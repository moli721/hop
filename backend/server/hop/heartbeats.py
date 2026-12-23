"""What happens when a machine reports in."""
from __future__ import annotations

import datetime
import hashlib
import json
import logging
import sqlite3
import time
from collections import deque

from hop.audit import audit
from hop.catalogs.speed import SPEED_DURATION, load_speed_config, speed_targets_payload
from hop.checks.block import block_targets_for_agent, load_block_config
from hop.checks.ipquality import load_ipq_config
from hop.checks.route_settings import load_route_config
from hop.checks.tasks import SCHEDULE_GRACE_SECONDS, bump_node_trigger, trigger_map_for_kind
from hop.errors import Problem
from hop.monitoring.latency_settings import load_cn_latency_display, load_intl_latency_config
from hop.monitoring.load_history import summarize
from hop.monitoring.observations import MAX_TARGETS
from hop.monitoring.traffic_ledger import (
    accrue_traffic_delta, build_agent_observation_targets, calc_billed_bytes, compute_traffic_delta,
    evaluate_quotas_batch, flush_accrued_traffic, parse_tests_config, parse_traffic_config,
    record_heartbeat_traffic,
)
from hop.nodes.agents import ONLINE_SECONDS, parse_semver
from hop.nodes.fields import auto_group_from_geo, telemetry_data
from hop.nodes.renewal import BEIJING_TZ, compute_auto_renew_date
from hop.nodes.sorting import load_node_sort_config, sort_node_rows
from hop.nodes.view import build_traffic_summaries, public_traffic_quota, resolve_ipv6_egress
from hop.settings import load_report_interval


LIVE_TELEMETRY_LIMIT = 3600
HEARTBEAT_FLUSH_INTERVAL = 15
BUCKET_SECONDS = 300
OBS_BUCKET_SECONDS = 60
HISTORY_SECONDS = 90 * 86400


# What the pages show about a machine: when one of these changes, they are told at once.
PUBLIC_COLUMNS = ('hardware_json', 'geo_json', 'ipv6_configured', 'expires_at', 'group_name', 'published')


def _merged_route_options(tasks) -> dict:
    """One scope that covers every due route task; what any of them leaves open stays open."""
    scopes = [json.loads(task['options_json'] or '{}') for task in tasks if task['kind'] == 'route']
    return {
        key: list(dict.fromkeys(value for scope in scopes for value in scope[key]))
        for key in ('regions', 'carriers', 'protocols') if scopes and all(scope.get(key) for scope in scopes)
    }


