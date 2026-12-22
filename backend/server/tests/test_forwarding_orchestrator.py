"""Concurrency, instant-delete, auto-apply, and companion-port tests for ForwarderRouteOrchestrator."""
from __future__ import annotations

import datetime
import hashlib
import hmac
import http.client
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

from hop import server
from hop.forwarding.bridge import ForwarderBridgeClient

TEST_BRIDGE_SECRET = 'orchestrator-test-secret-0123456789abcdef'


def _iso_now(offset_sec: float = 0.0) -> str:
    dt = datetime.datetime.fromtimestamp(time.time() + offset_sec, datetime.timezone.utc)
    return dt.isoformat().replace('+00:00', 'Z')


class StatefulMockForwarder(ThreadingHTTPServer):
    """Loopback forwarder double enforcing SQLite-like port/name uniqueness and slow SSH ops."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(('127.0.0.1', 0), StatefulMockForwarderHandler)
        self.lock = threading.Lock()
        self.valid_tokens: set[str] = {'valid_session_tok'}
        self.revoked_tokens: list[str] = []
        self.sso_seq = 0
        self.get_route_seq = 0

        self.nodes: dict[int, dict[str, Any]] = {
            10: {'id': 10, 'name': 'HK-Edge', 'host': '192.0.2.10', 'ssh_port': 22, 'status': 'online'},
            20: {'id': 20, 'name': 'JP-Relay', 'host': '192.0.2.20', 'ssh_port': 22, 'status': 'online'},
            30: {'id': 30, 'name': 'SG-Independent', 'host': '192.0.2.30', 'ssh_port': 22, 'status': 'online'},
        }
        self.routes: dict[int, dict[str, Any]] = {}
        self.route_order: list[int] = []
        self.next_route_id = 1

        self.delete_gate: dict[int, threading.Event] = {}
        self.delete_entered: dict[int, threading.Event] = {}
        self.delete_delay_sec: float = 0.0
        self.delete_leftovers: dict[int, list[dict[str, Any]]] = {}

        self.apply_gate: dict[int, threading.Event] = {}
        self.apply_entered: dict[int, threading.Event] = {}
        self.apply_delay_sec: float = 0.0
        self.apply_errors: dict[int, str] = {}
        self.apply_calls: list[tuple[int, float]] = []
        self.delete_finished_at: dict[int, float] = {}
        self.create_started_at: list[tuple[str, float]] = []

        self.force_status_false_for: set[int] = set()
        self.serve_html_on_root = False
        self.last_root_headers: dict[str, str] = {}

    def seed_route(
        self,
        name: str,
        node_ids: list[int],
        *,
        entry_port: int = 21000,
        target: str = '198.51.100.8:443',
        protocol: str = 'tcp',
        enabled: bool = True,
        listen_ipv6: bool = False,
        running: bool | None = True,
        checked_offset: float = 0.0,
    ) -> dict[str, Any]:
        """Insert a route directly into the mock database."""
        with self.lock:
            rid = self.next_route_id
            self.next_route_id += 1
            hops = []
            for idx, nid in enumerate(node_ids):
                hops.append({
                    'route_id': rid,
                    'hop_order': idx,
                    'node_id': nid,
                    'relay_port': entry_port + idx,
                    'running': running,
                    'checked_at': _iso_now(checked_offset) if running is not None else None,
                    'reachable': running,
                    'reach_at': _iso_now(checked_offset) if running is not None else None,
                })
            route = {
                'id': rid,
                'name': name,
                'slug': f'r-{rid}',
                'target': target,
                'protocol': protocol,
                'entry_port': entry_port,
                'listen_ipv6': listen_ipv6,
                'enabled': enabled,
                'quota_bytes': 10 * 1024**3,
                'quota_reset_day': 1,
                'hops': hops,
            }
            self.routes[rid] = route
            self.route_order.append(rid)
            return json.loads(json.dumps(route))


class StatefulMockForwarderHandler(BaseHTTPRequestHandler):
    """Speak the exact forwarder routes, status, order, and bridge wire protocol."""

    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt: str, *args: object) -> None:
        """Silence test logs."""

    def _reply(self, code: int, payload: Any, *, content_type: str = 'application/json') -> None:
        raw = (
            payload
            if isinstance(payload, bytes)
            else json.dumps(payload, ensure_ascii=False).encode('utf-8')
        )
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(raw)

    def _cookie_token(self) -> str:
        raw = self.headers.get('Cookie') or ''
        for part in raw.split(';'):
            part = part.strip()
            if part.startswith('hop_forwarder_session='):
                return part.split('=', 1)[1].strip()
        return ''

    def _require_auth(self, fwd: StatefulMockForwarder) -> bool:
        tok = self._cookie_token()
        with fwd.lock:
            ok = tok in fwd.valid_tokens
        if not ok:
            self._reply(401, {'error': 'session expired'})
        return ok

    def _verify_bridge_hmac(self, raw_body: bytes) -> bool:
        ts = self.headers.get('X-Hop-Bridge-Ts', '')
        sig = self.headers.get('X-Hop-Bridge-Sig', '')
        canonical = f'{ts}\n{self.command}\n{self.path}\n{hashlib.sha256(raw_body).hexdigest()}'
        expected = hmac.new(
            TEST_BRIDGE_SECRET.encode('utf-8'),
            canonical.encode('utf-8'),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, sig)

    def handle_all(self) -> None:
        fwd = cast(StatefulMockForwarder, self.server)
        length = int(self.headers.get('Content-Length') or '0')
        raw_body = self.rfile.read(length) if length > 0 else b''
        parsed_url = urlsplit(self.path)
        path = parsed_url.path

        if path == '/api/setup/status':
            return self._reply(200, {'setup_needed': False})

        if path.startswith('/api/internal/'):
            if not self._verify_bridge_hmac(raw_body):
                return self._reply(401, {'error': 'bad bridge signature'})
            if path == '/api/internal/sso/issue' and self.command == 'POST':
                with fwd.lock:
                    fwd.sso_seq += 1
                    tok = f'bridge_sso_token_{fwd.sso_seq:030d}'
                    fwd.valid_tokens.add(tok)
                return self._reply(200, {
                    'token': tok,
                    'username': 'admin',
                    'expires_at': int(time.time()) + 600,
                    'max_age': 600,
                })
            if path == '/api/internal/sso/revoke' and self.command == 'POST':
                body = json.loads(raw_body.decode('utf-8') or '{}')
                tok = str(body.get('token') or '')
                with fwd.lock:
                    fwd.valid_tokens.discard(tok)
                    fwd.revoked_tokens.append(tok)
                return self._reply(200, {'ok': True})
            if path == '/api/internal/nodes' and self.command == 'GET':
                with fwd.lock:
                    counts: dict[int, int] = {nid: 0 for nid in fwd.nodes}
                    for r in fwd.routes.values():
                        for nid in {h['node_id'] for h in r['hops']}:
                            counts[nid] = counts.get(nid, 0) + 1
                    nodes_out = [
                        {**n, 'route_count': counts.get(nid, 0), 'singbox_count': 0}
                        for nid, n in fwd.nodes.items()
                    ]
                return self._reply(200, {'public_url': 'http://127.0.0.1/fl', 'nodes': nodes_out})
            if path.startswith('/api/internal/nodes/') and self.command == 'DELETE':
                nid = int(path.rsplit('/', 1)[-1])
                with fwd.lock:
                    if nid not in fwd.nodes:
                        return self._reply(404, {'code': 'node_not_found', 'error': 'missing'})
                    in_use = any(
                        any(h['node_id'] == nid for h in r['hops'])
                        for r in fwd.routes.values()
                    )
                    if in_use:
                        return self._reply(409, {'code': 'node_in_use', 'error': 'active routes'})
                    del fwd.nodes[nid]
                return self._reply(200, {'ok': True, 'forced': False})
            return self._reply(404, {'error': 'unknown bridge endpoint'})

        if path.startswith('/sub/'):
            return self._reply(200, {'sub': path})

        if not path.startswith('/api/'):
            fwd.last_root_headers = {k.lower(): v for k, v in self.headers.items()}
            if fwd.serve_html_on_root:
                if 'if-modified-since' in fwd.last_root_headers or 'if-none-match' in fwd.last_root_headers:
                    self.send_response(304)
                    self.end_headers()
                    return
                html = b'<!doctype html><html><head><title>forwarder</title></head><body><div id="root"></div></body></html>'
                return self._reply(200, html, content_type='text/html; charset=utf-8')
            return self._reply(200, {'spa_path': path})

        if not self._require_auth(fwd):
            return

        if path == '/api/me' and self.command == 'GET':
            return self._reply(200, {'username': 'admin', 'avatar': ''})

        if path == '/api/routes' and self.command == 'GET':
            with fwd.lock:
                ordered = [
                    json.loads(json.dumps(fwd.routes[rid]))
                    for rid in fwd.route_order
                    if rid in fwd.routes
                ]
            return self._reply(200, ordered)

        if path == '/api/status' and self.command == 'GET':
            with fwd.lock:
                out = []
                for rid in fwd.route_order:
                    r = fwd.routes.get(rid)
                    if not r:
                        continue
                    force_down = rid in fwd.force_status_false_for
                    hops = []
                    for h in r['hops']:
                        hops.append({
                            'hop_order': h['hop_order'],
                            'node_id': h['node_id'],
                            'running': False if force_down else h['running'],
                            'checked_at': _iso_now() if force_down else h['checked_at'],
                        })
                    out.append({'route_id': rid, 'hops': hops})
            return self._reply(200, out)

        if path == '/api/quotas' and self.command == 'GET':
            with fwd.lock:
                out = [
                    {'route_id': rid, 'used_bytes': 1024, 'quota_bytes': r['quota_bytes']}
                    for rid, r in fwd.routes.items()
                ]
            return self._reply(200, out)

        if path == '/api/traffic' and self.command == 'GET':
            with fwd.lock:
                out = {
                    str(rid): {'bytes_in': 100, 'bytes_out': 200, 'from_entry': True, 'hop_order': 0}
                    for rid in fwd.routes
                }
            return self._reply(200, out)

        if path == '/api/online-ips' and self.command == 'GET':
            with fwd.lock:
                out = {
                    'window_sec': 120,
                    'routes': {str(rid): {'peers': [], 'state': 'ok'} for rid in fwd.routes},
                    'users': {},
                }
            return self._reply(200, out)

        if path == '/api/routes/order' and self.command == 'PUT':
            body = json.loads(raw_body.decode('utf-8') or '{}')
            ids = body.get('ids') or []
            with fwd.lock:
                existing = set(fwd.routes.keys())
                if len(ids) != len(existing) or set(ids) != existing:
                    return self._reply(409, {'error': 'list changed; refresh before reordering'})
                fwd.route_order = list(ids)
            return self._reply(200, {'ok': True})

        if path == '/api/routes' and self.command == 'POST':
            body = json.loads(raw_body.decode('utf-8') or '{}')
            name = str(body.get('name') or '').strip()
            listen_v6 = bool(body.get('listen_ipv6', False))
            node_ids = [int(x) for x in (body.get('node_ids') or [])]
            req_port = body.get('entry_port')
            with fwd.lock:
                fwd.create_started_at.append((name, time.monotonic()))
                for r in fwd.routes.values():
                    if bool(r['listen_ipv6']) == listen_v6 and r['name'] == name:
                        return self._reply(409, {'error': f'已经有名为「{name}」的链路'})
                used_ports: set[tuple[int, int]] = set()
                for r in fwd.routes.values():
                    for h in r['hops']:
                        used_ports.add((h['node_id'], h['relay_port']))
                base_port = int(req_port) if req_port else 21000
                if req_port and (node_ids[0], base_port) in used_ports:
                    return self._reply(409, {'error': 'entry port is already claimed on the node'})
                while not req_port and any((nid, base_port + idx) in used_ports for idx, nid in enumerate(node_ids)):
                    base_port += 10
                rid = fwd.next_route_id
                fwd.next_route_id += 1
                hops = [
                    {
                        'route_id': rid,
                        'hop_order': idx,
                        'node_id': nid,
                        'relay_port': base_port + idx,
                        'running': None,
                        'checked_at': None,
                    }
                    for idx, nid in enumerate(node_ids)
                ]
                route = {
                    'id': rid,
                    'name': name,
                    'slug': f'r-{rid}',
                    'target': body.get('target') or '198.51.100.8:443',
                    'protocol': body.get('protocol') or 'tcp',
                    'entry_port': base_port,
                    'listen_ipv6': listen_v6,
                    'enabled': bool(body.get('enabled', True)),
                    'quota_bytes': body.get('quota_bytes'),
                    'quota_reset_day': int(body.get('quota_reset_day') or 1),
                    'hops': hops,
                }
                fwd.routes[rid] = route
                fwd.route_order.append(rid)
                created_copy = json.loads(json.dumps(route))
            return self._reply(201, created_copy)

        parts = [p for p in path.split('/') if p]
        if len(parts) >= 3 and parts[0] == 'api' and parts[1] == 'routes' and parts[2].isdigit():
            rid = int(parts[2])
            action = parts[3] if len(parts) > 3 else None

            if self.command == 'GET' and action is None:
                with fwd.lock:
                    fwd.get_route_seq += 1
                    r = fwd.routes.get(rid)
                    if not r:
                        return self._reply(404, {'error': 'route not found'})
                    copy_r = json.loads(json.dumps(r))
                return self._reply(200, copy_r)

            if self.command == 'PUT' and action is None:
                body = json.loads(raw_body.decode('utf-8') or '{}')
                with fwd.lock:
                    old = fwd.routes.get(rid)
                    if not old:
                        return self._reply(404, {'error': 'route not found'})
                    node_ids = [int(x) for x in (body.get('node_ids') or [])]
                    req_port = body.get('entry_port')
                    base_port = int(req_port) if req_port else old['entry_port']
                    db_hops = []
                    resp_hops = []
                    for idx, nid in enumerate(node_ids):
                        port_val = base_port + idx
                        prev = next(
                            (
                                h for h in old['hops']
                                if h['hop_order'] == idx and h['node_id'] == nid and h['relay_port'] == port_val
                            ),
                            None,
                        )
                        db_hops.append({
                            'route_id': rid,
                            'hop_order': idx,
                            'node_id': nid,
                            'relay_port': port_val,
                            'running': prev['running'] if prev else None,
                            'checked_at': prev['checked_at'] if prev else None,
                        })
                        # Exact forwarder UpdateRoute contract: response hops always have running=None!
                        resp_hops.append({
                            'route_id': rid,
                            'hop_order': idx,
                            'node_id': nid,
                            'relay_port': port_val,
                            'running': None,
                            'checked_at': None,
                        })
                    old.update({
                        'name': str(body.get('name') or old['name']).strip(),
                        'target': body.get('target') or old['target'],
                        'protocol': body.get('protocol') or old['protocol'],
                        'entry_port': base_port,
                        'listen_ipv6': bool(body.get('listen_ipv6', old['listen_ipv6'])),
                        'enabled': bool(body.get('enabled', old['enabled'])),
                        'quota_bytes': body.get('quota_bytes'),
                        'hops': db_hops,
                    })
                    resp_obj = {**json.loads(json.dumps(old)), 'hops': resp_hops}
                return self._reply(200, resp_obj)

            if self.command == 'DELETE' and action is None:
                entered = fwd.delete_entered.get(rid)
                if entered:
                    entered.set()
                gate = fwd.delete_gate.get(rid)
                if gate:
                    gate.wait(timeout=5.0)
                if fwd.delete_delay_sec > 0:
                    time.sleep(fwd.delete_delay_sec)
                with fwd.lock:
                    if rid not in fwd.routes:
                        return self._reply(404, {'error': 'route not found'})
                    del fwd.routes[rid]
                    fwd.route_order = [x for x in fwd.route_order if x != rid]
                    fwd.delete_finished_at[rid] = time.monotonic()
                    leftovers = fwd.delete_leftovers.get(rid, [])
                return self._reply(200, {'ok': True, 'leftovers': leftovers})

            if self.command == 'POST' and action == 'apply':
                entered = fwd.apply_entered.get(rid)
                if entered:
                    entered.set()
                gate = fwd.apply_gate.get(rid)
                if gate:
                    gate.wait(timeout=5.0)
                if fwd.apply_delay_sec > 0:
                    time.sleep(fwd.apply_delay_sec)
                with fwd.lock:
                    r = fwd.routes.get(rid)
                    if not r:
                        return self._reply(404, {'error': 'route not found'})
                    if not r['enabled']:
                        return self._reply(409, {'error': '链路已停用，请点「启动」'})
                    fwd.apply_calls.append((rid, time.monotonic()))
                    fwd.force_status_false_for.discard(rid)
                    hop_err = fwd.apply_errors.get(rid, '')
                    res_hops = []
                    for h in r['hops']:
                        ok = not hop_err
                        h['running'] = ok
                        h['checked_at'] = _iso_now()
                        node_name = fwd.nodes.get(h['node_id'], {}).get('name', f"#{h['node_id']}")
                        res_hops.append({
                            'node_name': node_name,
                            'hop_order': h['hop_order'],
                            'listen': f"0.0.0.0:{h['relay_port']}",
                            'remote': r['target'],
                            'changed': True,
                            'action': 'restarted' if ok else 'failed',
                            'error': hop_err,
                        })
                    code = 207 if hop_err else 200
                    payload = {'route_name': r['name'], 'hops': res_hops}
                return self._reply(code, payload)

            if self.command == 'POST' and action == 'stop':
                with fwd.lock:
                    r = fwd.routes.get(rid)
                    if not r:
                        return self._reply(404, {'error': 'route not found'})
                    r['enabled'] = False
                    for h in r['hops']:
                        h['running'] = None
                        h['checked_at'] = None
                return self._reply(200, {'ok': True})

        return self._reply(404, {'error': f'unhandled {self.command} {path}'})

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = handle_all


class ForwarderOrchestratorTests(unittest.TestCase):
    """Verify <0.08s instant deletion, per-node FIFO serialization, auto-apply, and companion proxy."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.fwd = StatefulMockForwarder()
        self.fwd_thread = threading.Thread(target=self.fwd.serve_forever, daemon=True)
        self.fwd_thread.start()
        self.bridge = ForwarderBridgeClient(
            base_url=f'http://127.0.0.1:{self.fwd.server_port}',
            secret=TEST_BRIDGE_SECRET,
            public_url='http://127.0.0.1/fl',
        )
        self.admin_pw = 'OrchAdminPass#2026'
        self.app = server.HopServer(
            ('127.0.0.1', 0),
            Path(self.tmp.name) / 'hop.sqlite3',
            None,
            'http://127.0.0.1',
            admin_username='admin',
            admin_password=self.admin_pw,
            forwarder_bridge=self.bridge,
        )
        self.app.public_url = f'http://127.0.0.1:{self.app.server_port}'
        self.hop_thread = threading.Thread(target=self.app.serve_forever, daemon=True)
        self.hop_thread.start()
        self.cookie = 'hop_forwarder_session=valid_session_tok'

    def tearDown(self) -> None:
        for ev in list(self.fwd.delete_gate.values()) + list(self.fwd.apply_gate.values()):
            ev.set()
        self.app.shutdown()
        self.app.server_close()
        self.fwd.shutdown()
        self.fwd.server_close()
        self.tmp.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        port: int | None = None,
        cookie: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], Any]:
        target_port = self.app.server_port if port is None else port
        raw = None if body is None else json.dumps(body).encode('utf-8')
        hdrs: dict[str, str] = {}
        if cookie is not None:
            if cookie:
                hdrs['Cookie'] = cookie
        else:
            hdrs['Cookie'] = self.cookie
        if raw is not None:
            hdrs['Content-Type'] = 'application/json'
        if headers:
            hdrs.update(headers)
        conn = http.client.HTTPConnection('127.0.0.1', target_port, timeout=10.0)
        try:
            conn.request(method, path, body=raw, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            resp_hdrs = {k.lower(): v for k, v in resp.msg.items()}
            ctype = resp_hdrs.get('content-type', '')
            if 'application/json' in ctype and data:
                parsed: Any = json.loads(data.decode('utf-8'))
            else:
                parsed = data.decode('utf-8', errors='replace')
            return resp.status, resp_hdrs, parsed
        finally:
            conn.close()

    def _wait_until(self, predicate: Any, timeout: float = 4.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.02)
        self.assertTrue(predicate(), 'Condition did not settle within timeout')

    def test_instant_async_delete_filters_all_reads_and_supports_reorder(self) -> None:
        r1 = self.fwd.seed_route('香港专线', [10], entry_port=21000)
        r2 = self.fwd.seed_route('日本专线', [20], entry_port=22000)
        gate = threading.Event()
        entered = threading.Event()
        self.fwd.delete_gate[r1['id']] = gate
        self.fwd.delete_entered[r1['id']] = entered

        # Unauthenticated DELETE must be rejected without creating a tombstone
        code_unauth, _, _ = self._req('DELETE', f"/fl/api/routes/{r1['id']}", cookie='hop_forwarder_session=bad')
        self.assertEqual(code_unauth, 401)
        self.assertFalse(self.app.forwarder_orchestrator.is_deleting(r1['id']))

        # Authenticated DELETE must return in < 0.08s even while upstream blocks
        t0 = time.monotonic()
        code, _, payload = self._req('DELETE', f"/fl/api/routes/{r1['id']}")
        elapsed = time.monotonic() - t0
        self.assertEqual(code, 200)
        self.assertEqual(payload, {'ok': True, 'leftovers': []})
        self.assertLess(elapsed, 0.08)
        self.assertTrue(entered.wait(timeout=2.0))

        # Every read endpoint must strip the tombstoned route to prevent UI resurrection
        _, _, routes = self._req('GET', '/fl/api/routes')
        self.assertEqual([r['id'] for r in routes], [r2['id']])

        _, _, statuses = self._req('GET', '/fl/api/status')
        self.assertEqual([s['route_id'] for s in statuses], [r2['id']])

        _, _, quotas = self._req('GET', '/fl/api/quotas')
        self.assertEqual([q['route_id'] for q in quotas], [r2['id']])

        _, _, traffic = self._req('GET', '/fl/api/traffic')
        self.assertNotIn(str(r1['id']), traffic)
        self.assertIn(str(r2['id']), traffic)

        _, _, online = self._req('GET', '/fl/api/online-ips')
        self.assertNotIn(str(r1['id']), online['routes'])
        self.assertIn(str(r2['id']), online['routes'])

        # Direct item access and mutations on tombstoned route must return 404
        self.assertEqual(self._req('GET', f"/fl/api/routes/{r1['id']}")[0], 404)
        self.assertEqual(self._req('POST', f"/fl/api/routes/{r1['id']}/apply")[0], 404)

        # Drag-reorder with only visible route IDs must auto-append tombstoned ID and succeed
        order_code, _, _ = self._req('PUT', '/fl/api/routes/order', {'ids': [r2['id']]})
        self.assertEqual(order_code, 200)

        # Release upstream delete and verify tombstone drains cleanly
        gate.set()
        self._wait_until(lambda: not self.app.forwarder_orchestrator.is_deleting(r1['id']))
        st_code, _, st_body = self._req('GET', '/fl/api/hop-orchestrator-state?since=0')
        self.assertEqual(st_code, 200)
        self.assertEqual(st_body['deleting_ids'], [])
        self.assertTrue(any(ev['kind'] == 'delete_done' and ev['route_id'] == r1['id'] for ev in st_body['events']))

    def test_delete_then_immediate_recreate_same_port_and_same_name_serialized(self) -> None:
        r1 = self.fwd.seed_route('同名链路', [10], entry_port=25000)
        self.fwd.delete_delay_sec = 0.22

        t0 = time.monotonic()
        del_code, _, _ = self._req('DELETE', f"/fl/api/routes/{r1['id']}")
        self.assertEqual(del_code, 200)
        self.assertLess(time.monotonic() - t0, 0.08)

        results: dict[str, tuple[int, Any]] = {}

        def create_same_port() -> None:
            c, _, b = self._req('POST', '/fl/api/routes', {
                'name': '同端口新链路',
                'target': '198.51.100.9:443',
                'protocol': 'tcp',
                'node_ids': [10],
                'entry_port': 25000,
                'enabled': True,
                'listen_ipv6': False,
            })
            results['port'] = (c, b)

        def create_same_name_other_node() -> None:
            c, _, b = self._req('POST', '/fl/api/routes', {
                'name': '同名链路',
                'target': '198.51.100.9:443',
                'protocol': 'tcp',
                'node_ids': [20],
                'entry_port': 26000,
                'enabled': True,
                'listen_ipv6': False,
            })
            results['name'] = (c, b)

        t_port = threading.Thread(target=create_same_port)
        t_name = threading.Thread(target=create_same_name_other_node)
        t_port.start()
        t_name.start()
        t_port.join(timeout=5.0)
        t_name.join(timeout=5.0)

        self.assertEqual(results['port'][0], 201, results.get('port'))
        self.assertEqual(results['name'][0], 201, results.get('name'))

        del_done_at = self.fwd.delete_finished_at[r1['id']]
        for _, created_at in self.fwd.create_started_at:
            self.assertGreaterEqual(created_at, del_done_at)

        self._wait_until(lambda: not self.app.forwarder_orchestrator.get_state()['syncing_ids'])

    def test_admin_node_count_projection_and_delete_waits_for_route_teardown(self) -> None:
        r1 = self.fwd.seed_route('待删节点链路', [10], entry_port=21500)
        gate = threading.Event()
        self.fwd.delete_gate[r1['id']] = gate

        # Login to Hop admin
        login_code, login_hdrs, _ = self._req(
            'POST',
            '/api/admin/session',
            {'username': 'admin', 'password': self.admin_pw},
            cookie='',
            headers={'Origin': self.app.public_url},
        )
        self.assertEqual(login_code, 200)
        with self.app.connection() as c:
            c.execute(
                "INSERT INTO nodes(id,name,provider,location,specs,price,published,public_ipv4) "
                "VALUES (1,'HK-Edge','','','','',1,'192.0.2.10')"
            )
            c.execute(
                'INSERT INTO forwarder_node_links(monitor_node_id,forwarder_node_id,sync_name,linked_at) VALUES (1,10,1,1700000000)'
            )

        # Grab hop_admin cookie via opener
        import urllib.request
        from http.cookiejar import CookieJar
        jar = CookieJar()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))
        req_login = urllib.request.Request(
            self.app.public_url + '/api/admin/session',
            data=json.dumps({'username': 'admin', 'password': self.admin_pw}).encode(),
            headers={'Content-Type': 'application/json', 'Origin': self.app.public_url},
        )
        opener.open(req_login, timeout=5).read()

        # Instant delete route on node 10 while holding upstream gate
        self.assertEqual(self._req('DELETE', f"/fl/api/routes/{r1['id']}")[0], 200)

        # Admin nodes projection must immediately reflect route_count == 0
        nodes_resp = json.loads(opener.open(self.app.public_url + '/api/admin/nodes', timeout=5).read().decode())
        self.assertEqual(nodes_resp['nodes'][0]['forwarder']['route_count'], 0)

        # Release gate after 0.15s in background while node delete waits cleanly
        threading.Timer(0.15, gate.set).start()
        req_del_node = urllib.request.Request(
            self.app.public_url + '/api/admin/nodes/1/delete',
            data=json.dumps({'confirm': True}).encode(),
            headers={'Content-Type': 'application/json', 'Origin': self.app.public_url},
        )
        del_node_resp = json.loads(opener.open(req_del_node, timeout=5).read().decode())
        self.assertTrue(del_node_resp.get('ok'))
        self.assertNotIn(10, self.fwd.nodes)

    def test_auto_apply_old_route_hops_check_status_masking_and_coalescing(self) -> None:
        # 1. Create route -> auto-queues apply and masks transient false running state
        apply_gate = threading.Event()
        apply_entered = threading.Event()
        self.fwd.apply_gate[1] = apply_gate
        self.fwd.apply_entered[1] = apply_entered
        self.fwd.force_status_false_for.add(1)

        c_code, c_hdrs, created = self._req('POST', '/fl/api/routes', {
            'name': '自动下发链路',
            'target': '198.51.100.50:443',
            'protocol': 'tcp',
            'node_ids': [10],
            'entry_port': 23000,
            'enabled': True,
            'listen_ipv6': False,
        })
        self.assertEqual(c_code, 201)
        self.assertEqual(c_hdrs.get('x-hop-auto-apply'), 'queued')
        rid = created['id']
        self.assertTrue(apply_entered.wait(timeout=2.0))

        # While syncing, transient running=False from 10s watcher is masked to None
        _, _, st_during = self._req('GET', '/fl/api/status')
        self.assertIsNone(st_during[0]['hops'][0]['running'])

        apply_gate.set()
        self._wait_until(lambda: rid not in self.app.forwarder_orchestrator.get_state()['syncing_ids'])
        self.assertEqual(len(self.fwd.apply_calls), 1)
        _, _, st_after = self._req('GET', '/fl/api/status')
        self.assertIs(st_after[0]['hops'][0]['running'], True)

        # 2. Pure rename on healthy running route must NOT trigger apply (even though PUT returns running=None)
        u1_code, u1_hdrs, u1_body = self._req('PUT', f'/fl/api/routes/{rid}', {
            'name': '仅改名不重下发',
            'target': '198.51.100.50:443',
            'protocol': 'tcp',
            'node_ids': [10],
            'entry_port': 23000,
            'enabled': True,
            'listen_ipv6': False,
            'quota_bytes': 50 * 1024**3,
        })
        self.assertEqual(u1_code, 200)
        self.assertIsNone(u1_body['hops'][0]['running'])  # Confirms mock reproduces Go UpdateRoute behavior
        self.assertEqual(u1_hdrs.get('x-hop-auto-apply'), 'skipped')
        time.sleep(0.1)
        self.assertEqual(len(self.fwd.apply_calls), 1)

        # 3. Editing a stopped route (enabled=False) must NOT trigger auto-apply
        self.assertEqual(self._req('POST', f'/fl/api/routes/{rid}/stop')[0], 200)
        u2_code, u2_hdrs, _ = self._req('PUT', f'/fl/api/routes/{rid}', {
            'name': '停用改目标',
            'target': '198.51.100.99:8443',
            'protocol': 'tcp',
            'node_ids': [10],
            'entry_port': 23000,
            'enabled': False,
            'listen_ipv6': False,
        })
        self.assertEqual(u2_code, 200)
        self.assertEqual(u2_hdrs.get('x-hop-auto-apply'), 'skipped')
        self.assertEqual(len(self.fwd.apply_calls), 1)

        # 4. Coalescing multiple queued auto-applies for the same route while node is busy
        with self.app.forwarder_orchestrator.reserve(frozenset({10})):
            for idx in range(4):
                self.app.forwarder_orchestrator.enqueue_auto_apply(
                    rid, f'合并测试-{idx}', frozenset({10}), session_token='valid_session_tok'
                )
        # Re-enable first? No, rid is currently disabled in mock, let's test coalescing on an enabled route!
        r_enabled = self.fwd.seed_route('高频编辑链路', [30], entry_port=24000, running=True)
        rid2 = r_enabled['id']
        before_cnt = len([x for x, _ in self.fwd.apply_calls if x == rid2])
        with self.app.forwarder_orchestrator.reserve(frozenset({30})):
            for idx in range(5):
                self.app.forwarder_orchestrator.enqueue_auto_apply(
                    rid2, f'高频编辑-{idx}', frozenset({30}), session_token='valid_session_tok'
                )
        self._wait_until(lambda: rid2 not in self.app.forwarder_orchestrator.get_state()['syncing_ids'])
        after_cnt = len([x for x, _ in self.fwd.apply_calls if x == rid2])
        self.assertEqual(after_cnt - before_cnt, 1)

    def test_manual_apply_piggybacks_on_inflight_auto_apply_once(self) -> None:
        gate = threading.Event()
        entered = threading.Event()
        next_rid = self.fwd.next_route_id
        self.fwd.apply_gate[next_rid] = gate
        self.fwd.apply_entered[next_rid] = entered

        c_code, c_hdrs, created = self._req('POST', '/fl/api/routes', {
            'name': '并发搭便车测试',
            'target': '198.51.100.77:443',
            'protocol': 'tcp',
            'node_ids': [10],
            'entry_port': 29100,
            'enabled': True,
            'listen_ipv6': False,
        })
        self.assertEqual(c_code, 201)
        self.assertEqual(c_hdrs.get('x-hop-auto-apply'), 'queued')
        rid = created['id']
        self.assertTrue(entered.wait(timeout=2.0))

        manual_res: dict[str, Any] = {}

        def _call_manual_apply() -> None:
            code, _, body = self._req('POST', f'/fl/api/routes/{rid}/apply')
            manual_res['code'] = code
            manual_res['body'] = body

        before_gets = self.fwd.get_route_seq
        th = threading.Thread(target=_call_manual_apply)
        th.start()
        self._wait_until(lambda: self.fwd.get_route_seq > before_gets)
        time.sleep(0.05)
        gate.set()
        th.join(timeout=5.0)

        self.assertEqual(manual_res.get('code'), 200, manual_res)
        self.assertEqual(manual_res['body']['route_name'], '并发搭便车测试')
        self._wait_until(lambda: rid not in self.app.forwarder_orchestrator.get_state()['syncing_ids'])
        calls_for_rid = [x for x, _ in self.fwd.apply_calls if x == rid]
        self.assertEqual(len(calls_for_rid), 1)

    def test_leftovers_401_sso_fallback_and_session_revocation(self) -> None:
        r1 = self.fwd.seed_route('离线残留测试链路', [10], entry_port=27000)
        self.fwd.delete_leftovers[r1['id']] = [
            {'node_id': 10, 'node_name': 'HK-Edge', 'reason': 'dial tcp timeout'}
        ]

        # Verify orchestrator-state authenticates and caches session
        self.assertEqual(self._req('GET', '/fl/api/hop-orchestrator-state')[0], 200)

        # Hold node 10 reservation so background upstream DELETE cannot start until after
        # the user's session is revoked (eliminating fast loopback auth-before-gate races).
        with self.app.forwarder_orchestrator.reserve(frozenset({10})):
            self.assertEqual(self._req('DELETE', f"/fl/api/routes/{r1['id']}")[0], 200)
            with self.fwd.lock:
                self.fwd.valid_tokens.discard('valid_session_tok')
            self.bridge.revoke_sso('valid_session_tok')

            # Revoked session must immediately fail orchestrator-state check (no 5s stale window)
            self.assertEqual(self._req('GET', '/fl/api/hop-orchestrator-state')[0], 401)

        # Exiting reserve({10}) unblocks background worker: it hits 401 on revoked token,
        # auto-issues temporary SSO, deletes, and immediately revokes the temp SSO.
        self._wait_until(lambda: not self.app.forwarder_orchestrator.is_deleting(r1['id']))
        self.assertNotIn(r1['id'], self.fwd.routes)
        self.assertGreaterEqual(self.fwd.sso_seq, 1)
        self.assertIn(f'bridge_sso_token_{1:030d}', self.fwd.revoked_tokens)

        # Re-add a fresh session to inspect emitted delete_leftovers event and SQLite audit log
        with self.fwd.lock:
            self.fwd.valid_tokens.add('fresh_session_tok')
        st_code, _, st_data = self._req(
            'GET', '/fl/api/hop-orchestrator-state?since=0', cookie='hop_forwarder_session=fresh_session_tok'
        )
        self.assertEqual(st_code, 200)
        leftover_events = [e for e in st_data['events'] if e['kind'] == 'delete_leftovers' and e['route_id'] == r1['id']]
        self.assertEqual(len(leftover_events), 1)
        self.assertIn('HK-Edge', leftover_events[0]['message'])

        def notice() -> Any:
            with self.app.connection() as c:
                return c.execute(
                    "SELECT detail FROM audit_events WHERE action='forwarder_route_delete_notice'"
                ).fetchone()

        self._wait_until(notice)  # written just after the route stops counting as deleting
        self.assertIn('HK-Edge', notice()[0])

    def test_companion_port_stripped_prefix_html_injection_and_isolation(self) -> None:
        comp_port = self.app.start_forwarder_companion('127.0.0.1', 0)
        self.fwd.serve_html_on_root = True
        r1 = self.fwd.seed_route('伴生端口链路', [10], entry_port=28000)

        # 1. Stripped prefix request (simulating Caddy `handle_path /fl/*` with X-Forwarded-Prefix: /fl)
        code_routes, _, routes = self._req(
            'GET',
            '/api/routes',
            port=comp_port,
            headers={'X-Forwarded-Prefix': '/fl'},
        )
        self.assertEqual(code_routes, 200)
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]['id'], r1['id'])

        # 2. SPA HTML request with If-Modified-Since must NOT return 304; must strip caching headers
        code_html, html_hdrs, html_txt = self._req(
            'GET',
            '/routes',
            port=comp_port,
            headers={
                'X-Forwarded-Prefix': '/fl',
                'If-Modified-Since': 'Wed, 21 Oct 2026 07:28:00 GMT',
                'Accept-Encoding': 'gzip, br',
            },
        )
        self.assertEqual(code_html, 200)
        self.assertEqual(html_hdrs.get('cache-control'), 'no-store')
        self.assertIn('Sec-Fetch-Dest', html_hdrs.get('vary', ''))
        self.assertNotIn('if-modified-since', self.fwd.last_root_headers)
        self.assertNotIn('accept-encoding', self.fwd.last_root_headers)
        self.assertIn('<div id="root"></div>', html_txt)

        # Companion port also bounces direct top-level document navigation back to unified console
        top_code, top_hdrs, _ = self._req(
            'GET',
            '/',
            port=comp_port,
            headers={'X-Forwarded-Prefix': '/fl', 'Sec-Fetch-Dest': 'document'},
        )
        self.assertEqual(top_code, 302)
        self.assertEqual(top_hdrs.get('location'), '/admin#fl-routes')

        # 3. Compat path without prefix header works on companion port (embed=False)
        code_sub, _, sub_body = self._req('GET', '/sub/tok999', port=comp_port, cookie='')
        self.assertEqual(code_sub, 200)
        self.assertEqual(sub_body, {'sub': '/sub/tok999'})

        # 4. Internal bridge paths and unrelated Hop admin paths are strictly 404 on companion port
        for blocked in ('/api/internal/nodes', '/fl/api/internal/sso/issue', '/admin', '/api/admin/nodes', '/api/nodes'):
            b_code, _, _ = self._req('GET', blocked, port=comp_port, headers={'X-Forwarded-Prefix': '/fl'} if 'internal' in blocked else {})
            self.assertEqual(b_code, 404, blocked)

        # 5. Dual-domain isolation enforced on companion port
        self.app.public_url = 'https://public.example.test'
        self.app._admin_url = 'https://admin.example.test'
        pub_code, _, _ = self._req(
            'GET',
            '/api/routes',
            port=comp_port,
            headers={'Host': 'public.example.test', 'X-Forwarded-Prefix': '/fl'},
        )
        self.assertEqual(pub_code, 404)
        adm_code, _, _ = self._req(
            'GET',
            '/api/routes',
            port=comp_port,
            headers={'Host': 'admin.example.test', 'X-Forwarded-Prefix': '/fl'},
        )
        self.assertEqual(adm_code, 200)


if __name__ == '__main__':
    unittest.main()
