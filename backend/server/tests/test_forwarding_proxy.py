"""Unit tests for single-port HTTP/SSE/WebSocket reverse proxy and empty-DB SSO bootstrap."""
from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

import server
from flux_bridge import FluxBridgeClient

BRIDGE_SECRET = 'proxy-test-bridge-secret-0123456789'


class DummyForwarder(ThreadingHTTPServer):
    """Lightweight loopback double speaking HTTP, chunked SSE, WebSocket, and bridge SSO."""

    daemon_threads = True

    def __init__(self, *, setup_needed: bool = False) -> None:
        """Bind on a random loopback port."""
        super().__init__(('127.0.0.1', 0), DummyForwarderHandler)
        self.setup_needed = setup_needed
        self.created_users: list[tuple[str, str]] = []
        self.password_updates: list[tuple[str, str, str]] = []
        self.last_headers: dict[str, str] = {}
        self.last_method = ''
        self.last_path = ''
        self.last_body = b''
        self.sse_release = threading.Event()


class DummyForwarderHandler(BaseHTTPRequestHandler):
    """Handle forwarder routes for single-port proxy tests."""

    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt: str, *args: object) -> None:
        """Silence test server logs."""

    def _json(self, code: int, payload: object, cookies: list[str] | None = None) -> None:
        raw = json.dumps(payload).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        for ck in cookies or ():
            self.send_header('Set-Cookie', ck)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(raw)

    def handle_all(self) -> None:
        """Dispatch HTTP, SSE, WebSocket, and signed internal bridge requests."""
        fwd = cast(DummyForwarder, self.server)
        length = int(self.headers.get('Content-Length') or '0')
        body = self.rfile.read(length) if length > 0 else b''
        fwd.last_method = self.command
        fwd.last_path = self.path
        fwd.last_body = body
        fwd.last_headers = {k.lower(): v for k, v in self.headers.items()}

        parsed = urlsplit(self.path)
        if parsed.path == '/api/setup/status' and self.command == 'GET':
            return self._json(200, {'setup_needed': fwd.setup_needed})
        if parsed.path == '/api/setup' and self.command == 'POST':
            if not fwd.setup_needed:
                return self._json(409, {'error': 'already initialized'})
            data = json.loads(body.decode('utf-8'))
            uname = data.get('username', '')
            pw = data.get('password', '')
            if len(uname) < 3 or len(pw) < 12 or uname == pw:
                return self._json(400, {'error': 'weak credentials'})
            fwd.created_users.append((uname, pw))
            fwd.setup_needed = False
            return self._json(201, {'secret': 'TOTPSECRET', 'url': 'otpauth://totp/test'})
        if parsed.path == '/api/password' and self.command == 'POST':
            data = json.loads(body.decode('utf-8'))
            fwd.password_updates.append((
                self.headers.get('Cookie', ''),
                data.get('current', ''),
                data.get('next', ''),
            ))
            return self._json(200, {'ok': True})
        if parsed.path == '/api/internal/nodes' and self.command == 'GET':
            return self._json(200, {
                'nodes': [
                    {
                        'id': 52,
                        'name': 'FAC-TW',
                        'host': 'nat.example.test',
                        'ssh_port': 22,
                        'port_range_start': 20000,
                        'port_range_end': 20100,
                        'online': True,
                    },
                ],
            })
        if parsed.path == '/api/internal/sso/issue' and self.command == 'POST':
            ts = self.headers.get('X-Pulse-Bridge-Ts', '')
            canonical = f"{ts}\nPOST\n{self.path}\n{hashlib.sha256(body).hexdigest()}"
            expected = hmac.new(BRIDGE_SECRET.encode(), canonical.encode(), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, self.headers.get('X-Pulse-Bridge-Sig', '')):
                return self._json(401, {'error': 'bad sig'})
            if fwd.setup_needed:
                return self._json(404, {'error': 'not found'})
            return self._json(200, {
                'token': 'sso_token_' + 'a' * 33,
                'username': fwd.created_users[0][0] if fwd.created_users else 'admin',
                'expires_at': int(time.time()) + 3600,
                'max_age': 3600,
            })

        if (self.headers.get('Upgrade') or '').lower() == 'websocket':
            if (self.headers.get('Origin') or '') and urlsplit(self.headers['Origin']).netloc != self.headers.get('Host'):
                self._json(403, {'error': 'origin mismatch'})
                return
            self.send_response(101, 'Switching Protocols')
            self.send_header('Connection', 'Upgrade')
            self.send_header('Upgrade', 'websocket')
            self.end_headers()
            self.wfile.flush()
            self.close_connection = True
            while True:
                data = self.connection.recv(4096)
                if not data:
                    break
                if data == b'quit':
                    self.connection.sendall(b'bye')
                    break
                self.connection.sendall(b'echo:' + data)
            return

        if parsed.path == '/api/events':
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            first = b'event: ready\ndata: {"ok":true}\n\n'
            self.wfile.write(f'{len(first):X}\r\n'.encode() + first + b'\r\n')
            self.wfile.flush()
            fwd.sse_release.wait(timeout=3.0)
            second = b'event: tick\ndata: 2\n\n'
            self.wfile.write(f'{len(second):X}\r\n'.encode() + second + b'\r\n0\r\n\r\n')
            self.wfile.flush()
            self.close_connection = True
            return

        return self._json(
            200,
            {
                'method': self.command,
                'path': self.path,
                'embed': self.headers.get('X-Pulse-Embed', ''),
                'prefix': self.headers.get('X-Forwarded-Prefix', ''),
                'host': self.headers.get('Host', ''),
                'body': body.decode('utf-8', errors='replace'),
            },
            cookies=['a=1; Path=/', 'b=2; Path=/'],
        )

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = handle_all