class Heartbeats:
    def _flush_loop(self):
        while not self._maint_stop.wait(3.0):
            try:
                self.flush_dirty_heartbeats()
            except sqlite3.Error:
                logging.exception('Heartbeat flush failed, keeping pending counters for retry')

    def _write_history(self, c, nid, now, uptime, ipv6, metrics, probe, metrics_at, probe_at):
        bucket = now // BUCKET_SECONDS * BUCKET_SECONDS
        if metrics is not None:
            readings = {p['seen_at']: p['metrics'] for p in self.live_telemetry.get(nid, ())
                        if p['seen_at'] >= bucket and p['metrics'] is not None}
            # The latest reading may not be among those kept yet.
            readings[metrics_at] = json.loads(metrics)
            metrics = json.dumps(summarize(list(readings.values())))
        c.execute(
            'INSERT INTO heartbeats(node_id,bucket,seen_at,uptime_seconds,ipv6_configured) VALUES(?,?,?,?,?) '
            'ON CONFLICT(node_id,bucket) DO UPDATE SET seen_at=excluded.seen_at,'
            'uptime_seconds=excluded.uptime_seconds,ipv6_configured=excluded.ipv6_configured',
            (nid, bucket, now, uptime, ipv6),
        )
        if metrics is not None or probe is not None:
            c.execute(
                'INSERT INTO telemetry_history VALUES(?,?,?,?,?,?) ON CONFLICT(node_id,bucket) DO UPDATE SET '
                'metrics_json=COALESCE(excluded.metrics_json,telemetry_history.metrics_json),'
                'management_probe_json=COALESCE(excluded.management_probe_json,telemetry_history.management_probe_json),'
                'metrics_at=COALESCE(excluded.metrics_at,telemetry_history.metrics_at),'
                'management_probe_at=COALESCE(excluded.management_probe_at,telemetry_history.management_probe_at)',
                (nid, bucket, metrics, probe, metrics_at, probe_at),
            )

    def _write_dirty(self, c, rt):
        nid = rt['id']
        updated = c.execute(
            'UPDATE nodes SET last_seen=?,uptime_seconds=?,metrics_json=?,metrics_at=? '
            'WHERE id=? AND agent_hash=?',
            (rt['last_seen'], rt['uptime_seconds'], rt['metrics_json'], rt['metrics_at'], nid, rt['agent_hash']),
        )
        if not updated.rowcount:
            return
        self._write_history(c, nid, rt['last_seen'], rt['uptime_seconds'], rt['ipv6_configured'],
                            rt['metrics_json'] if rt['metrics_dirty'] else None, None,
                            rt['metrics_at'] if rt['metrics_dirty'] else None, None)
        flush_accrued_traffic(c, nid, rt['cursor'] if rt['metrics_dirty'] else None, rt['pending_daily'])

    def flush_dirty_heartbeats(self, force: bool = False):
        with self._heartbeat_lock:
            now = int(time.time())
            with self.live_lock:
                dirty = [rt for rt in self.node_runtime.values() if rt['dirty'] and
                         (force or now - rt['last_flush_at'] >= HEARTBEAT_FLUSH_INTERVAL)]
            if not dirty:
                return
            with self.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                for rt in dirty:
                    self._write_dirty(c, rt)
                quotas = evaluate_quotas_batch(c, dirty, now_ts=now)
            # Only discard deltas after the context manager has committed successfully.
            with self.live_lock:
                for rt in dirty:
                    rt['quota'] = quotas.get(rt['id'])
                    rt['pending_daily'].clear()
                    rt.update(dirty=False, metrics_dirty=False, last_flush_at=now)
                self.traffic_cache = self.admin_traffic_cache = None

    def _evict_runtime(self, nid):
        with self.live_lock:
            rt = self.node_runtime.pop(nid, None)
            if rt:
                self._agent_nodes.pop(rt['agent_hash'], None)

    @staticmethod
    def _quota_crossed(rt, delta):
        quota = rt['quota']
        if not quota or quota['exhausted']:
            return False
        rx = quota['cycle_rx_bytes'] + delta['delta_rx']
        tx = quota['cycle_tx_bytes'] + delta['delta_tx']
        for day in rt['pending_daily'].values():
            rx += day['rx_bytes']
            tx += day['tx_bytes']
        used = calc_billed_bytes(rx, tx, quota['mode']) + rt['offset']
        threshold = 100 if quota['warn_reached'] else quota['warn_pct']
        return used * 100 >= quota['limit_bytes'] * threshold

    def _try_accrue(self, rt, body, fields, metrics, bucket):
        now, host, os_val, version, uptime, ipv6 = fields
        if (not rt or now - rt['last_seen'] >= ONLINE_SECONDS or rt['auto_publish']
                or now - rt['last_flush_at'] >= HEARTBEAT_FLUSH_INTERVAL
                or rt['last_db_bucket'] != bucket
                or (metrics is not None and not rt['has_telemetry'])
                or (rt['next_scheduled_at'] is not None and rt['next_scheduled_at'] <= now)
                or any(k in body for k in ('hardware', 'geo', 'public_ips', 'management_probe'))
                or any(value is not None and value != rt[key] for key, value in (
                    ('hostname', host), ('os', os_val), ('agent_version', version), ('ipv6_configured', ipv6)))
                or compute_auto_renew_date(rt['expires_at'], rt['auto_renew'], rt['renew_cycle'], rt['price'], now)):
            return False
        if metrics is not None:
            delta = compute_traffic_delta(*rt['cursor'][:3], body['metrics'], now, uptime)
            if self._quota_crossed(rt, delta):
                return False
            rt['cursor'] = accrue_traffic_delta(rt['pending_daily'], delta, now)
            rt.update(metrics_json=metrics, metrics_dict=json.loads(metrics), metrics_at=now, metrics_dirty=True)
        rt.update(last_seen=now, uptime_seconds=uptime, dirty=True)
        return True

    def heartbeat(self, agent, body, fields, hw, geo, metrics, probe, public_ips):
        with self._heartbeat_lock:
            now = int(time.time())
            fields = (now, *fields)
            bucket = now // BUCKET_SECONDS * BUCKET_SECONDS
            with self.live_lock:
                rt = self.node_runtime.get(self._agent_nodes.get(agent))
                cfg_ver = (self.obs_version, self.settings_version)
                hit = self._try_accrue(rt, body, fields, metrics, bucket)
            if not hit:
                rt = self._sync_heartbeat(agent, body, fields, hw, geo, metrics, probe, public_ips, rt, cfg_ver)
            elif rt['cfg_ver'] != cfg_ver:
                with self.connection() as c:
                    c.execute('BEGIN')
                    settings = self._read_settings(c, rt)
                config = self._heartbeat_config(rt, rt['quota'], settings)
                with self.live_lock:
                    rt.update(config, cfg_ver=cfg_ver)

            nid = rt['id']
            with self.live_lock:
                self.public_nodes_cache = self.public_live_cache = None
                if metrics is not None or probe is not None:
                    buf = self.live_telemetry.setdefault(nid, deque(maxlen=LIVE_TELEMETRY_LIMIT))
                    buf.append(dict(seen_at=now, metrics_at=now if metrics is not None else None,
                                    management_probe_at=now if probe is not None else None,
                                    metrics=rt['metrics_dict'] if metrics is not None else None,
                                    management_probe=json.loads(probe) if probe is not None else None))
                    while buf and buf[0]['seen_at'] < now - 3600:
                        buf.popleft()
                probes = self.pop_peer_probes_for_agent(nid) if rt['allow_peer'] and nid in self.peer_probe_queue else []
            self.sse.notify(rt['published'])
            reply = {'ok': True, 'rev': rt['rev'], 'hb_interval': rt['hb_interval']}
            need_meta = not rt['hardware_json']
            if (isinstance(body.get('config_rev'), str) and body['config_rev'] == rt['rev']
                    and not probes and not need_meta):
                return reply
            reply.update(rt['config'], peer_probes=probes)
            if need_meta:
                reply['need_meta'] = True
            return reply

    def _sync_heartbeat(self, agent, body, fields, hw, geo, metrics, probe, public_ips, previous, cfg_ver):
        now, _, _, version, uptime, ipv6 = fields
        pub_v4, pub_v6, has_pub_ips = public_ips
        bucket = now // BUCKET_SECONDS * BUCKET_SECONDS
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if previous and previous['dirty']:
                self._write_dirty(c, previous)
            row = c.execute('SELECT * FROM nodes WHERE agent_hash=?', (agent,)).fetchone()
            if not row:
                raise Problem(401, '此机器的凭据无效或已撤销')
            nid = row['id']
            changed_version = version is not None and version != row['agent_version']
            c.execute(
                'UPDATE nodes SET last_seen=?,hostname=COALESCE(?,hostname),os=COALESCE(?,os),'
                'agent_version=COALESCE(?,agent_version),uptime_seconds=?,ipv6_configured=COALESCE(?,ipv6_configured),'
                'hardware_json=COALESCE(?,hardware_json),geo_json=COALESCE(?,geo_json) WHERE id=?',
                (*fields, hw, geo, nid),
            )
            next_exp = compute_auto_renew_date(row['expires_at'], row['auto_renew'], row['renew_cycle'], row['price'], now)
            if next_exp:
                c.execute('UPDATE nodes SET expires_at=?, last_auto_renew_at=? WHERE id=?', (next_exp, now, nid))
                audit(c, 'auto_renew', nid, target_name=row['name'], detail=f"{row['expires_at']} → {next_exp}")
            if has_pub_ips:
                c.execute(
                    'UPDATE nodes SET public_ipv4=COALESCE(?,public_ipv4), '
                    'public_ipv6=CASE WHEN ? IS NOT NULL THEN ? WHEN ?=0 THEN NULL ELSE public_ipv6 END, '
                    'public_ip_at=? WHERE id=?',
                    (pub_v4, pub_v6, pub_v6, 0 if ipv6 is False else 1, now, nid),
                )
            elif ipv6 is False:
                c.execute('UPDATE nodes SET public_ipv6=NULL WHERE id=?', (nid,))
            if not row['group_name'] and not row['group_manual'] and geo is not None:
                c.execute('UPDATE nodes SET group_name=? WHERE id=?', (auto_group_from_geo(json.loads(geo), row['location']), nid))
            will_auto_publish = bool(row['auto_publish'] and not row['published'])
            if will_auto_publish:
                c.execute('UPDATE nodes SET published=1,auto_publish=0 WHERE id=?', (nid,))
                audit(c, 'publish', nid, target_name=row['name'], detail='首次心跳自动发布')
            for k,blob in (('metrics',metrics),('management_probe',probe)):
                if blob is not None: c.execute(f'UPDATE nodes SET {k}_json=?,{k}_at=? WHERE id=?',(blob,now,nid))
            if body.get('metrics') is not None:
                record_heartbeat_traffic(c, row, body['metrics'], now, uptime_seconds=uptime)
            self._write_history(c, nid, now, uptime, ipv6 if ipv6 is not None else row['ipv6_configured'],
                                metrics, probe, now if metrics is not None else None,
                                now if probe is not None else None)
            if self._history_bucket != bucket:
                c.execute('DELETE FROM heartbeats WHERE bucket<?', (bucket - HISTORY_SECONDS,))
                c.execute('DELETE FROM telemetry_history WHERE bucket<?', (bucket - HISTORY_SECONDS,))
            c.execute(
                "UPDATE scheduled_tasks SET status='expired' WHERE node_id=? AND status='pending' AND run_at<?",
                (nid, now - SCHEDULE_GRACE_SECONDS),
            )
            due = c.execute(
                "SELECT id,kind,options_json FROM scheduled_tasks "
                "WHERE node_id=? AND status='pending' AND run_at<=? ORDER BY run_at,id",
                (nid, now),
            ).fetchall()
            c.executemany(
                "UPDATE scheduled_tasks SET status='dispatched',dispatched_at=? WHERE id=?",
                [(now, task['id']) for task in due],
            )
            due_kinds = sorted({task['kind'] for task in due})
            for kind in due_kinds:
                audit(c, f'scheduled_{kind}_dispatch', nid)
            next_task = c.execute(
                "SELECT min(run_at) FROM scheduled_tasks WHERE node_id=? AND status='pending'", (nid,)
            ).fetchone()[0]
            before, row = row, dict(c.execute('SELECT * FROM nodes WHERE id=?', (nid,)).fetchone())
            hb_quota = evaluate_quotas_batch(c, [row], now_ts=now).get(nid)
            settings = self._read_settings(c, row)
        # The old cursor and pending deltas are now durable, even if response construction fails.
        if previous:
            self._evict_runtime(nid)
        self._history_bucket = bucket
        paused = bool(hb_quota and hb_quota['exhausted'])
        if paused:
            self.clear_node_peer_state(nid)
        with self.live_lock:
            if not paused:
                for kind in due_kinds:
                    bump_node_trigger(trigger_map_for_kind(self, kind), nid, now)
                if 'route' in due_kinds:
                    self.route_trigger_opts[nid] = _merged_route_options(due)
            if due_kinds or will_auto_publish or changed_version:
                self.settings_version += 1
                cfg_ver = (cfg_ver[0], cfg_ver[1] + 1)
        config = self._heartbeat_config(row, hb_quota, settings)
        traffic_cfg = parse_traffic_config(row['traffic_config_json'])
        offset = traffic_cfg['offset_bytes']
        if hb_quota and traffic_cfg['offset_cycle'] not in ('', hb_quota['cycle_key']):
            offset = 0
        row.update(
            config, cfg_ver=cfg_ver, quota=hb_quota, offset=offset, next_scheduled_at=next_task,
            cursor=(row['net_rx_cursor'], row['net_tx_cursor'], row['net_cursor_at'], False),
            pending_daily={}, last_db_bucket=bucket, last_flush_at=now, dirty=False, metrics_dirty=False,
            metrics_dict=json.loads(row['metrics_json']) if row['metrics_json'] else None,
            has_telemetry=max(row['metrics_at'] or 0, row['management_probe_at'] or 0) >= bucket,
        )
        with self.live_lock:
            if self.fast_lane:
                self.node_runtime[nid] = row
                self._agent_nodes[agent] = nid
            self.traffic_cache = self.admin_traffic_cache = None
        if (before['last_seen'] is None or now - before['last_seen'] >= ONLINE_SECONDS
                or any(before[key] != row[key] for key in PUBLIC_COLUMNS)
                or resolve_ipv6_egress(before) != resolve_ipv6_egress(row)):
            self.invalidate_public_nodes(clear_reports=will_auto_publish)
            self.node_changed(nid)
        if changed_version:
            self.admin_event('ota_updated', nid)
        return row

    @staticmethod
    def _read_settings(c, row):
        targets=[dict(r) for r in c.execute(
            'SELECT t.id,t.category,t.region,t.carrier,t.host,t.port,t.trace_enabled,t.protocol,t.interval_sec '
            'FROM observation_targets t WHERE t.enabled=1 '
            'AND (t.peer_node_id IS NULL OR t.peer_node_id!=?) '
            "AND (t.category!='custom' OR EXISTS(SELECT 1 FROM target_nodes tn WHERE tn.target_id=t.id AND tn.node_id=?)) "
            'ORDER BY t.sort_order, t.id LIMIT ?',
            (row['id'], row['id'], MAX_TARGETS),
        )]
        ota_row=c.execute("SELECT value FROM app_settings WHERE key='agent.ota_global_trigger'").fetchone()
        return (
            targets, load_speed_config(c), load_ipq_config(c), load_route_config(c), load_block_config(c),
            load_cn_latency_display(c), load_intl_latency_config(c), int(ota_row[0]) if ota_row else 0,
            load_report_interval(c),
        )

    def _heartbeat_config(self, row, quota, settings):
        """What the agent does from now on; a machine that used up its traffic measures nothing."""
        targets, scfg, icfg, rcfg, bcfg, cn_cfg, intl_cfg, global_ota_ts, report_iv = settings
        nid = row['id']
        paused = bool(quota and quota['exhausted'])
        tests = parse_tests_config(row['tests_config_json'])
        version = parse_semver(row['agent_version'])
        with self.live_lock:
            triggers = {
                kind: trigger_map_for_kind(self, kind).get(nid, 0)
                for kind in ('speedtest', 'ipquality', 'bgp', 'route', 'block')
            }
            benchmark = self.benchmark_triggers.get(nid) or {}
            triggers['benchmark'] = benchmark.get('trigger_at', 0)
            trace_filter = {} if paused else dict(self.route_trigger_opts.get(nid) or {})
            last_runs = {kind: runs.get(nid, 0) for kind, runs in self.last_task_runs.items()}
            upgrade_at = max(self.agent_upgrade_triggers.get(nid, 0), global_ota_ts)
            if row['agent_version'] and self.latest_agent_version and version >= parse_semver(self.latest_agent_version):
                self.agent_upgrade_triggers.pop(nid, None)
                upgrade_at = 0
            attach = self.forward_enroll_tasks.get(nid)
            waiting = attach and attach.get('status') in ('queued', 'dispatched')
            if waiting and attach.get('expires_at', 0) <= time.time():
                del self.forward_enroll_tasks[nid]
                waiting = False
            attach = dict(attach) if waiting else None
        is_https = self.public_url.startswith('https://')
        stagger_sec = nid * 47 % 540 if is_https else 0
        allowed = {kind: tests.get(kind, True) and not paused for kind in last_runs}

        def check(kind, enabled, interval, **options):
            return {
                'enabled': bool(enabled and allowed[kind]),
                'interval': interval,
                'trigger_at': triggers[kind] if allowed[kind] else 0,
                'last_run_at': last_runs[kind],
                'stagger_sec': stagger_sec,
                **options,
            }

        speed_targets = [] if paused else speed_targets_payload(scfg['targets'])
        block_v4, block_v6 = block_targets_for_agent(bcfg) if allowed['block'] else ([], [])
        traceable = [] if paused else [
            {
                **{key: t[key] for key in ('id', 'category', 'region', 'carrier', 'host', 'port')},
                'trace_enabled': True,
            }
            for t in targets if t['category'] == 'cn' and t['trace_enabled']
        ]
        chosen = [t for t in traceable if f"{t['region']}:{t['carrier']}" in rcfg['targets']]
        # A trace asked for with its own scope may go to lines that are not on the schedule.
        trace_pool = traceable if triggers['route'] and trace_filter else chosen
        route_cfg = check(
            'route', rcfg['enabled'] and nid in rcfg['node_ids'] and chosen, rcfg['interval'],
            initial_delay=rcfg['initial_delay'], include_outbound=rcfg['include_outbound'],
            protocols=rcfg['protocols'], trigger_filter=trace_filter,
        )
        if traceable and not trace_pool:
            route_cfg['trigger_at'] = 0
        if trace_pool and (route_cfg['enabled'] or route_cfg['trigger_at']):
            route_cfg['trace_targets'] = trace_pool
        config = {
            'targets': [] if paused else build_agent_observation_targets(
                targets, node_id=nid, cn_cfg=cn_cfg, intl_enabled=nid in intl_cfg['node_ids'],
            ),
            'probe_interval': OBS_BUCKET_SECONDS,
            'speed_config': check(
                'speedtest', is_https and scfg['enabled'] and speed_targets, scfg['interval'],
                duration=SPEED_DURATION, targets=speed_targets,
            ),
            'ipquality_config': check(
                'ipquality', is_https and icfg['enabled'], icfg['interval'],
                keys={k: v for k, v in icfg['keys'].items() if v} if is_https and allowed['ipquality'] else {},
            ),
            # Hardware rarely changes: benchmark once after the machine joins, then only on request.
            'benchmark_config': check(
                'benchmark', is_https, 0 if last_runs['benchmark'] else 604800,
                include_geekbench=bool(allowed['benchmark'] and benchmark.get('include_geekbench')),
            ),
            'bgp_config': check('bgp', is_https, 86400),
            'route_config': route_cfg,
            'block_config': check('block', bcfg['enabled'], bcfg['interval'], targets_v4=block_v4, targets_v6=block_v6),
        }
        if upgrade_at and self.latest_agent_version and self.latest_agent_sha256:
            config['agent_upgrade'] = {
                'target_version': self.latest_agent_version,
                'sha256': self.latest_agent_sha256,
                'trigger_at': upgrade_at,
            }
        # Agents before 2.13 cannot attach the forwarder: let the upgrade go first.
        upgrade_first = is_https and upgrade_at and self.latest_agent_version and version < (2, 13, 0)
        if attach and not upgrade_first:
            config['forward_enroll'] = {key: attach[key] for key in ('panel_url', 'token', 'trigger_at')}
            with self.live_lock:
                current = self.forward_enroll_tasks.get(nid)
                if current and current.get('token') == attach['token'] and current.get('status') == 'queued':
                    current['status'] = 'dispatched'
        canonical = json.dumps(config, sort_keys=True, separators=(',', ':')).encode('utf-8')
        return dict(config=config, rev=hashlib.sha256(canonical).hexdigest()[:16],
                    hb_interval=max(5, report_iv) if paused else report_iv, allow_peer=not paused)

    def _node_snapshot(self, c, *, admin=False, ordered=False):
        """Pin a WAL snapshot before copying the matching uncommitted daily counters."""
        where = '' if admin else 'WHERE published=1'
        order = 'DESC' if admin else 'ASC'
        pending = {}
        live = {}
        latencies = {}
        with self._heartbeat_lock:
            c.execute('BEGIN')
            rows = [dict(r) for r in c.execute(f'SELECT * FROM nodes {where} ORDER BY id {order}')]
            with self.live_lock:
                for row in rows:
                    nid = row['id']
                    rt = self.node_runtime.get(nid)
                    if (rt and rt['agent_hash'] == row['agent_hash']
                            and rt['last_seen'] >= (row['last_seen'] or 0)):
                        for key in ('last_seen', 'uptime_seconds', 'metrics_json', 'metrics_at',
                                    'management_probe_json', 'management_probe_at'):
                            row[key] = rt[key]
                        if rt['pending_daily']:
                            pending[nid] = {day: dict(d) for day, d in rt['pending_daily'].items()}
                    if pts := self.live_telemetry.get(nid):
                        live[nid] = [pts[-1]]
                    if nid in self.live_latencies:
                        latencies[nid] = self.live_latencies[nid]
        sort_cfg = None
        if ordered:
            sort_cfg = load_node_sort_config(c)
            rows = sort_node_rows(rows, sort_cfg)
        ids = [r['id'] for r in rows]
        now = int(time.time())
        traffic = build_traffic_summaries(c, ids, live, pending_traffic=pending, now_ts=now)
        quotas = evaluate_quotas_batch(c, rows, now_ts=now, pending_traffic=pending)
        return rows, sort_cfg, traffic, quotas, latencies

    def live_payload(self, channel):
        admin = channel == 'admin'
        with self.connection() as c:
            rows, _, traffic, quotas, latencies = self._node_snapshot(c, admin=admin)
            cn_cfg = load_cn_latency_display(c)
            intl_nodes = load_intl_latency_config(c)['node_ids']
        now = int(time.time())
        today = datetime.datetime.fromtimestamp(now, BEIJING_TZ).date()
        items = []
        for row in rows:
            nid = row['id']
            seen = row['last_seen']
            online = row['agent_hash'] and seen is not None and now - seen < ONLINE_SECONDS
            item = {
                'id': nid,
                'status': 'pending' if seen is None else ('online' if online else 'offline'),
                'last_seen': seen,
                'uptime_seconds': row['uptime_seconds'],
                'ipv6_configured': None if row['ipv6_configured'] is None else bool(row['ipv6_configured']),
                'ipv6_egress': resolve_ipv6_egress(row),
                **telemetry_data(row),
                'metrics_at': row['metrics_at'],
                'management_probe_at': row['management_probe_at'],
                'traffic_summary': traffic.get(nid),
            }
            if admin:
                version = row['agent_version']
                item.update(
                    agent_version=version, published=bool(row['published']), connected=bool(row['agent_hash']),
                    ota_capable=bool(version and parse_semver(version) >= (2, 10, 0)),
                    agent_outdated=bool(row['agent_hash'] and version and self.latest_agent_version
                                        and parse_semver(version) < parse_semver(self.latest_agent_version)),
                    traffic_quota=quotas.get(nid),
                )
                metrics = item['metrics'] or {}
                rates = [metrics.get(k) for k in ('rx_bytes_per_second', 'tx_bytes_per_second')]
                if row['metrics_at'] is not None and any(rate is not None for rate in rates):
                    item['bw_point'] = [row['metrics_at'], *rates]
            else:
                item['cn_enabled'] = bool(cn_cfg['items']) and nid in cn_cfg['node_ids']
                item['intl_enabled'] = nid in intl_nodes
                if item['cn_enabled'] and cn_cfg['interval_sec'] < 60:
                    item['cn_probe_interval'] = cn_cfg['interval_sec']
                if quota := public_traffic_quota(quotas.get(nid), today):
                    item['traffic_quota'] = quota
                if nid in latencies:
                    item['live_latency'] = latencies[nid]
            items.append(item)
        payload = {'now': now, 'nodes': items}
        if admin:
            payload['latest_agent_version'] = self.latest_agent_version
        else:
            payload['cn_display'] = cn_cfg['items']
            payload['intl_enabled'] = any(item['intl_enabled'] for item in items)
        return payload
