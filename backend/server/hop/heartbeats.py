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
from hop.checks.block import BLOCK_DEFAULT_INTERVAL, block_targets_for_agent, load_block_config
from hop.checks.ipquality import load_ipq_config
from hop.checks.route_settings import load_route_config
from hop.checks.tasks import (
    SCHEDULED_TASK_KINDS, SCHEDULE_GRACE_SECONDS, bump_node_trigger, trigger_map_for_kind,
)
from hop.errors import Problem
from hop.monitoring.latency_settings import load_cn_latency_display, load_intl_latency_config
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


class Heartbeats:
    def _flush_loop(self):
        while not self._maint_stop.wait(3.0):
            try:
                self.flush_dirty_heartbeats()
            except sqlite3.Error:
                logging.exception('Heartbeat flush failed, keeping pending counters for retry')

    @staticmethod
    def _write_history(c, nid, now, uptime, ipv6, metrics, probe, metrics_at, probe_at):
        bucket = now // BUCKET_SECONDS * BUCKET_SECONDS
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
            prev_v6_egress = resolve_ipv6_egress(row)
            public_state_changed = (row['last_seen'] is None or now - row['last_seen'] >= ONLINE_SECONDS
                                    or (hw is not None and hw != row['hardware_json'])
                                    or (geo is not None and geo != row['geo_json'])
                                    or (ipv6 is not None and ipv6 != row['ipv6_configured']))
            c.execute(
                'UPDATE nodes SET last_seen=?,hostname=COALESCE(?,hostname),os=COALESCE(?,os),'
                'agent_version=COALESCE(?,agent_version),uptime_seconds=?,ipv6_configured=COALESCE(?,ipv6_configured),'
                'hardware_json=COALESCE(?,hardware_json),geo_json=COALESCE(?,geo_json) WHERE id=?',
                (*fields, hw, geo, nid),
            )
            next_exp = compute_auto_renew_date(row['expires_at'], row['auto_renew'], row['renew_cycle'], row['price'], fields[0])
            if next_exp and next_exp != row['expires_at']:
                c.execute('UPDATE nodes SET expires_at=?, last_auto_renew_at=? WHERE id=?', (next_exp, fields[0], row['id']))
                audit(c, 'auto_renew', row['id'], target_name=row['name'], detail=f"{row['expires_at']} → {next_exp}")
                public_state_changed = True
            if has_pub_ips:
                c.execute(
                    'UPDATE nodes SET public_ipv4=COALESCE(?,public_ipv4), '
                    'public_ipv6=CASE WHEN ? IS NOT NULL THEN ? WHEN ?=0 THEN NULL ELSE public_ipv6 END, '
                    'public_ip_at=? WHERE id=?',
                    (pub_v4, pub_v6, pub_v6, 0 if ipv6 is False else 1, fields[0], row['id']),
                )
                next_v6_egress = True if (pub_v6 or (ipv6 is not False and row['public_ipv6'])) else False
                if next_v6_egress != prev_v6_egress:
                    public_state_changed = True
            elif ipv6 is False:
                c.execute('UPDATE nodes SET public_ipv6=NULL WHERE id=?', (row['id'],))
                if prev_v6_egress is not False:
                    public_state_changed = True
            if not row['group_name'] and not row['group_manual'] and geo is not None:
                try:
                    auto_grp=auto_group_from_geo(json.loads(geo), row['location'])
                except Exception:
                    auto_grp=''
                if auto_grp:
                    c.execute('UPDATE nodes SET group_name=? WHERE id=?',(auto_grp,row['id']))
                    public_state_changed = True
            will_auto_publish = bool(row['auto_publish'] and not row['published'])
            if will_auto_publish:
                c.execute('UPDATE nodes SET published=1,auto_publish=0 WHERE id=?',(row['id'],))
                audit(c,'publish',row['id'],target_name=row['name'],detail='首次心跳自动发布')
                public_state_changed = True
            for k,blob in (('metrics',metrics),('management_probe',probe)):
                if blob is not None: c.execute(f'UPDATE nodes SET {k}_json=?,{k}_at=? WHERE id=?',(blob,fields[0],row['id']))
            if body.get('metrics') is not None:
                record_heartbeat_traffic(c, row, body.get('metrics'), fields[0], uptime_seconds=uptime)
            self._write_history(c, nid, now, uptime, ipv6 if ipv6 is not None else row['ipv6_configured'],
                                metrics, probe, now if metrics is not None else None,
                                now if probe is not None else None)
            if self._history_bucket != bucket:
                c.execute('DELETE FROM heartbeats WHERE bucket<?', (bucket - HISTORY_SECONDS,))
                c.execute('DELETE FROM telemetry_history WHERE bucket<?', (bucket - HISTORY_SECONDS,))
            hb_now=fields[0]
            c.execute(
                "UPDATE scheduled_tasks SET status='expired' WHERE node_id=? AND status='pending' AND run_at<?",
                (row['id'], hb_now - SCHEDULE_GRACE_SECONDS),
            )
            due_rows=c.execute(
                "SELECT id,kind,options_json FROM scheduled_tasks WHERE node_id=? AND status='pending' AND run_at<=? ORDER BY run_at,id",
                (row['id'], hb_now),
            ).fetchall()
            due_kinds=set()
            due_route_opts=None
            if due_rows:
                due_ids=[r['id'] for r in due_rows]
                due_kinds={r['kind'] for r in due_rows}
                for dr in due_rows:
                    if dr['kind']=='route':
                        try:
                            loaded=json.loads(dr['options_json']) if dr['options_json'] else {}
                        except ValueError:
                            loaded={}
                        if not isinstance(loaded,dict) or not loaded:
                            due_route_opts={}
                        elif due_route_opts is None:
                            due_route_opts=loaded
                        elif due_route_opts:
                            merged={}
                            for key in ('regions','carriers','protocols'):
                                a=due_route_opts.get(key) or []
                                b=loaded.get(key) or []
                                if a and b:
                                    merged[key]=list(dict.fromkeys([*a,*b]))
                            due_route_opts=merged
                ph=','.join('?' for _ in due_ids)
                c.execute(
                    f"UPDATE scheduled_tasks SET status='dispatched',dispatched_at=? WHERE id IN ({ph})",
                    (hb_now, *due_ids),
                )
                for dk in sorted(due_kinds):
                    audit(c, f'scheduled_{dk}_dispatch', row['id'])
            next_task = c.execute(
                "SELECT min(run_at) FROM scheduled_tasks WHERE node_id=? AND status='pending'", (nid,)
            ).fetchone()[0]
            row = dict(c.execute('SELECT * FROM nodes WHERE id=?', (nid,)).fetchone())
            hb_quota = evaluate_quotas_batch(c, [row], now_ts=now).get(nid)
            settings = self._read_settings(c, row)
        # The old cursor and pending deltas are now durable, even if response construction fails.
        if previous:
            self._evict_runtime(nid)
        self._history_bucket = bucket
        is_quota_exhausted = bool(hb_quota and hb_quota['exhausted'])
        if is_quota_exhausted:
            self.clear_node_peer_state(row['id'])
        with self.live_lock:
            if not is_quota_exhausted:
                for dk in due_kinds:
                    if dk in SCHEDULED_TASK_KINDS:
                        bump_node_trigger(trigger_map_for_kind(self, dk), row['id'], hb_now)
                if 'route' in due_kinds:
                    self.route_trigger_opts[row['id']]=due_route_opts or {}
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
        if public_state_changed:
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
        scfg=load_speed_config(c)
        icfg=load_ipq_config(c)
        rcfg=load_route_config(c)
        bcfg=load_block_config(c)
        cn_cfg=load_cn_latency_display(c)
        intl_cfg=load_intl_latency_config(c)
        ota_row=c.execute("SELECT value FROM app_settings WHERE key='agent.ota_global_trigger'").fetchone()
        global_ota_ts=int(ota_row['value']) if (ota_row and str(ota_row['value']).isdigit()) else 0
        return targets, scfg, icfg, rcfg, bcfg, cn_cfg, intl_cfg, global_ota_ts, load_report_interval(c)

    def _heartbeat_config(self, row, quota, settings):
        targets, scfg, icfg, rcfg, bcfg, cn_cfg, intl_cfg, global_ota_ts, report_iv = settings
        node_tests_cfg = parse_tests_config(row['tests_config_json'])
        is_quota_exhausted = bool(quota and quota['exhausted'])
        now_ts = int(time.time())
        with self.live_lock:
            route_trigger_filter=dict(self.route_trigger_opts.get(row['id']) or {})
            trigger_at=self.speed_triggers.get(row['id'],0)
            ipq_trigger_at=self.ipquality_triggers.get(row['id'],0)
            b_trig=self.benchmark_triggers.get(row['id']) or {}
            bgp_trigger_at=self.bgp_triggers.get(row['id'],0)
            route_trigger_at=self.route_triggers.get(row['id'],0)
            block_trigger_at=self.block_triggers.get(row['id'],0)
            node_last_runs={k:d.get(row['id'],0) for k,d in self.last_task_runs.items()}
            rep_ver=row['agent_version'] or ''
            if rep_ver and self.latest_agent_version and parse_semver(rep_ver)>=parse_semver(self.latest_agent_version):
                self.agent_upgrade_triggers.pop(row['id'], None)
                upg_trigger_at=0
            else:
                upg_trigger_at=max(self.agent_upgrade_triggers.get(row['id'],0), global_ota_ts)
            raw_ft = self.forward_enroll_tasks.get(row['id'])
            if raw_ft and int(raw_ft.get('expires_at', 0)) <= now_ts and raw_ft.get('status') in ('queued', 'dispatched'):
                self.forward_enroll_tasks.pop(row['id'], None)
                raw_ft = None
            fwd_task = dict(raw_ft) if raw_ft else None
        is_https=self.public_url.startswith('https://')
        stagger_sec=((int(row['id'])*47)%540) if is_https else 0
        if is_quota_exhausted:
            targets=[]
            any_lat_on = False
            speed_cfg={'enabled':False,'interval':scfg['interval'],'duration':SPEED_DURATION,'trigger_at':0,'last_run_at':node_last_runs['speedtest'],'stagger_sec':stagger_sec,'targets':[]}
            ipq_cfg={'enabled':False,'interval':icfg['interval'],'trigger_at':0,'last_run_at':node_last_runs['ipquality'],'stagger_sec':stagger_sec,'keys':{}}
            bench_cfg={'enabled':False,'interval':0 if node_last_runs['benchmark'] else 604800,'trigger_at':0,'last_run_at':node_last_runs['benchmark'],'stagger_sec':stagger_sec,'include_geekbench':False}
            bgp_cfg={'enabled':False,'interval':86400,'trigger_at':0,'last_run_at':node_last_runs['bgp'],'stagger_sec':stagger_sec}
            route_cfg={
                'enabled':False,'interval':int(rcfg['interval']),'initial_delay':int(rcfg['initial_delay']),
                'include_outbound':bool(rcfg['include_outbound']),'protocols':list(rcfg['protocols']),
                'trigger_at':0,'last_run_at':node_last_runs['route'],'stagger_sec':stagger_sec,'trigger_filter':{},
            }
            block_cfg={'enabled':False,'interval':int(bcfg.get('interval', BLOCK_DEFAULT_INTERVAL)),'trigger_at':0,'last_run_at':node_last_runs['block'],'stagger_sec':stagger_sec,'targets_v4':[],'targets_v6':[]}
        else:
            raw_cn_trace_targets = [
                {
                    'id': t['id'],
                    'category': t['category'],
                    'region': t['region'],
                    'carrier': t['carrier'],
                    'host': t['host'],
                    'port': t['port'],
                    'trace_enabled': bool(t['trace_enabled']),
                }
                for t in targets
                if t.get('category') == 'cn' and t.get('trace_enabled')
            ]
            targets = build_agent_observation_targets(
                targets,
                node_id=int(row['id']),
                cn_cfg=cn_cfg,
                intl_enabled=int(row['id']) in intl_cfg['node_ids'],
            )
            any_lat_on = True
            ipq_on = bool(node_tests_cfg['ipquality'])
            bench_on = bool(node_tests_cfg['benchmark'])
            bgp_on = bool(node_tests_cfg['bgp'])
            block_on = bool(node_tests_cfg['block'])
            route_node_set = {int(x) for x in (rcfg.get('node_ids') or []) if type(x) is int}
            route_target_set = set(rcfg.get('targets') or [])
            selected_cn_trace_targets = [
                t for t in raw_cn_trace_targets
                if f"{t.get('region')}:{t.get('carrier')}" in route_target_set
            ]
            trace_pool = (
                raw_cn_trace_targets
                if (route_trigger_at > 0 and route_trigger_filter)
                else selected_cn_trace_targets
            )
            node_in_route = int(row['id']) in route_node_set
            route_auto_on = bool(rcfg['enabled']) and node_in_route and bool(selected_cn_trace_targets)
            speed_targets = speed_targets_payload(scfg['targets'])
            speed_cfg={
                'enabled': is_https and scfg['enabled'] and bool(speed_targets),
                'interval': scfg['interval'],
                'duration': SPEED_DURATION,
                'trigger_at': trigger_at,
                'last_run_at': node_last_runs['speedtest'],
                'stagger_sec': stagger_sec,
                'targets': speed_targets,
            }
            ipq_keys={k:v for k,v in (icfg.get('keys') or {}).items() if v} if (is_https and ipq_on) else {}
            ipq_cfg={
                'enabled': is_https and icfg['enabled'] and ipq_on,
                'interval': icfg['interval'],
                'trigger_at': ipq_trigger_at if ipq_on else 0,
                'last_run_at': node_last_runs['ipquality'],
                'stagger_sec': stagger_sec,
                'keys': ipq_keys,
            }
            bench_cfg={
                'enabled': is_https and bench_on,
                # Hardware rarely changes: benchmark once after the machine joins, then only on request.
                'interval': 0 if node_last_runs['benchmark'] else 604800,
                'trigger_at': int(b_trig.get('trigger_at',0)) if bench_on else 0,
                'last_run_at': node_last_runs['benchmark'],
                'stagger_sec': stagger_sec,
                'include_geekbench': bool(b_trig.get('include_geekbench',False)) if bench_on else False,
            }
            bgp_cfg={
                'enabled': is_https and bgp_on,
                'interval': 86400,
                'trigger_at': bgp_trigger_at if bgp_on else 0,
                'last_run_at': node_last_runs['bgp'],
                'stagger_sec': stagger_sec,
            }
            eff_route_trigger = route_trigger_at if (trace_pool or not raw_cn_trace_targets) else 0
            route_cfg={
                'enabled': route_auto_on,
                'interval': int(rcfg['interval']),
                'initial_delay': int(rcfg['initial_delay']),
                'include_outbound': bool(rcfg['include_outbound']),
                'protocols': list(rcfg['protocols']),
                'trigger_at': eff_route_trigger,
                'last_run_at': node_last_runs['route'],
                'stagger_sec': stagger_sec,
                'trigger_filter': route_trigger_filter,
            }
            if trace_pool and (route_auto_on or eff_route_trigger > 0):
                route_cfg['trace_targets'] = trace_pool
            bt_v4, bt_v6 = block_targets_for_agent(bcfg) if block_on else ([], [])
            block_cfg={
                'enabled': bool(bcfg.get('enabled', True)) and block_on,
                'interval': int(bcfg.get('interval', BLOCK_DEFAULT_INTERVAL)),
                'trigger_at': block_trigger_at if block_on else 0,
                'last_run_at': node_last_runs['block'],
                'stagger_sec': stagger_sec,
                'targets_v4': bt_v4,
                'targets_v6': bt_v6,
            }
        hb_reply = {
            'targets': targets, 'probe_interval': OBS_BUCKET_SECONDS,
            'speed_config': speed_cfg, 'ipquality_config': ipq_cfg, 'benchmark_config': bench_cfg,
            'bgp_config': bgp_cfg, 'route_config': route_cfg, 'block_config': block_cfg,
        }
        if upg_trigger_at and self.latest_agent_version and self.latest_agent_sha256:
            hb_reply['agent_upgrade']={
                'target_version': self.latest_agent_version,
                'sha256': self.latest_agent_sha256,
                'trigger_at': upg_trigger_at,
            }
        if fwd_task and fwd_task.get('status') in ('queued', 'dispatched'):
            wait_ota = bool(
                is_https
                and upg_trigger_at
                and self.latest_agent_version
                and (not rep_ver or parse_semver(rep_ver) < (2, 13, 0))
            )
            if not wait_ota:
                hb_reply['forward_enroll'] = {
                    'panel_url': str(fwd_task['panel_url']),
                    'token': str(fwd_task['token']),
                    'trigger_at': int(fwd_task['trigger_at']),
                }
                with self.live_lock:
                    cur_ft = self.forward_enroll_tasks.get(row['id'])
                    if cur_ft and cur_ft.get('token') == fwd_task.get('token') and cur_ft.get('status') == 'queued':
                        cur_ft['status'] = 'dispatched'
        canonical = json.dumps(hb_reply, sort_keys=True, separators=(',', ':')).encode('utf-8')
        return dict(config=hb_reply, rev=hashlib.sha256(canonical).hexdigest()[:16],
                    hb_interval=max(5, report_iv) if is_quota_exhausted else report_iv, allow_peer=any_lat_on)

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
        sort_cfg = load_node_sort_config(c) if ordered else None
        if ordered:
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
            cn_cfg = None if admin else load_cn_latency_display(c)
            intl_cfg = None if admin else load_intl_latency_config(c)
        cn_disp = cn_cfg['items'] if cn_cfg else []
        cn_node_set = set(cn_cfg['node_ids']) if cn_cfg else set()
        cn_iv_val = int(cn_cfg['interval_sec']) if cn_cfg else 60
        intl_set = set(intl_cfg['node_ids']) if intl_cfg else set()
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
                cn_on = bool(cn_disp) and (nid in cn_node_set)
                item['cn_enabled'] = cn_on
                item['intl_enabled'] = nid in intl_set
                if cn_on and cn_iv_val < 60:
                    item['cn_probe_interval'] = cn_iv_val
                if quota := public_traffic_quota(quotas.get(nid), today):
                    item['traffic_quota'] = quota
                if nid in latencies:
                    item['live_latency'] = latencies[nid]
            items.append(item)
        payload = {'now': now, 'nodes': items}
        if admin:
            payload['latest_agent_version'] = self.latest_agent_version
        else:
            payload['cn_display'] = cn_disp
            payload['intl_enabled'] = any(item['id'] in intl_set for item in items)
        return payload
