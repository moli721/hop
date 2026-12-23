"""Tools for port forwarding, proxy nodes and subscriptions."""
from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Iterator

from hop.forwarding.bridge import ForwarderBridgeError
from hop.forwarding.nodes import forwarder_admin_data, redact_forwarder_text
from hop.forwarding.orchestrator import (
    extract_input_nodes, extract_name_key, extract_route_nodes, sanitize_read_payload,
)
from hop.mcp.arguments import ToolError
from hop.monitoring.traffic_ledger import format_bytes_human

GIB = 1024**3
APPLY_WAIT_SEC = 30.0
MACHINE_TIMEOUT_SEC = 45.0
MAX_PREVIEW_CHARS = 32768


class Engine:
    """The forwarding engine, signed in for the length of one tool call."""

    def __init__(self, orchestrator: Any, token: str) -> None:
        self._orchestrator = orchestrator
        self._token = token

    def send(self, method: str, path: str, payload: Any = None, *, timeout: float = 15.0) -> tuple[int, Any]:
        return self._orchestrator.loopback_json(method, path, payload, session_token=self._token, timeout=timeout)

    def call(self, label: str, method: str, path: str, payload: Any = None, *, timeout: float = 15.0) -> Any:
        """The engine's answer; `label` names what failed when it refuses."""
        return self.accepted(label, *self.send(method, path, payload, timeout=timeout))

    @staticmethod
    def accepted(label: str, status: int, data: Any) -> Any:
        if 200 <= status < 300:
            return data
        reason = (data.get('error') or data.get('message') or '') if isinstance(data, dict) else ''
        reason = redact_forwarder_text(str(reason).strip()) or f'HTTP {status}'
        raise ToolError(f'{label}失败：{reason}', code=f'forwarder_http_{status}')

    def read(self, path: str, kind: type) -> Any:
        """Something the tool can do without: None when the engine has no such answer."""
        status, data = self.send('GET', path)
        return data if status == 200 and isinstance(data, kind) else None


