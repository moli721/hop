"""Comprehensive unit tests for MCP Streamable HTTP protocol, multi-key security, and all 18 ops tools."""
from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from hop.mcp import server as mcp_server
from hop.mcp.access import MCP_RATE_IP_MAX, MCP_TOKEN_RE
from hop.mcp import ssh as mcp_ssh
from hop.mcp.tool_list import TOOLS
from hop import server
from hop.accounts import digest
from hop.forwarding.nodes import link_forwarder_node
from hop.forwarding.bridge import ForwarderBridgeClient

BRIDGE_SECRET = 'mcp-test-bridge-secret-0123456789abcdef'


class McpDummyForwarder(ThreadingHTTPServer):
    """Stateful loopback forwarder double for end-to-end MCP orchestration tests."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(('127.0.0.1', 0), McpDummyForwarderHandler)
        self.lock = threading.Lock()
        self.issued_tokens: set[str] = set()
        self.revoked_tokens: set[str] = set()
        self.apply_calls: list[int] = []
        self.deleted_routes: list[int] = []
        self.nodes: list[dict[str, Any]] = [
            {
                'id': 101,
                'name': 'HK-Entry',
                'host': '198.51.100.11',
                'ssh_port': 22,
                'ssh_user': 'root',
                'auth_type': 'key',
                'port_start': 20000,
                'port_end': 30000,
                'status': 'online',
                'online': True,
                'ipv6_capable': True,
                'route_count': 1,
                'singbox_count': 1,
            },
            {
                'id': 102,
                'name': 'JP-Exit',
                'host': '198.51.100.22',
                'ssh_port': 22,
                'ssh_user': 'root',
                'auth_type': 'key',
                'port_start': 20000,
                'port_end': 30000,
                'status': 'online',
                'online': True,
                'ipv6_capable': False,
                'route_count': 0,
                'singbox_count': 0,
            },
            {
                'id': 199,
                'name': 'Standalone-SG',
                'host': '198.51.100.99',
                'ssh_port': 22,
                'ssh_user': 'root',
                'auth_type': 'key',
                'port_start': 20000,
                'port_end': 30000,
                'status': 'online',
                'online': True,
                'ipv6_capable': False,
                'route_count': 0,
                'singbox_count': 0,
            },
        ]
        self.routes: dict[int, dict[str, Any]] = {}
        self.next_route_id = 10
        self.singbox_users: dict[int, dict[str, Any]] = {}
        self.next_user_id = 20
        self.subscriptions: dict[int, dict[str, Any]] = {}
        self.next_sub_id = 30


class McpDummyForwarderHandler(BaseHTTPRequestHandler):
    """HTTP handler for McpDummyForwarder."""

    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def _json(self, code: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(raw)

    def _empty(self, code: int) -> None:
        self.send_response(code)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def _verify_bridge_sig(self, body: bytes) -> bool:
        ts = self.headers.get('X-Hop-Bridge-Ts', '')
        canonical = f'{ts}\n{self.command.upper()}\n{self.path}\n{hashlib.sha256(body).hexdigest()}'
        expected = hmac.new(BRIDGE_SECRET.encode(), canonical.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, self.headers.get('X-Hop-Bridge-Sig', ''))

    def _check_session(self, fwd: McpDummyForwarder) -> bool:
        raw_cookie = self.headers.get('Cookie', '')
        jar = SimpleCookie()
        jar.load(raw_cookie)
        morsel = jar.get('hop_forwarder_session')
        if not morsel:
            return False
        with fwd.lock:
            return morsel.value in fwd.issued_tokens and morsel.value not in fwd.revoked_tokens

    def handle_all(self) -> None:
        fwd = cast(McpDummyForwarder, self.server)
        cl = int(self.headers.get('Content-Length') or '0')
        raw_body = self.rfile.read(cl) if cl > 0 else b''
        body = json.loads(raw_body.decode('utf-8')) if raw_body else {}
        parsed = urlsplit(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        # Internal HMAC endpoints
        if path.startswith('/api/internal/'):
            if not self._verify_bridge_sig(raw_body):
                return self._json(401, {'error': 'bad bridge signature'})
            if path == '/api/internal/sso/issue' and self.command == 'POST':
                tok = f'fl_sso_{len(fwd.issued_tokens) + 1}_{"x" * 24}'
                with fwd.lock:
                    fwd.issued_tokens.add(tok)
                return self._json(200, {'token': tok, 'username': 'admin', 'expires_at': int(time.time()) + 3600, 'max_age': 3600})
            if path == '/api/internal/sso/revoke' and self.command == 'POST':
                tok = str(body.get('token') or '')
                with fwd.lock:
                    fwd.revoked_tokens.add(tok)
                return self._json(200, {'ok': True})
            if path == '/api/internal/nodes' and self.command == 'GET':
                with fwd.lock:
                    return self._json(200, {'nodes': list(fwd.nodes), 'public_url': 'https://hop.example.test/fl'})
            if path.startswith('/api/internal/nodes/') and path.endswith('/rename') and self.command == 'POST':
                return self._json(200, {'ok': True})
            if path.startswith('/api/internal/nodes/') and self.command == 'DELETE':
                return self._json(200, {'ok': True})
            if path == '/api/internal/audit' and self.command == 'GET':
                return self._json(200, [{'id': 1, 'ts': int(time.time()), 'actor': 'admin', 'action': 'route.apply', 'target': 'HK-JP', 'detail': '123456:secret_bot_token_0123456789abcdefghij'}])
            return self._json(404, {'error': 'not found'})

        # Public loopback panel APIs require valid hop_forwarder_session
        if not self._check_session(fwd):
            return self._json(401, {'error': 'unauthorized'})

        if path == '/api/me' and self.command == 'GET':
            return self._json(200, {'username': 'admin'})

        # Routes
        if path == '/api/routes' and self.command == 'GET':
            with fwd.lock:
                return self._json(200, list(fwd.routes.values()))
        if path == '/api/routes' and self.command == 'POST':
            with fwd.lock:
                rid = fwd.next_route_id
                fwd.next_route_id += 1
                nids = body.get('node_ids') or []
                entry_port = body.get('entry_port') or (21000 + rid)
                hops = [
                    {
                        'route_id': rid,
                        'hop_order': idx + 1,
                        'node_id': int(fnid),
                        'relay_port': entry_port if idx == 0 else (22000 + idx),
                        'running': False,
                        'checked_at': '2026-12-20T00:00:00Z',
                    }
                    for idx, fnid in enumerate(nids)
                ]
                rt = {
                    'id': rid,
                    'name': body['name'],
                    'target': body['target'],
                    'protocol': body.get('protocol', 'tcp+udp'),
                    'entry_port': entry_port,
                    'enabled': bool(body.get('enabled', True)),
                    'listen_ipv6': bool(body.get('listen_ipv6', False)),
                    'quota_bytes': body.get('quota_bytes'),
                    'quota_reset_day': body.get('quota_reset_day', 1),
                    'hops': hops,
                }
                fwd.routes[rid] = rt
                return self._json(201, rt)

        if path.startswith('/api/routes/'):
            parts = path.strip('/').split('/')
            rid = int(parts[2])
            if len(parts) == 3:
                if self.command == 'GET':
                    with fwd.lock:
                        rt = fwd.routes.get(rid)
                    return self._json(200, rt) if rt else self._json(404, {'error': 'not found'})
                if self.command == 'PUT':
                    with fwd.lock:
                        old = fwd.routes.get(rid)
                        if not old:
                            return self._json(404, {'error': 'not found'})
                        nids = body.get('node_ids') or []
                        ep = body.get('entry_port') or old['entry_port']
                        hops = [
                            {
                                'route_id': rid,
                                'hop_order': idx + 1,
                                'node_id': int(fnid),
                                'relay_port': ep if idx == 0 else (22000 + idx),
                                'running': True,
                                'checked_at': '2026-12-20T00:00:00Z',
                            }
                            for idx, fnid in enumerate(nids)
                        ]
                        updated = {
                            **old,
                            'name': body['name'],
                            'target': body['target'],
                            'protocol': body.get('protocol', old['protocol']),
                            'entry_port': ep,
                            'enabled': bool(body.get('enabled', True)),
                            'listen_ipv6': bool(body.get('listen_ipv6', False)),
                            'quota_bytes': body.get('quota_bytes'),
                            'quota_reset_day': body.get('quota_reset_day', 1),
                            'hops': hops,
                        }
                        fwd.routes[rid] = updated
                        return self._json(200, updated)
                if self.command == 'DELETE':
                    time.sleep(0.05)
                    with fwd.lock:
                        fwd.routes.pop(rid, None)
                        fwd.deleted_routes.append(rid)
                    return self._json(200, {'ok': True, 'leftovers': []})
            elif len(parts) == 4 and self.command == 'POST':
                act = parts[3]
                with fwd.lock:
                    rt = fwd.routes.get(rid)
                    if not rt:
                        return self._json(404, {'error': 'not found'})
                    if act == 'apply':
                        fwd.apply_calls.append(rid)
                        for h in rt['hops']:
                            h['running'] = True
                        return self._json(200, {
                            'route_name': rt['name'],
                            'hops': [{'node_name': f"node-{h['node_id']}", 'hop_order': h['hop_order'], 'changed': True, 'action': 'applied'} for h in rt['hops']],
                        })
                    if act == 'stop':
                        rt['enabled'] = False
                        for h in rt['hops']:
                            h['running'] = False
                        return self._json(200, {'ok': True})
                    if act == 'start':
                        rt['enabled'] = True
                        for h in rt['hops']:
                            h['running'] = True
                        return self._json(200, {'started': True, 'result': {'route_name': rt['name'], 'hops': []}})
                    if act == 'verify':
                        return self._json(200, {'route_name': rt['name'], 'proven': True, 'checks': [{'name': 'e2e', 'verdict': 'pass', 'latency_ms': 32.5}]})

        if path == '/api/status' and self.command == 'GET':
            with fwd.lock:
                st = [{'route_id': r['id'], 'name': r['name'], 'hops': r['hops']} for r in fwd.routes.values()]
            return self._json(200, st)
        if path == '/api/quotas' and self.command == 'GET':
            with fwd.lock:
                qt = [{'route_id': r['id'], 'period_start': '2026-12-01', 'used_bytes': 1048576, 'measured': True} for r in fwd.routes.values()]
            return self._json(200, qt)
        if path == '/api/traffic' and self.command == 'GET':
            with fwd.lock:
                tr = {str(r['id']): {'bytes_in': 2048, 'bytes_out': 4096} for r in fwd.routes.values()}
            return self._json(200, tr)
        if path == '/api/online-ips' and self.command == 'GET':
            with fwd.lock:
                oi = {'window_sec': 120, 'routes': {str(r['id']): {'state': 'ok', 'peers': 2} for r in fwd.routes.values()}}
            return self._json(200, oi)
        if path == '/api/traffic-audit' and self.command == 'GET':
            return self._json(200, {'items': [{'id': 1, 'at': int(time.time()), 'name': 'HK-JP', 'target': '198.51.100.22:443', 'count': 5}], 'page': 1, 'total': 1})

        # Sing-box
        if path == '/api/singbox/users' and self.command == 'GET':
            with fwd.lock:
                return self._json(200, list(fwd.singbox_users.values()))
        if path == '/api/singbox/users' and self.command == 'POST':
            with fwd.lock:
                uid = fwd.next_user_id
                fwd.next_user_id += 1
                u = {
                    'id': uid,
                    'node_id': int(body['node_id']),
                    'node_name': 'HK-Entry',
                    'name': body['name'],
                    'protocol': body['protocol'],
                    'port': body.get('port') or 24443,
                    'enabled': True,
                    'source': 'managed',
                    'status': 'running',
                    'base_quota_bytes': int(body.get('quota_bytes') or 0),
                    'top_up_bytes': 0,
                    'used_in': 0,
                    'used_out': 0,
                    'period_days': 30,
                    'expires_at': body.get('expires_at') or '',
                    'upload_limit_bps': int(body.get('upload_limit_mbps') or 0) * 1_000_000,
                    'download_limit_bps': int(body.get('download_limit_mbps') or 0) * 1_000_000,
                }
                fwd.singbox_users[uid] = u
                return self._json(201, u)
        if path.startswith('/api/nodes/') and path.endswith('/singbox/scan') and self.command == 'GET':
            return self._json(200, [{'node_id': 101, 'path': '/etc/sing-box/config.json', 'tag': 'ext-vless', 'protocol': 'vless', 'port': 8443, 'running': True}])
        if path.startswith('/api/singbox/users/'):
            parts = path.strip('/').split('/')
            uid = int(parts[3])
            with fwd.lock:
                u = fwd.singbox_users.get(uid)
            if not u:
                return self._json(404, {'error': 'user not found'})
            if len(parts) == 4:
                if self.command == 'PUT':
                    with fwd.lock:
                        u.update(
                            name=body['name'],
                            base_quota_bytes=body['quota_bytes'],
                            period_days=body['period_days'],
                            expires_at=body.get('expires_at') or '',
                            enabled=body['enabled'],
                            upload_limit_bps=body['upload_limit_mbps'] * 1_000_000,
                            download_limit_bps=body['download_limit_mbps'] * 1_000_000,
                        )
                    return self._json(200, {'ok': True})
                if self.command == 'DELETE':
                    with fwd.lock:
                        fwd.singbox_users.pop(uid, None)
                    return self._json(200, {'ok': True})
            elif len(parts) == 5:
                sub_act = parts[4]
                if sub_act == 'export' and self.command == 'GET':
                    fam = (qs.get('address_family') or ['ipv4'])[0]
                    return self._json(200, {
                        'protocol': u['protocol'],
                        'name': u['name'],
                        'port': u['port'],
                        'link': f"vless://uuid@198.51.100.11:{u['port']}#{u['name']}",
                        'qr_data_url': 'data:image/png;base64,' + ('A' * 4096),
                        'address_family': fam,
                    })
                if sub_act == 'port' and self.command == 'PUT':
                    with fwd.lock:
                        u['port'] = int(body['port'])
                    return self._json(200, {'port': u['port'], 'landing_routes': None})
                if sub_act in ('start', 'stop') and self.command == 'POST':
                    with fwd.lock:
                        u['enabled'] = sub_act == 'start'
                    return self._json(200, {'enabled': u['enabled']})
                if sub_act == 'top-up' and self.command == 'POST':
                    with fwd.lock:
                        u['top_up_bytes'] = int(u.get('top_up_bytes') or 0) + int(body['bytes'])
                    return self._json(200, {'ok': True})
                if sub_act == 'reset' and self.command == 'POST':
                    with fwd.lock:
                        u['used_in'] = 0
                        u['used_out'] = 0
                    return self._json(200, {'ok': True})
                if sub_act == 'expiry' and self.command == 'POST':
                    with fwd.lock:
                        u['expires_at'] = str(body.get('expires_at') or '')
                    return self._json(200, {'ok': True})

        # Subscriptions
        if path == '/api/subscriptions' and self.command == 'GET':
            with fwd.lock:
                return self._json(200, {'subscriptions': list(fwd.subscriptions.values())})
        if path == '/api/subscriptions/candidates' and self.command == 'GET':
            with fwd.lock:
                cands = [{'user_id': u['id'], 'node_id': u['node_id'], 'name': u['name'], 'protocol': u['protocol'], 'port': u['port']} for u in fwd.singbox_users.values()]
            return self._json(200, {'nodes': cands})
        if path == '/api/subscriptions' and self.command == 'POST':
            with fwd.lock:
                sid = fwd.next_sub_id
                fwd.next_sub_id += 1
                stok = f'subtok_{sid}_abcdef123456'
                sub = {
                    'id': sid,
                    'mode': 'collection',
                    'info_nodes': True,
                    'link_available': True,
                    'name': body['name'],
                    'enabled': True,
                    'status': 'active',
                    'members': [{'user_id': int(x)} for x in body['user_ids']],
                    '_token': stok,
                }
                fwd.subscriptions[sid] = sub
                return self._json(201, {'subscription': {k: v for k, v in sub.items() if k != '_token'}, 'token': stok})
        if path.startswith('/api/subscriptions/'):
            parts = path.strip('/').split('/')
            sid = int(parts[2])
            with fwd.lock:
                sub = fwd.subscriptions.get(sid)
            if not sub:
                return self._json(404, {'error': 'sub not found'})
            if len(parts) == 3:
                if self.command == 'PATCH':
                    with fwd.lock:
                        if 'name' in body:
                            sub['name'] = body['name']
                        if 'user_ids' in body:
                            sub['members'] = [{'user_id': int(x)} for x in body['user_ids']]
                        if 'info_nodes' in body:
                            sub['info_nodes'] = bool(body['info_nodes'])
                        clean = {k: v for k, v in sub.items() if k != '_token'}
                    return self._json(200, clean)
                if self.command == 'DELETE':
                    with fwd.lock:
                        fwd.subscriptions.pop(sid, None)
                    return self._empty(204)
            elif len(parts) == 4:
                sact = parts[3]
                if sact == 'link' and self.command == 'GET':
                    return self._json(200, {'token': sub['_token']})
                if sact == 'reset-token' and self.command == 'POST':
                    with fwd.lock:
                        sub['_token'] = f'subtok_{sid}_rotated999'
                    return self._json(200, {'token': sub['_token']})
                if sact == 'preview' and self.command == 'GET':
                    fmt = (qs.get('format') or ['clash'])[0]
                    return self._json(200, {'content': f'proxies: # format={fmt}\n  - name: HK\n', 'content_type': 'text/yaml', 'included_count': 1})

        return self._json(404, {'error': f'unhandled {self.command} {path}'})

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = handle_all


class McpServerTestCase(unittest.TestCase):
    """Test suite covering MCP protocol compliance, security guardrails, and all 18 ops tools."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / 'hop.sqlite3'
        self.fwd = McpDummyForwarder()
        self.fwd_thread = threading.Thread(target=self.fwd.serve_forever, args=(0.01,), daemon=True)
        self.fwd_thread.start()

        self.bridge = ForwarderBridgeClient(
            base_url=f'http://127.0.0.1:{self.fwd.server_port}',
            secret=BRIDGE_SECRET,
            public_url='https://hop.example.test/fl',
        )
        self.admin_password = 'AdminTestPassword123!'
        self.srv = server.HopServer(
            ('127.0.0.1', 0),
            self.db_path,
            None,
            'https://hop.example.test',
            admin_url='https://admin.example.test',
            admin_username='admin',
            admin_password=self.admin_password,
            auto_seed_cn=False,
            forwarder_bridge=self.bridge,
        )
        self.srv_thread = threading.Thread(target=self.srv.serve_forever, args=(0.01,), daemon=True)
        self.srv_thread.start()
        self.port = self.srv.server_port
        self.admin_cookie = self._login_admin()
        with self.fwd.lock:
            self.admin_login_forwarder_tokens = set(self.fwd.issued_tokens)

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.fwd.shutdown()
        self.fwd.server_close()
        self.tmp.cleanup()

    # ------------------------------------------------------------------
    # HTTP Test Helpers
    # ------------------------------------------------------------------

    def _raw_request(
        self,
        method: str,
        path: str,
        body: bytes | dict[str, Any] | list[Any] | None = None,
        *,
        headers: dict[str, str] | None = None,
        host: str = 'admin.example.test',
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=15)
        try:
            hdrs: dict[str, str] = {'Host': host}
            if headers:
                hdrs.update(headers)
            raw_bytes: bytes | None
            if isinstance(body, (dict, list)):
                raw_bytes = json.dumps(body, ensure_ascii=False).encode('utf-8')
                hdrs.setdefault('Content-Type', 'application/json')
            else:
                raw_bytes = body
            conn.request(method, path, body=raw_bytes, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            resp_hdrs: dict[str, str] = {}
            for k, v in resp.getheaders():
                lk = k.lower()
                if lk in resp_hdrs:
                    resp_hdrs[lk] = f'{resp_hdrs[lk]}; {v}' if lk == 'set-cookie' else f'{resp_hdrs[lk]}, {v}'
                else:
                    resp_hdrs[lk] = v
            return resp.status, resp_hdrs, data
        finally:
            conn.close()

    def _login_admin(self) -> str:
        code, hdrs, raw = self._raw_request(
            'POST',
            '/api/admin/session',
            {'username': 'admin', 'password': self.admin_password},
            headers={'Origin': 'https://admin.example.test'},
        )
        self.assertEqual(code, 200, raw.decode('utf-8', errors='replace'))
        jar = SimpleCookie()
        jar.load(hdrs.get('set-cookie', ''))
        return f"hop_admin={jar['hop_admin'].value}"

    def _create_mcp_token(
        self,
        name: str = 'Claude Code 运维',
        *,
        scope: str = 'write',
        allow_ssh: bool = True,
    ) -> tuple[int, str, dict[str, Any]]:
        code, _hdrs, raw = self._raw_request(
            'POST',
            '/api/admin/mcp/tokens',
            {'name': name, 'scope': scope, 'allow_ssh': allow_ssh},
            headers={'Cookie': self.admin_cookie, 'Origin': 'https://admin.example.test'},
        )
        self.assertEqual(code, 201, raw.decode('utf-8', errors='replace'))
        data = json.loads(raw.decode('utf-8'))
        return int(data['item']['id']), str(data['token']), data['item']

    def _mcp_rpc(
        self,
        token: str,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        req_id: int | str = 1,
        path: str = '/api/admin/mcp',
        session_id: str = '',
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], dict[str, Any]]:
        hdrs = {'Authorization': f'Bearer {token}'}
        if session_id:
            hdrs['Mcp-Session-Id'] = session_id
        if extra_headers:
            hdrs.update(extra_headers)
        msg: dict[str, Any] = {'jsonrpc': '2.0', 'id': req_id, 'method': method}
        if params is not None:
            msg['params'] = params
        code, rhdrs, raw = self._raw_request('POST', path, msg, headers=hdrs)
        parsed = json.loads(raw.decode('utf-8')) if raw else {}
        return code, rhdrs, parsed

    def _call_tool(
        self,
        token: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        expect_error: bool = False,
    ) -> dict[str, Any]:
        code, _hdrs, rpc = self._mcp_rpc(
            token,
            'tools/call',
            {'name': tool_name, 'arguments': arguments or {}},
        )
        self.assertEqual(code, 200, rpc)
        self.assertIn('result', rpc, rpc)
        res = rpc['result']
        self.assertEqual(bool(res.get('isError')), expect_error, f'{tool_name} unexpected result: {res}')
        txt = res['content'][0]['text']
        parsed_text = json.loads(txt)
        self.assertEqual(parsed_text, res['structuredContent'])
        return parsed_text

    # ------------------------------------------------------------------
    # 1. Schema Contract & Multi-Client Compatibility Guardrails
    # ------------------------------------------------------------------

    def test_tool_registry_json_schemas_strict_multi_client_compatibility(self) -> None:
        self.assertEqual(len(TOOLS), 18)
        tiers = {'read': 0, 'write': 0, 'ssh': 0}
        for tool in TOOLS:
            tiers[tool['tier']] += 1
            schema = tool['inputSchema']
            self.assertEqual(schema.get('type'), 'object', tool['name'])
            self.assertIs(schema.get('additionalProperties'), False, tool['name'])
            for forbidden in ('oneOf', 'anyOf', 'allOf', 'not'):
                self.assertNotIn(forbidden, schema, f"{tool['name']} top-level {forbidden}")
            for prop_name, prop_spec in (schema.get('properties') or {}).items():
                self.assertIn('type', prop_spec, f"{tool['name']}.{prop_name}")
                if prop_spec['type'] == 'array':
                    self.assertIsInstance(prop_spec.get('items'), dict, f"{tool['name']}.{prop_name} missing items")
        self.assertEqual(tiers, {'read': 11, 'write': 6, 'ssh': 1})

    # ------------------------------------------------------------------
    # 2. Streamable HTTP Protocol Handshake, Empty-Body 202/204, Batch, Chunked
    # ------------------------------------------------------------------

    def test_streamable_http_handshake_versions_notifications_sessions_and_batch(self) -> None:
        _tid1, tok1, _ = self._create_mcp_token('Token-A', scope='read', allow_ssh=False)
        _tid2, tok2, _ = self._create_mcp_token('Token-B', scope='read', allow_ssh=False)

        # Version negotiation for all 3 official versions + fallback on unknown future version
        for req_ver, exp_ver in (
            ('2025-06-18', '2025-06-18'),
            ('2025-03-26', '2025-03-26'),
            ('2024-11-05', '2024-11-05'),
            ('2099-01-01', '2025-06-18'),
        ):
            code, hdrs, rpc = self._mcp_rpc(
                tok1, 'initialize', {'protocolVersion': req_ver, 'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '1'}}
            )
            self.assertEqual(code, 200)
            self.assertEqual(rpc['result']['protocolVersion'], exp_ver)
            self.assertEqual(rpc['result']['serverInfo'], {'name': 'hop', 'version': '2.1.0'})
            self.assertEqual(rpc['result']['capabilities'], {'tools': {'listChanged': False}})
            self.assertTrue(rpc['result']['instructions'])
            sid = hdrs.get('mcp-session-id', '')
            self.assertTrue(len(sid) >= 24)

        # Alias /api/mcp works identically
        code, hdrs, rpc = self._mcp_rpc(tok1, 'initialize', {'protocolVersion': '2025-06-18'}, path='/api/mcp')
        self.assertEqual(code, 200)
        sid_a = hdrs['mcp-session-id']

        # Single notification -> HTTP 202 Accepted, empty body, NO Content-Type!
        ncode, nhdrs, nbody = self._raw_request(
            'POST',
            '/api/admin/mcp',
            {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
            headers={'Authorization': f'Bearer {tok1}', 'Mcp-Session-Id': sid_a},
        )
        self.assertEqual(ncode, 202)
        self.assertEqual(nbody, b'')
        self.assertEqual(nhdrs.get('content-length'), '0')
        self.assertNotIn('content-type', nhdrs)

        # All-notification Batch -> HTTP 202 Accepted, empty body, NO Content-Type!
        bcode, bhdrs, bbody = self._raw_request(
            'POST',
            '/api/admin/mcp',
            [
                {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                {'jsonrpc': '2.0', 'method': 'notifications/cancelled', 'params': {'requestId': 99}},
            ],
            headers={'Authorization': f'Bearer {tok1}'},
        )
        self.assertEqual(bcode, 202)
        self.assertEqual(bbody, b'')
        self.assertNotIn('content-type', bhdrs)

        # Mixed Batch (1 notification + 2 requests) -> HTTP 200 array of 2 responses
        mcode, _mhdrs, mbody = self._raw_request(
            'POST',
            '/api/admin/mcp',
            [
                {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                {'jsonrpc': '2.0', 'id': 10, 'method': 'ping'},
                {'jsonrpc': '2.0', 'id': 11, 'method': 'resources/list'},
            ],
            headers={'Authorization': f'Bearer {tok1}', 'Mcp-Session-Id': sid_a},
        )
        self.assertEqual(mcode, 200)
        batch_res = json.loads(mbody.decode('utf-8'))
        self.assertEqual(len(batch_res), 2)
        self.assertEqual(batch_res[0], {'jsonrpc': '2.0', 'id': 10, 'result': {}})
        self.assertEqual(batch_res[1], {'jsonrpc': '2.0', 'id': 11, 'result': {'resources': []}})

        # Chunked transfer-encoding POST works seamlessly
        chunk_payload = json.dumps({'jsonrpc': '2.0', 'id': 77, 'method': 'prompts/list'}).encode('utf-8')
        chunked_wire = f'{len(chunk_payload):x}\r\n'.encode('ascii') + chunk_payload + b'\r\n0\r\n\r\n'
        ccode, _chdrs, craw = self._raw_request(
            'POST',
            '/api/admin/mcp',
            chunked_wire,
            headers={
                'Authorization': f'Bearer {tok1}',
                'Content-Type': 'application/json',
                'Transfer-Encoding': 'chunked',
            },
        )
        self.assertEqual(ccode, 200)
        self.assertEqual(json.loads(craw.decode('utf-8'))['result'], {'prompts': []})

        # GET checks Bearer BEFORE returning 405
        g401, gh401, _ = self._raw_request('GET', '/api/admin/mcp')
        self.assertEqual(g401, 401)
        self.assertIn('Bearer', gh401.get('www-authenticate', ''))

        g405, gh405, _ = self._raw_request('GET', '/api/admin/mcp', headers={'Authorization': f'Bearer {tok1}'})
        self.assertEqual(g405, 405)
        self.assertEqual(gh405.get('allow'), 'POST, DELETE')

        # Cross-token Mcp-Session-Id hijack MUST return 403 on both POST and DELETE
        hijack_post, _, _ = self._mcp_rpc(tok2, 'ping', session_id=sid_a)
        self.assertEqual(hijack_post, 403)
        hijack_del, _, _ = self._raw_request(
            'DELETE',
            '/api/admin/mcp',
            headers={'Authorization': f'Bearer {tok2}', 'Mcp-Session-Id': sid_a},
        )
        self.assertEqual(hijack_del, 403)

        # Stateless / post-restart unknown Mcp-Session-Id is tolerated
        stateless_code, _, _ = self._mcp_rpc(tok1, 'ping', session_id='stale_session_after_server_restart')
        self.assertEqual(stateless_code, 200)

        # Owner DELETE returns 204 empty body without Content-Type
        dcode, dhdrs, dbody = self._raw_request(
            'DELETE',
            '/api/admin/mcp',
            headers={'Authorization': f'Bearer {tok1}', 'Mcp-Session-Id': sid_a},
        )
        self.assertEqual(dcode, 204)
        self.assertEqual(dbody, b'')
        self.assertNotIn('content-type', dhdrs)

        # Origin header protection
        evil_code, _, _ = self._mcp_rpc(
            tok1, 'ping', extra_headers={'Origin': 'https://evil-attacker.example.org'}
        )
        self.assertEqual(evil_code, 403)
        good_origin_code, _, _ = self._mcp_rpc(
            tok1, 'ping', extra_headers={'Origin': 'https://admin.example.test'}
        )
        self.assertEqual(good_origin_code, 200)

    # ------------------------------------------------------------------
    # 3. Dual-Domain 404 Isolation, Token Hashing, Rate Limit & Admin CRUD
    # ------------------------------------------------------------------

    def test_dual_domain_404_isolation_crud_hashing_stdio_download_and_rate_limit(self) -> None:
        tid, plain_tok, item = self._create_mcp_token('Cursor 排障密钥', scope='write', allow_ssh=True)
        self.assertTrue(MCP_TOKEN_RE.fullmatch(plain_tok))
        self.assertIn('…', item['token_prefix'])

        # Plaintext token MUST NEVER exist anywhere in SQLite
        with self.srv.connection() as c:
            row = c.execute('SELECT token_prefix, token_hash FROM mcp_tokens WHERE id=?', (tid,)).fetchone()
        self.assertNotEqual(row['token_hash'], plain_tok)
        self.assertEqual(row['token_hash'], hashlib.sha256(plain_tok.encode('utf-8')).hexdigest())

        # Public front-end domain Host MUST physically return 404 on ALL MCP paths & methods!
        for pub_path in ('/api/admin/mcp', '/api/mcp', '/api/admin/mcp/stdio.py', '/api/admin/mcp/tokens', f'/api/admin/mcp/tokens/{tid}/delete'):
            for mth in ('GET', 'POST', 'DELETE'):
                pcode, _, _ = self._raw_request(
                    mth,
                    pub_path,
                    {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'} if mth == 'POST' else None,
                    headers={
                        'Authorization': f'Bearer {plain_tok}',
                        'Cookie': self.admin_cookie,
                        'Origin': 'https://admin.example.test',
                    },
                    host='hop.example.test',
                )
                self.assertEqual(pcode, 404, f'Public host leaked {mth} {pub_path} -> {pcode}')

        # Admin cookie without Bearer MUST NOT be accepted on /api/admin/mcp
        cookie_only_code, _, _ = self._raw_request(
            'POST',
            '/api/admin/mcp',
            {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'},
            headers={'Cookie': self.admin_cookie, 'Origin': 'https://admin.example.test'},
        )
        self.assertEqual(cookie_only_code, 401)

        # GET /api/admin/mcp/stdio.py works with BOTH admin cookie and valid MCP Bearer token
        dl_cookie_code, dl_hdrs, dl_body = self._raw_request(
            'GET', '/api/admin/mcp/stdio.py', headers={'Cookie': self.admin_cookie}
        )
        self.assertEqual(dl_cookie_code, 200)
        self.assertIn('hop_mcp_stdio.py', dl_hdrs.get('content-disposition', ''))
        self.assertTrue(dl_body.startswith(b'#!/usr/bin/env python3'))

        dl_bearer_code, _, _ = self._raw_request(
            'GET', '/api/admin/mcp/stdio.py', headers={'Authorization': f'Bearer {plain_tok}'}
        )
        self.assertEqual(dl_bearer_code, 200)

        # GET /api/admin/mcp/tokens contract verification
        lcode, _, lraw = self._raw_request(
            'GET', '/api/admin/mcp/tokens', headers={'Cookie': self.admin_cookie}
        )
        self.assertEqual(lcode, 200)
        ldata = json.loads(lraw.decode('utf-8'))
        self.assertEqual(ldata['endpoints']['http_url'], 'https://admin.example.test/api/admin/mcp')
        self.assertEqual(ldata['endpoints']['alias_http_url'], 'https://admin.example.test/api/mcp')
        self.assertEqual(ldata['endpoints']['stdio_download_url'], 'https://admin.example.test/api/admin/mcp/stdio.py')
        self.assertIs(ldata['ssh_available'], True)
        self.assertEqual(ldata['stats']['total'], 1)
        self.assertEqual(ldata['stats']['ssh_enabled'], 1)

        # Disable token -> immediately rejects requests and evicts session
        _, init_hdrs, _ = self._mcp_rpc(plain_tok, 'initialize', {'protocolVersion': '2025-06-18'})
        active_sid = init_hdrs['mcp-session-id']
        self.assertIsNotNone(self.srv.mcp_runtime.session_store.get(active_sid))

        ucode, _, _ = self._raw_request(
            'POST',
            f'/api/admin/mcp/tokens/{tid}/update',
            {'enabled': False},
            headers={'Cookie': self.admin_cookie, 'Origin': 'https://admin.example.test'},
        )
        self.assertEqual(ucode, 200)
        self.assertIsNone(self.srv.mcp_runtime.session_store.get(active_sid))
        disabled_code, _, _ = self._mcp_rpc(plain_tok, 'ping')
        self.assertEqual(disabled_code, 401)

        # Re-enable then delete (revoke)
        self._raw_request(
            'POST',
            f'/api/admin/mcp/tokens/{tid}/update',
            {'enabled': True},
            headers={'Cookie': self.admin_cookie, 'Origin': 'https://admin.example.test'},
        )
        self.assertEqual(self._mcp_rpc(plain_tok, 'ping')[0], 200)
        del_code, _, _ = self._raw_request(
            'POST',
            f'/api/admin/mcp/tokens/{tid}/delete',
            {},
            headers={'Cookie': self.admin_cookie, 'Origin': 'https://admin.example.test'},
        )
        self.assertEqual(del_code, 200)
        self.assertEqual(self._mcp_rpc(plain_tok, 'ping')[0], 401)

        # Independent brute-force rate limiter triggers 429 after 15 bad attempts from an IP
        _, valid_tok, _ = self._create_mcp_token('ValidAfterBrute')
        bad_ip_hdr = {'X-Real-IP': '203.0.113.77'}
        for _ in range(MCP_RATE_IP_MAX):
            c401, _, _ = self._mcp_rpc('pmcp_' + '0' * 43, 'ping', extra_headers=bad_ip_hdr)
            self.assertEqual(c401, 401)
        c429, h429, _ = self._mcp_rpc(valid_tok, 'ping', extra_headers=bad_ip_hdr)
        self.assertEqual(c429, 429)
        self.assertIn('retry-after', h429)

        # Verify all token CRUD and auth_failed audit rows strictly have node_id IS NULL
        with self.srv.connection() as c:
            null_check = c.execute(
                "SELECT action, node_id FROM audit_events WHERE action IN "
                "('mcp_token_create','mcp_token_update','mcp_token_revoke','mcp_auth_failed')"
            ).fetchall()
        self.assertTrue(len(null_check) >= 4)
        for ar in null_check:
            self.assertIsNone(ar['node_id'], f"Audit {ar['action']} polluted node_id={ar['node_id']}")

    # ------------------------------------------------------------------
    # 4. Dynamic Tool Filtering & Hard Secondary Permission Checks
    # ------------------------------------------------------------------

    def test_scope_and_ssh_permission_matrix_filtering_and_hard_blocking(self) -> None:
        _, tok_ro, _ = self._create_mcp_token('RO', scope='read', allow_ssh=False)
        _, tok_ro_ssh, _ = self._create_mcp_token('RO+SSH', scope='read', allow_ssh=True)
        _, tok_rw_nossh, _ = self._create_mcp_token('RW-NoSSH', scope='write', allow_ssh=False)
        tid_full, tok_full, _ = self._create_mcp_token('RW+SSH', scope='write', allow_ssh=True)

        def listed_names(tok: str) -> set[str]:
            _, _, rpc = self._mcp_rpc(tok, 'tools/list')
            return {t['name'] for t in rpc['result']['tools']}

        ro_tools = listed_names(tok_ro)
        self.assertEqual(len(ro_tools), 11)
        self.assertNotIn('hop_node_manage', ro_tools)
        self.assertNotIn('hop_ssh_exec', ro_tools)

        ro_ssh_tools = listed_names(tok_ro_ssh)
        self.assertEqual(len(ro_ssh_tools), 12)
        self.assertIn('hop_ssh_exec', ro_ssh_tools)
        self.assertNotIn('hop_node_manage', ro_ssh_tools)

        rw_nossh_tools = listed_names(tok_rw_nossh)
        self.assertEqual(len(rw_nossh_tools), 17)
        self.assertIn('hop_node_manage', rw_nossh_tools)
        self.assertNotIn('hop_ssh_exec', rw_nossh_tools)

        self.assertEqual(len(listed_names(tok_full)), 18)

        # Hard secondary blocking on tools/call even if client guesses hidden tool names
        err_w = self._call_tool(tok_ro, 'hop_node_manage', {'action': 'create', 'name': 'X'}, expect_error=True)
        self.assertEqual(err_w['code'], 'permission_denied')

        err_ssh1 = self._call_tool(tok_ro, 'hop_ssh_exec', {'forwarder_node_id': 101, 'command': 'id'}, expect_error=True)
        self.assertEqual(err_ssh1['code'], 'ssh_permission_denied')

        err_ssh2 = self._call_tool(tok_rw_nossh, 'hop_ssh_exec', {'forwarder_node_id': 101, 'command': 'id'}, expect_error=True)
        self.assertEqual(err_ssh2['code'], 'ssh_permission_denied')

        # Usage counters increment accurately
        self._call_tool(tok_full, 'hop_cluster_overview', {})
        with self.srv.connection() as c:
            trow = c.execute('SELECT call_count, last_tool, last_used_at FROM mcp_tokens WHERE id=?', (tid_full,)).fetchone()
        self.assertEqual(trow['call_count'], 1)
        self.assertEqual(trow['last_tool'], 'hop_cluster_overview')
        self.assertIsNotNone(trow['last_used_at'])

    def test_null_arguments_count_as_left_out(self) -> None:
        _, tok, _ = self._create_mcp_token()
        for tool, names in (
            ('hop_traffic_quota_report', ('days', 'node_id', 'expiring_within_days')),
            ('hop_recommend_nodes', ('scenario', 'carrier', 'min_remaining_gb', 'top_k')),
            ('hop_audit_alerts_query', ('include_audit', 'action_filter', 'node_id', 'limit')),
        ):
            self.assertEqual(
                self._call_tool(tok, tool, dict.fromkeys(names)).keys(), self._call_tool(tok, tool, {}).keys(), tool)

    # ------------------------------------------------------------------
    # 5. End-to-End Verification of All 18 Golden Tools + Orchestrator & SSH
    # ------------------------------------------------------------------

    def test_all_18_golden_tools_end_to_end_and_orchestrator_non_deadlock(self) -> None:
        _, tok, _ = self._create_mcp_token('FullOps', scope='write', allow_ssh=True)
        now = int(time.time())

        # Tool 12: hop_node_manage (create 2 nodes, update, batch_group, set_published, upgrade_agent, delete)
        created_hk = self._call_tool(tok, 'hop_node_manage', {
            'action': 'create',
            'name': 'HK-Premium-01',
            'provider': 'ExampleCloud',
            'location': '香港',
            'specs': '2C2G',
            'price': '$5/月',
            'group_name': '亚太精品',
            'expires_at': '2027-01-05',
            'auto_renew': True,
            'renew_cycle': 'monthly',
        })
        nid_hk = int(created_hk['node_id'])

        created_jp = self._call_tool(tok, 'hop_node_manage', {
            'action': 'create',
            'name': 'JP-Tokyo-02',
            'provider': 'TokyoHost',
            'location': '日本',
            'price': '¥35/月',
        })
        nid_jp = int(created_jp['node_id'])

        created_temp = self._call_tool(tok, 'hop_node_manage', {'action': 'create', 'name': 'Temp-Delete-Me'})
        nid_temp = int(created_temp['node_id'])

        # Seed realistic online agent telemetry, latency, routes, speed, ipquality, bgp, block, traffic & forwarder links
        with self.srv.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            for nid, ip4, ver in ((nid_hk, '203.0.113.11', '2.10.0'), (nid_jp, '203.0.113.22', '2.11.0')):
                c.execute(
                    'UPDATE nodes SET agent_hash=?, last_seen=?, published=1, agent_version=?, public_ipv4=?, '
                    'public_ip_at=?, metrics_json=?, metrics_at=? WHERE id=?',
                    (
                        digest(f'agent_secret_{nid}'),
                        now,
                        ver,
                        ip4,
                        now,
                        json.dumps({
                            'cpu_percent': 12.5,
                            'memory_used_bytes': 512 * 1024**2,
                            'memory_total_bytes': 2048 * 1024**2,
                            'root_disk_used_bytes': 5 * 1024**3,
                            'root_disk_total_bytes': 20 * 1024**3,
                            'rx_bytes_per_second': 125000.0,
                            'tx_bytes_per_second': 250000.0,
                        }),
                        now,
                        nid,
                    ),
                )
            link_forwarder_node(c, nid_hk, 101)
            link_forwarder_node(c, nid_jp, 102)

            # Seed CN target, latency sample, route trace, speed sample, ipquality, bgp, block_checks, daily traffic
            c.execute(
                "INSERT INTO observation_targets(id,name,category,region,carrier,host,port,trace_enabled,enabled,protocol,interval_sec,sort_order,created_at) "
                "VALUES(1,'广东电信','cn','广东','电信','203.0.113.200',443,1,1,'tcp',60,1,?)",
                (now,),
            )
            bucket = (now // 60) * 60
            c.execute(
                "INSERT INTO latency_samples(node_id,target_id,family,bucket,measured_at,status,rtt_ms,sent,lost) "
                "VALUES(?,1,'ipv4',?,?,'ok',14.2,10,0)",
                (nid_hk, bucket, now),
            )
            c.execute(
                "INSERT INTO latency_samples(node_id,target_id,family,bucket,measured_at,status,rtt_ms,sent,lost) "
                "VALUES(?,1,'ipv4',?,?,'ok',48.6,10,0)",
                (nid_jp, bucket, now),
            )
            c.execute(
                "INSERT INTO route_traces(node_id,target_id,direction,protocol,family,measured_at,route_label,hops_json) "
                "VALUES(?,1,'return','tcp','ipv4',?,'CN2 GIA',?)",
                (nid_hk, now, json.dumps([{'hop': 1, 'asn': 4809, 'rtt_ms': 14.2}])),
            )
            c.execute(
                "INSERT INTO speed_samples(node_id,round_at,family,target_name,region,carrier,direction,status,avg_mbps,max_mbps,tcp_rtt_ms,retrans_pkt,per_sec_json,measured_at) "
                "VALUES(?,?,'ipv4','广东电信','广东','电信','return','ok',480.0,620.0,14.0,0,'[500,620]',?)",
                (nid_hk, now, now),
            )
            ipq_payload = {
                'measured_at': now,
                'source': 'native',
                'info': {'asn': 'AS45102', 'country': 'HK', 'ip_type': 'isp'},
                'scores': {'scamalytics': 10},
                'media': [
                    {'name': 'Netflix', 'status': 'yes', 'region': 'HK'},
                    {'name': 'ChatGPT', 'status': 'yes', 'region': 'HK'},
                ],
            }
            c.execute(
                "INSERT INTO node_reports(node_id,kind,family,collected_at,payload) VALUES(?,'ipquality','ipv4',?,?)",
                (nid_hk, now, json.dumps(ipq_payload)),
            )
            c.execute(
                "INSERT INTO node_reports(node_id,kind,family,collected_at,payload) VALUES(?,'bgp','ipv4',?,?)",
                (nid_hk, now, json.dumps({'prefix': '203.0.113.0/24', 'origins': [45102], 'rpki': {'state': 'valid'}})),
            )
            c.execute(
                "INSERT INTO block_checks(node_id,family,kind,label,note,targets_json,checked_at) VALUES(?,4,'normal','正常','全部畅通','[]',?)",
                (nid_hk, now),
            )
            c.execute(
                "INSERT INTO block_checks(node_id,family,kind,label,note,targets_json,checked_at) VALUES(?,4,'tcp_blocked','TCP 阻断','端口阻断','[]',?)",
                (nid_jp, now),
            )
            today_str = time.strftime('%Y-%m-%d', time.gmtime(now + 8 * 3600))
            c.execute(
                "INSERT INTO node_traffic_daily(node_id,day_date,rx_bytes,tx_bytes,peak_rx_bps,peak_rx_at,peak_tx_bps,peak_tx_at,updated_at) "
                "VALUES(?,?,?,?,1000.0,?,2000.0,?,?)",
                (nid_hk, today_str, 5 * 1024**3, 15 * 1024**3, now, now, now),
            )

        # Tool 12 continued: update, batch_group, set_published, upgrade_agent, delete (requiring confirm=True)
        self._call_tool(tok, 'hop_node_manage', {'action': 'update', 'node_id': nid_hk, 'specs': '4C4G NVMe'})
        self._call_tool(tok, 'hop_node_manage', {'action': 'batch_group', 'node_ids': [nid_hk, nid_jp], 'group_name': '核心集群'})
        self._call_tool(tok, 'hop_node_manage', {'action': 'set_published', 'node_id': nid_hk, 'published': True})
        upg = self._call_tool(tok, 'hop_node_manage', {'action': 'upgrade_agent', 'node_ids': [nid_hk]})
        self.assertIn(nid_hk, upg['queued_ids'] + upg['already_latest_ids'])

        del_err = self._call_tool(tok, 'hop_node_manage', {'action': 'delete', 'node_id': nid_temp}, expect_error=True)
        self.assertEqual(del_err['code'], 'confirm_required')
        self._call_tool(tok, 'hop_node_manage', {'action': 'delete', 'node_id': nid_temp, 'confirm': True})

        # Tool 13: hop_traffic_calibrate
        cal = self._call_tool(tok, 'hop_traffic_calibrate', {
            'node_id': nid_hk,
            'limit_gb': 500,
            'mode': 'sum',
            'reset_mode': 'day',
            'reset_day': 1,
            'warn_pct': 85,
            'set_used_gb': 50,
        })
        self.assertAlmostEqual(cal['traffic_quota']['usage_pct'], 10.0, places=1)
        cal_reset = self._call_tool(tok, 'hop_traffic_calibrate', {'node_id': nid_hk, 'reset_cycle_now': True})
        self.assertEqual(cal_reset['traffic_quota']['used_bytes'], 0)

        # Tool 1: hop_cluster_overview (verify no credential hash leakage)
        ov = self._call_tool(tok, 'hop_cluster_overview', {'group': '核心集群'})
        self.assertEqual(ov['matched_count'], 2)
        raw_ov_str = json.dumps(ov)
        self.assertNotIn('agent_hash', raw_ov_str)
        self.assertNotIn('enroll_hash', raw_ov_str)
        self.assertEqual(ov['forwarder']['linked_count'], 2)

        # Tool 2: hop_node_detail (resolve by partial name)
        nd = self._call_tool(tok, 'hop_node_detail', {'name': 'HK-Premium'})
        self.assertEqual(nd['node']['id'], nid_hk)
        self.assertEqual(nd['node']['specs'], '4C4G NVMe')
        self.assertIn('ipquality', nd['reports'])

        # Tool 3: hop_latency_query (single without points, compare, matrix)
        lat_s = self._call_tool(tok, 'hop_latency_query', {'node_id': nid_hk, 'region': '广东'})
        self.assertEqual(lat_s['province_map']['广东']['电信']['median_ms'], 14.2)
        self.assertNotIn('points', lat_s['cn_targets'][0])
        lat_cmp = self._call_tool(tok, 'hop_latency_query', {'mode': 'compare', 'node_ids': [nid_hk, nid_jp], 'region': '广东'})
        self.assertIn(str(nid_hk), lat_cmp['nodes'])
        lat_mat = self._call_tool(tok, 'hop_latency_query', {'mode': 'matrix'})
        self.assertIn('广东', lat_mat['origin_to_node'])

        # Tool 4: hop_speed_route_query
        sr = self._call_tool(tok, 'hop_speed_route_query', {'node_id': nid_hk, 'family': 'ipv4'})
        self.assertEqual(sr['routes'][0]['route_label'], 'CN2 GIA')
        self.assertEqual(sr['speedtests']['ipv4']['return'][0]['max_mbps'], 620.0)

        # Tool 5: hop_ip_health_query (single & cluster abnormal filter)
        iph_s = self._call_tool(tok, 'hop_ip_health_query', {'node_id': nid_hk})
        self.assertEqual(iph_s['bgp']['ipv4']['rpki']['state'], 'valid')
        iph_abn = self._call_tool(tok, 'hop_ip_health_query', {'only_abnormal': True})
        self.assertEqual(iph_abn['abnormal_nodes'], 1)
        self.assertEqual(iph_abn['items'][0]['node_id'], nid_jp)

        # Tool 6: hop_traffic_quota_report
        tqr = self._call_tool(tok, 'hop_traffic_quota_report', {'days': 30})
        self.assertEqual(len(tqr['quota_ranking']), 1)
        self.assertTrue(tqr['estimated_monthly_cost_cny'] > 0)

        # Tool 7: hop_recommend_nodes (HK passes unlock+normal block; JP disqualified due to tcp_blocked)
        rec = self._call_tool(tok, 'hop_recommend_nodes', {
            'scenario': 'streaming_ai',
            'target_province': '广东',
            'require_unlock': ['Netflix', 'ChatGPT'],
            'require_forwarder_ready': True,
        })
        self.assertEqual(len(rec['recommended']), 1)
        self.assertEqual(rec['recommended'][0]['node_id'], nid_hk)
        self.assertTrue(any(d['node_id'] == nid_jp for d in rec['disqualified']))

        # Tool 14: hop_probe_trigger (trigger_now + quota exhaustion guard + peer_probe + schedule + custom target CRUD)
        trig = self._call_tool(tok, 'hop_probe_trigger', {'action': 'trigger_now', 'kind': 'speedtest', 'node_ids': [nid_hk]})
        self.assertEqual(trig['node_ids'], [nid_hk])

        # Exhaust quota on JP and verify trigger_now enforces stop-probe protection
        self._call_tool(tok, 'hop_traffic_calibrate', {'node_id': nid_jp, 'limit_gb': 10, 'set_used_gb': 12})
        q_err = self._call_tool(tok, 'hop_probe_trigger', {'action': 'trigger_now', 'kind': 'speedtest', 'node_ids': [nid_jp]}, expect_error=True)
        self.assertIn('停测保护', q_err['error'])

        pp = self._call_tool(tok, 'hop_probe_trigger', {
            'action': 'peer_probe',
            'pairs': [{'src_id': nid_hk, 'dst_id': nid_jp, 'family': 'ipv4'}],
        })
        self.assertIn(f'{nid_hk}->{nid_jp}:ipv4', pp['results'])

        sch = self._call_tool(tok, 'hop_probe_trigger', {
            'action': 'schedule',
            'kind': 'route',
            'node_ids': [nid_hk],
            'run_at': now + 3600,
        })
        task_id = sch['task_ids'][0]
        self._call_tool(tok, 'hop_probe_trigger', {'action': 'cancel_schedule', 'task_id': task_id})

        # Reserved/private target IP is rejected by SSRF validation
        ssrf_err = self._call_tool(tok, 'hop_probe_trigger', {
            'action': 'create_custom_target',
            'target_config': {'name': '保留地址测试', 'protocol': 'tcp', 'target': '203.0.113.88:443'},
        }, expect_error=True)
        self.assertEqual(ssrf_err['code'], 'validation_error')

        ct = self._call_tool(tok, 'hop_probe_trigger', {
            'action': 'create_custom_target',
            'target_config': {'name': '深圳BGP网关', 'protocol': 'tcp', 'target': 'gateway.example.com:443', 'interval_sec': 30, 'node_ids': [nid_hk]},
        })
        ct_id = int(ct['target_id'])
        self._call_tool(tok, 'hop_probe_trigger', {
            'action': 'update_custom_target',
            'target_id': ct_id,
            'target_config': {'interval_sec': 15},
        })
        self._call_tool(tok, 'hop_probe_trigger', {'action': 'delete_custom_target', 'target_id': ct_id})

        # Tool 15 & Tool 8: hop_forwarder_route_manage + hop_forwarder_routes_query
        # Verify monitor_node_ids -> forwarder_node_ids translation AND wait_apply=True non-deadlock!
        rt_created = self._call_tool(tok, 'hop_forwarder_route_manage', {
            'action': 'create',
            'name': 'HK-to-JP-Cascade',
            'monitor_node_ids': [nid_hk, nid_jp],
            'target': '198.51.100.250:443',
            'protocol': 'tcp+udp',
            'wait_apply': True,
        })
        rid = int(rt_created['route']['id'])
        self.assertEqual(rt_created['auto_apply'], 'queued')
        self.assertIs(rt_created['settled'], True)
        self.assertIn(rid, self.fwd.apply_calls)
        self.assertTrue(all(h['running'] for h in rt_created['route']['hops']))

        rq = self._call_tool(tok, 'hop_forwarder_routes_query', {'include_online_ips': True})
        self.assertEqual(rq['count'], 1)
        self.assertEqual(rq['routes'][0]['hops'][0]['monitor_node_id'], nid_hk)

        self._call_tool(tok, 'hop_forwarder_route_manage', {'action': 'update', 'route_id': rid, 'target': '198.51.100.251:8443', 'wait_apply': True})
        self._call_tool(tok, 'hop_forwarder_route_manage', {'action': 'verify', 'route_id': rid})
        self._call_tool(tok, 'hop_forwarder_route_manage', {'action': 'stop', 'route_id': rid})
        self._call_tool(tok, 'hop_forwarder_route_manage', {'action': 'start', 'route_id': rid})

        # Async tombstone delete immediately hides the route from hop_forwarder_routes_query
        self._call_tool(tok, 'hop_forwarder_route_manage', {'action': 'delete', 'route_id': rid, 'confirm': True})
        rq_after = self._call_tool(tok, 'hop_forwarder_routes_query', {})
        self.assertEqual(rq_after['count'], 0)
        for _ in range(30):
            if rid in self.fwd.deleted_routes and not self.srv.forwarder_orchestrator.deleting_ids():
                break
            time.sleep(0.05)
        self.assertIn(rid, self.fwd.deleted_routes)

        # Tool 16 & Tool 9: hop_forwarder_singbox_manage + hop_forwarder_singbox_query
        sb_c = self._call_tool(tok, 'hop_forwarder_singbox_manage', {
            'action': 'create',
            'node_id': nid_hk,
            'name': 'HK-VLESS-01',
            'protocol': 'vless-reality',
            'quota_gb': 100,
            'upload_limit_mbps': 50,
            'download_limit_mbps': 200,
        })
        uid = int(sb_c['user']['id'])
        sb_q = self._call_tool(tok, 'hop_forwarder_singbox_query', {
            'node_id': nid_hk,
            'include_export': True,
            'scan_unmanaged': True,
        })
        self.assertEqual(sb_q['count'], 1)
        self.assertIn('link', sb_q['users'][0]['export'])
        self.assertNotIn('qr_data_url', sb_q['users'][0]['export'])
        self.assertEqual(len(sb_q['scanned_external']), 1)

        self._call_tool(tok, 'hop_forwarder_singbox_manage', {'action': 'update', 'user_id': uid, 'name': 'HK-VLESS-Pro'})
        renamed = self._call_tool(tok, 'hop_forwarder_singbox_query', {'node_id': nid_hk})['users'][0]
        self.assertEqual((renamed['upload_limit_bps'], renamed['download_limit_bps']), (50_000_000, 200_000_000))
        self._call_tool(tok, 'hop_forwarder_singbox_manage', {'action': 'change_port', 'user_id': uid, 'port': 34443})
        self._call_tool(tok, 'hop_forwarder_singbox_manage', {'action': 'top_up', 'user_id': uid, 'quota_gb': 20})
        self._call_tool(tok, 'hop_forwarder_singbox_manage', {'action': 'reset_traffic', 'user_id': uid})
        self._call_tool(tok, 'hop_forwarder_singbox_manage', {'action': 'set_expiry', 'user_id': uid, 'expires_at': '2027-12-31T00:00:00Z'})
        self._call_tool(tok, 'hop_forwarder_singbox_manage', {'action': 'stop', 'user_id': uid})
        self._call_tool(tok, 'hop_forwarder_singbox_manage', {'action': 'start', 'user_id': uid})

        # Tool 17 & Tool 10: hop_forwarder_subscription_manage + hop_forwarder_subscriptions_query
        sub_c = self._call_tool(tok, 'hop_forwarder_subscription_manage', {
            'action': 'create',
            'name': '主力订阅',
            'user_ids': [uid],
        })
        sub_id = int(sub_c['subscription']['id'])
        self.assertTrue(sub_c['subscription_url'].startswith('https://hop.example.test/sub/'))

        sub_q = self._call_tool(tok, 'hop_forwarder_subscriptions_query', {
            'subscription_id': sub_id,
            'include_candidates': True,
            'preview_format': 'clash',
        })
        self.assertEqual(sub_q['count'], 1)
        self.assertIn('proxies:', sub_q['subscriptions'][0]['preview']['content'])
        self.assertEqual(len(sub_q['candidates']), 1)

        self._call_tool(tok, 'hop_forwarder_subscription_manage', {'action': 'update', 'subscription_id': sub_id, 'name': 'VIP 订阅'})
        rot = self._call_tool(tok, 'hop_forwarder_subscription_manage', {'action': 'reset_token', 'subscription_id': sub_id})
        self.assertIn('rotated999', rot['subscription_url'])
        self._call_tool(tok, 'hop_forwarder_subscription_manage', {'action': 'delete', 'subscription_id': sub_id, 'confirm': True})
        self._call_tool(tok, 'hop_forwarder_singbox_manage', {'action': 'delete', 'user_id': uid, 'confirm': True})

        # Verify every temporary SSO token issued during MCP tool runs was properly revoked in finally!
        with self.fwd.lock:
            mcp_issued = self.fwd.issued_tokens - self.admin_login_forwarder_tokens
            self.assertTrue(len(mcp_issued) >= 8)
            self.assertEqual(mcp_issued, self.fwd.revoked_tokens)

        # Tool 18: hop_ssh_exec (test linked node, unlinked standalone forwarder node -> node_id=None, and guardrail block)

        def fake_execute_node_ssh(
            _srv: Any,
            *,
            forwarder_node_id: int,
            node_label: str = '',
            command: str,
            timeout_sec: int = 30,
            max_output_bytes: int = 65536,
        ) -> dict[str, Any]:
            if 'rm -rf /' in command:
                return {
                    'ok': False,
                    'blocked': True,
                    'error': '高危命令已被安全护栏拦截：禁止破坏根目录',
                    'exit_code': None,
                    'output': '',
                    'truncated': False,
                    'duration_ms': 0,
                }
            return {
                'ok': True,
                'blocked': False,
                'error': '',
                'exit_code': 0,
                'output': f'uid=0(root) node={forwarder_node_id} label={node_label}\n',
                'truncated': False,
                'duration_ms': 42,
            }

        with mock.patch.object(mcp_ssh, 'execute_node_ssh', fake_execute_node_ssh):
            # 1) Linked Hop node -> audit_events.node_id == nid_hk
            ssh_ok = self._call_tool(tok, 'hop_ssh_exec', {'node_id': nid_hk, 'command': 'id'})
            self.assertEqual(ssh_ok['exit_code'], 0)
            self.assertEqual(ssh_ok['forwarder_node_id'], 101)
            self.assertIn('uid=0(root)', ssh_ok['output'])

            # 2) Unlinked standalone Forwarder node (forwarder_node_id=199) -> audit_events.node_id MUST BE None!
            ssh_unlinked = self._call_tool(tok, 'hop_ssh_exec', {'node_name': 'Standalone-SG', 'command': 'uptime'})
            self.assertEqual(ssh_unlinked['forwarder_node_id'], 199)
            self.assertIsNone(ssh_unlinked['node_id'])

            # 3) Blocked destructive command -> isError=True & mcp_ssh_blocked audit
            ssh_blk = self._call_tool(
                tok, 'hop_ssh_exec', {'node_id': nid_hk, 'command': 'rm -rf /'}, expect_error=True
            )
            self.assertIs(ssh_blk['blocked'], True)

        # Tool 11: hop_audit_alerts_query (verify audit trail, redaction, and node_id=None invariant)
        aud = self._call_tool(tok, 'hop_audit_alerts_query', {
            'action_filter': 'mcp_',
            'include_forwarder_audit': True,
            'include_traffic_audit': True,
        })
        self.assertIn('[已隐藏]', json.dumps(aud['forwarder_audit'], ensure_ascii=False))
        events_by_action: dict[str, list[dict[str, Any]]] = {}
        for ev in aud['audit_events']:
            events_by_action.setdefault(ev['action'], []).append(ev)

        self.assertIn('mcp_ssh_exec', events_by_action)
        self.assertIn('mcp_ssh_blocked', events_by_action)
        self.assertIn('mcp_tool_write', events_by_action)

        # Standalone-SG ssh audit row must have node_id is None
        sg_audits = [e for e in events_by_action['mcp_ssh_exec'] if e['target_name'] == 'Standalone-SG']
        self.assertEqual(len(sg_audits), 1)
        self.assertIsNone(sg_audits[0]['node_id'])
        # Linked HK ssh audit row must have node_id == nid_hk
        hk_audits = [e for e in events_by_action['mcp_ssh_exec'] if e['target_name'] == 'HK-Premium-01']
        self.assertEqual(len(hk_audits), 1)
        self.assertEqual(hk_audits[0]['node_id'], nid_hk)

    def test_real_stdio_bridge_and_mcp_ssh_guardrail_integration(self) -> None:
        """Verify real hop_mcp_stdio.py subprocess <-> HopServer /api/admin/mcp <-> real mcp_ssh.py."""
        import subprocess

        stdio_script = Path(mcp_server.__file__).with_name('stdio.py')

        _tid, plain_tok, _ = self._create_mcp_token('StdioSubprocessE2E', scope='write', allow_ssh=True)
        created = self._call_tool(plain_tok, 'hop_node_manage', {'action': 'create', 'name': 'HK-Stdio-Node'})
        nid = int(created['node_id'])
        with self.srv.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            link_forwarder_node(c, nid, 101)

        # Download stdio.py from /api/admin/mcp/stdio.py and verify byte identity with on-disk script
        dl_code, _dl_hdrs, dl_bytes = self._raw_request(
            'GET', '/api/admin/mcp/stdio.py', headers={'Authorization': f'Bearer {plain_tok}'}
        )
        self.assertEqual(dl_code, 200)
        self.assertEqual(dl_bytes, stdio_script.read_bytes())

        mcp_url = f'http://127.0.0.1:{self.port}/api/admin/mcp'
        stdin_wire = '\n'.join([
            json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18'}}),
            json.dumps({'jsonrpc': '2.0', 'method': 'notifications/initialized'}),
            json.dumps({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}),
            json.dumps({
                'jsonrpc': '2.0',
                'id': 3,
                'method': 'tools/call',
                'params': {'name': 'hop_ssh_exec', 'arguments': {'node_id': nid, 'command': 'sudo rm -rf /'}},
            }),
        ]) + '\n'

        proc = subprocess.run(
            [sys.executable, '-B', str(stdio_script), '--url', mcp_url, '--token', plain_tok, '--no-proxy'],
            input=stdin_wire.encode('utf-8'),
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', errors='replace'))
        out_lines = proc.stdout.decode('utf-8').splitlines()
        self.assertEqual(len(out_lines), 3, f'Notification 202 must produce zero stdout lines: {out_lines}')
        r1, r2, r3 = [json.loads(line) for line in out_lines]
        self.assertEqual(r1['result']['protocolVersion'], '2025-06-18')
        self.assertEqual(len(r2['result']['tools']), 18)
        self.assertIs(r3['result']['isError'], True)
        self.assertIs(r3['result']['structuredContent']['blocked'], True)


if __name__ == '__main__':
    unittest.main()
