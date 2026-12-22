"""Unit and integration tests for sing-box IPv6/dual/NAT profiles, subscription rewriting, and batch ops."""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import http.client
import json
import os
import sqlite3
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
from hop.forwarding.qr import generate_qr_svg_data_url
from hop.forwarding.singbox import (
    normalize_public_host,
    rewrite_client_config_json,
    rewrite_share_uri,
    validate_singbox_profile_input,
)

BRIDGE_SECRET = 'singbox-test-bridge-secret-0123456789abcdef'


class MockSingBoxForwarder(ThreadingHTTPServer):
    """Stateful mock forwarder serving nodes, singbox users, exports, and 5-format subscriptions."""

    daemon_threads = True

    def __init__(self, fwd_db_path: Path) -> None:
        super().__init__(('127.0.0.1', 0), MockSingBoxForwarderHandler)
        self.lock = threading.Lock()
        self.fwd_db_path = fwd_db_path
        self.next_uid = 100
        self.nodes: dict[int, dict[str, Any]] = {
            10: {
                'id': 10,
                'name': 'DMIT-JP',
                'host': '198.51.100.10',
                'ssh_port': 22,
                'port_start': 30000,
                'port_end': 31000,
                'ipv6_address': '',
                'ipv6_entry': '',
                'status': 'online',
                'online': True,
            },
            20: {
                'id': 20,
                'name': 'ONLY-V4-HK',
                'host': '203.0.113.20',
                'ssh_port': 22,
                'port_start': 30000,
                'port_end': 31000,
                'ipv6_address': '',
                'ipv6_entry': '',
                'status': 'online',
                'online': True,
            },
            30: {
                'id': 30,
                'name': 'PURE-V6-DE',
                'host': '[2001:db8:30::1]',
                'ssh_port': 22,
                'port_start': 30000,
                'port_end': 31000,
                'ipv6_address': '2001:db8:30::1',
                'ipv6_entry': '',
                'status': 'online',
                'online': True,
            },
        }
        self.users: dict[int, dict[str, Any]] = {}
        self.sub_token = 'T' * 43
        self._init_sqlite()

    def _init_sqlite(self) -> None:
        self.fwd_db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.fwd_db_path) as conn:
            conn.executescript("""
                CREATE TABLE nodes (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    host TEXT NOT NULL,
                    ipv6_address TEXT NOT NULL DEFAULT '',
                    ipv6_entry TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE singbox_users (
                    id INTEGER PRIMARY KEY,
                    node_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    protocol TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    source TEXT NOT NULL DEFAULT 'managed',
                    status TEXT NOT NULL DEFAULT 'running',
                    quota_paused_at TEXT,
                    expires_at TEXT
                );
                CREATE TABLE subscriptions (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'collection',
                    token_hash BLOB NOT NULL
                );
                CREATE TABLE subscription_members (
                    subscription_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    node_id INTEGER NOT NULL,
                    protocol TEXT NOT NULL
                );
            """)
            for n in self.nodes.values():
                conn.execute(
                    'INSERT INTO nodes(id, name, host, ipv6_address, ipv6_entry) VALUES(?,?,?,?,?)',
                    (n['id'], n['name'], n['host'], n['ipv6_address'], n['ipv6_entry']),
                )
            tok_hash = hashlib.sha256(self.sub_token.encode('ascii')).digest()
            conn.execute(
                "INSERT INTO subscriptions(id, name, mode, token_hash) VALUES(1, '主力订阅', 'collection', ?)",
                (tok_hash,),
            )

    def sync_sqlite_members(self) -> None:
        with sqlite3.connect(self.fwd_db_path) as conn:
            conn.execute('DELETE FROM singbox_users')
            conn.execute('DELETE FROM subscription_members')
            for uid, u in sorted(self.users.items()):
                conn.execute(
                    'INSERT INTO singbox_users(id,node_id,name,protocol,port,enabled,source,status,quota_paused_at,expires_at) '
                    'VALUES(?,?,?,?,?,?,?,?,?,?)',
                    (
                        uid,
                        u['node_id'],
                        u['name'],
                        u['protocol'],
                        u['port'],
                        1 if u['enabled'] else 0,
                        u['source'],
                        u['status'],
                        u.get('quota_paused_at'),
                        u.get('expires_at'),
                    ),
                )
                if u['source'] == 'managed':
                    conn.execute(
                        'INSERT INTO subscription_members(subscription_id,user_id,node_id,protocol) VALUES(1,?,?,?)',
                        (uid, u['node_id'], u['protocol']),
                    )


class MockSingBoxForwarderHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt: str, *args: object) -> None:
        """Silence HTTP test logs."""

    def _reply_json(self, code: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(raw)

    def _reply_text(self, code: int, text: str, content_type: str = 'text/plain; charset=utf-8') -> None:
        raw = text.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Subscription-Userinfo', 'upload=100; download=200; total=107374182400')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(raw)

    def _render_mock_sub(self, fmt: str) -> tuple[str, int]:
        fwd = cast(MockSingBoxForwarder, self.server)
        now_utc = dt.datetime.now(dt.timezone.utc)
        active_users = []
        for uid, u in sorted(fwd.users.items()):
            if u['source'] != 'managed' or not u['enabled'] or u['status'] == 'error' or u.get('quota_paused_at'):
                continue
            exp = u.get('expires_at')
            if exp and not str(exp).startswith('0001-'):
                exp_dt = dt.datetime.fromisoformat(str(exp).replace('Z', '+00:00'))
                if exp_dt <= now_utc:
                    continue
            active_users.append(u)

        if fmt == 'clash':
            proxies = []
            names = []
            for u in active_users:
                node = fwd.nodes[u['node_id']]
                host = node['host'].strip('[]')
                pname = f"{u['name']} / {node['name']} / {u['protocol']}"
                names.append(pname)
                proxies.append({
                    'name': pname,
                    'type': 'vless',
                    'server': host,
                    'port': u['port'],
                    'uuid': '11111111-2222-3333-4444-555555555555',
                    'udp': True,
                })
            doc = {
                'mixed-port': 7890,
                'mode': 'rule',
                'proxies': proxies,
                'proxy-groups': [{'name': '订阅节点', 'type': 'select', 'proxies': names}],
                'rules': ['MATCH,订阅节点'],
            }
            return json.dumps(doc, ensure_ascii=False, indent=2), len(proxies)

        if fmt == 'loon':
            lines = []
            for u in active_users:
                node = fwd.nodes[u['node_id']]
                host = node['host'].strip('[]')
                h_fmt = f'[{host}]' if ':' in host else host
                pname = f"{u['name']} / {node['name']} / {u['protocol']}"
                lines.append(f'{pname} = VLESS,{h_fmt},{u["port"]},"uuid-1",transport=tcp,udp=true')
            return '\n'.join(lines) + '\n', len(lines)

        if fmt == 'qx':
            lines = []
            for u in active_users:
                node = fwd.nodes[u['node_id']]
                host = node['host'].strip('[]')
                hp = f'[{host}]:{u["port"]}' if ':' in host else f'{host}:{u["port"]}'
                pname = f"{u['name']} / {node['name']} / {u['protocol']}"
                lines.append(f'vless={hp}, password=uuid-1, udp-relay=true, tag={pname}')
            return '\n'.join(lines) + '\n', len(lines)

        # base64 / shadowrocket
        lines = ['ss:// placeholder@127.0.0.1:1#%E5%88%B0%E6%9C%9F%E6%8F%90%E7%A4%BA'.replace(' ', '')]
        for u in active_users:
            node = fwd.nodes[u['node_id']]
            host = node['host'].strip('[]')
            hp = f'[{host}]:{u["port"]}' if ':' in host else f'{host}:{u["port"]}'
            from urllib.parse import quote
            pname = quote(f"{u['name']} / {node['name']} / {u['protocol']}", safe='')
            lines.append(f'vless://11111111-2222-3333-4444-555555555555@{hp}?encryption=none&security=reality#{pname}')
        raw = '\n'.join(lines) + '\n'
        return base64.b64encode(raw.encode('utf-8')).decode('ascii'), len(lines)

    def handle_all(self) -> None:
        fwd = cast(MockSingBoxForwarder, self.server)
        length = int(self.headers.get('Content-Length') or '0')
        raw_body = self.rfile.read(length) if length > 0 else b''
        parsed = urlsplit(self.path)
        path = parsed.path

        if path == '/api/me' and self.command == 'GET':
            if 'hop_forwarder_session=valid_forwarder_tok' in (self.headers.get('Cookie') or ''):
                return self._reply_json(200, {'username': 'admin'})
            return self._reply_json(401, {'error': 'unauthorized'})

        if path == '/api/internal/nodes' and self.command == 'GET':
            with fwd.lock:
                return self._reply_json(200, {'nodes': list(fwd.nodes.values())})

        if path == '/api/nodes' and self.command == 'GET':
            with fwd.lock:
                return self._reply_json(200, list(fwd.nodes.values()))

        if path == '/api/singbox/users' and self.command == 'GET':
            with fwd.lock:
                out = []
                for uid, u in sorted(fwd.users.items()):
                    item = dict(u)
                    item['node_name'] = fwd.nodes[u['node_id']]['name']
                    out.append(item)
                return self._reply_json(200, out)

        if path == '/api/singbox/users' and self.command == 'POST':
            body = json.loads(raw_body.decode('utf-8'))
            # Forwarder rejects unknown keys if strict; assert Hop stripped extension fields!
            for forbidden in ('address_family', 'public_host', 'public_port'):
                if forbidden in body:
                    return self._reply_json(400, {'error': f'unexpected field {forbidden}'})
            with fwd.lock:
                fwd.next_uid += 1
                uid = fwd.next_uid
                now_iso = '2026-12-01T00:00:00Z'
                end_iso = '2026-12-31T00:00:00Z'
                u = {
                    'id': uid,
                    'node_id': int(body['node_id']),
                    'name': str(body['name']),
                    'protocol': str(body.get('protocol') or 'vless-reality'),
                    'port': int(body.get('port') or (30000 + uid)),
                    'enabled': True,
                    'source': 'managed',
                    'status': 'running',
                    'service_name': f'hop-forwarder-singbox-{uid}',
                    'config_path': f'/etc/hop-forwarder/singbox/{uid}/config.json',
                    'base_quota_bytes': int(body.get('quota_bytes') or 0),
                    'top_up_bytes': 0,
                    'used_in': 0,
                    'used_out': 0,
                    'period_started_at': now_iso,
                    'period_ends_at': end_iso,
                    'period_days': 30,
                    'expires_at': body.get('expires_at') or '0001-01-01T00:00:00Z',
                    'quota_paused_at': None,
                    'upload_limit_bps': int(body.get('upload_limit_mbps') or 0) * 1_000_000,
                    'download_limit_bps': int(body.get('download_limit_mbps') or 0) * 1_000_000,
                }
                fwd.users[uid] = u
                fwd.sync_sqlite_members()
                return self._reply_json(201, u)

        if path.startswith('/api/singbox/users/'):
            rest = path[len('/api/singbox/users/'):].split('/')
            uid = int(rest[0])
            sub = rest[1] if len(rest) > 1 else ''
            with fwd.lock:
                u = fwd.users.get(uid)
                if u is None:
                    return self._reply_json(404, {'error': 'not found'})
                if sub == '' and self.command == 'PUT':
                    body = json.loads(raw_body.decode('utf-8'))
                    for forbidden in ('address_family', 'public_host', 'public_port'):
                        if forbidden in body:
                            return self._reply_json(400, {'error': f'unexpected field {forbidden}'})
                    u['name'] = body['name']
                    u['base_quota_bytes'] = int(body['quota_bytes'])
                    u['top_up_bytes'] = 0
                    u['period_days'] = int(body['period_days'])
                    u['expires_at'] = body.get('expires_at') or '0001-01-01T00:00:00Z'
                    u['enabled'] = bool(body['enabled'])
                    fwd.sync_sqlite_members()
                    return self._reply_json(200, {'ok': True})
                if sub == '' and self.command == 'DELETE':
                    del fwd.users[uid]
                    fwd.sync_sqlite_members()
                    return self._reply_json(200, {'ok': True})
                if sub == 'export' and self.command == 'GET':
                    node = fwd.nodes[u['node_id']]
                    host = node['host'].strip('[]')
                    hp = f'[{host}]:{u["port"]}' if ':' in host else f'{host}:{u["port"]}'
                    link = f'vless://11111111-2222-3333-4444-555555555555@{hp}?encryption=none&security=reality&sni=www.apple.com#{u["name"]}'
                    cfg = {
                        'outbounds': [{
                            'type': 'vless',
                            'tag': 'proxy',
                            'server': host,
                            'server_port': u['port'],
                            'uuid': '11111111-2222-3333-4444-555555555555',
                        }],
                    }
                    fam = 'ipv6' if ':' in host else 'ipv4'
                    return self._reply_json(200, {
                        'protocol': u['protocol'],
                        'name': u['name'],
                        'port': u['port'],
                        'link': link,
                        'config': cfg,
                        'address_family': fam,
                        'available_families': [fam],
                        'qr_data_url': 'data:image/png;base64,ORIGINALPNG',
                    })
                if sub == 'expiry' and self.command == 'POST':
                    body = json.loads(raw_body.decode('utf-8'))
                    u['expires_at'] = body['expires_at']
                    u['enabled'] = True
                    u['status'] = 'running'
                    fwd.sync_sqlite_members()
                    return self._reply_json(200, {'ok': True})
                if sub == 'top-up' and self.command == 'POST':
                    body = json.loads(raw_body.decode('utf-8'))
                    u['top_up_bytes'] += int(body['bytes'])
                    u['quota_paused_at'] = None
                    u['enabled'] = True
                    u['status'] = 'running'
                    fwd.sync_sqlite_members()
                    return self._reply_json(200, {'ok': True})
                if sub == 'reduce' and self.command == 'POST':
                    body = json.loads(raw_body.decode('utf-8'))
                    dec = int(body['bytes'])
                    total = u['base_quota_bytes'] + u['top_up_bytes']
                    used = u['used_in'] + u['used_out']
                    if total == 0 or dec >= total or dec > total - used:
                        return self._reply_json(400, {'error': '扣减超出可用余额'})
                    if dec <= u['top_up_bytes']:
                        u['top_up_bytes'] -= dec
                    else:
                        rem = dec - u['top_up_bytes']
                        u['top_up_bytes'] = 0
                        u['base_quota_bytes'] -= rem
                    return self._reply_json(200, {'ok': True})
                if sub == 'reset' and self.command == 'POST':
                    u['used_in'] = 0
                    u['used_out'] = 0
                    u['quota_paused_at'] = None
                    return self._reply_json(200, {'ok': True})
                if sub in ('start', 'stop') and self.command == 'POST':
                    u['enabled'] = (sub == 'start')
                    u['status'] = 'running' if u['enabled'] else 'stopped'
                    fwd.sync_sqlite_members()
                    return self._reply_json(200, {'enabled': u['enabled']})

        if path == '/api/subscriptions/1/preview' and self.command == 'GET':
            fmt = (parse_qs(parsed.query).get('format') or ['base64'])[0]
            with fwd.lock:
                content, cnt = self._render_mock_sub(fmt)
            return self._reply_json(200, {
                'content': content,
                'content_type': 'application/yaml; charset=utf-8' if fmt == 'clash' else 'text/plain; charset=utf-8',
                'unsupported': [],
                'included_count': cnt,
            })

        if path == f'/sub/{fwd.sub_token}' and self.command == 'GET':
            fmt = (parse_qs(parsed.query).get('format') or ['base64'])[0]
            with fwd.lock:
                content, _ = self._render_mock_sub(fmt)
            ctype = 'application/yaml; charset=utf-8' if fmt == 'clash' else 'text/plain; charset=utf-8'
            return self._reply_text(200, content, content_type=ctype)

        self._reply_json(404, {'error': 'not found'})

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = handle_all


class SingBoxProfileUnitTests(unittest.TestCase):
    """Pure unit tests for IPv6/NAT validation, URI rewriting, and SVG QR generation."""

    def test_public_host_validation_matches_singbox_rules(self) -> None:
        self.assertEqual(normalize_public_host(''), ('', 'empty'))
        self.assertEqual(normalize_public_host('198.51.100.9'), ('198.51.100.9', 'ipv4'))
        self.assertEqual(normalize_public_host('[2001:0db8:0000::10]'), ('2001:db8::10', 'ipv6'))
        self.assertEqual(normalize_public_host('node.example.com.'), ('node.example.com', 'domain'))

        for bad in (
            'fe80::1',
            '[fe80::1234]',
            'fd00:1::5',
            'fc00::1',
            '::',
            '0.0.0.0',
            '127.0.0.1',
            '::1',
            '2001:db8::1:443',  # valid v6 literal is allowed; port-appended v4 is rejected below
        ):
            if bad == '2001:db8::1:443':
                self.assertEqual(normalize_public_host(bad)[1], 'ipv6')
                continue
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    normalize_public_host(bad, allow_loopback=False)

        for malformed in ('198.51.100.1:8443', 'https://example.com', 'bad host', 'a@b.com'):
            with self.subTest(malformed=malformed):
                with self.assertRaises(ValueError):
                    normalize_public_host(malformed, allow_loopback=True)

        with self.assertRaises(ValueError):
            validate_singbox_profile_input({'address_family': 'ipv6', 'public_host': '198.51.100.1'})
        with self.assertRaises(ValueError):
            validate_singbox_profile_input({'address_family': 'ipv4', 'public_host': '2001:db8::1'})

    def test_rewrite_all_protocol_uris_and_qr_svg(self) -> None:
        vless = 'vless://uuid-1@198.51.100.10:30001?encryption=none&security=reality&sni=www.apple.com#Alice'
        self.assertEqual(
            rewrite_share_uri(vless, '2001:db8::88', 44001),
            'vless://uuid-1@[2001:db8::88]:44001?encryption=none&security=reality&sni=www.apple.com#Alice',
        )

        ss = 'ss://2022-blake3-aes-256-gcm:secret%2Bkey%3D@198.51.100.10:8388#JP'
        rewritten_ss = rewrite_share_uri(ss, '2001:db8::99', 58388)
        self.assertIn('2022-blake3-aes-256-gcm:secret%2Bkey%3D@[2001:db8::99]:58388#JP', rewritten_ss)

        vmess_obj = {'v': '2', 'ps': 'VM节点', 'add': '198.51.100.10', 'port': '30002', 'id': 'u-1', 'aid': '0'}
        vmess_raw = 'vmess://' + base64.b64encode(json.dumps(vmess_obj).encode()).decode().rstrip('=')
        vmess_v6 = rewrite_share_uri(vmess_raw, '2001:db8::77', 40002, 'VM节点 [IPv6]')
        self.assertTrue(vmess_v6.startswith('vmess://'))
        b64_body = vmess_v6[8:] + '=' * ((4 - len(vmess_v6[8:]) % 4) % 4)
        decoded_vm = json.loads(base64.b64decode(b64_body).decode('utf-8'))
        self.assertEqual(decoded_vm['add'], '2001:db8::77')
        self.assertEqual(decoded_vm['port'], '40002')
        self.assertEqual(decoded_vm['ps'], 'VM节点 [IPv6]')

        cfg = rewrite_client_config_json(
            {'outbounds': [{'type': 'vless', 'server': '198.51.100.10', 'server_port': 30001}]},
            '[2001:db8::88]',
            44001,
        )
        self.assertEqual(cfg['outbounds'][0]['server'], '2001:db8::88')
        self.assertEqual(cfg['outbounds'][0]['server_port'], 44001)

        # Short URI (QR v3..v5) and Long URI > 300 bytes (QR v10+ multi-block interleaving & version info)
        for sample in (vless, vless + '&extra=' + ('a' * 320)):
            qr_url = generate_qr_svg_data_url(sample)
            self.assertTrue(qr_url.startswith('data:image/svg+xml;base64,'))
            svg_txt = base64.b64decode(qr_url.split(',', 1)[1]).decode('utf-8')
            self.assertIn('<svg ', svg_txt)
            self.assertIn('<path fill="#000000" d="M', svg_txt)


class SingBoxProxyIntegrationTests(unittest.TestCase):
    """End-to-end HTTP integration tests over HopServer + forwarder_proxy + SQLite."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.hop_db = root / 'hop.sqlite3'
        self.fwd_db = root / 'forwarder' / 'forwarder.db'

        self.fwd = MockSingBoxForwarder(self.fwd_db)
        self.fwd_thread = threading.Thread(target=self.fwd.serve_forever, args=(0.01,), daemon=True)
        self.fwd_thread.start()
        self.addCleanup(self.fwd.server_close)
        self.addCleanup(self.fwd.shutdown)

        bridge = ForwarderBridgeClient(
            base_url=f'http://127.0.0.1:{self.fwd.server_port}',
            secret=BRIDGE_SECRET,
            public_url='https://panel.example.test/fl',
        )
        self.app = server.HopServer(
            ('127.0.0.1', 0),
            self.hop_db,
            None,
            'https://status.example.test',
            admin_url='https://panel.example.test',
            auto_seed_cn=False,
            admin_username='admin',
            admin_password='StrongPassword!234',
            forwarder_bridge=bridge,
        )
        # Seed linked Hop probe telemetry giving DMIT-JP (forwarder_node_id=10) a live public IPv6!
        with self.app.connection() as c:
            c.execute(
                "INSERT INTO nodes(id,name,provider,location,specs,price,published,public_ipv4,public_ipv6) "
                "VALUES(1,'DMIT-JP','DMIT','JP','','',1,'198.51.100.10','2001:db8:10::88')"
            )
            c.execute(
                'INSERT INTO forwarder_node_links(monitor_node_id,forwarder_node_id,sync_name,linked_at) VALUES(1,10,1,1000)'
            )

        self.hop_thread = threading.Thread(target=self.app.serve_forever, args=(0.01,), daemon=True)
        self.hop_thread.start()
        self.addCleanup(self.app.server_close)
        self.addCleanup(self.app.shutdown)

    def _req(
        self,
        method: str,
        path: str,
        payload: Any = None,
        *,
        host: str = 'panel.example.test',
        cookie: str = 'hop_forwarder_session=valid_forwarder_tok',
    ) -> tuple[int, Any]:
        conn = http.client.HTTPConnection('127.0.0.1', self.app.server_port, timeout=10.0)
        try:
            headers = {'Host': host}
            if cookie:
                headers['Cookie'] = cookie
            body = None
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
                headers['Content-Type'] = 'application/json'
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            ctype = resp.getheader('Content-Type') or ''
            if 'application/json' in ctype:
                return resp.status, json.loads(raw.decode('utf-8'))
            return resp.status, raw.decode('utf-8')
        finally:
            conn.close()

    def test_ipv6_dual_nat_creation_export_and_five_subscription_formats(self) -> None:
        # 1. GET /fl/api/nodes merges Hop probe public_ipv6 onto DMIT-JP (id=10)
        st, nodes = self._req('GET', '/fl/api/nodes')
        self.assertEqual(st, 200)
        dmit = next(n for n in nodes if n['id'] == 10)
        self.assertEqual(dmit['resolved_ipv4'], '198.51.100.10')
        self.assertEqual(dmit['resolved_ipv6'], '2001:db8:10::88')

        # 2. Pure IPv4 node (id=20) rejects direct IPv6 node creation without custom public_host
        st_err, err_obj = self._req('POST', '/fl/api/singbox/users', {
            'node_id': 20,
            'name': 'HK-Fail-v6',
            'protocol': 'vless-reality',
            'port': 30100,
            'quota_bytes': 0,
            'address_family': 'ipv6',
        })
        self.assertEqual(st_err, 400)
        self.assertIn('IPv6', err_obj['error'])

        # 3. Create IPv6 node with NAT external port 45101 on DMIT-JP
        st_v6, u_v6 = self._req('POST', '/fl/api/singbox/users', {
            'node_id': 10,
            'name': 'JP-Direct-v6',
            'protocol': 'vless-reality',
            'port': 30101,
            'quota_bytes': 100 * 1024 ** 3,
            'address_family': 'ipv6',
            'public_host': '',
            'public_port': 45101,
        })
        self.assertEqual(st_v6, 201, u_v6)
        self.assertEqual(u_v6['address_family'], 'ipv6')
        self.assertEqual(u_v6['public_port'], 45101)

        # 4. Create Dual-stack node on DMIT-JP
        st_dual, u_dual = self._req('POST', '/fl/api/singbox/users', {
            'node_id': 10,
            'name': 'JP-Dual',
            'protocol': 'vless-reality',
            'port': 30102,
            'quota_bytes': 0,
            'address_family': 'dual',
        })
        self.assertEqual(st_dual, 201, u_dual)

        # 5. Export IPv6 NAT node defaults directly to @[2001:db8:10::88]:45101 + SVG QR, and supports switching to ipv4
        st_exp, exp_v6 = self._req('GET', f"/fl/api/singbox/users/{u_v6['id']}/export")
        self.assertEqual(st_exp, 200, exp_v6)
        self.assertEqual(exp_v6['address_family'], 'ipv6')
        self.assertEqual(exp_v6['available_families'], ['ipv4', 'ipv6'])
        self.assertIn('@[2001:db8:10::88]:45101?', exp_v6['link'])
        self.assertEqual(exp_v6['config']['outbounds'][0]['server'], '2001:db8:10::88')
        self.assertEqual(exp_v6['config']['outbounds'][0]['server_port'], 45101)
        self.assertTrue(exp_v6['qr_data_url'].startswith('data:image/svg+xml;base64,'))

        st_exp4, exp_v4 = self._req('GET', f"/fl/api/singbox/users/{u_v6['id']}/export?address_family=ipv4")
        self.assertEqual(st_exp4, 200)
        self.assertEqual(exp_v4['address_family'], 'ipv4')
        self.assertIn('@198.51.100.10:45101?', exp_v4['link'])

        # 6. Verify subscription preview & public /sub/{token} across all 5 formats!
        st_prev, prev_clash = self._req('GET', '/fl/api/subscriptions/1/preview?format=clash')
        self.assertEqual(st_prev, 200)
        # 2 users, 1 is dual -> 3 proxies total!
        self.assertEqual(prev_clash['included_count'], 3)
        clash_doc = json.loads(prev_clash['content'])
        by_pname = {p['name']: p for p in clash_doc['proxies']}
        self.assertEqual(by_pname['JP-Direct-v6 / DMIT-JP / vless-reality']['server'], '2001:db8:10::88')
        self.assertEqual(by_pname['JP-Direct-v6 / DMIT-JP / vless-reality']['port'], 45101)
        self.assertEqual(by_pname['JP-Dual / DMIT-JP / vless-reality']['server'], '198.51.100.10')
        self.assertEqual(by_pname['JP-Dual / DMIT-JP / vless-reality [IPv6]']['server'], '2001:db8:10::88')
        self.assertIn('JP-Dual / DMIT-JP / vless-reality [IPv6]', clash_doc['proxy-groups'][0]['proxies'])

        # Public /sub/{token} for base64, loon, and qx
        st_b64, raw_b64 = self._req('GET', f'/sub/{self.fwd.sub_token}?format=base64', cookie='')
        self.assertEqual(st_b64, 200)
        b64_lines = base64.b64decode(raw_b64).decode('utf-8').splitlines()
        self.assertEqual(len(b64_lines), 4)  # 1 info placeholder + 1 v6 + 2 dual
        self.assertTrue(any('@[2001:db8:10::88]:45101?' in ln for ln in b64_lines))
        self.assertTrue(any('@198.51.100.10:30102?' in ln for ln in b64_lines))
        self.assertTrue(any('@[2001:db8:10::88]:30102?' in ln for ln in b64_lines))

        st_loon, raw_loon = self._req('GET', f'/sub/{self.fwd.sub_token}?format=loon', cookie='')
        self.assertEqual(st_loon, 200)
        self.assertIn('VLESS,[2001:db8:10::88],45101,', raw_loon)
        self.assertIn('JP-Dual / DMIT-JP / vless-reality [IPv6] = VLESS,[2001:db8:10::88],30102,', raw_loon)

        st_qx, raw_qx = self._req('GET', f'/sub/{self.fwd.sub_token}?format=qx', cookie='')
        self.assertEqual(st_qx, 200)
        self.assertIn('vless=[2001:db8:10::88]:45101,', raw_qx)
        self.assertIn('tag=JP-Dual / DMIT-JP / vless-reality [IPv6]', raw_qx)

    def test_batch_operations_expiry_quota_and_delete(self) -> None:
        # Unauthenticated batch call must be rejected with 401
        st_unauth, _ = self._req('POST', '/fl/api/hop-singbox/batch', {'user_ids': [1], 'action': 'delete'}, cookie='')
        self.assertEqual(st_unauth, 401)

        future_base = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=10)).replace(microsecond=0)
        past_expired = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=5)).replace(microsecond=0)

        _, u1 = self._req('POST', '/fl/api/singbox/users', {
            'node_id': 10,
            'name': 'Batch-Active',
            'protocol': 'ss2022',
            'quota_bytes': 100 * 1024 ** 3,
            'expires_at': future_base.isoformat().replace('+00:00', 'Z'),
            'address_family': 'ipv6',
        })
        _, u2 = self._req('POST', '/fl/api/singbox/users', {
            'node_id': 20,
            'name': 'Batch-Expired',
            'protocol': 'anytls',
            'quota_bytes': 200 * 1024 ** 3,
            'expires_at': past_expired.isoformat().replace('+00:00', 'Z'),
            'address_family': 'ipv4',
        })
        _, u3 = self._req('POST', '/fl/api/singbox/users', {
            'node_id': 30,
            'name': 'Batch-Unlimited-Perm',
            'protocol': 'hysteria2',
            'quota_bytes': 0,
            'address_family': 'ipv6',
        })
        self.fwd.users[u2['id']]['enabled'] = False
        self.fwd.users[u2['id']]['status'] = 'expired'
        ids = [u1['id'], u2['id'], u3['id']]

        # 1. Batch extend_expiry +30 days (u1 adds 30d to future_base, u2 adds 30d from now & restarts, u3 permanent skipped)
        st_ext, res_ext = self._req('POST', '/fl/api/hop-singbox/batch', {
            'user_ids': ids,
            'action': 'extend_expiry',
            'days_delta': 30,
        })
        self.assertEqual(st_ext, 200, res_ext)
        self.assertEqual(res_ext['succeeded_count'], 2)
        self.assertEqual(res_ext['skipped_count'], 1)
        u1_exp = dt.datetime.fromisoformat(self.fwd.users[u1['id']]['expires_at'].replace('Z', '+00:00'))
        self.assertAlmostEqual((u1_exp - future_base).total_seconds(), 30 * 86400, delta=5)
        self.assertTrue(self.fwd.users[u2['id']]['enabled'])

        # 2. Batch top_up +50 GB (u1 & u2 topped up, u3 unlimited skipped)
        gb50 = 50 * 1024 ** 3
        st_top, res_top = self._req('POST', '/fl/api/hop-singbox/batch', {
            'user_ids': ids,
            'action': 'top_up',
            'bytes': gb50,
        })
        self.assertEqual(st_top, 200)
        self.assertEqual(res_top['succeeded_count'], 2)
        self.assertEqual(res_top['skipped_count'], 1)
        self.assertEqual(self.fwd.users[u1['id']]['top_up_bytes'], gb50)

        # 3. Batch reduce_quota -20 GB
        gb20 = 20 * 1024 ** 3
        st_red, res_red = self._req('POST', '/fl/api/hop-singbox/batch', {
            'user_ids': ids,
            'action': 'reduce_quota',
            'bytes': gb20,
        })
        self.assertEqual(st_red, 200)
        self.assertEqual(res_red['succeeded_count'], 2)
        self.assertEqual(self.fwd.users[u1['id']]['top_up_bytes'], 30 * 1024 ** 3)

        # 4. Batch delete across all 3 nodes concurrently and verify profile cleanup
        st_del, res_del = self._req('POST', '/fl/api/hop-singbox/batch', {
            'user_ids': ids,
            'action': 'delete',
        })
        self.assertEqual(st_del, 200)
        self.assertEqual(res_del['succeeded_count'], 3)
        self.assertEqual(len(self.fwd.users), 0)
        with self.app.connection() as c:
            rem = c.execute('SELECT count(*) FROM singbox_user_profiles').fetchone()[0]
            self.assertEqual(rem, 0)


if __name__ == '__main__':
    unittest.main()
