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
from hop.forwarding.bridge import ForwarderBridgeError, delete_linked_forwarder_node
from hop.forwarding.nodes import redact_forwarder_text
from hop.mcp import ssh as mcp_ssh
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
from hop.nodes.removal import delete_node_records
from hop.nodes.renewal import validate_auto_renew, validate_expires_at, validate_renew_cycle
from hop.nodes.sorting import next_node_sort_order
from hop.schema import next_node_id, next_target_id


GIB = 1024**3
_NODE_TEXTS = ('name', 'provider', 'location', 'specs', 'price', 'group_name')


class ManageTools:
    def _tool_node_manage(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        act = {
            'create': self._create_node,
            'update': self._update_node,
            'set_published': self._publish_nodes,
            'batch_group': self._group_nodes,
            'upgrade_agent': self._upgrade_agents,
            'delete': self._delete_node,
        }[args['action']]
        return {'ok': True, 'action': args['action'], **act(args, token)}

    def _create_node(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        if not (args.get('name') or '').strip():
            raise ToolError('创建机器需要填写 name', code='invalid_params')
        fields = node_fields({key: args.get(key, '') for key in _NODE_TEXTS})
        name, provider, location, _specs, price, group = fields
        renewal = _renewal(args, {'expires_at': '', 'auto_renew': 0, 'renew_cycle': ''})
        tests_config = validate_tests_config(args.get('tests_config'))
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            nid = next_node_id(c)
            c.execute(
                'INSERT INTO nodes(id,name,provider,location,specs,price,expires_at,auto_renew,renew_cycle,'
                'group_name,group_manual,sort_order,traffic_config_json,tests_config_json) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (nid, *fields[:5], *renewal, group, int(bool(group)), next_node_sort_order(c),
                 serialize_traffic_config(None), serialize_tests_config(tests_config)),
            )
            audit(c, 'create', nid, target_name=name, detail=' · '.join(filter(None, (provider, location, price))))
            self._log_write(token, 'hop_node_manage', '创建机器档案', node_id=nid, target=name, c=c)
        self.server.admin_event('node_changed', nid)
        return {'node_id': nid, 'name': name}

    def _update_node(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        nid = args.get('node_id')
        if nid is None:
            raise ToolError('update 操作需提供整数 node_id', code='invalid_params')
        bridge = self.server.forwarder_bridge
        link = None
        with self.server.node_mutation() as (c, prepare):
            prepare(nid)
            row = _machine(c, nid)
            fields = node_fields({key: args.get(key, row[key]) for key in _NODE_TEXTS})
            name, provider, location, _specs, price, group = fields
            manual = int(bool(group)) if 'group_name' in args else row['group_manual']
            if bridge.enabled:
                link = c.execute('SELECT forwarder_node_id, sync_name FROM forwarder_node_links WHERE monitor_node_id=?',
                                 (nid,)).fetchone()
            renewal = _renewal(args, row)
            if not group and not manual:
                group = _group_by_region(row['geo_json'], location)
            tests_config = parse_tests_config(row['tests_config_json'])
            if 'tests_config' in args:
                tests_config = validate_tests_config(args['tests_config'], tests_config)
            c.execute(
                'UPDATE nodes SET name=?,provider=?,location=?,specs=?,price=?,expires_at=?,auto_renew=?,'
                'renew_cycle=?,group_name=?,group_manual=?,tests_config_json=? WHERE id=?',
                (*fields[:5], *renewal, group, manual, serialize_tests_config(tests_config), nid),
            )
            summary = ' · '.join(filter(None, (provider, location, price, renewal[0])))
            audit(c, 'edit', nid, target_name=name, detail=summary)
            self._log_write(token, 'hop_node_manage', f'更新机器配置（{summary or "常规字段"}）', node_id=nid, target=name, c=c)
        self.server.invalidate_public_nodes()
        result = {'node_id': nid, 'name': name}
        if link and link['sync_name'] and name != row['name']:
            try:
                bridge.rename_node(link['forwarder_node_id'], name)
            except ForwarderBridgeError as exc:
                result['forwarder_warning'] = redact_forwarder_text(str(exc))
        self.server.node_changed(nid)
        return result

    def _publish_nodes(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        published = args.get('published')
        if published is None:
            raise ToolError('set_published 需提供布尔值 published', code='invalid_params')
        nids = _asked_nodes(args)
        if not nids:
            raise ToolError('set_published 需提供 node_id 或 node_ids', code='invalid_params')
        with self.server.node_mutation() as (c, prepare):
            prepare(*nids)
            found = _machines(c, nids)
            if not found:
                raise ToolError('目标机器不存在', code='node_not_found')
            ready = [r['id'] for r in found if not published or r['agent_hash'] and r['last_seen']]
            skipped = len(found) - len(ready)
            if not ready:
                raise ToolError('所选机器尚未收到 Agent 首次心跳，无法公开展示', code='conflict')
            c.executemany('UPDATE nodes SET published=?, auto_publish=0 WHERE id=?', [(int(published), nid) for nid in ready])
            self._log_write(
                token, 'hop_node_manage',
                f"{'上架公开展示' if published else '隐藏下架'}（成功 {len(ready)} 台，跳过 {skipped} 台）",
                node_id=_only(nids), target=found[0]['name'] if len(nids) == 1 else f'{len(ready)} 台机器', c=c)
        self.server.bump_obs_version(invalidate=True)
        self.server.node_changed()
        return {'published': published, 'updated': len(ready), 'skipped': skipped}

    def _group_nodes(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        nids = _asked_nodes(args)
        if not nids:
            raise ToolError('batch_group 需提供 node_ids 或 node_id', code='invalid_params')
        group = text({'group_name': args.get('group_name', '')}, 'group_name', 80)
        with self.server.node_mutation() as (c, prepare):
            prepare(*nids)
            found = _machines(c, nids)
            if not found:
                raise ToolError('选中的机器均不存在', code='node_not_found')
            c.executemany('UPDATE nodes SET group_name=?, group_manual=? WHERE id=?', [
                (group or _group_by_region(r['geo_json'], r['location']), int(bool(group)), r['id']) for r in found
            ])
            self._log_write(token, 'hop_node_manage', f'归入分组「{group}」' if group else '恢复按地区自动归组',
                            target=f'{len(found)} 台机器', c=c)
        self.server.bump_obs_version(invalidate=True)
        self.server.node_changed()
        return {'group_name': group, 'updated': len(found)}

    def _upgrade_agents(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        nids = _asked_nodes(args)
        now = int(time.time())
        latest = self.server.latest_agent_version or ''
        with self.server.connection() as c:
            machines = [r for r in _machines(c, nids or None) if r['agent_hash']]
            current = [
                r['id'] for r in machines
                if latest and parse_semver(r['agent_version'] or '') >= parse_semver(latest) > (0, 0, 0)
            ]
            queued = [r['id'] for r in machines if r['id'] not in current]
            if queued:
                c.execute('BEGIN IMMEDIATE')
                if not nids:
                    c.execute(
                        "INSERT INTO app_settings(key,value) VALUES('agent.ota_global_trigger',?) "
                        'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                        (str(now),),
                    )
                self._log_write(token, 'hop_node_manage', f'触发远程 OTA 升级 → v{latest}',
                                node_id=_only(queued), target=f'{len(queued)} 台机器', c=c)
        if queued:
            with self.server.live_lock:
                for nid in queued:
                    bump_node_trigger(self.server.agent_upgrade_triggers, nid, now)
                self.server.settings_version += 1
        return {'latest_agent_version': latest, 'queued_ids': queued, 'already_latest_ids': current}

    def _delete_node(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        if args.get('confirm') is not True:
            raise ToolError('删除机器属于不可逆高危操作，必须显式传入 confirm=true', code='confirm_required')
        nid = args.get('node_id')
        if nid is None:
            raise ToolError('delete 操作需提供整数 node_id', code='invalid_params')
        with self.server.forwarder_link_lock:
            if self.server.forwarder_bridge.enabled and args.get('also_delete_forwarder', True):
                delete_linked_forwarder_node(self.server, nid, force=bool(args.get('force_forwarder')))
            with self.server.node_mutation() as (c, prepare):
                prepare(nid)
                name = _machine(c, nid)['name']
                delete_node_records(c, nid)
                self.server.forget_node(nid)
                audit(c, 'delete', nid, target_name=name)
                self._log_write(token, 'hop_node_manage', '永久删除机器档案', node_id=nid, target=name, c=c)
        self.server.wake_latency_purge()
        self.server.bump_obs_version(invalidate=True)
        self.server.node_changed(nid)
        return {'deleted_node_id': nid, 'name': name}

    def _tool_traffic_calibrate(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        now = int(time.time())
        args = {key: value for key, value in args.items() if value is not None}
        with self.server.connection() as c:
            nid = self._need_node(c, args.get('node_id'), args.get('name'))['id']
        with self.server.node_mutation() as (c, prepare):
            prepare(nid)
            row = _machine(c, nid)
            patch = {key: args[key] for key in ('limit_bytes', 'mode', 'reset_mode', 'reset_day', 'warn_pct') if key in args}
            if 'limit_gb' in args:
                patch['limit_bytes'] = round(args['limit_gb'] * GIB)
            config, _ = validate_traffic_config(patch, parse_traffic_config(row['traffic_config_json']))
            if args.get('reset_cycle_now'):
                config = apply_cycle_reset_offset(c, nid, config, row['expires_at'], now_ts=now)
            elif 'set_used_gb' in args:
                config = apply_cycle_used_target(
                    c, nid, config, row['expires_at'], round(args['set_used_gb'] * GIB), now_ts=now)
            c.execute('DELETE FROM alert_states WHERE state_key=?', (f'traffic:{nid}',))
            c.execute('UPDATE nodes SET traffic_config_json=? WHERE id=?', (serialize_traffic_config(config), nid))
            quota = evaluate_quotas_batch(c, [_machine(c, nid)], now_ts=now).get(nid)
            limit = format_bytes_human(config['limit_bytes']) if config['limit_bytes'] > 0 else '不限额'
            self._log_write(token, 'hop_traffic_calibrate', f'配额 {limit} · 模式 {config["mode"]}',
                            node_id=nid, target=row['name'], c=c)
        self.server.invalidate_public_nodes()
        self.server.node_changed(nid)
        return {'ok': True, 'node_id': nid, 'node_name': row['name'], 'traffic_config': config, 'traffic_quota': quota}

    def _tool_probe_trigger(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        act = {
            'trigger_now': self._start_checks,
            'peer_probe': self._probe_peers,
            'schedule': self._schedule_checks,
            'cancel_schedule': self._cancel_scheduled_check,
            'create_custom_target': self._create_target,
            'update_custom_target': self._update_target,
            'delete_custom_target': self._delete_target,
        }[args['action']]
        return {'ok': True, 'action': args['action'], **act(args, token)}

    def _start_checks(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        kind = args.get('kind')
        if kind is None:
            raise ToolError('trigger_now 需指定有效 kind（speedtest/route/ipquality/bgp/block/benchmark）', code='invalid_params')
        nids = parse_target_node_ids(args.get('node_ids'))
        route_options = parse_route_options(args.get('route_options')) if kind == 'route' else {}
        now = trigger_at = int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            resolve_connected_node_ids(c, nids, now_ts=now, enforce_quota=True)
            for nid in nids:
                audit(c, f'{kind}_trigger', nid)
            self._log_write(token, 'hop_probe_trigger', f'即时触发 {kind} 检测',
                            node_id=_only(nids), target=f'{len(nids)} 台机器', c=c)
        with self.server.live_lock:
            for nid in nids:
                if kind == 'benchmark':
                    last = self.server.benchmark_triggers.get(nid, {}).get('trigger_at', 0)
                    trigger_at = max(now, last + 1)
                    self.server.benchmark_triggers[nid] = {
                        'trigger_at': trigger_at, 'include_geekbench': bool(args.get('include_geekbench'))}
                    continue
                triggers = self.server.bgp_triggers if kind == 'bgp' else trigger_map_for_kind(self.server, kind)
                trigger_at = bump_node_trigger(triggers, nid, now)
                if kind == 'route':
                    self.server.route_trigger_opts[nid] = route_options
        self.server.settings_changed()
        return {'kind': kind, 'node_ids': nids, 'trigger_at': trigger_at}

    def _probe_peers(self, args: dict[str, Any], _token: dict[str, Any]) -> dict[str, Any]:
        pairs, force = parse_probe_pairs_post({'pairs': args.get('pairs'), 'force': bool(args.get('force'))})
        with self.server.connection() as c:
            return {'results': self.server.request_peer_probes(c, pairs, force=force, enqueue=True)}

    def _schedule_checks(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        now = int(time.time())
        kind = parse_task_kind(args.get('kind'))
        nids = parse_target_node_ids(args.get('node_ids'), limit=100)
        run_at = args.get('run_at')
        if run_at is None or not now - 60 <= run_at <= now + MAX_SCHEDULE_AHEAD_SECONDS:
            raise ToolError('run_at 须为未来 30 天内的 Unix 时间戳', code='invalid_params')
        options = parse_route_options(args.get('route_options')) if kind == 'route' else {}
        options_json = json.dumps(options, ensure_ascii=False, separators=(',', ':')) if options else None
        with self.server.node_mutation() as (c, prepare):
            prepare(*nids)
            expire_and_prune_scheduled_tasks(c, now)
            resolve_connected_node_ids(c, nids, now_ts=now, enforce_quota=True)
            pending = c.execute("SELECT count(*) FROM scheduled_tasks WHERE status='pending'").fetchone()[0]
            if pending + len(nids) > MAX_PENDING_SCHEDULED_TASKS:
                raise ToolError('待执行预约任务已达上限', code='rate_limited')
            task_ids = [
                c.execute(
                    "INSERT INTO scheduled_tasks(kind,node_id,run_at,status,created_at,options_json) VALUES(?,?,?,'pending',?,?)",
                    (kind, nid, run_at, now, options_json),
                ).lastrowid
                for nid in nids
            ]
            self._log_write(token, 'hop_probe_trigger', f'预约 {kind} 检测 @ {run_at}',
                            node_id=_only(nids), target=f'{len(nids)} 台机器', c=c)
        return {'kind': kind, 'run_at': run_at, 'task_ids': task_ids}

    def _cancel_scheduled_check(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        task_id = args.get('task_id')
        if task_id is None:
            raise ToolError('cancel_schedule 需提供整数 task_id', code='invalid_params')
        with self.server.node_mutation() as (c, prepare):
            row = c.execute('SELECT node_id, status FROM scheduled_tasks WHERE id=?', (task_id,)).fetchone()
            if row is None:
                raise ToolError(f'预约任务不存在（task_id={task_id}）', code='not_found')
            prepare(row['node_id'])
            if row['status'] != 'pending':
                raise ToolError('该预约任务已执行或已取消', code='conflict')
            c.execute("UPDATE scheduled_tasks SET status='cancelled' WHERE id=?", (task_id,))
            self._log_write(token, 'hop_probe_trigger', '取消定时预约',
                            node_id=row['node_id'], target=f'预约任务 #{task_id}', c=c)
        return {'task_id': task_id}

    def _checked_target(self, config: dict[str, Any]) -> dict[str, Any]:
        return validate_target({**config, 'category': 'custom'}, allow_loopback=self.server.public_url.startswith('http://'))

    def _create_target(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        wanted = args.get('target_config')
        if wanted is None:
            raise ToolError('create_custom_target 需提供 target_config 对象', code='invalid_params')
        target = self._checked_target(wanted)
        nids = target['node_ids'] or []
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT count(*) FROM observation_targets').fetchone()[0] >= MAX_TARGETS:
                raise ToolError(f'观测端点最多支持 {MAX_TARGETS} 个', code='limit_exceeded')
            target_id = next_target_id(c)
            c.execute(
                'INSERT INTO observation_targets(id,name,category,region,carrier,host,port,peer_node_id,'
                'trace_enabled,enabled,protocol,interval_sec,sort_order,created_at) '
                "VALUES(:id,:name,'custom','','',:host,:port,NULL,0,:enabled,:protocol,:interval_sec,:sort_order,:now)",
                {**target, 'node_ids': None, 'id': target_id, 'now': int(time.time())},
            )
            _bind_target(c, target_id, nids)
            if nids and wanted.get('set_as_overview') is True:
                apply_target_to_nodes_overview(c, target_id, nids)
            self._log_write(
                token, 'hop_probe_trigger',
                f"创建自定义探测 {target['protocol'].upper()} {target['host']}:{target['port']}",
                target=f"端点「{target['name']}」", c=c)
        self.server.targets_changed()
        return {'target_id': target_id, 'name': target['name']}

    def _update_target(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        target_id, changes = args.get('target_id'), args.get('target_config')
        if target_id is None or changes is None:
            raise ToolError('update_custom_target 需提供整数 target_id 与 target_config', code='invalid_params')
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            old = _custom_target(c, target_id)
            merged = {key: changes.get(key, old[key])
                      for key in ('name', 'host', 'port', 'enabled', 'protocol', 'interval_sec', 'sort_order')}
            target = self._checked_target({**merged, **{key: changes[key] for key in ('target', 'node_ids') if key in changes}})
            if target['node_ids'] is not None:
                _bind_target(c, target_id, target['node_ids'])
                prune_overview_latency_for_target(c, target_id, keep_node_ids=set(target['node_ids']))
            c.execute(
                'UPDATE observation_targets SET name=:name,host=:host,port=:port,enabled=:enabled,protocol=:protocol,'
                'interval_sec=:interval_sec,sort_order=:sort_order WHERE id=:id',
                {**target, 'node_ids': None, 'id': target_id},
            )
            self._log_write(token, 'hop_probe_trigger', '更新自定义探测配置', target=f"端点「{target['name']}」", c=c)
        self.server.targets_changed()
        return {'target_id': target_id}

    def _delete_target(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        target_id = args.get('target_id')
        if target_id is None:
            raise ToolError('delete_custom_target 需提供整数 target_id', code='invalid_params')
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            name = _custom_target(c, target_id)['name']
            enqueue_latency_purge(c, 'target', target_id)
            for table in ('target_nodes', 'route_traces', 'route_changes'):
                c.execute(f'DELETE FROM {table} WHERE target_id=?', (target_id,))
            c.execute('DELETE FROM observation_targets WHERE id=?', (target_id,))
            prune_overview_latency_for_target(c, target_id, keep_node_ids=set())
            self._log_write(token, 'hop_probe_trigger', '删除自定义探测任务', target=f'端点「{name}」', c=c)
        self.server.wake_latency_purge()
        self.server.targets_changed()
        return {'deleted_target_id': target_id}

    def _find_ssh_target(self, args: dict[str, Any]) -> tuple[int, int | None, str]:
        """The forwarding machine to log in to, the monitored machine behind it if known, and its name."""
        if not self.server.forwarder_bridge.enabled:
            raise ToolError('内置转发服务未启用，无法使用节点 SSH 远程执行功能', code='forwarder_disabled')
        fid, nid = args.get('forwarder_node_id'), args.get('node_id')
        wanted = (args.get('node_name') or '').strip()
        with self.server.connection() as c:
            _snapshot, forwarder_of, monitor_of, machines = self._forwarder_inventory_maps(c)
            if fid is not None:
                nid = monitor_of.get(fid)
                name = machines.get(fid, {}).get('name')
                if not name and nid is not None:
                    row = self._find_node(c, nid)
                    name = row and row['name']
                return fid, nid, name or f'转发节点 #{fid}'
            row = None
            if nid is not None:
                row = self._need_node(c, nid)
            elif wanted:
                row = self._find_node(c, name=wanted)
            else:
                raise ToolError('请提供 node_id、forwarder_node_id 或 node_name 以指定 SSH 目标机器', code='invalid_params')
        if row is not None:
            if row['id'] not in forwarder_of:
                raise ToolError(f"节点「{row['name']}」(#{row['id']}) 尚未绑定转发服务 SSH 凭据，无法执行远程命令",
                                code='forwarder_unlinked')
            return forwarder_of[row['id']], row['id'], row['name']
        names = {fid: str(machine.get('name') or '') for fid, machine in machines.items()}
        exact = [fid for fid, name in names.items() if name.strip().lower() == wanted.lower()]
        found = exact if len(exact) == 1 else [fid for fid, name in names.items() if wanted.lower() in name.lower()]
        if not found:
            raise ToolError(f'未找到名称匹配「{wanted}」的节点', code='node_not_found')
        if len(found) > 1:
            candidates = '、'.join(f'forwarder#{fid} {names[fid]}' for fid in found[:6])
            raise ToolError(f'名称「{wanted}」匹配到多台转发节点（{candidates}），请指定精确 ID', code='ambiguous_node')
        return found[0], monitor_of.get(found[0]), names[found[0]]

    def _tool_ssh_exec(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        command = args['command']
        if not command.strip():
            raise ToolError('command 不能为空', code='invalid_params')
        fid, nid, name = self._find_ssh_target(args)
        result = mcp_ssh.execute_node_ssh(
            self.server, forwarder_node_id=fid, node_label=name, command=command,
            timeout_sec=args.get('timeout_sec', 30), max_output_bytes=args.get('max_output_bytes', 65536),
        )
        if result['blocked']:
            outcome = f"拦截: {result['error']}"
        elif result['ok']:
            outcome = f"exit={result['exit_code']} ({result['duration_ms']}ms)"
        else:
            outcome = f"失败: {result['error']}"
        preview = redact_forwarder_text(' '.join(command.split())[:120])
        try:
            with self.server.connection() as c:
                audit(c, 'mcp_ssh_blocked' if result['blocked'] else 'mcp_ssh_exec', nid,
                      target_name=name, detail=f"[{token['name']}] {outcome} | {preview}")
        except sqlite3.Error:
            pass
        return {
            **result, 'node_id': nid, 'forwarder_node_id': fid, 'node_name': name, '_mcp_is_error': not result['ok'],
        }


def _asked_nodes(args: dict[str, Any]) -> list[int]:
    one = args.get('node_id')
    return list(dict.fromkeys(args.get('node_ids') or ([] if one is None else [one])))


def _only(nids: list[int]) -> int | None:
    """The log entry belongs to a machine only when there is just one."""
    return nids[0] if len(nids) == 1 else None


def _machine(c: sqlite3.Connection, nid: int) -> sqlite3.Row:
    row = c.execute('SELECT * FROM nodes WHERE id=?', (nid,)).fetchone()
    if row is None:
        raise ToolError(f'机器不存在（node_id={nid}）', code='node_not_found')
    return row


def _machines(c: sqlite3.Connection, nids: list[int] | None) -> list[sqlite3.Row]:
    """These machines, or every machine; unknown numbers are left out."""
    if nids is None:
        return c.execute('SELECT * FROM nodes ORDER BY id').fetchall()
    marks = ','.join('?' * len(nids))
    return c.execute(f'SELECT * FROM nodes WHERE id IN ({marks}) ORDER BY id', nids).fetchall()


def _renewal(args: dict[str, Any], old: Any) -> tuple[str, int, str]:
    """Expiry date, automatic renewal and its cycle; without a date there is nothing to renew."""
    expires = validate_expires_at(args['expires_at']) if 'expires_at' in args else old['expires_at']
    renew = validate_auto_renew(args['auto_renew']) if 'auto_renew' in args else old['auto_renew']
    cycle = validate_renew_cycle(args['renew_cycle']) if 'renew_cycle' in args else old['renew_cycle'] or ''
    if not renew or not expires or expires == 'permanent':
        return expires, 0, ''
    return expires, 1, cycle


def _group_by_region(geo_json: str | None, location: str | None) -> str:
    if not geo_json:
        return ''
    try:
        return auto_group_from_geo(json.loads(geo_json), location or '')
    except (ValueError, AttributeError):
        return ''


def _custom_target(c: sqlite3.Connection, target_id: int) -> sqlite3.Row:
    row = c.execute("SELECT * FROM observation_targets WHERE id=? AND category='custom'", (target_id,)).fetchone()
    if row is None:
        raise ToolError(f'自定义探测任务不存在（target_id={target_id}）', code='not_found')
    return row


def _bind_target(c: sqlite3.Connection, target_id: int, nids: list[int]) -> None:
    """Probe a target from exactly these machines."""
    if len(_machines(c, nids)) != len(set(nids)):
        raise ToolError('关联机器列表中包含不存在的机器', code='node_not_found')
    c.execute('DELETE FROM target_nodes WHERE target_id=?', (target_id,))
    c.executemany('INSERT INTO target_nodes(target_id,node_id) VALUES(?,?)', [(target_id, nid) for nid in nids])
