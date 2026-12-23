"""Tools for port forwarding, proxy nodes and subscriptions."""
from __future__ import annotations

import sqlite3
import time
from typing import Any

from hop.forwarding.engine import EngineError
from hop.mcp.arguments import ToolError
from hop.monitoring.traffic_ledger import format_bytes_human

GIB = 1024**3
APPLY_WAIT_SEC = 30.0
MACHINE_TIMEOUT_SEC = 45.0
MAX_PREVIEW_CHARS = 32768


class ToolEngine:
    """The forwarding engine on behalf of the key that called a tool."""

    def __init__(self, engine: Any, token: dict[str, Any]) -> None:
        if not engine.enabled:
            raise ToolError('没有开启转发功能', code='forwarding_disabled')
        self._engine = engine
        self._actor = f"mcp:{token['name']}"

    def ask(self, label: str, method: str, path: str, payload: Any = None, *, timeout: float = 15.0) -> tuple[Any, Any]:
        """The engine's answer and response; `label` names what failed when it refuses."""
        try:
            return self._engine.ask(method, path, payload, actor=self._actor, timeout=timeout)
        except EngineError as exc:
            raise ToolError(f'{label}失败：{exc.message}', code=exc.code or f'forwarding_http_{exc.status}') from exc

    def call(self, label: str, method: str, path: str, payload: Any = None, *, timeout: float = 15.0) -> Any:
        return self.ask(label, method, path, payload, timeout=timeout)[0]

    def read(self, path: str, kind: type) -> Any:
        """Something the tool can do without: empty when the engine has no such answer."""
        try:
            data = self._engine.call('GET', path, actor=self._actor, timeout=15.0)
        except EngineError:
            return kind()
        return data if isinstance(data, kind) else kind()


