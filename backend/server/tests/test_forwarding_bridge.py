"""Exercise the Hop admin API against a signed, loopback-only forwarder double."""

from __future__ import annotations

import hashlib
import hmac
import io
import ipaddress
import json
import os
import re
import shlex
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from http.client import HTTPMessage
from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, cast
from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlsplit

from hop.paths import AGENT_DIR
from hop import server
from hop.accounts import digest
from hop.checks.route_settings import load_route_config
from hop.cli import main
from hop.nodes.agents import REGISTER_SECONDS
from hop.nodes.enrollment import build_monitor_install_shell
from hop.schema import next_node_id
from hop.monitoring.traffic_ledger import TEST_KEYS
from hop.forwarding.bridge import ForwarderBridgeClient, ForwarderBridgeError, reconcile_forwarder_links


SECRET = 'test-bridge-secret'
PUBLIC = 'https://forward.example.test'
COMMAND = 'sh forwarder-enroll.sh ticket'
SESSION = '/api/admin/session'
NODES = '/api/admin/nodes'
ENROLL = '/api/admin/enrollments'
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


class MockForwarder(ThreadingHTTPServer):
    """State for a single test, reachable only over the local HTTP listener."""

    def __init__(self) -> None:
        """Create a fresh mock on a kernel-assigned port."""
        super().__init__(('127.0.0.1', 0), BridgeHandler)
        self.nodes: dict[int, dict] = {}
        self.revoked: list[str] = []
        self.tickets: list[dict] = []
        self.ticket_state: dict = {}
        self.settings = {'events': {'daily': True}, 'daily_hour': 9}
        self.telegram: dict = {}
        self.installs: list[dict] = []
        self.install_callback: Callable[[str], dict] | None = None
        self.maintenance: list[str] = []
        self.order: list[int] = []
        self.deletes: list[tuple[int, dict]] = []
        self.issued = 0
        self.listed = 0
        self.invalid_snapshot = False

    def add(self, nid: int, name: str, **fields: object) -> None:
        """Add a forwarder machine with optional network and usage details."""
        self.nodes[nid] = dict(id=nid, name=name, status='online', ssh_port=22, **fields)


class BridgeHandler(BaseHTTPRequestHandler):
    """Check the Go wire contract independently of the Python client's signer."""

    def log_message(self, format: str, *args: object) -> None:
        """Suppress HTTP access logs from the local double."""

    def reply(self, status: int, **fields: object) -> None:
        """Send one JSON response without a persistent connection."""
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps(fields).encode())

    def dispatch(self) -> None:
        """Authenticate the raw request before decoding or changing state."""
        if not ipaddress.ip_address(self.client_address[0]).is_loopback:
            return self.reply(403, error='loopback only')
        raw = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        ts = self.headers.get('X-Hop-Bridge-Ts', '')
        canonical = '\n'.join((ts, self.command, self.path, hashlib.sha256(raw).hexdigest()))
        signature = hmac.digest(SECRET.encode(), canonical.encode(), 'sha256').hex()
        if (not ts.isdecimal() or abs(int(time.time()) - int(ts)) > 30
                or not hmac.compare_digest(signature, self.headers.get('X-Hop-Bridge-Sig', ''))):
            return self.reply(401, error='invalid bridge signature')
        if raw and self.headers.get_content_type() != 'application/json':
            return self.reply(400, error='expected JSON')
        body = json.loads(raw or b'{}')
        url = urlsplit(self.path)
        mock = cast(MockForwarder, self.server)
        if url.path == '/api/internal/alerts':
            if self.command == 'PUT':
                mock.settings = body
            return self.reply(200, settings=mock.settings, telegram=mock.telegram)
        if self.command == 'POST' and url.path == '/api/internal/alerts/sync-telegram':
            mock.telegram = {**body, 'bound': True}
            return self.reply(200, telegram=mock.telegram)
        if self.command == 'POST' and url.path == '/api/internal/alerts/test':
            return self.reply(200, ok=True)
        if self.command == 'GET' and self.path == '/api/internal/audit?limit=200':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps([{'action': 'route.apply', 'data': mock.telegram}]).encode())
            return
        if url.path == '/api/internal/enroll/ticket/ticket':
            if self.command == 'PUT':
                mock.tickets[-1].update(body)
            return self.reply(200, **mock.ticket_state)
        if self.command == 'POST' and url.path == '/api/internal/nodes':
            mock.installs.append(body)
            fid = 80 + len(mock.installs)
            mock.add(fid, body['name'], host=body['host'], secret=body['secret'])
            if body['monitor_command'] and mock.install_callback:
                mock.install_callback(shlex.split(body['monitor_command'])[-1])
            return self.reply(201, node=mock.nodes[fid], monitor_installed=bool(body['monitor_command']),
                              probe={'facts': {'Hostname': 'late-host'}})
        if self.command == 'GET' and url.path == '/api/internal/nodes':
            mock.listed += 1
            if mock.invalid_snapshot:
                return self.reply(200, public_url=PUBLIC)
            return self.reply(200, public_url=PUBLIC, nodes=list(mock.nodes.values()))
        if self.command == 'POST' and url.path == '/api/internal/sso/issue':
            mock.issued += 1
            return self.reply(200, token=f'{mock.issued:043d}', username='operator',
                              expires_at=int(time.time()) + 600, max_age=600, totp_enrolled=True)
        if self.command == 'POST' and url.path == '/api/internal/sso/revoke':
            mock.revoked.append(body['token'])
            return self.reply(200, ok=True)
        if self.command == 'POST' and url.path == '/api/internal/enroll/ticket':
            mock.tickets.append(body)
            if any(node['name'] == body['name'] for node in mock.nodes.values()):
                return self.reply(400, error='a node with this name already exists')
            return self.reply(201, command=COMMAND, token='ticket', expires_at='2030-01-01T00:00:00Z')
        if self.command == 'PUT' and url.path == '/api/internal/nodes/order':
            mock.order = body['ids']
            return self.reply(200, ok=True)
        match = re.fullmatch(r'/api/internal/nodes/(\d+)(/rename|/reenroll|/install-agent|/probe|/install-realm)?', url.path)
        if not match:
            return self.reply(404, error='unexpected endpoint')
        nid, action = int(match[1]), match[2]
        if nid not in mock.nodes:
            return self.reply(404, code='node_not_found', error='missing machine')
        if self.command == 'DELETE' and not action:
            mock.deletes.append((nid, parse_qs(url.query)))
            if mock.nodes[nid].get('subscription'):
                return self.reply(409, code='subscription_policy', error='active subscription')
            if mock.nodes[nid].get('unconfirmed'):
                return self.reply(200, ok=False)
            if mock.nodes[nid].get('route_count'):
                return self.reply(409, code='node_in_use', error='active routes')
            del mock.nodes[nid]
            return self.reply(200, ok=True, forced=False)
        if self.command == 'POST' and action == '/rename':
            if any(n['name'] == body['name'] for n in mock.nodes.values()):
                return self.reply(409, error='duplicate name')
            mock.nodes[nid]['name'] = body['name']
            return self.reply(200, ok=True, id=nid, name=body['name'])
        if self.command == 'POST' and action == '/reenroll':
            return self.reply(201, command=COMMAND, token='ticket', expires_at='2030-01-01T00:00:00Z')
        if self.command == 'PUT' and not action:
            mock.nodes[nid].update({k: v for k, v in body.items() if k != 'secret' or v})
            return self.reply(200, node=mock.nodes[nid])
        if self.command == 'POST' and action in ('/install-agent', '/probe', '/install-realm'):
            mock.maintenance.append(action)
            return self.reply(200, ok=True)
        self.reply(405, error='unexpected method')

    do_GET = do_POST = do_DELETE = do_PUT = dispatch


