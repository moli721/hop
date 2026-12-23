"""Who gets through to the forwarding engine, and what it is told about them."""
import json
import socket
import threading
import time
import unittest
from unittest.mock import patch

from fake_engine import PASSWORD, HopWithEngine
from hop.api.request import PAGE_CSP
from hop.forwarding import gateway
from hop.forwarding.engine import Engine

UNLOCK = '/api/admin/forwarding/console/unlock'
TERMINAL = '/api/admin/forwarding/nodes/{}/console'


class GatewayTests(HopWithEngine):
    def test_only_hop_says_who_is_asking(self):
        self.fake.answers['PUT /api/routes/3'] = {'id': 3}
        lies = {'X-Hop-Actor': 'root', 'X-Hop-Else': '1', 'X-Real-IP': '198.51.100.1', 'X-Forwarded-Proto': 'x',
                'Authorization': '', 'Forwarded': 'for=198.51.100.1'}
        self.assertEqual(self.request('/api/admin/forwarding/routes/3?a=1&b=%2F', {'name': '甲'}, method='PUT', headers=lies),
                         {'id': 3})
        asked = self.fake.last('PUT /api/routes/3')
        self.assertEqual((asked.query, asked.body), ('a=1&b=%2F', {'name': '甲'}))
        self.assertEqual(asked.headers.get_all('X-Hop-Actor'), ['admin'])
        self.assertEqual(asked.headers.get_all('X-Real-IP'), ['198.51.100.1'])  # the proxy in front of Hop says so
        for name in ('X-Hop-Else', 'X-Forwarded-Proto', 'Forwarded', 'Cookie', 'Origin'):
            self.assertIsNone(asked.headers[name], name)
        self.assertEqual(self.headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(self.headers['Cache-Control'], 'no-store')

    def test_visitors_and_other_sites_are_refused(self):
        routes = '/api/admin/forwarding/routes'
        self.fake.answers |= {'GET /api/routes': [], 'POST /api/routes': (201, {'id': 1})}
        self.request(routes, {}, 403, headers={'Origin': 'https://evil.example'})
        self.request(routes, {}, 403, headers={'Origin': ''})
        self.assertEqual(self.request(routes, {}, 201), {'id': 1})
        self.request('/api/admin/session/logout', {})
        self.request(routes, status=401, headers={'X-Hop-Actor': 'admin'})
        self.request(routes, {}, 401, headers={'X-Hop-Actor': 'admin'})
        self.assertEqual(self.fake.calls(), ['POST /api/routes'])

    def test_addresses_that_are_not_for_the_browser(self):
        for method, path in (
            ('POST', 'nodes'), ('PUT', 'nodes/3'), ('DELETE', 'nodes/3'), ('POST', 'nodes/3/exec'),
            ('POST', 'enroll/tickets'), ('GET', 'enroll/key'), ('GET', 'alerts/settings'), ('PUT', 'alerts/settings'),
            ('GET', 'audit'), ('GET', 'telegram/nodes'), ('GET', 'nodes/../audit'), ('GET', 'nodes%2F..%2Faudit'),
            ('GET', 'nodes//3'), ('GET', 'healthz'),
        ):
            with self.subTest(path=path, method=method):
                self.request(f'/api/admin/forwarding/{path}', None if method == 'GET' else {}, 404, method=method)
        self.assertEqual(self.fake.calls(), [])
        for path in ('/fl/', '/fl/api/nodes', '/api/internal/nodes', '/api/nodes/3/exec'):
            self.request(path, status=404)
        self.assertEqual(self.fake.calls(), [])

    def test_answers_come_back_as_they_are(self):
        self.fake.answers['GET /api/routes'] = 409, {'error': '端口被占用', 'code': 'port_taken'}
        self.assertEqual(self.request('/api/admin/forwarding/routes', status=409), {'error': '端口被占用', 'code': 'port_taken'})
        self.fake.answers['POST /api/routes'] = {'id': 1}
        self.fake.answers['X-Hop-Auto-Apply'] = 'queued'
        self.request('/api/admin/forwarding/routes', {})
        self.assertEqual(self.headers['X-Hop-Auto-Apply'], 'queued')
        self.request('/api/admin/forwarding/routes', {}, 413, headers={'Content-Length': str(gateway.MAX_BODY_BYTES + 1)})

    def test_without_an_engine(self):
        self.app.engine = Engine('/nonexistent/engine.sock')
        self.assertIn('error', self.request('/api/admin/forwarding/routes', status=502))
        self.app.engine = Engine()
        self.request('/api/admin/forwarding/routes', status=404)
        self.request('/sub/' + 'a' * 32, status=404)
        nodes = self.request('/api/admin/nodes')
        self.assertEqual((nodes['forwarding_enabled'], nodes['forwarding_online']), (False, False))

    def test_callers_the_engine_checks_itself(self):
        self.request('/api/admin/session/logout', {})
        link = '/sub/' + 'a' * 32
        self.fake.answers |= {
            f'GET {link}': {'proxies': []}, f'HEAD {link}': b'', 'GET /api/enroll/key': b'ssh-ed25519 AAAA',
            'POST /api/enroll/report': {'verified': True}, 'POST /api/telegram/auth': {'token': 't'},
            'GET /api/telegram/nodes': [],
        }
        self.request(link + '?format=clash')
        self.assertEqual(self.fake.last(f'GET {link}').query, 'format=clash')
        self.request(link, method='HEAD')
        self.assertEqual(self.request('/api/enroll/key?token=x'), 'ssh-ed25519 AAAA')
        before = self.app.settings_version
        told = threading.Event()  # once the answer is out
        with patch.object(self.app, 'node_changed', told.set):
            self.request('/api/enroll/report', {'token': 'x'})
            self.assertTrue(told.wait(5))
        self.assertEqual(self.app.settings_version, before)
        self.request('/api/telegram/auth', {'init_data': 'x'}, headers={'Origin': 'https://web.telegram.org'})
        self.request('/api/telegram/nodes', headers={'Authorization': 'Bearer theirs', 'X-Hop-Actor': 'admin'})
        asked = self.fake.last('GET /api/telegram/nodes')
        self.assertEqual(asked.headers['Authorization'], 'Bearer theirs')
        self.assertIsNone(asked.headers['X-Hop-Actor'])
        self.assertEqual(asked.headers['X-Real-IP'], '127.0.0.1')

    def test_pages(self):
        # The public pages must not tell what the admin knows about forwarding.
        nid = self.add_machine()
        with self.app.connection() as c:
            c.execute("UPDATE nodes SET published=1, expires_at='2030-01-01' WHERE id=?", (nid,))
        self.assertEqual(self.request('/api/admin/nodes')['nodes'][0]['forwarding']['port_start'], 10000)
        self.assertEqual(self.request('/api/nodes')['nodes'][0]['id'], nid)
        self.assertEqual(self.headers['Content-Security-Policy'], PAGE_CSP)
        for path in ('/api/nodes', '/api/nodes/live', *(f'/api/nodes/{nid}/{part}' for part in (
                'metrics', 'reports', 'benchmarks', 'latency', 'routes', 'speedtests'))):
            with self.subTest(path=path):
                self.assertNotRegex(json.dumps(self.request(path)),
                                    r'"(?:forward|ssh|route_count|singbox|public_ip|expires_at|port_start|port_end|via_node_id|ipv6_entry)[^"]*":')
        self.request('/admin')
        policy = self.headers['Content-Security-Policy']
        self.assertIn("script-src 'self';", policy)
        self.assertIn("frame-ancestors 'none'", policy)
        self.assertNotIn('frame-src', policy)


class LiveTests(HopWithEngine):
    """Connections that stay open."""

    def dial(self, path, **headers):
        """The status of the answer and the open connection."""
        sock = socket.create_connection(self.app.server_address, timeout=8)
        self.addCleanup(sock.close)
        sent = {'Host': 'hop', 'Cookie': self.cookie(), 'Origin': self.url} | headers
        lines = [f'GET {path} HTTP/1.1', *(f'{name.replace("_", "-")}: {value}' for name, value in sent.items() if value)]
        sock.sendall('\r\n'.join([*lines, '', '']).encode())
        head = b''
        while b'\r\n\r\n' not in head:
            piece = sock.recv(1)
            if not piece:
                break
            head += piece
        return int(head.split()[1]), sock

    def terminal(self, nid, **headers):
        return self.dial(TERMINAL.format(nid), Upgrade='websocket', Connection='Upgrade', **headers)

    def ended(self, sock):
        try:
            return sock.recv(99) == b''
        except ConnectionResetError:
            return True

    def test_live_events(self):
        self.fake.answers['GET /api/events'] = self.fake.events
        status, sock = self.dial('/api/admin/forwarding/events')
        self.assertEqual(status, 200)
        self.assertEqual(sock.recv(99), b'data: first\n\n')

    def test_the_terminal_needs_the_right_page_a_session_and_the_password(self):
        nid = self.add_machine()
        self.fake.answers[f'GET /api/nodes/{nid}/console'] = self.fake.echo
        self.fake.answers['GET /api/console/commands'] = []
        self.assertEqual(self.terminal(nid)[0], 403)  # not unlocked
        self.request('/api/admin/forwarding/console/commands', status=403)
        self.assertEqual(self.request('/api/admin/forwarding/console/status'), {'unlocked': False})
        self.request(UNLOCK, {'password': 'wrong'}, 403)
        self.request(UNLOCK, {'password': PASSWORD}, 403, headers={'Origin': 'https://evil.example'})
        self.assertEqual(self.request(UNLOCK, {'password': PASSWORD}), {'unlocked': True})
        self.assertEqual(self.request('/api/admin/forwarding/console/status'), {'unlocked': True})
        self.request('/api/admin/forwarding/console/commands')

        asked = len(self.fake.asked)
        for headers in ({'Origin': 'https://evil.example'}, {'Origin': ''}, {'Origin': self.url + '.evil.example'}):
            with self.subTest(headers=headers):
                self.assertEqual(self.terminal(nid, **headers)[0], 403)
        self.assertEqual(self.terminal(nid, Cookie='')[0], 401)
        self.assertEqual(self.terminal(nid, Cookie='hop_admin=' + 'x' * 43)[0], 401)
        # Without the WebSocket headers the same address has the same checks.
        self.assertEqual(self.dial(TERMINAL.format(nid), Origin='https://evil.example')[0], 403)
        self.assertEqual(len(self.fake.asked), asked)

        status, sock = self.terminal(nid, X_Hop_Actor='root', Sec_WebSocket_Key='abc')
        self.assertEqual(status, 101)
        sock.sendall(b'whoami')
        self.assertEqual(sock.recv(99), b'whoami')
        headers = self.fake.last(f'GET /api/nodes/{nid}/console').headers
        self.assertEqual(headers.get_all('X-Hop-Actor'), ['admin'])
        self.assertEqual((headers['Upgrade'], headers['Sec-WebSocket-Key']), ('websocket', 'abc'))
        self.assertIsNone(headers['Cookie'])

        # Another session of the same account has to unlock for itself.
        self.cookies.clear()
        self.login()
        self.assertEqual(self.terminal(nid)[0], 403)

    def test_the_terminal_ends_with_the_session(self):
        nid = self.add_machine()
        self.fake.answers |= {f'GET /api/nodes/{nid}/console': self.fake.echo, 'GET /api/events': self.fake.events}
        with patch.object(gateway, 'RECHECK_SECONDS', 0.05):
            self.request(UNLOCK, {'password': PASSWORD})
            _, first = self.terminal(nid)
            _, events = self.dial('/api/admin/forwarding/events')
            events.recv(99)
            time.sleep(0.2)
            first.sendall(b'still there')
            self.assertEqual(first.recv(99), b'still there')
            with self.app.connection() as c:
                c.execute('UPDATE admin_sessions SET console_unlocked=0')
            self.assertTrue(self.ended(first))
            self.assertEqual(self.terminal(nid)[0], 403)

            self.request(UNLOCK, {'password': PASSWORD})
            status, second = self.terminal(nid)
            self.assertEqual(status, 101)
            cookie = self.cookie()
            self.request('/api/admin/session/logout', {})
            self.assertTrue(self.ended(second))
            self.assertTrue(self.ended(events))
            self.assertEqual(self.terminal(nid, Cookie=cookie)[0], 401)

    def test_there_is_a_limit(self):
        self.fake.answers['GET /api/events'] = self.fake.events
        with patch.object(gateway, 'MAX_TUNNELS', 1):
            _, first = self.dial('/api/admin/forwarding/events')
            first.recv(99)
            self.assertEqual(self.dial('/api/admin/forwarding/events')[0], 503)
            self.app.tunnels.stop()
            self.assertTrue(self.ended(first))

    def test_a_refused_handshake_is_passed_on(self):
        nid = self.add_machine()
        self.request(UNLOCK, {'password': PASSWORD})
        self.fake.answers[f'GET /api/nodes/{nid}/console'] = 409, {'error': '连不上'}
        self.assertEqual(self.terminal(nid)[0], 409)


if __name__ == '__main__':
    unittest.main()