class SinglePortFluxProxyTests(unittest.TestCase):
    """Verify single-port HTTP/SSE/WebSocket transparent proxy and auto-setup."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.fwd = DummyForwarder(setup_needed=True)
        self.fwd_thread = threading.Thread(target=self.fwd.serve_forever, daemon=True)
        self.fwd_thread.start()
        self.fwd_url = f'http://127.0.0.1:{self.fwd.server_port}'
        self.bridge = FluxBridgeClient(
            base_url=self.fwd_url,
            secret=BRIDGE_SECRET,
            public_url='http://127.0.0.1/fl',
        )
        self.admin_pw = 'InitialAdminPass99'
        self.pulse = server.PulseServer(
            ('127.0.0.1', 0),
            Path(self.tmp.name) / 'pulse.sqlite3',
            None,
            'http://127.0.0.1',
            admin_username='admin',
            admin_password=self.admin_pw,
            flux_bridge=self.bridge,
        )
        self.pulse.public_url = f'http://127.0.0.1:{self.pulse.server_port}'
        self.pulse_thread = threading.Thread(target=self.pulse.serve_forever, daemon=True)
        self.pulse_thread.start()

    def tearDown(self) -> None:
        self.fwd.sse_release.set()
        self.pulse.shutdown()
        self.pulse.server_close()
        self.fwd.shutdown()
        self.fwd.server_close()
        self.tmp.cleanup()

    def _raw_http(self, method: str, path: str, body: bytes | None = None,
                  headers: dict[str, str] | None = None) -> http.client.HTTPResponse:
        conn = http.client.HTTPConnection('127.0.0.1', self.pulse.server_port, timeout=5.0)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        resp._test_conn = conn  # type: ignore[attr-defined]
        return resp

    def test_blocks_internal_bridge_paths_and_redirects_bare_fl(self) -> None:
        for bad in ('/api/internal', '/api/internal/sso/issue', '/fl/api/internal', '/fl/api/internal/nodes'):
            resp = self._raw_http('POST', bad, b'{}', {'Content-Type': 'application/json'})
            resp.read()
            resp._test_conn.close()  # type: ignore[attr-defined]
            self.assertEqual(resp.status, 404, bad)

        redir = self._raw_http('GET', '/fl?embed=1')
        redir.read()
        redir._test_conn.close()  # type: ignore[attr-defined]
        self.assertEqual(redir.status, 308)
        self.assertEqual(redir.getheader('Location'), '/fl/?embed=1')

    def test_proxies_all_methods_embed_headers_and_compat_paths(self) -> None:
        for method in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE'):
            payload = f'{{"m":"{method}"}}'.encode() if method in ('POST', 'PUT', 'PATCH') else None
            resp = self._raw_http(
                method,
                '/fl/api/subscriptions/7?x=1',
                payload,
                {'Content-Type': 'application/json'} if payload else {},
            )
            data = json.loads(resp.read().decode())
            cookies = resp.msg.get_all('Set-Cookie') or []
            resp._test_conn.close()  # type: ignore[attr-defined]
            self.assertEqual(resp.status, 200)
            self.assertEqual(data['method'], method)
            self.assertEqual(data['path'], '/api/subscriptions/7?x=1')
            self.assertEqual(data['embed'], '1')
            self.assertEqual(data['prefix'], '/fl')
            self.assertEqual(len(cookies), 2)

        for compat in ('/sub/tok123', '/api/enroll/key?token=abc', '/api/agent/binary?arch=amd64', '/telegram/'):
            resp = self._raw_http('GET', compat)
            data = json.loads(resp.read().decode())
            resp._test_conn.close()  # type: ignore[attr-defined]
            self.assertEqual(resp.status, 200)
            self.assertEqual(data['path'], compat)
            self.assertEqual(data['embed'], '')

        # Pulse's own /enroll.sh and /api/agent/enroll must still be served by Pulse!
        enr = self._raw_http('GET', '/enroll.sh')
        txt = enr.read().decode('utf-8', errors='replace')
        enr._test_conn.close()  # type: ignore[attr-defined]
        self.assertEqual(enr.status, 200)
        self.assertIn('pulse-agent', txt)

    def test_dual_domain_blocks_fl_on_public_host(self) -> None:
        self.pulse.public_url = 'https://public.example.test'
        self.pulse._admin_url = 'https://admin.example.test'

        blocked = self._raw_http('GET', '/fl/', headers={'Host': 'public.example.test'})
        blocked.read()
        blocked._test_conn.close()  # type: ignore[attr-defined]
        self.assertEqual(blocked.status, 404)

        allowed = self._raw_http('GET', '/fl/', headers={'Host': 'admin.example.test'})
        data = json.loads(allowed.read().decode())
        allowed._test_conn.close()  # type: ignore[attr-defined]
        self.assertEqual(allowed.status, 200)
        self.assertEqual(data['host'], 'admin.example.test')

    def test_streams_chunked_sse_immediately_without_buffering(self) -> None:
        conn = http.client.HTTPConnection('127.0.0.1', self.pulse.server_port, timeout=5.0)
        conn.request('GET', '/fl/api/events')
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        first_chunk = resp.fp.read1(1024)  # type: ignore[union-attr]
        self.assertIn(b'event: ready', first_chunk)
        self.fwd.sse_release.set()
        rest = resp.read()
        conn.close()
        self.assertIn(b'event: tick', rest)

    def test_upgrades_websocket_and_preserves_host_origin(self) -> None:
        host_hdr = f'127.0.0.1:{self.pulse.server_port}'
        sock = socket.create_connection(('127.0.0.1', self.pulse.server_port), timeout=5.0)
        try:
            req = (
                'GET /fl/api/nodes/1/console HTTP/1.1\r\n'
                f'Host: {host_hdr}\r\n'
                f'Origin: http://{host_hdr}\r\n'
                'Connection: Upgrade\r\n'
                'Upgrade: websocket\r\n'
                'Sec-WebSocket-Version: 13\r\n'
                'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n'
            ).encode('ascii')
            sock.sendall(req)
            hdr = b''
            while b'\r\n\r\n' not in hdr:
                hdr += sock.recv(4096)
            self.assertTrue(hdr.startswith(b'HTTP/1.1 101'))
            sock.sendall(b'hello-terminal')
            self.assertEqual(sock.recv(1024), b'echo:hello-terminal')
            sock.sendall(b'quit')
            self.assertEqual(sock.recv(1024), b'bye')
        finally:
            sock.close()

    def test_login_auto_initializes_empty_forwarder_and_syncs_password(self) -> None:
        self.assertTrue(self.fwd.setup_needed)
        origin = self.pulse.public_url
        login_body = json.dumps({'username': 'admin', 'password': self.admin_pw}).encode()
        resp = self._raw_http(
            'POST',
            '/api/admin/session',
            login_body,
            {'Content-Type': 'application/json', 'Origin': origin},
        )
        data = json.loads(resp.read().decode())
        cookies = resp.msg.get_all('Set-Cookie') or []
        resp._test_conn.close()  # type: ignore[attr-defined]

        self.assertEqual(resp.status, 200)
        self.assertTrue(data['flux_enabled'])
        self.assertFalse(self.fwd.setup_needed)
        self.assertEqual(self.fwd.created_users, [('admin', self.admin_pw)])
        self.assertTrue(any(c.startswith('fluxlite_session=sso_token_') for c in cookies))

        pulse_cookie = next(c.split(';', 1)[0] for c in cookies if c.startswith('pulse_admin='))
        flux_cookie = next(c.split(';', 1)[0] for c in cookies if c.startswith('fluxlite_session='))
        new_pw = 'UpdatedAdminPass88'
        pw_resp = self._raw_http(
            'POST',
            '/api/admin/account/password',
            json.dumps({'current_password': self.admin_pw, 'new_password': new_pw}).encode(),
            {
                'Content-Type': 'application/json',
                'Origin': origin,
                'Cookie': f'{pulse_cookie}; {flux_cookie}',
            },
        )
        pw_resp.read()
        pw_resp._test_conn.close()  # type: ignore[attr-defined]
        self.assertEqual(pw_resp.status, 200)
        self.assertEqual(len(self.fwd.password_updates), 1)
        self.assertEqual(self.fwd.password_updates[0][1:], (self.admin_pw, new_pw))

    def test_resolve_admin_targets_matches_unlinked_pulse_nodes_and_caches_external_geo(self) -> None:
        lookup_calls: list[str] = []

        def fake_geo(ip_str: str) -> str:
            lookup_calls.append(ip_str)
            return {'8.8.8.8': 'SG'}.get(ip_str, '')

        self.pulse.geo_lookup_fn = fake_geo
        with self.pulse.connection() as c:
            c.execute(
                "INSERT INTO nodes(id,name,provider,location,specs,price,published,public_ipv4,public_ipv6,geo_json) "
                "VALUES (10,'FACHOST-TW','FAC','','','',1,'203.0.113.10',NULL,'{\"country_code\":\"TW\"}')"
            )
            c.execute(
                "INSERT INTO flux_node_links(pulse_node_id,flux_node_id,sync_name,linked_at) VALUES (10,52,1,1700000000)"
            )
            c.execute(
                "INSERT INTO nodes(id,name,provider,location,specs,price,published,public_ipv4,public_ipv6,geo_json) "
                "VALUES (13,'DATA-TW','DATAWAVE','','','',1,'1.1.1.1','2001:4860:4860::8888','{\"country_code\":\"TW\"}')"
            )

        # Unauthenticated caller must receive 401
        unauth = self._raw_http(
            'POST',
            '/api/admin/resolve-targets',
            json.dumps({'hosts': ['1.1.1.1']}).encode(),
            {'Content-Type': 'application/json', 'Origin': self.pulse.public_url},
        )
        unauth.read()
        unauth._test_conn.close()  # type: ignore[attr-defined]
        self.assertEqual(unauth.status, 401)

        # Login as admin
        origin = self.pulse.public_url
        login_resp = self._raw_http(
            'POST',
            '/api/admin/session',
            json.dumps({'username': 'admin', 'password': self.admin_pw}).encode(),
            {'Content-Type': 'application/json', 'Origin': origin},
        )
        login_resp.read()
        cookies = login_resp.msg.get_all('Set-Cookie') or []
        login_resp._test_conn.close()  # type: ignore[attr-defined]
        pulse_cookie = next(c.split(';', 1)[0] for c in cookies if c.startswith('pulse_admin='))

        # Resolve unlinked Pulse node IPv4 + IPv6 (expanded form), external public IP, and private IP
        res1 = self._raw_http(
            'POST',
            '/api/admin/resolve-targets',
            json.dumps({'hosts': ['1.1.1.1', '[2001:4860:4860:0:0:0:0:8888]', 'nat.example.test', '8.8.8.8', '10.0.0.5', '127.0.0.1']}).encode(),
            {'Content-Type': 'application/json', 'Origin': origin, 'Cookie': pulse_cookie},
        )
        body1 = json.loads(res1.read().decode())
        res1._test_conn.close()  # type: ignore[attr-defined]
        self.assertEqual(res1.status, 200)
        targets1 = body1['targets']
        self.assertEqual(targets1['1.1.1.1']['country_code'], 'TW')
        self.assertEqual(targets1['1.1.1.1']['node_name'], 'DATA-TW')
        self.assertEqual(targets1['2001:4860:4860::8888']['node_name'], 'DATA-TW')
        self.assertEqual(targets1['nat.example.test']['node_name'], 'FACHOST-TW')
        self.assertEqual(targets1['8.8.8.8']['country_code'], 'SG')
        self.assertNotIn('10.0.0.5', targets1)
        self.assertNotIn('127.0.0.1', targets1)
        self.assertEqual(lookup_calls, ['8.8.8.8'])

        # Second call hits memory cache without re-invoking external geo_lookup_fn
        res2 = self._raw_http(
            'POST',
            '/api/admin/resolve-targets',
            json.dumps({'hosts': ['8.8.8.8']}).encode(),
            {'Content-Type': 'application/json', 'Origin': origin, 'Cookie': pulse_cookie},
        )
        body2 = json.loads(res2.read().decode())
        res2._test_conn.close()  # type: ignore[attr-defined]
        self.assertEqual(body2['targets']['8.8.8.8']['country_code'], 'SG')
        self.assertEqual(lookup_calls, ['8.8.8.8'])

    def test_stripped_forwarded_prefix_routes_as_embed(self) -> None:
        resp = self._raw_http(
            'GET',
            '/api/subscriptions/9?z=1',
            headers={'X-Forwarded-Prefix': '/fl'},
        )
        data = json.loads(resp.read().decode())
        resp._test_conn.close()  # type: ignore[attr-defined]
        self.assertEqual(resp.status, 200)
        self.assertEqual(data['path'], '/api/subscriptions/9?z=1')
        self.assertEqual(data['embed'], '1')
        self.assertEqual(data['prefix'], '/fl')

    def test_toplevel_browser_navigation_on_fl_redirects_to_pulse_admin(self) -> None:
        # Single-domain mode: top-level Sec-Fetch-Dest: document bounces to /admin#fl-*
        r_bare = self._raw_http('GET', '/fl', headers={'Sec-Fetch-Dest': 'document'})
        r_bare.read()
        r_bare._test_conn.close()  # type: ignore[attr-defined]
        self.assertEqual(r_bare.status, 302)
        self.assertEqual(r_bare.getheader('Location'), '/admin#fl-routes')
        self.assertEqual(r_bare.getheader('Cache-Control'), 'no-store')
        self.assertIn('Sec-Fetch-Dest', r_bare.getheader('Vary') or '')

        r_sb = self._raw_http('GET', '/fl/?tab=singbox', headers={'Sec-Fetch-Dest': 'document'})
        r_sb.read()
        r_sb._test_conn.close()  # type: ignore[attr-defined]
        self.assertEqual(r_sb.status, 302)
        self.assertEqual(r_sb.getheader('Location'), '/admin#fl-singbox')

        r_nodes = self._raw_http('GET', '/fl/nodes', headers={'Sec-Fetch-Dest': 'document'})
        r_nodes.read()
        r_nodes._test_conn.close()  # type: ignore[attr-defined]
        self.assertEqual(r_nodes.status, 302)
        self.assertEqual(r_nodes.getheader('Location'), '/admin#nodes')

        # Embedded iframe navigation (Sec-Fetch-Dest: iframe) and assets/APIs are NOT redirected
        r_iframe = self._raw_http('GET', '/fl/?embed=1&tab=singbox', headers={'Sec-Fetch-Dest': 'iframe'})
        iframe_data = json.loads(r_iframe.read().decode())
        r_iframe._test_conn.close()  # type: ignore[attr-defined]
        self.assertEqual(r_iframe.status, 200)
        self.assertEqual(iframe_data['embed'], '1')

        # Dual-domain dedicated admin host bounces cleanly to /#fl-* while public host remains 404
        self.pulse.public_url = 'https://public.example.test'
        self.pulse._admin_url = 'https://admin.example.test'

        r_pub = self._raw_http(
            'GET',
            '/fl/',
            headers={'Host': 'public.example.test', 'Sec-Fetch-Dest': 'document'},
        )
        r_pub.read()
        r_pub._test_conn.close()  # type: ignore[attr-defined]
        self.assertEqual(r_pub.status, 404)

        r_adm = self._raw_http(
            'GET',
            '/fl/?tab=singbox',
            headers={'Host': 'admin.example.test', 'Sec-Fetch-Dest': 'document'},
        )
        r_adm.read()
        r_adm._test_conn.close()  # type: ignore[attr-defined]
        self.assertEqual(r_adm.status, 302)
        self.assertEqual(r_adm.getheader('Location'), '/#fl-singbox')


if __name__ == '__main__':
    unittest.main()