class ForwardingTools:
    def _forwarder_inventory_maps(
        self, c: sqlite3.Connection
    ) -> tuple[dict[str, Any], dict[int, int], dict[int, int], dict[int, dict[str, Any]]]:
        """The engine's snapshot, monitored to forwarding IDs, the reverse, and machines without secrets by ID."""
        bridge = self.server.forwarder_bridge
        if not bridge.enabled:
            return {'online': False, 'nodes': []}, {}, {}, {}
        snapshot = bridge.list_nodes()
        nodes = self.server.forwarder_orchestrator.adjust_node_route_counts(snapshot.get('nodes') or [])
        forwarder_of = dict(c.execute('SELECT monitor_node_id, forwarder_node_id FROM forwarder_node_links').fetchall())
        monitor_of = {fid: nid for nid, fid in forwarder_of.items()}
        machines = {node['id']: forwarder_admin_data(node) for node in nodes}
        return {**snapshot, 'nodes': nodes}, forwarder_of, monitor_of, machines

    @contextmanager
    def _forwarder_session(self) -> Iterator[Engine]:
        bridge = self.server.forwarder_bridge
        if not bridge.enabled:
            raise ToolError('内置转发服务桥接未启用（HOP_FORWARDER_BRIDGE_SECRET 未配置）', code='forwarder_disabled')
        token = bridge.issue_sso().get('token')
        if not token:
            raise ToolError('转发服务未能签发内部会话令牌', code='forwarder_sso_failed')
        try:
            yield Engine(self.server.forwarder_orchestrator, token)
        finally:
            try:
                bridge.revoke_sso(token)
            except ForwarderBridgeError:
                pass

    def _subscription_url(self, token: str | None) -> str:
        if not token:
            return ''
        base = (self.server.forwarder_bridge.public_url or '').strip().rstrip('/').removesuffix('/fl').rstrip('/')
        return f"{base or self.server.public_url.rstrip('/')}/sub/{token}"

    def _tool_forwarder_routes_query(self, args: dict[str, Any], _token: dict[str, Any]) -> dict[str, Any]:
        route_id = args.get('route_id')
        keyword = args.get('keyword', '').strip().lower()
        with_traffic = args.get('include_traffic', True)
        with_ips = args.get('include_online_ips', False)
        orch = self.server.forwarder_orchestrator
        with self.server.connection() as c:
            _snapshot, _forwarder_of, monitor_of, machines = self._forwarder_inventory_maps(c)

        deleted_before, _ = orch.filter_snapshots()
        with self._forwarder_session() as engine:
            answers = {
                '/api/routes': engine.call('查询转发链路', 'GET', '/api/routes') or [],
                '/api/status': engine.read('/api/status', list) or [],
                '/api/quotas': engine.read('/api/quotas', list) or [],
                '/api/traffic': (engine.read('/api/traffic', dict) if with_traffic else None) or {},
                '/api/online-ips': (engine.read('/api/online-ips', dict) if with_ips else None) or {},
            }
        # A deletion may finish between these reads: leave out what was going away before or after them.
        deleted_after, syncing = orch.filter_snapshots()
        answers = {
            path: sanitize_read_payload(path, answer, deleted_before | deleted_after, syncing)
            for path, answer in answers.items()
        }
        status_of = {entry['route_id']: entry for entry in answers['/api/status']}
        quota_of = {entry['route_id']: entry for entry in answers['/api/quotas']}
        ips_of = answers['/api/online-ips'].get('routes') or {}
        state = orch.get_state()

        routes: list[dict[str, Any]] = []
        for route in answers['/api/routes']:
            rid = route['id']
            if route_id not in (None, rid) or args.get('enabled_only') and not route.get('enabled'):
                continue
            hops = []
            for hop in route.get('hops') or ():
                fid = hop.get('node_id')
                name = machines.get(fid, {}).get('name') or hop.get('node_name') or f'#{fid}'
                hops.append({**hop, 'node_name': name, 'monitor_node_id': monitor_of.get(fid)})
            words = (route.get('name') or '', route.get('target') or '', *(hop['node_name'] for hop in hops))
            if keyword and keyword not in ' '.join(words).lower():
                continue
            routes.append({
                **route,
                'hops': hops,
                'syncing': rid in syncing,
                'apply_error': state['route_errors'].get(str(rid), ''),
                'live_status': status_of.get(rid),
                'quota_usage': quota_of.get(rid),
                **({'traffic': answers['/api/traffic'].get(str(rid))} if with_traffic else {}),
                **({'online_ips': ips_of.get(str(rid))} if with_ips else {}),
            })
        if route_id is not None and not routes:
            raise ToolError(f'转发链路不存在或正在删除中（route_id={route_id}）', code='route_not_found')
        return {
            'ok': True,
            'count': len(routes),
            'orchestrator': {key: state[key] for key in ('syncing_ids', 'deleting_ids', 'route_errors')},
            'routes': routes,
        }

    def _tool_forwarder_singbox_query(self, args: dict[str, Any], _token: dict[str, Any]) -> dict[str, Any]:
        user_id, nid, fid = args.get('user_id'), args.get('node_id'), args.get('forwarder_node_id')
        with self.server.connection() as c:
            _snapshot, forwarder_of, monitor_of, _machines = self._forwarder_inventory_maps(c)
        if nid is not None and fid is None:
            fid = forwarder_of.get(nid)
            if fid is None:
                raise ToolError(f'探针机器 #{nid} 尚未绑定转发服务节点', code='forwarder_unlinked')

        with self._forwarder_session() as engine:
            users = [
                {**user, 'monitor_node_id': monitor_of.get(user.get('node_id'))}
                for user in engine.call('查询 sing-box 代理节点', 'GET', '/api/singbox/users') or ()
                if user_id in (None, user['id']) and fid in (None, user.get('node_id'))
            ]
            if args.get('include_export') or user_id is not None:
                family = args.get('address_family', 'ipv4')
                for user in users:
                    export = engine.read(f"/api/singbox/users/{user['id']}/export?address_family={family}", dict)
                    if export is not None:
                        user['export'] = {k: v for k, v in export.items() if k not in ('qr_data_url', 'qrcode')}
            if user_id is not None and not users:
                raise ToolError(f'代理节点不存在（user_id={user_id}）', code='user_not_found')
            result = {'ok': True, 'count': len(users), 'users': users}
            if args.get('scan_unmanaged'):
                if fid is None:
                    raise ToolError('扫描外部未纳管 sing-box 实例需指定 node_id 或 forwarder_node_id', code='invalid_params')
                result['scanned_external'] = engine.call(
                    '扫描节点 sing-box 实例', 'GET', f'/api/nodes/{fid}/singbox/scan', timeout=30.0) or []
        return result

    def _tool_forwarder_subscriptions_query(self, args: dict[str, Any], _token: dict[str, Any]) -> dict[str, Any]:
        wanted = args.get('subscription_id')
        preview_format = args.get('preview_format', 'none')
        with self._forwarder_session() as engine:
            known = engine.call('查询客户端订阅', 'GET', '/api/subscriptions').get('subscriptions') or []
            found = [dict(sub) for sub in known if wanted in (None, sub['id'])]
            for sub in found:
                path = f"/api/subscriptions/{sub['id']}"
                if args.get('include_links', True) and sub.get('link_available'):
                    link = engine.read(f'{path}/link', dict) or {}
                    if link.get('token'):
                        sub['subscription_url'] = self._subscription_url(link['token'])
                if preview_format != 'none' and (wanted is not None or len(known) <= 3):
                    preview = engine.read(f'{path}/preview?format={preview_format}', dict)
                    if preview is not None:
                        content = str(preview.get('content') or '')
                        if len(content) > MAX_PREVIEW_CHARS:
                            preview = {**preview, 'content': content[:MAX_PREVIEW_CHARS], 'truncated': True}
                        sub['preview'] = preview
            if wanted is not None and not found:
                raise ToolError(f'订阅不存在（subscription_id={wanted}）', code='subscription_not_found')
            result = {'ok': True, 'count': len(found), 'subscriptions': found}
            if args.get('include_candidates'):
                candidates = engine.read('/api/subscriptions/candidates', dict)
                if candidates is not None:
                    result['candidates'] = candidates.get('nodes') or []
        return result

    def _find_hops(self, c: sqlite3.Connection, args: dict[str, Any]) -> list[int] | None:
        """The forwarding machines a route should pass, however they were named."""
        for key in ('forwarder_node_ids', 'monitor_node_ids'):
            if key in args:
                break
        else:
            return None
        if not args[key]:
            raise ToolError(f'{key} 不能为空列表', code='invalid_params')
        if key == 'forwarder_node_ids':
            return args[key]
        _snapshot, forwarder_of, _monitor_of, _machines = self._forwarder_inventory_maps(c)
        for nid in args[key]:
            if nid not in forwarder_of:
                row = self._find_node(c, nid)
                name = f"「{row['name']}」(#{nid})" if row else f'#{nid}'
                raise ToolError(f'探针机器 {name} 尚未绑定转发服务，无法作为转发跳点', code='forwarder_unlinked')
        return [forwarder_of[nid] for nid in args[key]]

    def _wait_for_apply(self, route_id: int) -> dict[str, Any]:
        deadline = time.monotonic() + APPLY_WAIT_SEC
        while True:
            state = self.server.forwarder_orchestrator.get_state()
            settled = route_id not in state['syncing_ids']
            if settled or time.monotonic() >= deadline:
                return {'settled': settled, 'apply_error': state['route_errors'].get(str(route_id), '')}
            time.sleep(0.1)

    def _save_route(
        self, engine: Engine, args: dict[str, Any], wanted: dict[str, Any], old: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a route or change `old`, and have its machines set up."""
        orch = self.server.forwarder_orchestrator
        with orch.reserve(extract_route_nodes(old) | extract_input_nodes(wanted), name_key=extract_name_key(wanted)):
            if old is None:
                route = engine.call('创建转发链路', 'POST', '/api/routes', wanted)
            else:
                self._need_live_route(old['id'], '已删除')
                route = engine.call('修改转发链路', 'PUT', f"/api/routes/{old['id']}", wanted)
            queued = orch.route_saved(route, wanted, old=old)
        result = {'route': route, 'auto_apply': 'queued' if queued else 'skipped'}
        # Setting the machines up needs the reservation made above, so wait only once it is given back.
        if queued and args.get('wait_apply', True):
            result.update(self._wait_for_apply(route['id']))
            result['route'] = engine.read(f"/api/routes/{route['id']}", dict) or route
        return result

    def _need_live_route(self, route_id: int, gone: str) -> None:
        if self.server.forwarder_orchestrator.is_deleting(route_id):
            raise ToolError(f'链路 #{route_id} {gone}', code='route_not_found')

    def _tool_forwarder_route_manage(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        action, rid = args['action'], args.get('route_id')
        orch = self.server.forwarder_orchestrator

        def log(detail: str, name: str) -> None:
            self._log_write(token, 'hop_forwarder_route_manage', detail, target=name)

        with self.server.connection() as c:
            hop_ids = self._find_hops(c, args)
        with self._forwarder_session() as engine:
            if action == 'create':
                wanted = _route_input(args, hop_ids, {})
                if not wanted['name'] or not wanted['target'] or not hop_ids:
                    raise ToolError(
                        '创建转发链路需提供 name、target（如 host:port）以及 monitor_node_ids 或 forwarder_node_ids',
                        code='invalid_params')
                saved = self._save_route(engine, args, wanted)
                log(f"创建转发链路 #{saved['route']['id']} → {wanted['target']}（{len(hop_ids)} 跳）", wanted['name'])
                return {'ok': True, 'action': action, **saved}

            if rid is None:
                raise ToolError(f'{action} 操作需提供整数 route_id', code='invalid_params')
            self._need_live_route(rid, '正在异步删除中')
            old = engine.call('读取转发链路', 'GET', f'/api/routes/{rid}')
            if action == 'update':
                wanted = _route_input(args, hop_ids, old)
                saved = self._save_route(engine, args, wanted, old)
                log(f"更新转发链路 #{rid} → {wanted['target']}", wanted['name'])
                return {'ok': True, 'action': action, **saved}

            if action == 'delete':
                if not args.get('confirm'):
                    raise ToolError('删除转发链路必须显式传入 confirm=true', code='confirm_required')
                orch.schedule_async_delete(old, session_token='')
                log(f'异步秒删转发链路 #{rid}', old['name'])
                return {'ok': True, 'action': action, 'deleted_route_id': rid, 'async_scheduled': True}

            running = orch.prepare_action(rid, action)
            if running is not None:
                engine.accepted('下发转发链路', running.status, running.payload)
                return {'ok': True, 'action': 'apply', 'status': running.status, 'result': running.payload}
            nodes = extract_route_nodes(old)
            with orch.reserve(nodes, all_nodes=not nodes):
                self._need_live_route(rid, '已删除')
                status, result = engine.send('POST', f'/api/routes/{rid}/{action}', {}, timeout=90.0)
                orch.action_done(rid, action, status, result)
                engine.accepted(f'链路 {action}', status, result)
            log(f'执行链路动作 {action} (#{rid})', old['name'])
            return {'ok': True, 'action': action, 'route_id': rid, 'status': status, 'result': result}

    def _tool_forwarder_singbox_manage(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        action = args['action']
        with self.server.connection() as c:
            _snapshot, forwarder_of, _monitor_of, _machines = self._forwarder_inventory_maps(c)
        with self._forwarder_session() as engine:
            act = self._create_proxy_node if action == 'create' else self._change_proxy_node
            target, detail, result = act(engine, args, forwarder_of)
        self._log_write(token, 'hop_forwarder_singbox_manage', detail, target=target)
        return {'ok': True, 'action': action, **result}

    def _create_proxy_node(
        self, engine: Engine, args: dict[str, Any], forwarder_of: dict[int, int],
    ) -> tuple[str, str, dict[str, Any]]:
        nid, fid = args.get('node_id'), args.get('forwarder_node_id')
        if fid is None and nid is not None:
            fid = forwarder_of.get(nid)
            if fid is None:
                raise ToolError(f'探针机器 #{nid} 尚未绑定转发服务节点', code='forwarder_unlinked')
        if fid is None:
            raise ToolError('create 需提供 node_id 或 forwarder_node_id', code='invalid_params')
        name, protocol = args.get('name', '').strip(), args.get('protocol')
        if not name or not protocol:
            raise ToolError('create 需提供 name 与 protocol', code='invalid_params')
        user = engine.call('创建 sing-box 代理节点', 'POST', '/api/singbox/users', {
            'node_id': fid,
            'name': name,
            'protocol': protocol,
            'port': args.get('port', 0),
            'quota_bytes': _quota_bytes(args) or 0,
            'cipher': args.get('cipher', ''),
            'access_days': args.get('access_days', 0),
            'expires_at': args.get('expires_at') or None,
            'upload_limit_mbps': args.get('upload_limit_mbps', 0),
            'download_limit_mbps': args.get('download_limit_mbps', 0),
        }, timeout=60.0)
        return name, f'部署 {protocol} 代理节点（机器 #{fid}）', {'user': user}

    def _change_proxy_node(
        self, engine: Engine, args: dict[str, Any], _forwarder_of: dict[int, int],
    ) -> tuple[str, str, dict[str, Any]]:
        action, uid = args['action'], args.get('user_id')
        if uid is None:
            raise ToolError(f'{action} 需提供整数 user_id', code='invalid_params')
        path, target = f'/api/singbox/users/{uid}', f'代理节点 #{uid}'

        def change(label: str, method: str, suffix: str = '', payload: Any = None) -> Any:
            return engine.call(label, method, path + suffix, payload, timeout=MACHINE_TIMEOUT_SEC)

        if action == 'delete':
            if not args.get('confirm'):
                raise ToolError('删除 sing-box 代理节点必须显式传入 confirm=true', code='confirm_required')
            change('删除代理节点', 'DELETE')
            return target, '删除 sing-box 节点', {'deleted_user_id': uid}
        if action == 'update':
            users = engine.call('读取代理节点列表', 'GET', '/api/singbox/users') or ()
            old = next((user for user in users if user['id'] == uid), None)
            if old is None:
                raise ToolError(f'代理节点不存在（user_id={uid}）', code='user_not_found')
            wanted = _proxy_node_input(args, old)
            result = change('更新代理节点', 'PUT', payload=wanted)
            return wanted['name'], f'修改代理节点 #{uid}', {'user_id': uid, 'result': result}
        if action == 'change_port':
            port = args.get('port')
            if not port:
                raise ToolError('change_port 需提供 1–65535 的整数 port', code='invalid_params')
            result = change('更换代理节点端口', 'PUT', '/port', {'port': port})
            return target, f'更换监听端口 → {port}', {'user_id': uid, 'result': result}
        if action == 'top_up':
            added = _quota_bytes(args)
            if not added:
                raise ToolError('top_up 需通过 quota_gb 或 quota_bytes 指定大于 0 的流量包大小', code='invalid_params')
            change('代理节点流量加包', 'POST', '/top-up', {'bytes': added})
            return target, f'流量加包 +{format_bytes_human(added)}', {'user_id': uid, 'added_bytes': added}
        if action == 'set_expiry':
            expires = args.get('expires_at')
            if expires is None:
                raise ToolError('set_expiry 需提供 expires_at（RFC3339 时间字符串或空串清除）', code='invalid_params')
            change('设置代理节点到期时间', 'POST', '/expiry', {'expires_at': expires})
            return target, f'设置到期时间 {expires or "不过期"}', {'user_id': uid, 'expires_at': expires}
        result = change(f'代理节点 {action}', 'POST', '/reset' if action == 'reset_traffic' else f'/{action}', {})
        return target, f'执行 {action}', {'user_id': uid, 'result': result}

    def _tool_forwarder_subscription_manage(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        with self._forwarder_session() as engine:
            target, detail, result = self._change_subscription(engine, args)
        self._log_write(token, 'hop_forwarder_subscription_manage', detail, target=target)
        return {'ok': True, 'action': args['action'], **result}

    def _change_subscription(self, engine: Engine, args: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
        action, sid = args['action'], args.get('subscription_id')
        path, target = f'/api/subscriptions/{sid}', f'订阅 #{sid}'
        wanted = {key: args[key] for key in ('name', 'user_ids', 'info_nodes') if key in args}
        if 'name' in wanted:
            wanted['name'] = wanted['name'].strip()
        if action == 'create':
            if not wanted.get('name') or not wanted.get('user_ids'):
                raise ToolError('创建订阅需提供 name 与非空 user_ids 数组', code='invalid_params')
            wanted.pop('info_nodes', None)
            data = engine.call('创建客户端订阅', 'POST', '/api/subscriptions', wanted)
            return wanted['name'], f"创建订阅（含 {len(wanted['user_ids'])} 个节点）", {
                'subscription': data.get('subscription'), 'subscription_url': self._subscription_url(data.get('token')),
            }
        if sid is None:
            raise ToolError(f'{action} 需提供整数 subscription_id', code='invalid_params')
        if action == 'update':
            if not wanted:
                raise ToolError('update 至少需提供 name、user_ids 或 info_nodes 之一', code='invalid_params')
            data = engine.call('更新订阅', 'PATCH', path, wanted)
            return wanted.get('name') or target, f'更新订阅 #{sid}', {'subscription': data}
        if action == 'reset_token':
            data = engine.call('重置订阅链接令牌', 'POST', f'{path}/reset-token', {})
            return target, '重置订阅分享短链 Token', {
                'subscription_id': sid, 'subscription_url': self._subscription_url(data.get('token')),
            }
        if not args.get('confirm'):
            raise ToolError('删除订阅必须显式传入 confirm=true', code='confirm_required')
        engine.call('删除客户端订阅', 'DELETE', path)
        return target, '删除订阅', {'deleted_subscription_id': sid}


def _quota_bytes(args: dict[str, Any]) -> int | None:
    """The quota asked for; GiB win when both are given."""
    if 'quota_gb' in args:
        return round(args['quota_gb'] * GIB)
    return args.get('quota_bytes')


def _route_input(args: dict[str, Any], hop_ids: list[int] | None, old: dict[str, Any]) -> dict[str, Any]:
    """What to save for a route: the arguments, and `old` for everything they leave out."""
    quota = _quota_bytes(args)
    if old:
        # Zero lifts the limit of an existing route; the engine itself only knows "no limit" as null.
        quota = old.get('quota_bytes') if quota is None else quota or None
    return {
        'name': (args.get('name') or old.get('name') or '').strip(),
        'target': (args.get('target') or old.get('target') or '').strip(),
        'protocol': args.get('protocol') or old.get('protocol') or 'tcp+udp',
        'node_ids': [hop['node_id'] for hop in old.get('hops') or ()] if hop_ids is None else hop_ids,
        'entry_port': args.get('entry_port', old.get('entry_port')) or None,
        'enabled': args.get('enabled', old.get('enabled', True)),
        'listen_ipv6': args.get('listen_ipv6', old.get('listen_ipv6', False)),
        'quota_bytes': quota,
        'quota_reset_day': args.get('quota_reset_day', old.get('quota_reset_day') or 1),
    }


def _proxy_node_input(args: dict[str, Any], old: dict[str, Any]) -> dict[str, Any]:
    quota = _quota_bytes(args)
    return {
        'name': (args.get('name') or old['name']).strip(),
        'quota_bytes': (old.get('base_quota_bytes') or 0) if quota is None else quota,
        'period_days': args.get('period_days') or old.get('period_days') or 30,
        'expires_at': args.get('expires_at', old.get('expires_at') or ''),
        'enabled': args.get('enabled', old.get('enabled', True)),
        'upload_limit_mbps': args.get('upload_limit_mbps', round((old.get('upload_limit_bps') or 0) / 1_000_000)),
        'download_limit_mbps': args.get('download_limit_mbps', round((old.get('download_limit_bps') or 0) / 1_000_000)),
    }
