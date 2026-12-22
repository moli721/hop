"""Tools that change machines, start checks and run commands over SSH."""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from hop.audit import audit
from hop.checks.tasks import (
    MAX_PENDING_SCHEDULED_TASKS, MAX_SCHEDULE_AHEAD_SECONDS, bump_node_trigger,
    expire_and_prune_scheduled_tasks, parse_route_options, parse_target_node_ids, parse_task_kind,
    resolve_connected_node_ids, trigger_map_for_kind,
)
from hop.forwarding.bridge import ForwarderBridgeError
from hop.forwarding.nodes import redact_forwarder_text
from hop.mcp.arguments import ToolError
from hop.monitoring.latency_rollup import enqueue_latency_purge
from hop.monitoring.observations import MAX_TARGETS, validate_target
from hop.monitoring.peer_probes import parse_probe_pairs_post
from hop.monitoring.traffic_ledger import (
    apply_cycle_reset_offset, apply_cycle_used_target, evaluate_quotas_batch, format_bytes_human,
    parse_tests_config, parse_traffic_config, serialize_tests_config, serialize_traffic_config,
    validate_tests_config, validate_traffic_config,
)
from hop.nodes.agents import parse_semver
from hop.nodes.fields import auto_group_from_geo, node_fields, text
from hop.nodes.overview import apply_target_to_nodes_overview, prune_overview_latency_for_target
from hop.nodes.renewal import validate_auto_renew, validate_expires_at, validate_renew_cycle
from hop.nodes.sorting import next_node_sort_order
from hop.schema import next_node_id, next_target_id