class ForwardingTools:
    def _tool_engine(self, token: dict[str, Any]) -> ToolEngine:
        return ToolEngine(self.server.engine, token)

    def _subscription_url(self, token: str | None) -> str:
        return f'{self.server.public_url}/sub/{token}' if token else ''

    def _tool_forwarder_routes_query(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        route_id = args.get('route_id')
        keyword = args.get('keyword', '').strip().lower()
        with_traffic = args.get('include_traffic', True)
        with_ips = args.get('include_online_ips', False)
        engine = self._tool_engine(token)
        found = engine.call('查询转发链路', 'GET', '/routes') or []
        state = engine.call('查询转发链路', 'GET', '/routes/state')
        status_of = {entry['route_id']: entry for entry in engine.read('/status', list)}
        quota_of = {entry['route_id']: entry for entry in engine.read('/quotas', list)}
        traffic = engine.read('/traffic', dict) if with_traffic else {}
        ips_of = (engine.read('/online-ips', dict) if with_ips else {}).get('routes') or {}
        with self.server.connection() as c:
            names = dict(c.execute('SELECT id, name FROM nodes').fetchall())

        routes: list[dict[str, Any]] = []
        for route in found:
            rid = route['id']
            if route_id not in (None, rid) or args.get('enabled_only') and not route.get('enabled'):
                continue
            hops = [{**hop, 'node_name': names.get(hop['node_id'], f"#{hop['node_id']}")} for hop in route.get('hops') or ()]
            words = (route.get('name') or '', route.get('target') or '', *(hop['node_name'] for hop in hops))
            if keyword and keyword not in ' '.join(words).lower():
                continue
            routes.append({
                **route,
                'hops': hops,
                'syncing': rid in state['syncing_ids'],
                'apply_error': state['route_errors'].get(str(rid), ''),
                'live_status': status_of.get(rid),
                'quota_usage': quota_of.get(rid),
                **({'traffic': traffic.get(str(rid))} if with_traffic else {}),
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

    def _tool_forwarder_singbox_query(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        user_id, nid = args.get('user_id'), args.get('node_id')
        engine = self._tool_engine(token)
        if nid is not None:
            with self.server.connection() as c:
                self._need_forwarding_node(c, nid)
        users = [
            user for user in engine.call('查询 sing-box 代理节点', 'GET', '/singbox/users') or ()
            if user_id in (None, user['id']) and nid in (None, user['node_id'])
        ]
        if user_id is not None and not users:
            raise ToolError(f'代理节点不存在（user_id={user_id}）', code='user_not_found')
        if args.get('include_export') or user_id is not None:
            family = args.get('address_family', 'ipv4')
            for user in users:
                export = engine.read(f"/singbox/users/{user['id']}/export?address_family={family}", dict)
                if export:
                    user['export'] = {k: v for k, v in export.items() if k not in ('qr_data_url', 'qrcode')}
        result = {'ok': True, 'count': len(users), 'users': users}
        if args.get('scan_unmanaged'):
            if nid is None:
                raise ToolError('扫描外部未纳管 sing-box 实例需指定 node_id', code='invalid_params')
            result['scanned_external'] = engine.call(
                '扫描节点 sing-box 实例', 'GET', f'/nodes/{nid}/singbox/scan', timeout=30.0) or []
        return result

    def _tool_forwarder_subscriptions_query(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        wanted = args.get('subscription_id')
        preview_format = args.get('preview_format', 'none')
        engine = self._tool_engine(token)
        known = engine.call('查询客户端订阅', 'GET', '/subscriptions').get('subscriptions') or []
        found = [dict(sub) for sub in known if wanted in (None, sub['id'])]
        if wanted is not None and not found:
            raise ToolError(f'订阅不存在（subscription_id={wanted}）', code='subscription_not_found')
        for sub in found:
            path = f"/subscriptions/{sub['id']}"
            if args.get('include_links', True) and sub.get('link_available'):
                link = engine.read(f'{path}/link', dict)
                if link.get('token'):
                    sub['subscription_url'] = self._subscription_url(link['token'])
            if preview_format != 'none' and (wanted is not None or len(known) <= 3):
                preview = engine.read(f'{path}/preview?format={preview_format}', dict)
                if preview:
                    content = str(preview.get('content') or '')
                    if len(content) > MAX_PREVIEW_CHARS:
                        preview = {**preview, 'content': content[:MAX_PREVIEW_CHARS], 'truncated': True}
                    sub['preview'] = preview
        result = {'ok': True, 'count': len(found), 'subscriptions': found}
        if args.get('include_candidates'):
            result['candidates'] = engine.read('/subscriptions/candidates', dict).get('nodes') or []
        return result

    def _need_forwarding_node(self, c: sqlite3.Connection, nid: int) -> None:
        if not c.execute('SELECT 1 FROM forwarding_nodes WHERE id=?', (nid,)).fetchone():
            row = self._need_node(c, nid)
            raise ToolError(f"机器「{row['name']}」(#{nid}) 还没有开启转发", code='forwarding_not_enabled')

    def _wait_for_apply(self, engine: ToolEngine, route_id: int) -> dict[str, Any]:
        deadline = time.monotonic() + APPLY_WAIT_SEC
        while True:
            state = engine.call('等待链路下发', 'GET', '/routes/state')
            settled = route_id not in state['syncing_ids']
            if settled or time.monotonic() >= deadline:
                return {'settled': settled, 'apply_error': state['route_errors'].get(str(route_id), '')}
            time.sleep(0.3)

    def _save_route(self, engine: ToolEngine, args: dict[str, Any], wanted: dict[str, Any], route_id: int | None = None,
                    ) -> dict[str, Any]:
        """Create a route or change one, and have its machines set up."""
        if route_id is None:
            route, response = engine.ask('创建转发链路', 'POST', '/routes', wanted, timeout=MACHINE_TIMEOUT_SEC)
        else:
            route, response = engine.ask('修改转发链路', 'PUT', f'/routes/{route_id}', wanted, timeout=MACHINE_TIMEOUT_SEC)
        queued = response.getheader('X-Hop-Auto-Apply') == 'queued'
        result = {'route': route, 'auto_apply': 'queued' if queued else 'skipped'}
        if queued and args.get('wait_apply', True):
            result.update(self._wait_for_apply(engine, route['id']))
            result['route'] = engine.read(f"/routes/{route['id']}", dict) or route
        return result

    def _tool_forwarder_route_manage(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        action, rid, hop_ids = args['action'], args.get('route_id'), args.get('node_ids')
        engine = self._tool_engine(token)

        def log(detail: str, name: str) -> None:
            self._log_write(token, 'hop_forwarder_route_manage', detail, target=name)

        if hop_ids is not None:
            if not hop_ids:
                raise ToolError('node_ids 不能为空列表', code='invalid_params')
            with self.server.connection() as c:
                for nid in hop_ids:
                    self._need_forwarding_node(c, nid)
        if action == 'create':
            wanted = _route_input(args, hop_ids, {})
            if not wanted['name'] or not wanted['target'] or not hop_ids:
                raise ToolError('创建转发链路需提供 name、target（如 host:port）以及 node_ids', code='invalid_params')
            saved = self._save_route(engine, args, wanted)
            log(f"创建转发链路 #{saved['route']['id']} → {wanted['target']}（{len(hop_ids)} 跳）", wanted['name'])
            return {'ok': True, 'action': action, **saved}

        if rid is None:
            raise ToolError(f'{action} 操作需提供整数 route_id', code='invalid_params')
        path = f'/routes/{rid}'
        old = engine.call('读取转发链路', 'GET', path)
        if action == 'update':
            wanted = _route_input(args, hop_ids, old)
            saved = self._save_route(engine, args, wanted, rid)
            log(f"更新转发链路 #{rid} → {wanted['target']}", wanted['name'])
            return {'ok': True, 'action': action, **saved}
        if action == 'delete':
            if not args.get('confirm'):
                raise ToolError('删除转发链路必须显式传入 confirm=true', code='confirm_required')
            engine.call('删除转发链路', 'DELETE', path)
            log(f'异步秒删转发链路 #{rid}', old['name'])
            return {'ok': True, 'action': action, 'deleted_route_id': rid, 'async_scheduled': True}
        result, response = engine.ask(f'链路 {action}', 'POST', f'{path}/{action}', {}, timeout=90.0)
        log(f'执行链路动作 {action} (#{rid})', old['name'])
        return {'ok': True, 'action': action, 'route_id': rid, 'status': response.status, 'result': result}

    def _tool_forwarder_singbox_manage(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        action = args['action']
        act = self._create_proxy_node if action == 'create' else self._change_proxy_node
        target, detail, result = act(self._tool_engine(token), args)
        self._log_write(token, 'hop_forwarder_singbox_manage', detail, target=target)
        return {'ok': True, 'action': action, **result}

    def _create_proxy_node(self, engine: ToolEngine, args: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
        nid = args.get('node_id')
        if nid is None:
            raise ToolError('create 需提供 node_id', code='invalid_params')
        with self.server.connection() as c:
            self._need_forwarding_node(c, nid)
        name, protocol = args.get('name', '').strip(), args.get('protocol')
        if not name or not protocol:
            raise ToolError('create 需提供 name 与 protocol', code='invalid_params')
        user = engine.call('创建 sing-box 代理节点', 'POST', '/singbox/users', {
            'node_id': nid,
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
        return name, f'部署 {protocol} 代理节点（机器 #{nid}）', {'user': user}

    def _change_proxy_node(self, engine: ToolEngine, args: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
        action, uid = args['action'], args.get('user_id')
        if uid is None:
            raise ToolError(f'{action} 需提供整数 user_id', code='invalid_params')
        path, target = f'/singbox/users/{uid}', f'代理节点 #{uid}'

        def change(label: str, method: str, suffix: str = '', payload: Any = None) -> Any:
            return engine.call(label, method, path + suffix, payload, timeout=MACHINE_TIMEOUT_SEC)

        if action == 'delete':
            if not args.get('confirm'):
                raise ToolError('删除 sing-box 代理节点必须显式传入 confirm=true', code='confirm_required')
            change('删除代理节点', 'DELETE')
            return target, '删除 sing-box 节点', {'deleted_user_id': uid}
        if action == 'update':
            users = engine.call('读取代理节点列表', 'GET', '/singbox/users') or ()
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
            change('设置代理节点到期时间', 'POST', '/expiry', {'expires_at': expires or None})
            return target, f'设置到期时间 {expires or "不过期"}', {'user_id': uid, 'expires_at': expires}
        result = change(f'代理节点 {action}', 'POST', '/reset' if action == 'reset_traffic' else f'/{action}', {})
        return target, f'执行 {action}', {'user_id': uid, 'result': result}

    def _tool_forwarder_subscription_manage(self, args: dict[str, Any], token: dict[str, Any]) -> dict[str, Any]:
        target, detail, result = self._change_subscription(self._tool_engine(token), args)
        self._log_write(token, 'hop_forwarder_subscription_manage', detail, target=target)
        return {'ok': True, 'action': args['action'], **result}

    def _change_subscription(self, engine: ToolEngine, args: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
        action, sid = args['action'], args.get('subscription_id')
        path, target = f'/subscriptions/{sid}', f'订阅 #{sid}'
        wanted = {key: args[key] for key in ('name', 'user_ids', 'info_nodes') if key in args}
        if 'name' in wanted:
            wanted['name'] = wanted['name'].strip()
        if action == 'create':
            if not wanted.get('name') or not wanted.get('user_ids'):
                raise ToolError('创建订阅需提供 name 与非空 user_ids 数组', code='invalid_params')
            wanted.pop('info_nodes', None)
            data = engine.call('创建客户端订阅', 'POST', '/subscriptions', wanted)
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
        'expires_at': args.get('expires_at', old.get('expires_at')) or None,  # Go reads no time from ""
        'enabled': args.get('enabled', old.get('enabled', True)),
        'upload_limit_mbps': args.get('upload_limit_mbps', round((old.get('upload_limit_bps') or 0) / 1_000_000)),
        'download_limit_mbps': args.get('download_limit_mbps', round((old.get('download_limit_bps') or 0) / 1_000_000)),
    }