def serve(stack: ExitStack, endpoint: ThreadingHTTPServer) -> None:
    """Stop each listener and join its worker before releasing test resources."""
    stack.enter_context(endpoint)
    worker = threading.Thread(target=endpoint.serve_forever, args=(0.02,), daemon=True)
    worker.start()
    stack.callback(worker.join)
    stack.callback(endpoint.shutdown)


class ForwarderBridgeTests(unittest.TestCase):
    """Run Hop with a private database, real cookies and a separately stoppable bridge."""

    def setUp(self) -> None:
        """Create independent listeners and an initially anonymous browser."""
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.mock_stack = stack.enter_context(ExitStack())
        self.mock = MockForwarder()
        serve(self.mock_stack, self.mock)
        self.url = f'http://127.0.0.1:{self.mock.server_port}'
        self.client = ForwarderBridgeClient(base_url=self.url, secret=SECRET, public_url=PUBLIC)
        tmp = stack.enter_context(tempfile.TemporaryDirectory())
        self.srv = server.HopServer(('127.0.0.1', 0), Path(tmp) / 'db.sqlite3',
                                      auto_seed_cn=False, admin_password='BridgeTest#2026',
                                      forwarder_bridge=self.client)
        self.srv.public_url = f'http://127.0.0.1:{self.srv.server_port}'
        serve(stack, self.srv)
        self.browser = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(CookieJar()))

    def request(self, path: str, body: dict | None = None, status: int | tuple[int, ...] = 200) -> dict:
        """Read JSON or a static asset, retaining all response headers for cookie and CSP checks."""
        data = None if body is None else json.dumps(body).encode()
        headers = {'Content-Type': 'application/json', 'Origin': self.srv.public_url}
        req = urllib.request.Request(self.srv.public_url + path, data=data, headers=headers)
        try:
            response = self.browser.open(req, timeout=8)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            self.headers = cast(HTTPMessage, response.headers)
            self.assertIn(response.code, (status,) if isinstance(status, int) else status, path)
            if path == '/api/nodes/stream':
                return json.loads(next(line[5:] for line in response if line.startswith(b'data:')))
            content = response.read().decode()
            return json.loads(content) if path.startswith('/api/') else {'source': content}

    def login(self) -> None:
        """Sign in with the configured Hop account."""
        self.assertTrue(self.request(SESSION, {'username': 'admin', 'password': 'BridgeTest#2026'})['ok'])

    def seed(self, name: str, ip: str = '', geo: str = '') -> int:
        """Insert a visible Hop node with optional report addresses."""
        with self.srv.connection() as conn:
            nid = next_node_id(conn)
            conn.execute("INSERT INTO nodes(id,name,provider,location,specs,price,published,"
                         "public_ipv4,geo_json,expires_at) VALUES(?,?,'','','','',1,?,?,'2030-01-01')",
                         (nid, name, ip, json.dumps({'ip': geo}) if geo else None))
            return nid

    def links(self) -> dict[int, int]:
        """Read persisted associations independently from the admin response."""
        with self.srv.connection() as conn:
            return dict(conn.execute('SELECT monitor_node_id,forwarder_node_id FROM forwarder_node_links'))

    def cli(self, *args: str, secret: str = SECRET) -> dict:
        """Run the real command dispatcher against the same isolated database."""
        env = {'HOP_DB': str(self.srv.db), 'HOP_PUBLIC_URL': self.srv.public_url,
               'HOP_FORWARDER_BRIDGE_URL': self.url, 'HOP_FORWARDER_BRIDGE_SECRET': secret}
        output = io.StringIO()
        with patch.dict(os.environ, env), redirect_stdout(output), redirect_stderr(io.StringIO()):
            main(list(args))
        return json.loads(output.getvalue())

    def test_cli_hidden_enrollment(self) -> None:
        """Keep only the digest and preserve every test outside the requested exclusions."""
        before = int(time.time())
        result = self.cli('issue-enrollment', '--db', str(self.srv.db), '--public-url', PUBLIC + '/',
                          '--name', 'AWS-SG', '--provider', 'AWS', '--group', 'Asia',
                          '--no-auto-publish', '--disable-tests', 'speedtest, route,benchmark')
        token = shlex.split(result['command'])[-1]
        with self.srv.connection() as c:
            row = c.execute('SELECT * FROM quick_enrollments').fetchone()
            event = c.execute("SELECT detail FROM audit_events WHERE action='enrollment'").fetchone()
        self.assertEqual(result, {'ok': True, 'command': build_monitor_install_shell(PUBLIC, token),
                                  'expires_at': row['expires'], 'auto_publish': False})
        self.assertLessEqual(before, row['expires'] - REGISTER_SECONDS)
        self.assertLessEqual(row['expires'] - REGISTER_SECONDS, int(time.time()))
        self.assertEqual(row['hash'], digest(token))
        self.assertEqual(row['auto_publish'], 0)
        self.assertEqual(event[0], 'CLI 签发接入令牌')
        preset = json.loads(row['preset_json'])
        self.assertEqual((preset['name'], preset['provider'], preset['group_name']), ('AWS-SG', 'AWS', 'Asia'))
        for key in TEST_KEYS:
            self.assertIs(preset['tests_config'][key], key not in ('speedtest', 'route', 'benchmark'))

    def test_cli_default_enrollment_and_validation(self) -> None:
        """Reject unknown tests and unsafe origins before issuing any ticket."""
        for args in (('--disable-tests', 'typo'), ('--public-url', 'http://example.test'),
                     ('--group', 'g' * 81)):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.cli('issue-enrollment', *args)
        result = self.cli('issue-enrollment')
        self.assertIs(result['auto_publish'], True)
        self.assertIn(self.srv.public_url + '/enroll.sh', result['command'])
        with self.srv.connection() as c:
            row, = c.execute('SELECT auto_publish, preset_json FROM quick_enrollments')
        self.assertEqual(row[0], 1)
        self.assertIsNone(row[1])

    def test_cli_reconcile(self) -> None:
        """Combine automatic matches and repeated pairs, printing only sorted identifiers."""
        first, second, third = self.seed('A'), self.seed('B'), self.seed('C')
        self.mock.add(52, 'Alias', host='private.example.test')
        self.mock.add(60, 'Other')
        self.mock.add(61, 'A')
        self.mock.add(70, 'Unmatched')
        result = self.cli('forwarder-reconcile', '--pair', f'{third}:60', '--pair', f'{second}:52')
        expected = {first: 61, second: 52, third: 60}
        self.assertEqual(self.links(), expected)
        self.assertEqual(result, {'ok': True, 'forwarder_total': 4, 'linked_count': 3,
                                  'unlinked_forwarder_ids': [70],
                                  'links': [{'hop_id': k, 'forwarder_id': v} for k, v in expected.items()]})
        with self.srv.connection() as c:
            event = c.execute("SELECT detail FROM audit_events WHERE action='forwarder_reconcile'").fetchone()
        self.assertEqual(event[0], 'CLI 对齐 3 台机器')

    def test_cli_reconcile_failures_preserve_links(self) -> None:
        """Malformed pairs, failed fetches and failed audit writes must not prune links."""
        nid = self.seed('A')
        self.mock.add(52, 'A')
        self.cli('forwarder-reconcile')
        self.mock.nodes.clear()
        self.mock.add(53, 'B')
        for pairs in (('1-2',), ('0:1',), (f'{nid}:99',), (f'{nid}:53', f'{nid}:53')):
            args = [arg for pair in pairs for arg in ('--pair', pair)]
            with self.subTest(pairs=pairs), self.assertRaises(SystemExit):
                self.cli('forwarder-reconcile', *args)
        with self.assertRaisesRegex(SystemExit, '未启用'):
            self.cli('forwarder-reconcile', secret='')
        with self.assertRaisesRegex(SystemExit, '离线'):
            self.cli('forwarder-reconcile', secret='invalid')
        with patch('hop.cli.audit', side_effect=ValueError('audit failed')):
            with self.assertRaisesRegex(SystemExit, 'audit failed'):
                self.cli('forwarder-reconcile', '--pair', f'{nid}:53')
        self.assertEqual(self.links(), {nid: 52})
        with self.srv.connection() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM audit_events WHERE action='forwarder_reconcile'").fetchone()[0], 1)

    def test_signature_cache_and_mutations(self) -> None:
        """Verify rejection of bad signatures, short caching and explicit refresh."""
        with self.assertRaises(ForwarderBridgeError) as caught:
            ForwarderBridgeClient(base_url=self.url, secret='wrong').issue_sso()
        self.assertEqual(caught.exception.status, 401)
        self.assertEqual(self.mock.issued, 0)
        self.mock.add(12, 'HK')
        self.assertTrue(self.client.list_nodes()['online'])
        self.client.list_nodes()
        self.assertEqual(self.mock.listed, 1)
        self.client.list_nodes(force_refresh=True)
        self.assertEqual(self.mock.listed, 2)
        self.client.rename_node(12, '香港')
        self.assertEqual(self.client.list_nodes()['nodes'][0]['name'], '香港')
        self.assertEqual(self.mock.listed, 3)
        self.assertEqual(self.client.create_reenroll_ticket(12)['command'], COMMAND)
        self.assertTrue(self.client.install_agent(12)['ok'])

    def test_session_lifecycle(self) -> None:
        """Authenticate, silently renew and revoke the latest forwarder session."""
        self.request('/api/admin/forwarder/sso', {}, 401)
        self.assertEqual(self.mock.issued, 0)
        self.login()
        cookies = self.headers.get_all('Set-Cookie', [])
        self.assertEqual(len(cookies), 2)
        self.assertTrue(cookies[0].startswith('hop_admin='))
        self.assertEqual(cookies[1], f'hop_forwarder_session={1:043d}; Path=/; Max-Age=600; HttpOnly; SameSite=Strict')
        self.assertTrue(self.request(SESSION)['forwarder_enabled'])
        renewed = self.request('/api/admin/forwarder/sso', {})
        self.assertTrue(renewed['ok'] and renewed['enabled'])
        self.assertEqual(renewed['username'], 'operator')
        self.assertNotIn('token', renewed)
        self.assertIn(f'hop_forwarder_session={2:043d};', self.headers['Set-Cookie'])
        self.request(SESSION + '/logout', {})
        self.assertIn(f'{2:043d}', self.mock.revoked)
        cleared = self.headers.get_all('Set-Cookie', [])
        self.assertEqual([cookie.split(';')[0] for cookie in cleared], ['hop_admin=', 'hop_forwarder_session='])
        self.assertTrue(all('Max-Age=0' in cookie for cookie in cleared))
        self.request(SESSION, status=401)

    def test_public_boundary_and_csp(self) -> None:
        """Exercise the public views after serving real linked admin data to the same browser."""
        self.login()
        nid = self.seed('HK')
        self.mock.add(12, 'HK', route_count=2, singbox_count=3, ssh_user='private-user')
        self.assertEqual(self.request(NODES)['nodes'][0]['forwarder']['route_count'], 2)
        html = self.request('/admin')['source']
        self.assertIn("frame-src 'self'", self.headers['Content-Security-Policy'])
        self.assertIn("style-src 'self'", self.headers['Content-Security-Policy'])
        self.assertNotIn('unsafe-inline', self.headers['Content-Security-Policy'])
        self.assertNotRegex(html, r'(?i)\sstyle\s*=')
        js = self.request('/admin.js')['source']
        self.assertNotRegex(js, r'\sstyle\s*=|\.style\.\w+\s*=')
        self.assertNotIn('data-view="fl-settings"', html)
        for removed in ('forwarder-settings-bar', 'forwarderSubtab', 'enroll-mode-bar', 'forwarder-enroll-form'):
            self.assertNotIn(removed, html + js)
        self.assertNotIn('SSH 与端口池</button>', html)
        self.assertIn('hop:open-nodes', js)
        self.assertIn('time(entry.ts ?? entry.at ?? entry.created_at ?? entry.timestamp)', js)
        self.assertIn('channel.bound_user_id || channel.chat_id', js)
        for panel in ('sys_alert', 'forwarder_alert', 'forwarder_audit', 'sys_backup'):
            self.assertIn(f'data-collapse-panel="{panel}"', html)
            self.assertIn(f'id="panel-body-{panel}"', html)
        self.request('/')
        self.assertEqual(self.headers['Content-Security-Policy'], CSP)
        for path in ('/api/nodes', '/api/nodes/live', '/api/nodes/stream',
                     '/api/nodes/pulses?region=' + quote('广东'),
                     f'/api/compare/latency?nodes={nid}&region=' + quote('广东'),
                     *(f'/api/nodes/{nid}/{part}' for part in (
                         'metrics', 'reports', 'benchmarks', 'latency', 'routes', 'speedtests'))):
            with self.subTest(path=path):
                result = self.request(path)
                if path == '/api/nodes':
                    self.assertEqual(result['nodes'][0]['id'], nid)
                    self.assertEqual(self.headers['Content-Security-Policy'], CSP)
                self.assertNotRegex(json.dumps(result), r'"(?:forwarder|ssh|route_count|singbox|expires_at|port_start|port_end|via_node_id|skip_udp_probe|ipv6_entry)[^"]*":')
        self.assertNotIn('forwarder', self.request(f'/api/nodes/{nid}', status=404))

    def test_auto_link_explicit_pair_and_import(self) -> None:
        """Prefer IP matches, then unique names, preserving manual choices across refreshes."""
        self.login()
        hk = self.seed('V6VPS-HK-NAT', '192.0.2.12')
        tw = self.seed('FACHOST-TW')
        jp = self.seed('Tokyo', geo='2001:0db8:0:0::20')
        us = self.seed('  US  ')
        self.mock.add(12, 'V6VPS-HK', host='192.0.2.12')
        self.mock.add(18, 'FAC-TW')
        self.mock.add(20, 'JP', ipv6_entry='2001:db8::20')
        self.mock.add(21, 'us')
        self.mock.add(22, 'Extra')
        initial = self.request(NODES)
        self.assertTrue(initial['forwarder_enabled'] and initial['forwarder_online'])
        self.assertEqual(initial['forwarder_public_url'], PUBLIC)
        self.assertEqual(initial['forwarder_nodes'][0], {'id': 12, 'name': 'V6VPS-HK', 'status': 'online'})
        self.assertEqual({n['id'] for n in initial['forwarder_unlinked_nodes']}, {18, 22})
        self.assertEqual(self.links(), {hk: 12, jp: 20, us: 21})
        self.request('/api/admin/forwarder/reconcile', {
            'explicit_pairs': [{'monitor_node_id': tw, 'forwarder_node_id': 18}], 'import_unlinked': True})
        self.assertEqual(self.links()[tw], 18)
        with self.srv.connection() as conn:
            extra = conn.execute("SELECT id,published,auto_publish FROM nodes WHERE name='Extra'").fetchone()
            self.assertEqual(tuple(extra)[1:], (0, 0))
            self.assertEqual(self.links()[extra['id']], 22)
        self.assertEqual(self.request(NODES)['forwarder_unlinked_nodes'], [])
        self.request(f'{NODES}/{tw}/forwarder-link', {'forwarder_node_id': None})
        self.assertNotIn(tw, self.links())
        self.request(f'{NODES}/{tw}/forwarder-link', {'forwarder_node_id': 18})
        self.assertEqual(self.links()[tw], 18)
        self.request(f'{NODES}/{hk}/forwarder-link', {'forwarder_node_id': None})
        self.request(NODES)
        self.assertNotIn(hk, self.links(), 'a routine refresh must respect an explicit unlink')

    def test_ambiguous_addresses_and_offline_snapshot(self) -> None:
        """A shared NAT must not create an arbitrary association, nor an outage erase one."""
        self.seed('a', '192.0.2.8')
        self.seed('b', '192.0.2.8')
        unique = self.seed('unique')
        self.mock.add(11, 'NAT', host='192.0.2.8')
        self.mock.add(12, 'unique')
        with self.srv.connection() as conn:
            reconcile_forwarder_links(conn, list(self.mock.nodes.values()))
            reconcile_forwarder_links(conn, [], online=False)
        self.assertEqual(self.links(), {unique: 12})
        with self.srv.connection() as conn:
            reconcile_forwarder_links(conn, [], online=True)
        self.assertEqual(self.links(), {})

    def test_enrollment_modes_and_attach(self) -> None:
        """Issue probe, combined and private tickets, then attach using reported IPv4."""
        self.login()
        probe = self.request(ENROLL, {'access_mode': 'probe_only'})
        self.assertTrue(probe['token'])
        self.assertEqual(self.mock.tickets, [])
        full = self.request(ENROLL, {'access_mode': 'full', 'name': '上海',
                                    'forwarder_config': {'host': 'cn.example.test'}})
        origin = self.srv.public_url
        self.assertEqual(full['access_mode'], 'full')
        self.assertEqual(full['combined_command'],
                         f"{COMMAND} && curl -fsSL {origin}/enroll.sh | sh -s -- {origin} {full['token']}")
        self.assertEqual(full['forwarder_ticket']['command'], COMMAND)
        for key, value in dict(name='上海', host='cn.example.test', ssh_user='root', ssh_port=0, auto_detect=True,
                               port_start=10000, port_end=65535, install_agent=True).items():
            self.assertEqual(self.mock.tickets[-1][key], value)
        private = self.request(ENROLL, {'access_mode': 'forward_only', 'name': 'Hidden',
                                        'provider': 'Test', 'expires_at': '2030-01-01', 'auto_renew': True,
                                        'renew_cycle': 'monthly', 'forwarder_config': {'host': '192.0.2.13'}})
        self.assertEqual(private['combined_command'], COMMAND)
        self.assertEqual(private['access_mode'], 'forward_only')
        self.assertEqual(self.request('/api/nodes')['nodes'], [])
        with self.srv.connection() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM quick_enrollments').fetchone()[0], 2)
            row = conn.execute('SELECT name,provider,published,auto_publish,agent_hash,expires_at,auto_renew,'
                               'renew_cycle FROM nodes WHERE id=?', (private['node_id'],)).fetchone()
            self.assertEqual(tuple(row), ('Hidden', 'Test', 0, 0, None, '2030-01-01', 1, 'monthly'))
        self.mock.add(19, 'Hidden')
        self.assertEqual(self.request(NODES)['nodes'][0]['forwarder']['forwarder_node_id'], 19)
        nid = self.seed('Existing', '192.0.2.54')
        self.assertEqual(self.request(f'{NODES}/{nid}/forwarder-enroll', {})['command'], COMMAND)
        self.assertEqual(self.mock.tickets[-1]['host'], '192.0.2.54')
        self.assertEqual(self.mock.tickets[-1]['name'], 'Existing')

    def test_invalid_enrollments_leave_no_local_rows(self) -> None:
        """Validate before issuing tickets and abort cleanly on a forwarder name conflict."""
        self.login()
        base = {'access_mode': 'full', 'name': 'HK', 'forwarder_config': {'host': 'hk.example.test'}}
        for update in ({'name': 'x' * 101}, {'access_mode': 'invalid'}, {'forwarder_config': {'host': 'bad host'}},
                       {'forwarder_config': {'host': 'hk', 'ssh_port': 65536}},
                       {'forwarder_config': {'host': 'hk', 'port_start': 500, 'port_end': 200}},
                       {'forwarder_config': {'host': 'hk', 'via_node_id': 0}}):
            with self.subTest(update=update):
                self.request(ENROLL, base | update, 400)
        self.assertEqual(self.mock.tickets, [])
        self.mock.add(12, 'HK')
        for mode in ('full', 'forward_only'):
            failure = self.request(ENROLL, base | {'access_mode': mode}, (400, 409))
            self.assertRegex(failure['error'], r'[\u4e00-\u9fff]')
        self.assertEqual(len(self.mock.tickets), 2)
        with self.srv.connection() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM quick_enrollments').fetchone()[0], 0)
            self.assertEqual(conn.execute('SELECT count(*) FROM nodes').fetchone()[0], 0)

    def test_auto_ticket_hot_update_and_nat_pair(self) -> None:
        self.login()
        enrolled = self.request(ENROLL, {})
        token = enrolled['token']
        self.assertEqual(enrolled['combined_command'], COMMAND + ' && ' +
                         build_monitor_install_shell(self.srv.public_url, token))
        ticket = self.mock.tickets[0]
        self.assertEqual((ticket['name'], ticket['host'], ticket['ssh_port'], ticket['auto_detect']),
                         ('', '', 0, True))
        with self.srv.connection() as c:
            row = c.execute('SELECT * FROM forwarder_pending_tickets').fetchone()
            self.assertEqual(tuple(row)[:3], (digest(token), 'ticket', None))
        cfg = {'host': '192.0.2.99', 'port_start': 20001, 'port_end': 20020, 'ssh_port': 20011,
               'skip_udp_probe': True}
        preset = {'name': 'NAT-1', 'token': token, 'forwarder_config': cfg}
        self.request(ENROLL + '/preset', preset)
        self.assertEqual(len(self.mock.tickets), 1)
        self.assertEqual({k: ticket[k] for k in cfg}, cfg)
        self.assertEqual(ticket['name'], 'NAT-1')
        self.request(ENROLL + '/preset', {**preset, 'name': 'invalid', 'forwarder_config': {'ssh_port': -1}}, 400)
        nid = self.request('/api/agent/enroll', {'token': token, 'hostname': 'nat-host'})['id']
        with self.srv.connection() as c:
            c.execute("UPDATE nodes SET public_ipv4='192.0.2.1' WHERE id=?", (nid,))
            self.assertEqual(c.execute('SELECT monitor_node_id FROM forwarder_pending_tickets').fetchone()[0], nid)
        self.mock.add(10, 'unrelated', host='192.0.2.1')
        self.mock.add(11, 'nat-host', host=cfg['host'])
        self.mock.ticket_state = {'used': True, 'node_id': True}
        self.request(NODES)
        self.assertEqual(self.links(), {})
        self.mock.ticket_state = {'used': True, 'node_id': 11}
        self.request(NODES)
        self.assertEqual(self.links(), {nid: 11})
        self.assertEqual(self.mock.nodes[11]['name'], 'NAT-1')
        with self.srv.connection() as c:
            self.assertFalse(c.execute('SELECT * FROM forwarder_pending_tickets').fetchall())

    def test_attach_ticket_refresh_expiration_and_manual_unlink(self) -> None:
        self.login()
        nid = self.seed('existing')
        path = f'{NODES}/{nid}/forwarder-enroll'
        self.request(path, {})
        self.assertEqual(self.mock.tickets[-1]['host'], '')
        self.request(path, {'forwarder_config': {'host': 'ingress.example.test'}})
        with self.srv.connection() as c:
            self.assertEqual([r[0] for r in c.execute('SELECT ticket_key FROM forwarder_pending_tickets')],
                             [f'attach:{nid}:ticket'])
            c.execute("INSERT INTO forwarder_pending_tickets VALUES ('old','stale',NULL,1)")
        self.mock.ticket_state = {'expired': True}
        self.request(NODES)
        with self.srv.connection() as c:
            self.assertFalse(c.execute('SELECT * FROM forwarder_pending_tickets').fetchall())
            c.execute('INSERT INTO forwarder_manual_unlinks VALUES (?,20)', (nid,))
        self.request(path, {})
        self.mock.add(20, 'different')
        self.mock.ticket_state = {'used': True, 'node_id': 20}
        self.request(NODES)
        self.assertEqual(self.links(), {nid: 20})
        with self.srv.connection() as c:
            self.assertIsNone(c.execute('SELECT * FROM forwarder_manual_unlinks').fetchone())

    def test_used_ticket_precedes_inventory_and_stale_lookup_is_ignored(self) -> None:
        self.login()
        nid = self.seed('NAT')
        self.request(f'{NODES}/{nid}/forwarder-enroll', {})

        def replace_pending(token):
            # Acquiring another writer here proves that the lookup is outside the transaction.
            with self.srv.connection() as c:
                c.execute('UPDATE forwarder_pending_tickets SET forwarder_token=? WHERE forwarder_token=?', ('new', token))
            return {'used': True, 'node_id': 21}

        with patch.object(self.client, 'get_enroll_ticket', side_effect=replace_pending):
            self.request(NODES)
        self.assertFalse(self.links())
        with patch.object(self.client, 'get_enroll_ticket', return_value={'used': True, 'node_id': 22}):
            self.request(NODES)
        self.assertEqual(self.links(), {nid: 22})
        self.mock.add(22, 'NAT')
        self.request(NODES)
        self.assertEqual(self.links(), {nid: 22})

    def test_ssh_error_removes_unconsumed_token_and_redacts_credentials(self) -> None:
        self.login()
        cfg = {'host': 'edge.example.test', 'secret': 'sensitive-example'}
        failure = ForwarderBridgeError(502, 'rejected ' + cfg['secret'])
        with patch.object(self.client, 'create_node_ssh', side_effect=failure):
            result = self.request(NODES + '/ssh-deploy', cfg, 502)
        self.assertNotIn(cfg['secret'], result['error'])
        with self.srv.connection() as c:
            self.assertIsNone(c.execute('SELECT * FROM forwarder_ssh_deployments').fetchone())
            self.assertIsNone(c.execute('SELECT * FROM quick_enrollments').fetchone())

    def test_offline_enrollment_falls_back_only_for_defaults(self) -> None:
        self.login()
        self.mock_stack.close()
        result = self.request(ENROLL, {'forwarder_config': {'ssh_port': 0, 'host': ''}})
        self.assertIn('forwarder_warning', result)
        self.assertNotIn('combined_command', result)
        self.request(ENROLL, {'forwarder_config': {'port_start': 20000}}, 502)
        self.request('/api/agent/enroll', {'token': result['token']})

    def test_edit_reinstall_and_maintenance(self) -> None:
        self.login()
        nid = self.seed('HK')
        self.mock.add(33, 'HK', host='hk.test', secret='original')
        path = f'{NODES}/{nid}/'
        self.assertNotIn('original', json.dumps(self.request(NODES)))
        cfg = {'host': 'new.test', 'ssh_port': 20011, 'port_start': 20001, 'port_end': 20020,
               'secret': '', 'auth_type': 'key', 'ipv6_entry': '2001:db8::3'}
        for key, value in (('host', ''), ('ssh_port', 0), ('auth_type', 'other'), ('secret', False),
                           ('ipv6_entry', 'x' * 129), ('via_node_id', True), ('port_end', 20000)):
            self.request(path + 'edit', {'name': 'invalid', 'forwarder_config': cfg | {key: value}}, 400)
        self.assertEqual(self.request(NODES)['nodes'][0]['name'], 'HK')
        result = self.request(path + 'edit', {'name': '香港', 'forwarder_config': cfg})
        self.assertNotIn('forwarder_warning', result)
        self.assertEqual({k: self.mock.nodes[33][k] for k in cfg}, cfg | {'secret': 'original'})
        self.assertEqual(self.mock.nodes[33]['name'], '香港')
        self.request(path + 'forwarder-probe', {})
        self.request(path + 'forwarder-repair', {})
        self.assertEqual(self.mock.maintenance, ['/probe', '/install-realm', '/install-agent'])
        reinstall = self.request(path + 'enrollment', {})
        self.assertEqual(reinstall['combined_command'], COMMAND + ' && ' +
                         build_monitor_install_shell(self.srv.public_url, reinstall['token']) + ' --reinstall')
        self.mock_stack.close()
        self.assertIn('forwarder_warning', self.request(path + 'enrollment', {}))

    def test_ssh_deploy_callback_before_and_after_response(self) -> None:
        self.login()
        path = NODES + '/ssh-deploy'
        cfg = {'host': 'edge.example.test', 'auth_type': 'password', 'secret': 'local-example'}
        self.request(path, {'forwarder_config': cfg | {'secret': ''}}, 400)
        self.mock.install_callback = lambda token: self.request('/api/agent/enroll', {'token': token, 'hostname': 'first'})
        result = self.request(path, {'forwarder_config': cfg, 'group_name': 'Asia', 'auto_publish': False})
        self.assertTrue(result['node_id'])
        self.assertEqual(self.links(), {result['node_id']: 81})
        self.assertEqual(self.mock.nodes[81]['name'], 'first')
        self.assertNotIn(cfg['secret'], json.dumps(result))
        self.mock.install_callback = None
        late = self.request(path, cfg)
        self.assertIsNone(late['node_id'])
        self.assertEqual(self.mock.nodes[82]['name'], 'late-host')
        token = shlex.split(self.mock.installs[-1]['monitor_command'])[-1]
        second = self.request('/api/agent/enroll', {'token': token, 'hostname': 'late-host'})['id']
        self.assertEqual(self.links()[second], 82)
        existing = self.seed('existing', '192.0.2.44')
        attach = {'node_id': existing, 'forwarder_config': {'secret': 'local-key'}}
        self.request(path, attach)
        self.assertEqual(self.mock.installs[-1]['host'], '192.0.2.44')
        self.assertEqual(self.mock.installs[-1]['monitor_command'], '')
        self.assertEqual(self.links()[existing], 83)
        self.request(path, attach, 409)
        with self.srv.connection() as c:
            self.assertIsNone(c.execute('SELECT * FROM forwarder_ssh_deployments').fetchone())
            self.assertEqual(tuple(c.execute('SELECT group_name,auto_publish FROM nodes WHERE id=?',
                                             (result['node_id'],)).fetchone()), ('Asia', 0))
            self.assertEqual([r[0] for r in c.execute("SELECT action FROM audit_events WHERE action LIKE 'forwarder_ssh_%' ORDER BY id")],
                             ['forwarder_ssh_deploy', 'forwarder_ssh_deploy', 'forwarder_ssh_attach'])

    def test_telegram_sync_and_audit_redaction(self) -> None:
        path = '/api/admin/forwarder/alerts'
        self.request(path, status=401)
        self.login()
        self.assertFalse(self.request(path)['monitor_telegram_ready'])
        settings = {'events': {'route_down': True, 'daily': False}, 'daily_hour': 7,
                    'excluded_nodes': {'node_offline': [12]}}
        self.assertEqual(self.request(path, settings)['settings'], settings)
        self.assertEqual(self.request(path + '/test', {}), {'ok': True})
        bot = '123456789:TestBotTokenabcdefghijklmnop'
        for chat in ('@channel', '-10012345678', '100010001'):
            self.request('/api/admin/alerts', {'telegram': {'chat_id': chat, 'bot_token': bot}})
            current = self.request(path)
            self.assertEqual(current['monitor_chat_id'], chat)
            self.assertNotIn(bot, json.dumps(current))
            if chat.startswith('@'):
                self.assertFalse(current['monitor_telegram_ready'])
                self.request(path + '/sync-telegram', {}, 400)
                continue
            self.assertTrue(current['monitor_telegram_ready'])
            synced = self.request(path + '/sync-telegram', {})
            self.assertEqual(self.mock.telegram, {'bot_token': bot, 'chat_id': int(chat), 'bound': True})
            self.assertTrue(synced['telegram']['bound'])
            self.assertNotIn(bot, json.dumps(synced))
        entries = self.request('/api/admin/forwarder/audit')['entries']
        self.assertEqual(entries[0]['action'], 'route.apply')
        self.assertNotIn(bot, json.dumps(entries))

    def test_machine_lifecycle(self) -> None:
        """Sync changes, refuse destructive conflicts, then delete both records and the link."""
        self.login()
        hk, tw = self.seed('HK'), self.seed('TW')
        self.mock.add(12, 'HK', route_count=1)
        self.mock.add(15, 'TW')
        self.request(NODES)
        self.request(f'{NODES}/{hk}/edit', {'name': '香港'})
        self.assertEqual(self.mock.nodes[12]['name'], '香港')
        self.request(NODES + '/sort', {'mode': 'manual', 'order': [tw, hk]})
        self.assertEqual(self.mock.order, [15, 12])
        delete = f'{NODES}/{hk}/delete'
        failure = self.request(delete, {'confirm': True}, 409)
        self.assertIn('转发服务', failure['error'])
        self.assertEqual(self.links()[hk], 12)
        self.assertEqual(self.mock.deletes, [(12, {'force': ['0'], 'auto_force_unreachable': ['1']})])
        self.mock.nodes[12]['route_count'] = 0
        self.request(delete, {'confirm': True})
        self.assertNotIn(12, self.mock.nodes)
        self.assertEqual(self.links(), {tw: 15})
        self.assertEqual([n['id'] for n in self.request(NODES)['nodes']], [tw])
        del self.mock.nodes[15]
        self.request(f'{NODES}/{tw}/delete', {'confirm': True})
        self.assertEqual(self.links(), {})

    def test_link_recovery_and_local_only_delete(self) -> None:
        """Preserve links on invalid snapshots and local edits when a rename is rejected."""
        self.login()
        nid = self.seed('HK')
        self.mock.add(12, 'HK', subscription=True)
        self.mock.add(13, 'Other')
        self.request(NODES)
        path = f'{NODES}/{nid}'
        self.assertIn('forwarder_warning', self.request(path + '/edit', {'name': 'Other'}))
        self.mock.invalid_snapshot = True
        listing = self.request(NODES)
        self.assertFalse(listing['forwarder_online'])
        self.assertEqual(listing['nodes'][0]['name'], 'Other')
        self.assertEqual(self.links(), {nid: 12})
        self.mock.invalid_snapshot = False
        self.request(path + '/delete', {'confirm': True}, 409)
        self.mock.nodes[12].update(subscription=False, unconfirmed=True)
        self.request(path + '/delete', {'confirm': True}, 502)
        self.assertEqual(self.links(), {nid: 12})
        self.request(path + '/delete', {'confirm': True, 'also_delete_forwarder': False})
        self.assertEqual(self.links(), {})
        self.assertIn(12, self.mock.nodes)
        self.assertEqual(len(self.mock.deletes), 2)

    def test_forwarding_config_and_private_fields(self) -> None:
        """Forward only expected configuration and retain private asset metadata."""
        self.login()
        config = {'host': 'host.test', 'ssh_user': 'ops', 'ssh_port': 2200,
                  'via_node_id': 15, 'port_start': 10001, 'port_end': 20000,
                  'install_agent': False, 'skip_udp_probe': True}
        payload = {'access_mode': 'forward_only', 'name': 'Private', 'group_name': 'US',
                   'traffic_config': {'limit_bytes': 1024**3},
                   'tests_config': {'benchmark': False, 'route': False, 'latency_cn': False}}
        for key, invalid in [('host', ' bad.test'), ('ssh_user', '  '), ('ssh_port', True),
                             ('install_agent', 'false'), ('skip_udp_probe', 1), ('via_node_id', False)]:
            with self.subTest(key=key):
                self.request(ENROLL, payload | {'forwarder_config': config | {key: invalid}}, 400)
        self.assertEqual(self.mock.tickets, [])
        self.request(ENROLL, payload | {'forwarder_config': config | {'base_url': 'https://ignored.test'}})
        self.assertEqual(self.mock.tickets, [config | {'name': 'Private', 'base_url': PUBLIC}])
        asset = self.request(NODES)['nodes'][0]
        self.assertEqual(asset['group_name'], 'US')
        self.assertEqual(asset['traffic_config']['limit_bytes'], 1024**3)
        self.assertFalse(asset['tests_config']['benchmark'])
        self.assertNotIn('route', asset['tests_config'])
        self.assertNotIn('latency_cn', asset['tests_config'])
        self.assertEqual(self.request('/api/nodes')['nodes'], [])

    def test_offline_login_and_nodes(self) -> None:
        """Close the real listener before login and verify Hop remains usable."""
        self.seed('HK')
        self.mock_stack.close()
        self.login()
        self.assertEqual(len(self.headers.get_all('Set-Cookie', [])), 1)
        nodes = self.request(NODES)
        self.assertTrue(nodes['forwarder_enabled'])
        self.assertFalse(nodes['forwarder_online'])
        self.assertEqual(nodes['nodes'][0]['name'], 'HK')
        self.assertEqual(nodes['forwarder_nodes'], [])

    def test_disabled_bridge(self) -> None:
        """Keep probe-only enrollment usable with no shared secret."""
        self.srv.forwarder_bridge = ForwarderBridgeClient(base_url=self.url, secret=' ')
        self.login()
        self.assertFalse(self.request(SESSION)['forwarder_enabled'])
        self.assertEqual(self.request('/api/admin/forwarder/sso', {}), {'ok': False, 'enabled': False})
        self.assertTrue(self.request(ENROLL, {})['token'])
        self.request(ENROLL, {'access_mode': 'full'}, 400)
        self.assertFalse(self.request(NODES)['forwarder_enabled'])
        self.assertEqual((self.mock.issued, self.mock.listed), (0, 0))

    def test_same_origin_fl_normalization_and_online_agent_auto_attach(self) -> None:
        """Normalize missing /fl suffix on same-origin bridge URLs and auto-attach online agents."""
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Empty or root-only same-origin bridge public_url auto-normalizes to <admin_url>/fl
            b_empty = ForwarderBridgeClient(base_url=self.url, secret=SECRET, public_url='')
            with server.HopServer(
                ('127.0.0.1', 0),
                Path(tmp) / 'n1.db',
                'pw-123456789012',
                'https://pub.example.test',
                admin_url='https://adm.example.test',
                forwarder_bridge=b_empty,
                auto_seed_cn=False,
            ) as s1:
                self.assertEqual(s1.forwarder_bridge.public_url, 'https://adm.example.test/fl')

            b_root = ForwarderBridgeClient(base_url=self.url, secret=SECRET, public_url='https://adm.example.test')
            with server.HopServer(
                ('127.0.0.1', 0),
                Path(tmp) / 'n2.db',
                'pw-123456789012',
                'https://pub.example.test',
                admin_url='https://adm.example.test',
                forwarder_bridge=b_root,
                auto_seed_cn=False,
            ) as s2:
                self.assertEqual(s2.forwarder_bridge.public_url, 'https://adm.example.test/fl')

        # 2. Online agent with older version (2.12.1) under HTTPS auto-queues OTA first, then receives forward_enroll & links
        self.login()
        enr = self.request(ENROLL, {'access_mode': 'probe_only', 'name': 'MiaoMiao-2'})
        reg = self.agent_post('/api/agent/enroll', {'token': enr['token'], 'hostname': 'miaomiao-2'})
        nid = int(reg['id'])
        atok = str(reg['token'])
        self.agent_post(
            '/api/agent/heartbeat',
            {'hostname': 'miaomiao-2', 'os': 'Debian 13', 'agent_version': '2.12.1', 'uptime_seconds': 120},
            bearer=atok,
        )

        local_base = f'http://127.0.0.1:{self.srv.server_port}'
        with patch.object(self.srv, 'public_url', 'https://hop.example.test'):
            att_req = urllib.request.Request(
                f'{local_base}{NODES}/{nid}/forwarder-enroll',
                data=b'{}',
                headers={'Content-Type': 'application/json', 'Origin': 'https://hop.example.test'},
            )
            with self.browser.open(att_req, timeout=8) as r:
                att = json.loads(r.read().decode('utf-8'))
            self.assertTrue(att['agent_online'])
            self.assertTrue(att['auto_dispatched'])
            self.assertTrue(att['upgrading_agent'])
            forwarder_tok = str(att['forwarder_ticket']['token'])

            # Old agent 2.12.1 heartbeat gets agent_upgrade first while forward_enroll waits for >=2.13.0
            hb_old = self.agent_post(
                '/api/agent/heartbeat',
                {'hostname': 'miaomiao-2', 'os': 'Debian 13', 'agent_version': '2.12.1', 'uptime_seconds': 121},
                bearer=atok,
            )
            self.assertIn('agent_upgrade', hb_old)
            self.assertNotIn('forward_enroll', hb_old)

            # Upgraded agent (latest version) heartbeat immediately receives forward_enroll
            hb_new = self.agent_post(
                '/api/agent/heartbeat',
                {'hostname': 'miaomiao-2', 'os': 'Debian 13', 'agent_version': self.srv.latest_agent_version, 'uptime_seconds': 123},
                bearer=atok,
            )
            self.assertNotIn('agent_upgrade', hb_new)
            self.assertIn('forward_enroll', hb_new)
            self.assertEqual(hb_new['forward_enroll']['token'], forwarder_tok)
            self.assertEqual(hb_new['forward_enroll']['panel_url'], PUBLIC)

        # Simulate forwarder ticket consumption + agent completion callback -> immediate link!
        self.mock.add(77, 'MiaoMiao-2', host='198.51.100.77')
        self.mock.ticket_state = {'used': True, 'node_id': 77, 'expired': False}
        cb = self.agent_post(
            '/api/agent/forward-enroll',
            {'token': forwarder_tok, 'trigger_at': hb_new['forward_enroll']['trigger_at'], 'ok': True, 'exit_code': 0, 'detail': '✓ 节点注册完成'},
            bearer=atok,
        )
        self.assertTrue(cb['ok'])
        self.assertTrue(cb['linked'])
        linked_node = next(n for n in self.request(NODES)['nodes'] if n['id'] == nid)
        self.assertTrue(linked_node['forwarder']['linked'])
        self.assertEqual(linked_node['forwarder']['forwarder_node_id'], 77)

        # 3. Verify legacy DB migration populates route_config.node_ids for existing route-enabled nodes
        with tempfile.TemporaryDirectory() as tmp2:
            mig_db = Path(tmp2) / 'legacy.db'
            with server.HopServer(('127.0.0.1', 0), mig_db, 'pw-123456789012', 'https://pub.example.test', auto_seed_cn=False) as s_old:
                with s_old.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    c.execute("INSERT INTO nodes(id,name,provider,location,specs,price,sort_order,tests_config_json) VALUES (1,'KeepOn','','','','',1,NULL)")
                    c.execute("INSERT INTO nodes(id,name,provider,location,specs,price,sort_order,tests_config_json) VALUES (2,'WasOff','','','','',2,'{\"route\":false}')")
                    c.execute("DELETE FROM app_settings WHERE key IN ('migrated_route_nodes_v1','route_config')")
            with server.HopServer(('127.0.0.1', 0), mig_db, 'pw-123456789012', 'https://pub.example.test', auto_seed_cn=False) as s_mig:
                with s_mig.connection() as c:
                    rc_after = load_route_config(c)
                    self.assertEqual(rc_after['node_ids'], [1])
                    self.assertEqual(len(rc_after['targets']), 93)

        # 4. Verify Agent ForwardEnrollRunner validates inputs, fetches script, strips ANSI, and reports back
        sys.path.insert(0, str(AGENT_DIR))
        import agent as agent_mod
        reported: list[tuple[str, dict]] = []
        fake_resp = io.BytesIO(b'#!/bin/sh\necho "ok"\n')
        fake_resp.status = 200  # type: ignore[attr-defined]
        fake_cm = unittest.mock.MagicMock()
        fake_cm.__enter__.return_value = fake_resp
        fake_opener = unittest.mock.MagicMock()
        fake_opener.open.return_value = fake_cm
        fake_proc = unittest.mock.MagicMock(returncode=0, stdout=b'\x1b[32m\xe2\x9c\x93\x1b[0m enrolled\n', stderr=b'')
        runner = agent_mod.ForwardEnrollRunner('http://127.0.0.1:9999', allow_loopback=True)
        self.assertFalse(runner.maybe_run('http://127.0.0.1:9999', 'tok', {'panel_url': 'ftp://bad', 'token': 'abcdefghijklmnop', 'trigger_at': 1}))
        self.assertFalse(runner.maybe_run('http://127.0.0.1:9999', 'tok', {'panel_url': 'http://127.0.0.1:9999/fl', 'token': 'bad;rm', 'trigger_at': 1}))
        with (
            patch('agent.urllib.request.build_opener', return_value=fake_opener),
            patch('agent.subprocess.run', return_value=fake_proc) as run_mock,
            patch('agent.post', side_effect=lambda u, p, b, token=None: reported.append((p, b))),
        ):
            runner._execute('http://127.0.0.1:9999', 'agent-secret', 'http://127.0.0.1:9999/fl', 'valid_enroll_token_123', 100)
        self.assertEqual(run_mock.call_count, 1)
        self.assertEqual(run_mock.call_args.args[0][1:], ['-s', '--', 'http://127.0.0.1:9999/fl', 'valid_enroll_token_123'])
        self.assertEqual(len(reported), 1)
        self.assertEqual(reported[0][0], '/api/agent/forward-enroll')
        self.assertTrue(reported[0][1]['ok'])
        self.assertIn('enrolled', reported[0][1]['detail'])
        self.assertNotIn('\x1b', reported[0][1]['detail'])

    def agent_post(self, path: str, body: dict, *, bearer: str = '') -> dict:
        """Send an unauthenticated or Bearer-authenticated agent JSON POST to self.srv."""
        hdrs = {'Content-Type': 'application/json'}
        if bearer:
            hdrs['Authorization'] = f'Bearer {bearer}'
        req = urllib.request.Request(
            f'http://127.0.0.1:{self.srv.server_port}{path}',
            data=json.dumps(body).encode('utf-8'),
            headers=hdrs,
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode('utf-8'))


if __name__ == '__main__':
    unittest.main()