class ManageTools:
    def _tool_node_manage(self, args: dict[str, Any], token_row: dict[str, Any]) -> dict[str, Any]:

        action = args['action']

        if action == 'create':
            name_val = (args.get('name') or '').strip()
            if not name_val:
                raise ToolError('创建机器需要填写 name', code='invalid_params')
            cbody = {
                'name': name_val,
                'provider': args.get('provider', ''),
                'location': args.get('location', ''),
                'specs': args.get('specs', ''),
                'price': args.get('price', ''),
                'group_name': args.get('group_name', ''),
            }
            fields = node_fields(cbody)
            exp_val = validate_expires_at(args.get('expires_at', ''))
            ar_val = validate_auto_renew(args.get('auto_renew', False))
            rc_val = validate_renew_cycle(args.get('renew_cycle', ''))
            if not exp_val or exp_val == 'permanent':
                ar_val = False
                rc_val = ''
            elif not ar_val:
                rc_val = ''
            c_ts_cfg = validate_tests_config(args.get('tests_config'))
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                nid = next_node_id(c)
                next_ord = next_node_sort_order(c)
                c.execute(
                    'INSERT INTO nodes(id,name,provider,location,specs,price,expires_at,auto_renew,renew_cycle,'
                    'group_name,group_manual,sort_order,traffic_config_json,tests_config_json) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (
                        nid, *fields[:5], exp_val, 1 if ar_val else 0, rc_val,
                        fields[5], 1 if fields[5] else 0, next_ord,
                        serialize_traffic_config(None), serialize_tests_config(c_ts_cfg),
                    ),
                )
                det = ' · '.join(x for x in (fields[1], fields[2], fields[4]) if x)
                audit(c, 'create', nid, target_name=fields[0], detail=det)
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_node_manage',
                    node_id=nid, target_name=fields[0], detail='创建机器档案',
                )
            self.server.admin_event('node_changed', nid)
            return {'ok': True, 'action': 'create', 'node_id': nid, 'name': fields[0]}

        if action == 'update':
            nid_arg = args.get('node_id')
            if type(nid_arg) is not int:
                raise ToolError('update 操作需提供整数 node_id', code='invalid_params')
            nid = int(nid_arg)
            bridge = self.server.forwarder_bridge
            link = None
            with self.server.node_mutation() as (c, prepare):
                prepare(nid)
                row = c.execute('SELECT * FROM nodes WHERE id=?', (nid,)).fetchone()
                if row is None:
                    raise ToolError(f'机器不存在（node_id={nid}）', code='node_not_found')
                merged_body = {
                    'name': args.get('name', row['name']),
                    'provider': args.get('provider', row['provider']),
                    'location': args.get('location', row['location']),
                    'specs': args.get('specs', row['specs']),
                    'price': args.get('price', row['price']),
                    'group_name': args.get('group_name', row['group_name']),
                }
                manual_flag = (
                    (1 if text(merged_body, 'group_name', 80) else 0)
                    if 'group_name' in args
                    else int(row['group_manual'] or 0)
                )
                nf = node_fields(merged_body)
                if bridge.enabled:
                    link = c.execute(
                        'SELECT forwarder_node_id, sync_name FROM forwarder_node_links WHERE monitor_node_id=?', (nid,)
                    ).fetchone()
                exp_val = validate_expires_at(args['expires_at']) if 'expires_at' in args else row['expires_at']
                ar_val = validate_auto_renew(args['auto_renew']) if 'auto_renew' in args else bool(row['auto_renew'])
                rc_val = validate_renew_cycle(args['renew_cycle']) if 'renew_cycle' in args else (row['renew_cycle'] or '')
                if not exp_val or exp_val == 'permanent':
                    ar_val = False
                    rc_val = ''
                elif not ar_val:
                    rc_val = ''
                if not nf[5] and not manual_flag and row['geo_json']:
                    try:
                        auto_grp = auto_group_from_geo(json.loads(row['geo_json']), nf[2])
                    except Exception:
                        auto_grp = ''
                    if auto_grp:
                        nf[5] = auto_grp
                cur_ts_cfg = parse_tests_config(row['tests_config_json'])
                next_ts_cfg = (
                    validate_tests_config(args.get('tests_config'), cur_ts_cfg)
                    if 'tests_config' in args
                    else cur_ts_cfg
                )
                c.execute(
                    'UPDATE nodes SET name=?,provider=?,location=?,specs=?,price=?,expires_at=?,auto_renew=?,'
                    'renew_cycle=?,group_name=?,group_manual=?,tests_config_json=? WHERE id=?',
                    (
                        *nf[:5], exp_val, 1 if ar_val else 0, rc_val,
                        nf[5], manual_flag, serialize_tests_config(next_ts_cfg), nid,
                    ),
                )
                snap_det = ' · '.join(x for x in (nf[1], nf[2], nf[4], exp_val) if x)
                audit(c, 'edit', nid, target_name=nf[0], detail=snap_det)
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_node_manage',
                    node_id=nid, target_name=nf[0], detail=f'更新机器配置（{snap_det or "常规字段"}）',
                )
            self.server.invalidate_public_nodes()
            forwarder_warning = ''
            if link and link['sync_name'] and nf[0] != row['name']:
                try:
                    bridge.rename_node(int(link['forwarder_node_id']), nf[0])
                except ForwarderBridgeError as exc:
                    forwarder_warning = redact_forwarder_text(str(exc))
            self.server.node_changed(nid)
            res: dict[str, Any] = {'ok': True, 'action': 'update', 'node_id': nid, 'name': nf[0]}
            if forwarder_warning:
                res['forwarder_warning'] = forwarder_warning
            return res

        if action == 'set_published':
            pub = args.get('published')
            if type(pub) is not bool:
                raise ToolError('set_published 需提供布尔值 published', code='invalid_params')
            nids = list(dict.fromkeys(args.get('node_ids') or ([args['node_id']] if type(args.get('node_id')) is int else [])))
            if not nids:
                raise ToolError('set_published 需提供 node_id 或 node_ids', code='invalid_params')
            ph = ','.join('?' for _ in nids)
            updated = 0
            skipped = 0
            with self.server.node_mutation() as (c, prepare):
                prepare(*nids)
                found = {
                    int(r['id']): r
                    for r in c.execute(f'SELECT id, name, agent_hash, last_seen FROM nodes WHERE id IN ({ph})', (*nids,)).fetchall()
                }
                if not found:
                    raise ToolError('目标机器不存在', code='node_not_found')
                for nid in nids:
                    row = found.get(nid)
                    if not row:
                        continue
                    if pub and not (row['agent_hash'] and row['last_seen']):
                        skipped += 1
                        continue
                    c.execute('UPDATE nodes SET published=?, auto_publish=0 WHERE id=?', (1 if pub else 0, nid))
                    updated += 1
                if pub and updated == 0 and skipped > 0:
                    raise ToolError('所选机器尚未收到 Agent 首次心跳，无法公开展示', code='conflict')
                act_lbl = '上架公开展示' if pub else '隐藏下架'
                single_id = nids[0] if len(nids) == 1 else None
                tname = str(found[single_id]['name']) if single_id in found else f'{updated} 台机器'
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_node_manage',
                    node_id=single_id, target_name=tname, detail=f'{act_lbl}（成功 {updated} 台，跳过 {skipped} 台）',
                )
            self.server.bump_obs_version(invalidate=True)
            self.server.node_changed()
            return {'ok': True, 'action': 'set_published', 'published': pub, 'updated': updated, 'skipped': skipped}

        if action == 'batch_group':
            nids = list(dict.fromkeys(args.get('node_ids') or ([args['node_id']] if type(args.get('node_id')) is int else [])))
            if not nids:
                raise ToolError('batch_group 需提供 node_ids 或 node_id', code='invalid_params')
            grp = text({'group_name': args.get('group_name', '')}, 'group_name', 80)
            manual = 1 if grp else 0
            ph = ','.join('?' for _ in nids)
            updated = 0
            with self.server.node_mutation() as (c, prepare):
                prepare(*nids)
                found = {
                    int(r['id']): r
                    for r in c.execute(f'SELECT id, geo_json, location FROM nodes WHERE id IN ({ph})', (*nids,)).fetchall()
                }
                if not found:
                    raise ToolError('选中的机器均不存在', code='node_not_found')
                for nid in nids:
                    row = found.get(nid)
                    if not row:
                        continue
                    next_grp = grp
                    if not next_grp and row['geo_json']:
                        try:
                            next_grp = auto_group_from_geo(json.loads(row['geo_json']), row['location'] or '')
                        except Exception:
                            next_grp = ''
                    c.execute('UPDATE nodes SET group_name=?, group_manual=? WHERE id=?', (next_grp, manual, nid))
                    updated += 1
                g_lbl = f'归入分组「{grp}」' if grp else '恢复按地区自动归组'
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_node_manage',
                    node_id=None, target_name=f'{updated} 台机器', detail=g_lbl,
                )
            self.server.bump_obs_version(invalidate=True)
            self.server.node_changed()
            return {'ok': True, 'action': 'batch_group', 'group_name': grp, 'updated': updated}

        if action == 'upgrade_agent':
            req_ids = list(dict.fromkeys(args.get('node_ids') or ([args['node_id']] if type(args.get('node_id')) is int else [])))
            now_ts = int(time.time())
            latest_ver = self.server.latest_agent_version or ''
            latest_tup = parse_semver(latest_ver) if latest_ver else (0, 0, 0)
            with self.server.connection() as c:
                if req_ids:
                    ph = ','.join('?' for _ in req_ids)
                    rows = c.execute(
                        f'SELECT id, name, agent_hash, agent_version FROM nodes WHERE id IN ({ph}) ORDER BY id',
                        (*req_ids,),
                    ).fetchall()
                else:
                    rows = c.execute(
                        'SELECT id, name, agent_hash, agent_version FROM nodes WHERE agent_hash IS NOT NULL ORDER BY id'
                    ).fetchall()
                queued_ids: list[int] = []
                already_latest: list[int] = []
                for r in rows:
                    if not r['agent_hash']:
                        continue
                    av_tup = parse_semver(r['agent_version'] or '')
                    if latest_tup > (0, 0, 0) and av_tup >= latest_tup:
                        already_latest.append(int(r['id']))
                        continue
                    queued_ids.append(int(r['id']))
                if queued_ids:
                    c.execute('BEGIN IMMEDIATE')
                    if not req_ids:
                        c.execute(
                            "INSERT INTO app_settings(key,value) VALUES('agent.ota_global_trigger',?) "
                            'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                            (str(now_ts),),
                        )
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_node_manage',
                        node_id=(queued_ids[0] if len(queued_ids) == 1 else None),
                        target_name=f'{len(queued_ids)} 台机器',
                        detail=f'触发远程 OTA 升级 → v{latest_ver}',
                    )
            if queued_ids:
                with self.server.live_lock:
                    for nid in queued_ids:
                        bump_node_trigger(self.server.agent_upgrade_triggers, nid, now_ts)
                    self.server.settings_version += 1
            return {
                'ok': True,
                'action': 'upgrade_agent',
                'latest_agent_version': latest_ver,
                'queued_ids': queued_ids,
                'already_latest_ids': already_latest,
            }

        if action == 'delete':
            if args.get('confirm') is not True:
                raise ToolError('删除机器属于不可逆高危操作，必须显式传入 confirm=true', code='confirm_required')
            nid_arg = args.get('node_id')
            if type(nid_arg) is not int:
                raise ToolError('delete 操作需提供整数 node_id', code='invalid_params')
            nid = int(nid_arg)
            also_del_forwarder = bool(args.get('also_delete_forwarder', True))
            force_forwarder = bool(args.get('force_forwarder', False))
            bridge = self.server.forwarder_bridge

            with self.server.forwarder_link_lock:
                if bridge.enabled and also_del_forwarder:
                    with self.server.connection() as c:
                        link = c.execute(
                            'SELECT forwarder_node_id FROM forwarder_node_links JOIN nodes ON id=monitor_node_id WHERE monitor_node_id=?',
                            (nid,),
                        ).fetchone()
                    if link is not None:
                        fid = int(link[0])
                        self.server.forwarder_orchestrator.wait_for_nodes(frozenset({fid}), timeout=35.0)
                        try:
                            del_res = bridge.delete_node(fid, force=force_forwarder, auto_force_unreachable=True)
                            if del_res.get('ok') is not True:
                                raise ToolError('转发服务未确认删除，已保留本地机器', code='forwarder_delete_failed')
                        except ForwarderBridgeError as exc:
                            if not (exc.status == 404 and exc.code == 'node_not_found'):
                                if exc.status == 409 or exc.code in ('node_in_use', 'subscription_policy'):
                                    raise ToolError(
                                        f'该机器在转发服务中仍挂载着链路或订阅，请先解除后再删除：{exc.message}',
                                        code='node_in_use',
                                    ) from exc
                                raise

                with self.server.node_mutation() as (c, prepare):
                    prepare(nid)
                    row = c.execute('SELECT * FROM nodes WHERE id=?', (nid,)).fetchone()
                    if row is None:
                        raise ToolError(f'机器不存在（node_id={nid}）', code='node_not_found')
                    snap_name = str(row['name'])
                    for tbl in (
                        'heartbeats', 'telemetry_history', 'node_traffic_daily', 'node_reports',
                        'route_traces', 'route_changes', 'speed_samples', 'benchmark_samples',
                        'scheduled_tasks', 'block_checks', 'target_nodes',
                    ):
                        c.execute(f'DELETE FROM {tbl} WHERE node_id=?', (nid,))
                    enqueue_latency_purge(c, 'node', nid)
                    c.execute(
                        'DELETE FROM alert_states WHERE state_key IN (?,?,?,?) OR state_key LIKE ?',
                        (f'node_online:{nid}', f'expiry:{nid}', f'route:{nid}', f'traffic:{nid}', f'block:{nid}:%'),
                    )
                    peer_tids = [
                        int(r['id'])
                        for r in c.execute('SELECT id FROM observation_targets WHERE peer_node_id=?', (nid,)).fetchall()
                    ]
                    if peer_tids:
                        peer_ph = ','.join('?' for _ in peer_tids)
                        for ptid in peer_tids:
                            enqueue_latency_purge(c, 'target', ptid)
                        c.execute(f'DELETE FROM route_traces WHERE target_id IN ({peer_ph})', (*peer_tids,))
                        c.execute(f'DELETE FROM route_changes WHERE target_id IN ({peer_ph})', (*peer_tids,))
                        c.execute(f'DELETE FROM observation_targets WHERE id IN ({peer_ph})', (*peer_tids,))
                        for ptid in peer_tids:
                            prune_overview_latency_for_target(c, ptid, keep_node_ids=set())
                    c.execute('DELETE FROM forwarder_node_links WHERE monitor_node_id=?', (nid,))
                    c.execute('DELETE FROM forwarder_manual_unlinks WHERE monitor_node_id=?', (nid,))
                    c.execute('DELETE FROM forwarder_pending_tickets WHERE monitor_node_id=?', (nid,))
                    c.execute('DELETE FROM forwarder_ssh_deployments WHERE monitor_node_id=?', (nid,))
                    c.execute('DELETE FROM nodes WHERE id=?', (nid,))
                    with self.server.live_lock:
                        for attr in (
                            'live_telemetry', 'live_latencies', 'speed_triggers', 'ipquality_triggers',
                            'benchmark_triggers', 'bgp_triggers', 'route_triggers', 'route_trigger_opts',
                            'block_triggers', 'agent_upgrade_triggers',
                        ):
                            getattr(self.server, attr).pop(nid, None)
                        self.server.traffic_cache = None
                        self.server.admin_traffic_cache = None
                    self.server.clear_node_peer_state(nid)
                    self.server.clear_node_task_runs(nid)
                    audit(c, 'delete', nid, target_name=snap_name)
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_node_manage',
                        node_id=nid, target_name=snap_name, detail='永久删除机器档案',
                    )
            self.server.wake_latency_purge()
            self.server.bump_obs_version(invalidate=True)
            self.server.node_changed(nid)
            return {'ok': True, 'action': 'delete', 'deleted_node_id': nid, 'name': snap_name}

        raise ToolError(f'不支持的操作：{action}', code='invalid_params')

    def _tool_traffic_calibrate(self, args: dict[str, Any], token_row: dict[str, Any]) -> dict[str, Any]:
        now = int(time.time())
        with self.server.connection() as c:
            pre_row = self._resolve_monitor_node(c, node_id=args.get('node_id'), name=args.get('name'))
            assert pre_row is not None
            nid = int(pre_row['id'])

        with self.server.node_mutation() as (c, prepare):
            prepare(nid)
            row = c.execute('SELECT * FROM nodes WHERE id=?', (nid,)).fetchone()
            if row is None:
                raise ToolError(f'机器不存在（node_id={nid}）', code='node_not_found')
            cur_cfg = parse_traffic_config(row['traffic_config_json'])
            patch: dict[str, Any] = {}
            if 'limit_gb' in args and args['limit_gb'] is not None:
                patch['limit_bytes'] = int(round(float(args['limit_gb']) * (1024**3)))
            elif 'limit_bytes' in args and args['limit_bytes'] is not None:
                patch['limit_bytes'] = int(args['limit_bytes'])
            for k in ('mode', 'reset_mode', 'reset_day', 'warn_pct'):
                if k in args and args[k] is not None:
                    patch[k] = args[k]

            next_cfg, target_used = validate_traffic_config(patch, cur_cfg)
            if args.get('reset_cycle_now') is True:
                next_cfg = apply_cycle_reset_offset(c, nid, next_cfg, row['expires_at'], now_ts=now)
            elif 'set_used_gb' in args and args['set_used_gb'] is not None:
                used_bytes = int(round(float(args['set_used_gb']) * (1024**3)))
                next_cfg = apply_cycle_used_target(c, nid, next_cfg, row['expires_at'], used_bytes, now_ts=now)
            elif target_used is not None:
                next_cfg = apply_cycle_used_target(c, nid, next_cfg, row['expires_at'], target_used, now_ts=now)

            c.execute("DELETE FROM alert_states WHERE state_key=?", (f'traffic:{nid}',))
            c.execute(
                'UPDATE nodes SET traffic_config_json=? WHERE id=?',
                (serialize_traffic_config(next_cfg), nid),
            )
            updated_row = c.execute('SELECT * FROM nodes WHERE id=?', (nid,)).fetchone()
            quota_after = evaluate_quotas_batch(c, [updated_row], now_ts=now).get(nid)
            lim_txt = format_bytes_human(int(next_cfg['limit_bytes'])) if int(next_cfg['limit_bytes']) > 0 else '不限额'
            self._record_write_audit(
                c, token_row=token_row, tool_name='hop_traffic_calibrate',
                node_id=nid, target_name=str(row['name']),
                detail=f'配额 {lim_txt} · 模式 {next_cfg["mode"]}',
            )

        self.server.invalidate_public_nodes()
        self.server.node_changed(nid)
        return {
            'ok': True,
            'node_id': nid,
            'node_name': str(row['name']),
            'traffic_config': next_cfg,
            'traffic_quota': quota_after,
        }

    def _tool_probe_trigger(self, args: dict[str, Any], token_row: dict[str, Any]) -> dict[str, Any]:

        action = args['action']
        now = int(time.time())

        if action == 'trigger_now':
            kind = args.get('kind')
            if kind not in ('speedtest', 'route', 'ipquality', 'bgp', 'block', 'benchmark'):
                raise ToolError('trigger_now 需指定有效 kind（speedtest/route/ipquality/bgp/block/benchmark）', code='invalid_params')
            req_ids = parse_target_node_ids(args.get('node_ids'))
            route_opts = parse_route_options(args.get('route_options')) if kind == 'route' else {}
            inc_gb = bool(args.get('include_geekbench', False))

            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                valid_ids = resolve_connected_node_ids(c, req_ids, now_ts=now, enforce_quota=True)
                for nid in valid_ids:
                    audit(c, f'{kind}_trigger', nid)
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_probe_trigger',
                    node_id=(valid_ids[0] if len(valid_ids) == 1 else None),
                    target_name=f'{len(valid_ids)} 台机器',
                    detail=f'即时触发 {kind} 检测',
                )

            trig_ts = now
            with self.server.live_lock:
                if kind == 'benchmark':
                    for nid in valid_ids:
                        last = self.server.benchmark_triggers.get(nid, {}).get('trigger_at', 0)
                        trig_ts = max(now, int(last) + 1)
                        self.server.benchmark_triggers[nid] = {'trigger_at': trig_ts, 'include_geekbench': inc_gb}
                elif kind == 'bgp':
                    for nid in valid_ids:
                        trig_ts = bump_node_trigger(self.server.bgp_triggers, nid, now)
                else:
                    tmap = trigger_map_for_kind(self.server, kind)
                    for nid in valid_ids:
                        trig_ts = bump_node_trigger(tmap, nid, now)
                        if kind == 'route':
                            self.server.route_trigger_opts[nid] = route_opts
            self.server.settings_changed()
            return {'ok': True, 'action': 'trigger_now', 'kind': kind, 'node_ids': valid_ids, 'trigger_at': trig_ts}

        if action == 'peer_probe':
            pairs, force = parse_probe_pairs_post({
                'pairs': args.get('pairs'),
                'force': bool(args.get('force', False)),
            })
            with self.server.connection() as c:
                res = self.server.request_peer_probes(c, pairs, force=force, enqueue=True)
            return {'ok': True, 'action': 'peer_probe', 'results': res}

        if action == 'schedule':
            kind = parse_task_kind(args.get('kind'))
            req_ids = parse_target_node_ids(args.get('node_ids'), limit=100)
            run_at = args.get('run_at')
            if type(run_at) is not int or run_at < now - 60 or run_at > now + MAX_SCHEDULE_AHEAD_SECONDS:
                raise ToolError('run_at 须为未来 30 天内的 Unix 时间戳', code='invalid_params')
            sched_opts = parse_route_options(args.get('route_options')) if kind == 'route' else {}
            sched_opts_json = json.dumps(sched_opts, ensure_ascii=False, separators=(',', ':')) if sched_opts else None
            task_ids: list[int] = []
            with self.server.node_mutation() as (c, prepare):
                prepare(*req_ids)
                expire_and_prune_scheduled_tasks(c, now)
                valid_ids = resolve_connected_node_ids(c, req_ids, now_ts=now, enforce_quota=True)
                pending_total = int(c.execute("SELECT count(*) FROM scheduled_tasks WHERE status='pending'").fetchone()[0])
                if pending_total + len(valid_ids) > MAX_PENDING_SCHEDULED_TASKS:
                    raise ToolError('待执行预约任务已达上限', code='rate_limited')
                for nid in valid_ids:
                    tid = int(c.execute(
                        "INSERT INTO scheduled_tasks(kind,node_id,run_at,status,created_at,options_json) VALUES(?,?,?,'pending',?,?)",
                        (kind, nid, run_at, now, sched_opts_json),
                    ).lastrowid)
                    task_ids.append(tid)
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_probe_trigger',
                    node_id=(valid_ids[0] if len(valid_ids) == 1 else None),
                    target_name=f'{len(valid_ids)} 台机器',
                    detail=f'预约 {kind} 检测 @ {run_at}',
                )
            return {'ok': True, 'action': 'schedule', 'kind': kind, 'run_at': run_at, 'task_ids': task_ids}

        if action == 'cancel_schedule':
            tid = args.get('task_id')
            if type(tid) is not int:
                raise ToolError('cancel_schedule 需提供整数 task_id', code='invalid_params')
            with self.server.node_mutation() as (c, prepare):
                row = c.execute('SELECT id, node_id, status FROM scheduled_tasks WHERE id=?', (tid,)).fetchone()
                if row is None:
                    raise ToolError(f'预约任务不存在（task_id={tid}）', code='not_found')
                prepare(int(row['node_id']))
                if row['status'] != 'pending':
                    raise ToolError('该预约任务已执行或已取消', code='conflict')
                c.execute("UPDATE scheduled_tasks SET status='cancelled' WHERE id=?", (tid,))
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_probe_trigger',
                    node_id=int(row['node_id']), target_name=f'预约任务 #{tid}', detail='取消定时预约',
                )
            return {'ok': True, 'action': 'cancel_schedule', 'task_id': tid}

        if action == 'create_custom_target':
            tcfg_raw = args.get('target_config')
            if not isinstance(tcfg_raw, dict):
                raise ToolError('create_custom_target 需提供 target_config 对象', code='invalid_params')
            allow_lb = self.server.public_url.startswith('http://')
            cfg = validate_target({**tcfg_raw, 'category': 'custom'}, allow_loopback=allow_lb)
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                if int(c.execute('SELECT count(*) FROM observation_targets').fetchone()[0]) >= MAX_TARGETS:
                    raise ToolError(f'观测端点最多支持 {MAX_TARGETS} 个', code='limit_exceeded')
                bind_ids = cfg['node_ids'] or []
                if bind_ids:
                    ph = ','.join('?' for _ in bind_ids)
                    found = {r[0] for r in c.execute(f'SELECT id FROM nodes WHERE id IN ({ph})', (*bind_ids,)).fetchall()}
                    if len(found) != len(bind_ids):
                        raise ToolError('关联机器列表中包含不存在的机器', code='node_not_found')
                tid = next_target_id(c)
                c.execute(
                    'INSERT INTO observation_targets(id,name,category,region,carrier,host,port,peer_node_id,'
                    'trace_enabled,enabled,protocol,interval_sec,sort_order,created_at) '
                    'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (
                        tid, cfg['name'], 'custom', '', '', cfg['host'], cfg['port'], None,
                        0, cfg['enabled'], cfg['protocol'], cfg['interval_sec'], cfg['sort_order'], now,
                    ),
                )
                if bind_ids:
                    c.executemany(
                        'INSERT OR IGNORE INTO target_nodes(target_id,node_id) VALUES(?,?)',
                        [(tid, nid) for nid in bind_ids],
                    )
                    if tcfg_raw.get('set_as_overview') is True:
                        apply_target_to_nodes_overview(c, tid, bind_ids)
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_probe_trigger',
                    node_id=None, target_name=f"端点「{cfg['name']}」",
                    detail=f"创建自定义探测 {cfg['protocol'].upper()} {cfg['host']}:{cfg['port']}",
                )
            self.server.targets_changed()
            return {'ok': True, 'action': 'create_custom_target', 'target_id': tid, 'name': cfg['name']}

        if action == 'update_custom_target':
            tid = args.get('target_id')
            tcfg_raw = args.get('target_config')
            if type(tid) is not int or not isinstance(tcfg_raw, dict):
                raise ToolError('update_custom_target 需提供整数 target_id 与 target_config', code='invalid_params')
            allow_lb = self.server.public_url.startswith('http://')
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                existing = c.execute(
                    "SELECT * FROM observation_targets WHERE id=? AND category='custom'", (tid,)
                ).fetchone()
                if existing is None:
                    raise ToolError(f'自定义探测任务不存在（target_id={tid}）', code='not_found')
                merged = {
                    k: tcfg_raw.get(k, existing[k])
                    for k in ('name', 'host', 'port', 'enabled', 'protocol', 'interval_sec', 'sort_order')
                }
                merged['category'] = 'custom'
                if 'target' in tcfg_raw:
                    merged['target'] = tcfg_raw['target']
                if 'node_ids' in tcfg_raw:
                    merged['node_ids'] = tcfg_raw['node_ids']
                cfg = validate_target(merged, allow_loopback=allow_lb)
                if cfg['node_ids'] is not None:
                    bind_ids = cfg['node_ids']
                    if bind_ids:
                        ph = ','.join('?' for _ in bind_ids)
                        found = {r[0] for r in c.execute(f'SELECT id FROM nodes WHERE id IN ({ph})', (*bind_ids,)).fetchall()}
                        if len(found) != len(bind_ids):
                            raise ToolError('关联机器列表中包含不存在的机器', code='node_not_found')
                    c.execute('DELETE FROM target_nodes WHERE target_id=?', (tid,))
                    if bind_ids:
                        c.executemany(
                            'INSERT OR IGNORE INTO target_nodes(target_id,node_id) VALUES(?,?)',
                            [(tid, nid) for nid in bind_ids],
                        )
                    prune_overview_latency_for_target(c, tid, keep_node_ids=set(bind_ids))
                c.execute(
                    'UPDATE observation_targets SET name=?,host=?,port=?,enabled=?,protocol=?,interval_sec=?,sort_order=? '
                    'WHERE id=?',
                    (cfg['name'], cfg['host'], cfg['port'], cfg['enabled'], cfg['protocol'], cfg['interval_sec'], cfg['sort_order'], tid),
                )
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_probe_trigger',
                    node_id=None, target_name=f"端点「{cfg['name']}」", detail='更新自定义探测配置',
                )
            self.server.targets_changed()
            return {'ok': True, 'action': 'update_custom_target', 'target_id': tid}

        if action == 'delete_custom_target':
            tid = args.get('target_id')
            if type(tid) is not int:
                raise ToolError('delete_custom_target 需提供整数 target_id', code='invalid_params')
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                existing = c.execute(
                    "SELECT * FROM observation_targets WHERE id=? AND category='custom'", (tid,)
                ).fetchone()
                if existing is None:
                    raise ToolError(f'自定义探测任务不存在（target_id={tid}）', code='not_found')
                c.execute('DELETE FROM target_nodes WHERE target_id=?', (tid,))
                enqueue_latency_purge(c, 'target', tid)
                c.execute('DELETE FROM route_traces WHERE target_id=?', (tid,))
                c.execute('DELETE FROM route_changes WHERE target_id=?', (tid,))
                c.execute('DELETE FROM observation_targets WHERE id=?', (tid,))
                prune_overview_latency_for_target(c, tid, keep_node_ids=set())
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_probe_trigger',
                    node_id=None, target_name=f"端点「{existing['name']}」", detail='删除自定义探测任务',
                )
            self.server.wake_latency_purge()
            self.server.targets_changed()
            return {'ok': True, 'action': 'delete_custom_target', 'deleted_target_id': tid}

        raise ToolError(f'不支持的操作：{action}', code='invalid_params')

    def _resolve_ssh_target(
        self, args: dict[str, Any]
    ) -> tuple[int, int | None, str]:
        """Resolve (forwarder_node_id, monitor_node_id_or_None, display_label) for hop_ssh_exec."""
        if not self.server.forwarder_bridge.enabled:
            raise ToolError('内置转发服务未启用，无法使用节点 SSH 远程执行功能', code='forwarder_disabled')

        req_fid = args.get('forwarder_node_id')
        req_pid = args.get('node_id')
        req_name = (args.get('node_name') or '').strip()

        with self.server.connection() as c:
            _fb, p2f, f2p, forwarder_by_id = self._forwarder_inventory_maps(c)
            if req_fid is not None:
                fid = int(req_fid)
                pid = f2p.get(fid)
                fmeta = forwarder_by_id.get(fid)
                label = str((fmeta or {}).get('name') or '')
                if not label and pid is not None:
                    prow = c.execute('SELECT name FROM nodes WHERE id=?', (pid,)).fetchone()
                    if prow:
                        label = str(prow['name'])
                return fid, pid, (label or f'转发节点 #{fid}')

            if req_pid is not None:
                prow = self._resolve_monitor_node(c, node_id=int(req_pid))
                assert prow is not None
                pid = int(prow['id'])
                fid_hit = p2f.get(pid)
                if fid_hit is None:
                    raise ToolError(
                        f"节点「{prow['name']}」(#{pid}) 尚未绑定转发服务 SSH 凭据，无法执行远程命令",
                        code='forwarder_unlinked',
                    )
                return fid_hit, pid, str(prow['name'])

            if req_name:
                prow = self._resolve_monitor_node(c, name=req_name, required=False)
                if prow is not None:
                    pid = int(prow['id'])
                    fid_hit = p2f.get(pid)
                    if fid_hit is None:
                        raise ToolError(
                            f"节点「{prow['name']}」(#{pid}) 尚未绑定转发服务 SSH 凭据，无法执行远程命令",
                            code='forwarder_unlinked',
                        )
                    return fid_hit, pid, str(prow['name'])
                q = req_name.lower()
                exact_f = [
                    (fid_k, fn)
                    for fid_k, fn in forwarder_by_id.items()
                    if str(fn.get('name') or '').strip().lower() == q
                ]
                if len(exact_f) == 1:
                    fid_k, fn = exact_f[0]
                    return fid_k, f2p.get(fid_k), str(fn.get('name') or f'#{fid_k}')
                part_f = [
                    (fid_k, fn)
                    for fid_k, fn in forwarder_by_id.items()
                    if q in str(fn.get('name') or '').strip().lower()
                ]
                if len(part_f) == 1:
                    fid_k, fn = part_f[0]
                    return fid_k, f2p.get(fid_k), str(fn.get('name') or f'#{fid_k}')
                if len(part_f) > 1:
                    cands = '、'.join(f"forwarder#{k} {v.get('name')}" for k, v in part_f[:6])
                    raise ToolError(f'名称「{req_name}」匹配到多台转发节点（{cands}），请指定精确 ID', code='ambiguous_node')
                raise ToolError(f'未找到名称匹配「{req_name}」的节点', code='node_not_found')

        raise ToolError('请提供 node_id、forwarder_node_id 或 node_name 以指定 SSH 目标机器', code='invalid_params')

    def _tool_ssh_exec(self, args: dict[str, Any], token_row: dict[str, Any]) -> dict[str, Any]:
        from hop.mcp import ssh as mcp_ssh

        command = args.get('command')
        if not isinstance(command, str) or not command.strip():
            raise ToolError('command 不能为空', code='invalid_params')
        timeout_sec = int(args.get('timeout_sec', 30))
        max_output_bytes = int(args.get('max_output_bytes', 65536))

        forwarder_nid, monitor_nid, node_label = self._resolve_ssh_target(args)
        ssh_res = mcp_ssh.execute_node_ssh(
            self.server,
            forwarder_node_id=forwarder_nid,
            node_label=node_label,
            command=command,
            timeout_sec=timeout_sec,
            max_output_bytes=max_output_bytes,
        )

        # Audit rule: pass monitor_nid ONLY when linked to a Hop node; otherwise strictly None!
        audit_nid: int | None = int(monitor_nid) if monitor_nid is not None else None
        cmd_preview = redact_forwarder_text(' '.join(command.strip().split())[:120])
        tok_name = str(token_row.get('name') or 'MCP')
        blocked = bool(ssh_res.get('blocked'))
        ok = bool(ssh_res.get('ok'))

        try:
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                if blocked:
                    audit(
                        c,
                        'mcp_ssh_blocked',
                        audit_nid,
                        target_name=node_label,
                        detail=f'[{tok_name}] 拦截: {ssh_res.get("error", "")} | {cmd_preview}',
                    )
                else:
                    st_txt = (
                        f'exit={ssh_res.get("exit_code")} ({ssh_res.get("duration_ms", 0)}ms)'
                        if ok
                        else f'失败: {ssh_res.get("error", "")}'
                    )
                    audit(
                        c,
                        'mcp_ssh_exec',
                        audit_nid,
                        target_name=node_label,
                        detail=f'[{tok_name}] {st_txt} | {cmd_preview}',
                    )
        except sqlite3.Error:
            pass

        payload: dict[str, Any] = {
            **ssh_res,
            'node_id': monitor_nid,
            'forwarder_node_id': forwarder_nid,
            'node_name': node_label,
        }
        if not ok:
            payload['_mcp_is_error'] = True
        return payload
