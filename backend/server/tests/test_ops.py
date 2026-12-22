#!/usr/bin/env python3
"""Unit and end-to-end tests for alerting, batch node ops, agent version checks, and backups."""

from __future__ import annotations

from contextlib import closing
import datetime as dt
import gzip
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from threading import Thread
import time
import unittest
import urllib.error
import urllib.request

from hop.monitoring.alerts import (
    DEFAULT_ALERT_CONFIG,
    evaluate_periodic_alerts,
    is_free_node_price,
    load_alert_config,
    mask_secret,
    redact_alert_config,
    validate_alert_config,
    validate_webhook_url,
)
from hop.backups import (
    BACKUP_NAME_RE,
    backups_dir_for,
    create_local_backup,
    ensure_backup_disk_space,
    maybe_run_scheduled_backup,
)
from hop.accounts import digest
from hop.server import HopServer


class _MockSinkServer(ThreadingHTTPServer):
    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []

        class SinkHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_POST(self_h):
                length = int(self_h.headers.get('Content-Length') or '0')
                raw = self_h.rfile.read(length)
                self_h.server.requests.append({  # type: ignore[attr-defined]
                    'path': self_h.path,
                    'headers': {k.lower(): v for k, v in self_h.headers.items()},
                    'raw': raw,
                    'json': json.loads(raw.decode('utf-8')),
                })
                self_h.send_response(200)
                self_h.send_header('Content-Type', 'application/json')
                body = b'{"ok":true}'
                self_h.send_header('Content-Length', str(len(body)))
                self_h.end_headers()
                self_h.wfile.write(body)

        super().__init__(('127.0.0.1', 0), SinkHandler)


def _req(
    base_url: str,
    path: str,
    *,
    method: str = 'GET',
    body: dict | None = None,
    cookie: str = '',
    token: str = '',
) -> tuple[int, dict[str, str], bytes]:
    headers: dict[str, str] = {}
    data: bytes | None = None
    if body is not None:
        data = json.dumps(body).encode('utf-8')
        headers['Content-Type'] = 'application/json'
        headers['Origin'] = base_url
    if cookie:
        headers['Cookie'] = cookie
    if token:
        headers['Authorization'] = f'Bearer {token}'
    req = urllib.request.Request(base_url + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()


def wait_for_latency_purge(srv) -> bool:
    """Whether the background clean-up finished the queued deletions in time."""
    srv.wake_latency_purge()
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        with srv.connection() as c:
            if not c.execute('SELECT 1 FROM latency_purge_queue LIMIT 1').fetchone():
                return True
        time.sleep(0.015)
    return False


class OpsFeaturesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / 'hop.sqlite3'
        self.sink = _MockSinkServer()
        self.sink_thread = Thread(target=self.sink.serve_forever, args=(0.01,), daemon=True)
        self.sink_thread.start()
        self.sink_url = f'http://127.0.0.1:{self.sink.server_port}'
        self.srv = HopServer(
            ('127.0.0.1', 0),
            self.db_path,
            None,
            'http://127.0.0.1',
            auto_seed_cn=False,
            admin_username='admin',
            admin_password='TestPassword123!',
            telegram_api_base=self.sink_url,
        )
        self.base_url = f'http://127.0.0.1:{self.srv.server_port}'
        self.srv.public_url = self.base_url
        self.srv.alert_dispatcher.public_url = self.base_url
        self.srv_thread = Thread(target=self.srv.serve_forever, args=(0.01,), daemon=True)
        self.srv_thread.start()
        code, headers, _ = _req(
            self.base_url,
            '/api/admin/session',
            method='POST',
            body={'username': 'admin', 'password': 'TestPassword123!'},
        )
        self.assertEqual(code, 200)
        self.cookie = headers['set-cookie'].split(';', 1)[0]

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.srv_thread.join(timeout=2)
        self.sink.shutdown()
        self.sink.server_close()
        self.sink_thread.join(timeout=2)
        self.tmp.cleanup()

    def _create_enrolled_node(
        self,
        name: str,
        *,
        version: str = '2.8.0',
        last_seen_offset: int | None = 0,
        expires_at: str = '',
        auto_renew: bool = False,
        price: str = '$3 / 月',
        pub_v4: str = '203.0.113.10',
    ) -> tuple[int, str]:
        code, _, raw = _req(
            self.base_url,
            '/api/admin/nodes',
            method='POST',
            cookie=self.cookie,
            body={'name': name, 'location': 'Tokyo', 'provider': 'TestCloud', 'price': price, 'expires_at': expires_at, 'auto_renew': auto_renew},
        )
        self.assertEqual(code, 201)
        nid = json.loads(raw)['id']
        tok = f'tok_{nid}_' + ('a' * (43 - len(f'tok_{nid}_')))
        with self.srv.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            seen = None if last_seen_offset is None else int(time.time()) + last_seen_offset
            c.execute(
                'UPDATE nodes SET agent_hash=?, agent_version=?, last_seen=?, public_ipv4=? WHERE id=?',
                (digest(tok), version, seen, pub_v4, nid),
            )
        return nid, tok

    def test_alert_validation_redaction_and_test_delivery(self) -> None:
        with self.assertRaises(ValueError):
            validate_webhook_url('http://127.0.0.1:9000/hook', allow_loopback=False)
        with self.assertRaises(ValueError):
            validate_webhook_url('https://10.0.0.8/hook', allow_loopback=False)
        with self.assertRaises(ValueError):
            validate_alert_config({'telegram': {'bot_token': 'bad-token'}}, DEFAULT_ALERT_CONFIG, allow_loopback=True)

        self.assertEqual(mask_secret('100000001:AAExampleUnitTestTokenPlaceholder0099'), '1000...0099')

        bot_tok = '123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi'
        wh_secret = 'wh_secret_key_987654'
        code, _, raw = _req(
            self.base_url,
            '/api/admin/alerts',
            method='POST',
            cookie=self.cookie,
            body={
                'enabled': True,
                'telegram': {'enabled': True, 'bot_token': bot_tok, 'chat_id': '100010001'},
                'webhook': {'enabled': True, 'url': f'{self.sink_url}/wh', 'secret': wh_secret},
                'rules': {'node_offline': True, 'expiry': True, 'block': True, 'route': True},
                'offline_grace_sec': 60,
                'expiry_days': 7,
                'cooldown_sec': 60,
            },
        )
        self.assertEqual(code, 200)
        saved = json.loads(raw)['config']
        self.assertTrue(saved['telegram']['bot_token_configured'])
        self.assertNotIn(bot_tok, raw.decode('utf-8'))
        self.assertNotIn(wh_secret, raw.decode('utf-8'))

        # Omitted token keeps existing secret intact.
        code, _, raw2 = _req(
            self.base_url,
            '/api/admin/alerts',
            method='POST',
            cookie=self.cookie,
            body={'telegram': {'enabled': True, 'chat_id': '-100123456789'}},
        )
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(raw2)['config']['telegram']['bot_token_configured'])

        code, _, raw_test = _req(
            self.base_url,
            '/api/admin/alerts/test',
            method='POST',
            cookie=self.cookie,
            body={'telegram': {'chat_id': '100010001'}},
        )
        self.assertEqual(code, 200)
        res_test = json.loads(raw_test)
        self.assertTrue(res_test['ok'])
        self.assertEqual(len(self.sink.requests), 2)

        tg_req = next(r for r in self.sink.requests if str(r['path']).startswith('/bot'))
        self.assertEqual(tg_req['path'], f'/bot{bot_tok}/sendMessage')
        self.assertEqual(tg_req['json']['chat_id'], '100010001')  # type: ignore[index]
        self.assertEqual(tg_req['json']['parse_mode'], 'HTML')  # type: ignore[index]

        wh_req = next(r for r in self.sink.requests if r['path'] == '/wh')
        expected_sig = 'sha256=' + hmac.new(wh_secret.encode('utf-8'), wh_req['raw'], hashlib.sha256).hexdigest()  # type: ignore[arg-type]
        self.assertEqual(wh_req['headers']['x-hop-signature'], expected_sig)  # type: ignore[index]
        self.assertEqual(wh_req['json']['event'], 'test')  # type: ignore[index]

        with self.srv.connection() as c:
            cfg = load_alert_config(c)
            redacted = redact_alert_config(cfg)
            self.assertEqual(redacted['telegram']['chat_id'], '-100123456789')  # type: ignore[index]

    def test_periodic_block_and_route_alert_state_machines(self) -> None:
        bot_tok = '123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi'
        code, _, _ = _req(
            self.base_url,
            '/api/admin/alerts',
            method='POST',
            cookie=self.cookie,
            body={
                'enabled': True,
                'telegram': {'enabled': True, 'bot_token': bot_tok, 'chat_id': '100010001'},
                'offline_grace_sec': 120,
                'expiry_days': 7,
                'cooldown_sec': 300,
            },
        )
        self.assertEqual(code, 200)

        for free_val in ('免费', 'free', 'FREE', '0', '$0 / 月', '¥0/年', '免费 / 月'):
            self.assertTrue(is_free_node_price(free_val), free_val)
        for paid_val in ('', '$3 / 月', '¥0.5 / 月', '€8.17 / 月'):
            self.assertFalse(is_free_node_price(paid_val), paid_val)

        today = dt.date(2026, 12, 10)
        exp_7d = (today + dt.timedelta(days=7)).isoformat()
        nid_off, tok_off = self._create_enrolled_node('Alpha-JP<script>', last_seen_offset=0, expires_at=exp_7d, auto_renew=False, price='$3 / 月')
        nid_auto, _ = self._create_enrolled_node('Beta-AutoRenew', last_seen_offset=0, expires_at=exp_7d, auto_renew=True, price='$5 / 月')
        self._create_enrolled_node('Gamma-Free', last_seen_offset=0, expires_at=exp_7d, auto_renew=False, price='免费')
        self._create_enrolled_node('Delta-Zero', last_seen_offset=0, expires_at=exp_7d, auto_renew=False, price='$0 / 月')

        now = int(time.time())
        started_old = now - 600
        # Step 1: all non-free nodes (including auto-renew) receive expiry reminders once per day; free nodes are excluded.
        with self.srv.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            q1 = evaluate_periodic_alerts(c, self.srv.alert_dispatcher, online_seconds=95, server_started_at=started_old, now=now, today=today)
        self.assertEqual(q1['expiry'], 2)
        self.assertEqual(q1['offline'], 0)

        # Same-day repeat check does not resend expiry reminder.
        with self.srv.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            q2 = evaluate_periodic_alerts(c, self.srv.alert_dispatcher, online_seconds=95, server_started_at=started_old, now=now + 30, today=today)
        self.assertEqual(q2['expiry'], 0)

        # Step 2: simulate offline debounce (first pending, second alerted).
        with self.srv.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            c.execute('UPDATE nodes SET last_seen=? WHERE id=?', (now - 130, nid_off))
            q3 = evaluate_periodic_alerts(c, self.srv.alert_dispatcher, online_seconds=95, server_started_at=started_old, now=now + 10, today=today)
            q4 = evaluate_periodic_alerts(c, self.srv.alert_dispatcher, online_seconds=95, server_started_at=started_old, now=now + 70, today=today)
        self.assertEqual(q3['offline'], 0)
        self.assertEqual(q4['offline'], 1)

        # Step 3: node recovers -> emits recovery alert.
        with self.srv.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            c.execute('UPDATE nodes SET last_seen=? WHERE id=?', (now + 120, nid_off))
            q5 = evaluate_periodic_alerts(c, self.srv.alert_dispatcher, online_seconds=95, server_started_at=started_old, now=now + 125, today=today)
        self.assertEqual(q5['recovery'], 1)

        # Step 4: block check transition -> alerts on tcp_blocked, skips duplicate, recovers on none.
        bad_payload = {'families': [{'family': 4, 'targets': [{'name': '成都电信', 'ip': '1.2.3.4', 'port': 80, 'icmp_loss': 0, 'tcp_ok': 0, 'tcp_total': 4}]}]}
        good_payload = {'families': [{'family': 4, 'targets': [{'name': '成都电信', 'ip': '1.2.3.4', 'port': 80, 'icmp_loss': 0, 'tcp_ok': 4, 'tcp_total': 4}]}]}
        self.assertEqual(_req(self.base_url, '/api/agent/block-check', method='POST', token=tok_off, body=bad_payload)[0], 200)
        self.assertEqual(_req(self.base_url, '/api/agent/block-check', method='POST', token=tok_off, body=bad_payload)[0], 200)
        self.assertEqual(_req(self.base_url, '/api/agent/block-check', method='POST', token=tok_off, body=good_payload)[0], 200)

        # Step 5: route degradation aggregated batch alert.
        with self.srv.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            tid = c.execute(
                "INSERT INTO observation_targets(name,category,region,carrier,host,port,trace_enabled,enabled,protocol,interval_sec,sort_order,created_at) "
                "VALUES('四川电信','cn','四川','电信','198.51.100.1',443,1,1,'tcp',60,1,?) RETURNING id",
                (now,),
            ).fetchone()[0]
        r1 = {
            'latencies': [],
            'traces': [{'target_id': tid, 'direction': 'return', 'protocol': 'tcp', 'family': 'ipv4', 'measured_at': now, 'route_label': '电信 CN2 GIA', 'hops': [{'hop': 1, 'ip': '198.51.100.1', 'asn': 4809, 'org': 'CN2', 'rtt_ms': 10.0}]}],
        }
        r2 = {
            'latencies': [],
            'traces': [{'target_id': tid, 'direction': 'return', 'protocol': 'tcp', 'family': 'ipv4', 'measured_at': now + 60, 'route_label': '电信 163', 'hops': [{'hop': 1, 'ip': '198.51.100.2', 'asn': 4134, 'org': '163', 'rtt_ms': 90.0}]}],
        }
        self.assertEqual(_req(self.base_url, '/api/agent/observations', method='POST', token=tok_off, body=r1)[0], 200)
        self.assertEqual(_req(self.base_url, '/api/agent/observations', method='POST', token=tok_off, body=r2)[0], 200)

        self.srv.alert_dispatcher.flush(timeout=5.0)
        # Expected Telegram messages: 2 expiry (Alpha + Beta-AutoRenew, excluding Gamma-Free & Delta-Zero) + 1 offline + 1 recovery + 1 block_alert + 1 block_recovery + 1 route_degrade = 7
        texts = [r['json']['text'] for r in self.sink.requests]  # type: ignore[index]
        titles = [t.splitlines()[0] for t in texts]
        self.assertEqual(len(titles), 7, titles)
        self.assertTrue(any('机器即将到期' in t and '&lt;script&gt;' in t for t in titles))
        self.assertTrue(any('Beta-AutoRenew' in t and '已开启自动续费' in t for t in texts))
        self.assertFalse(any('Gamma-Free' in t or 'Delta-Zero' in t for t in texts))
        self.assertTrue(any('机器掉线告警' in t for t in titles))
        self.assertTrue(any('机器恢复上线' in t for t in titles))
        self.assertTrue(any('封锁检测异常' in t for t in titles))
        self.assertTrue(any('封锁检测恢复正常' in t for t in titles))
        self.assertTrue(any('路由劣化告警' in t for t in titles))

    def test_batch_operations_and_version_check(self) -> None:
        latest = self.srv.latest_agent_version
        self.assertRegex(latest, r'^\d+\.\d+\.\d+$')
        n1, _ = self._create_enrolled_node('Node-Old', version='2.7.0', last_seen_offset=0, pub_v4='203.0.113.11')
        n2, _ = self._create_enrolled_node('Node-Curr', version=latest, last_seen_offset=0, pub_v4='203.0.113.12')
        n3, _ = self._create_enrolled_node('Node-Pending', version=latest, last_seen_offset=None, pub_v4='')

        # Batch group update
        code, _, raw_grp = _req(
            self.base_url,
            '/api/admin/nodes/batch',
            method='POST',
            cookie=self.cookie,
            body={'node_ids': [n1, n2], 'action': 'group', 'group_name': '测试集群'},
        )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw_grp)['updated'], 2)

        # Batch publish skips pending node n3 without heartbeat
        code, _, raw_pub = _req(
            self.base_url,
            '/api/admin/nodes/batch',
            method='POST',
            cookie=self.cookie,
            body={'node_ids': [n1, n2, n3], 'action': 'publish'},
        )
        self.assertEqual(code, 200)
        pub_res = json.loads(raw_pub)
        self.assertEqual(pub_res['updated'], 2)
        self.assertEqual(pub_res['skipped'], 1)

        # Verify /api/admin/nodes exposes version checks without leaking public IPs.
        code, _, admin_raw = _req(self.base_url, '/api/admin/nodes', cookie=self.cookie)
        self.assertEqual(code, 200)
        self.assertNotIn('public_ipv4', admin_raw.decode('utf-8'))
        self.assertNotIn('203.0.113.', admin_raw.decode('utf-8'))
        admin_data = json.loads(admin_raw)
        self.assertEqual(admin_data['latest_agent_version'], latest)
        by_id = {n['id']: n for n in admin_data['nodes']}
        self.assertTrue(by_id[n1]['agent_outdated'])
        self.assertFalse(by_id[n2]['agent_outdated'])
        self.assertEqual(by_id[n1]['group_name'], '测试集群')

        code, _, pub_nodes_raw = _req(self.base_url, '/api/nodes')
        self.assertEqual(code, 200)
        pub_nodes = json.loads(pub_nodes_raw)['nodes']
        self.assertEqual(len(pub_nodes), 2)
        for pn in pub_nodes:
            self.assertNotIn('public_ipv4', pn)
            self.assertNotIn('public_ipv6', pn)

        # Batch unpublish
        code, _, raw_unpub = _req(
            self.base_url,
            '/api/admin/nodes/batch',
            method='POST',
            cookie=self.cookie,
            body={'node_ids': [n1, n2], 'action': 'unpublish'},
        )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw_unpub)['updated'], 2)

    def test_backups_exports_and_rotation(self) -> None:
        self._create_enrolled_node('Backup-Target', version='2.8.0', last_seen_offset=0)
        _req(
            self.base_url,
            '/api/admin/alerts',
            method='POST',
            cookie=self.cookie,
            body={'telegram': {'bot_token': '987654321:secretsecretsecretsecretsecret1234', 'chat_id': '10001'}},
        )

        # Create local backup & test retention rotation
        bdir = backups_dir_for(self.db_path)
        for idx in range(5):
            created = create_local_backup(self.db_path, bdir, compress=True, retention_count=3, now=1700000000 + idx * 10)
            self.assertRegex(str(created['name']), BACKUP_NAME_RE)
        code, _, list_raw = _req(self.base_url, '/api/admin/backups', cookie=self.cookie)
        self.assertEqual(code, 200)
        b_list = json.loads(list_raw)['backups']
        self.assertEqual(len(b_list), 3)

        # Download one stored local backup and verify SQLite integrity
        dl_name = b_list[0]['name']
        code, hdrs, gz_bytes = _req(self.base_url, f'/api/admin/backups/download/{dl_name}', cookie=self.cookie)
        self.assertEqual(code, 200)
        self.assertIn('attachment;', hdrs['content-disposition'])
        raw_sqlite = gzip.decompress(gz_bytes)
        check_path = Path(self.tmp.name) / 'restored.sqlite3'
        check_path.write_bytes(raw_sqlite)
        with closing(sqlite3.connect(str(check_path))) as rc:
            self.assertEqual(rc.execute('PRAGMA quick_check').fetchone(), ('ok',))
            names = [r[0] for r in rc.execute('SELECT name FROM nodes').fetchall()]
            self.assertIn('Backup-Target', names)

        # Reject path traversal on download & delete
        self.assertEqual(_req(self.base_url, '/api/admin/backups/download/..%2Fhop.sqlite3', cookie=self.cookie)[0], 404)
        self.assertEqual(_req(self.base_url, '/api/admin/backups/delete', method='POST', cookie=self.cookie, body={'name': '../hop.sqlite3'})[0], 404)

        # Delete legitimate snapshot
        code, _, del_raw = _req(self.base_url, '/api/admin/backups/delete', method='POST', cookie=self.cookie, body={'name': dl_name})
        self.assertEqual(code, 200)
        self.assertEqual(len(json.loads(del_raw)['backups']), 2)

        # Export SQLite raw & gzip endpoints
        code, _, raw_db_bytes = _req(self.base_url, '/api/admin/backups/export-db?format=raw', cookie=self.cookie)
        self.assertEqual(code, 200)
        self.assertTrue(raw_db_bytes.startswith(b'SQLite format 3\x00'))

        # Export JSON config & verify secrets redacted
        code, _, cfg_bytes = _req(self.base_url, '/api/admin/backups/export-config', cookie=self.cookie)
        self.assertEqual(code, 200)
        cfg_txt = cfg_bytes.decode('utf-8')
        self.assertNotIn('secretsecretsecret', cfg_txt)
        cfg_json = json.loads(cfg_txt)
        self.assertEqual(cfg_json['nodes'][0]['name'], 'Backup-Target')

        # Dynamic site branding API updates /api/nodes immediately
        code_b0, _, raw_b0 = _req(self.base_url, '/api/admin/branding', cookie=self.cookie)
        self.assertEqual(code_b0, 200)
        self.assertEqual(json.loads(raw_b0)['branding']['deck_title'], '实时脉冲')
        code_b1, _, raw_b1 = _req(
            self.base_url,
            '/api/admin/branding',
            method='POST',
            cookie=self.cookie,
            body={'site_name': '测试观测站', 'deck_enabled': True, 'deck_title': '站点公告', 'deck_tag1': '全球节点', 'deck_tag2': '延迟监控', 'deck_bubble': '实时更新'},
        )
        self.assertEqual(code_b1, 200)
        self.assertEqual(json.loads(raw_b1)['branding']['site_name'], '测试观测站')
        _, _, pub_after_brand = _req(self.base_url, '/api/nodes')
        self.assertEqual(json.loads(pub_after_brand)['site']['site_name'], '测试观测站')
        self.assertEqual(json.loads(pub_after_brand)['site']['deck_tag1'], '全球节点')

        # Auto-backup runner respects interval and runs once when due
        ran1 = maybe_run_scheduled_backup(self.db_path, self.srv.connection, now=1800000000)
        self.assertIsNotNone(ran1)
        ran2 = maybe_run_scheduled_backup(self.db_path, self.srv.connection, now=1800000100)
        self.assertIsNone(ran2)

        # Built-in forwarder database alongside Hop DB is snapshotted and rotated independently
        fwd_dir = self.db_path.parent / 'forwarder'
        fwd_dir.mkdir(parents=True, exist_ok=True)
        fwd_db = fwd_dir / 'forwarder.db'
        with closing(sqlite3.connect(str(fwd_db))) as fc:
            fc.execute('CREATE TABLE routes (id INTEGER PRIMARY KEY, name TEXT)')
            fc.execute("INSERT INTO routes(name) VALUES ('HK-Relay')")
            fc.commit()
        for idx in range(3):
            dual = create_local_backup(self.db_path, bdir, compress=True, retention_count=2, now=1850000000 + idx * 10)
            self.assertIn('forwarder_backup', dual)
            self.assertRegex(str(dual['forwarder_backup']), BACKUP_NAME_RE)
        code, _, dual_list_raw = _req(self.base_url, '/api/admin/backups', cookie=self.cookie)
        self.assertEqual(code, 200)
        dual_list = json.loads(dual_list_raw)['backups']
        primary_snaps = [b for b in dual_list if not b['name'].startswith('hop-forwarder-backup-')]
        forwarder_snaps = [b for b in dual_list if b['name'].startswith('hop-forwarder-backup-')]
        self.assertEqual(len(primary_snaps), 2)
        self.assertEqual(len(forwarder_snaps), 2)
        fwd_dl_name = forwarder_snaps[0]['name']
        code, _, fwd_gz = _req(self.base_url, f'/api/admin/backups/download/{fwd_dl_name}', cookie=self.cookie)
        self.assertEqual(code, 200)
        fwd_restored = Path(self.tmp.name) / 'fwd_restored.sqlite3'
        fwd_restored.write_bytes(gzip.decompress(fwd_gz))
        with closing(sqlite3.connect(str(fwd_restored))) as frc:
            self.assertEqual(frc.execute('PRAGMA quick_check').fetchone(), ('ok',))
            self.assertEqual(frc.execute('SELECT name FROM routes').fetchone(), ('HK-Relay',))

        # Disk headroom guard refuses snapshot when free space falls below reserve
        with self.assertRaises(OSError) as disk_err:
            ensure_backup_disk_space(bdir, self.db_path, min_free_bytes=10**16)
        self.assertIn('磁盘可用空间不足', str(disk_err.exception))

    def test_etag_304_order_independent_cache_and_audit_snapshots(self) -> None:
        n1, _ = self._create_enrolled_node('Node-Alpha', version='2.8.0', last_seen_offset=0)
        n2, _ = self._create_enrolled_node('Node-Beta', version='2.8.0', last_seen_offset=0)
        _req(self.base_url, '/api/admin/nodes/batch', method='POST', cookie=self.cookie, body={'node_ids': [n1, n2], 'action': 'publish'})
        # Reverse manual sort order ([n2, n1]) vs DB primary key order ([n1, n2])
        code, _, _ = _req(
            self.base_url,
            '/api/admin/nodes/sort',
            method='POST',
            cookie=self.cookie,
            body={'mode': 'manual', 'order': [n2, n1]},
        )
        self.assertEqual(code, 200)

        # Warmup populates cache using ORDER BY id ([n1, n2]); GET /api/nodes uses manual order ([n2, n1]).
        self.srv._warmup_caches()
        with self.srv.live_lock:
            warm_key = self.srv.network_summary_cache[0]  # type: ignore[index]
        code, hdr1, body1 = _req(self.base_url, '/api/nodes')
        self.assertEqual(code, 200)
        with self.srv.live_lock:
            after_key = self.srv.network_summary_cache[0]  # type: ignore[index]
        self.assertEqual(warm_key, after_key)
        self.assertEqual([n['id'] for n in json.loads(body1)['nodes']], [n2, n1])

        # Verify weak ETag & HTTP 304 Not Modified (0-byte response) on /api/nodes and /api/network/matrix
        etag = hdr1.get('etag', '')
        self.assertTrue(etag.startswith('W/"'), etag)
        req_304 = urllib.request.Request(self.base_url + '/api/nodes', headers={'If-None-Match': etag})
        try:
            with urllib.request.urlopen(req_304, timeout=10) as resp:
                code_304, raw_304 = resp.status, resp.read()
        except urllib.error.HTTPError as err:
            code_304, raw_304 = err.code, err.read()
        self.assertEqual(code_304, 304)
        self.assertEqual(raw_304, b'')

        code_m, hdr_m, _ = _req(self.base_url, '/api/network/matrix')
        self.assertEqual(code_m, 200)
        self.assertTrue(hdr_m.get('etag', '').startswith('W/"'))

        # Delete n1 and verify audit_events preserves its snapshot target_name & detail
        del_code, _, _ = _req(
            self.base_url,
            f'/api/admin/nodes/{n1}/delete',
            method='POST',
            cookie=self.cookie,
            body={'confirm': True},
        )
        self.assertEqual(del_code, 200)
        _, _, audit_raw = _req(self.base_url, '/api/admin/audit', cookie=self.cookie)
        events = json.loads(audit_raw)['events']
        del_ev = next(e for e in events if e['action'] == 'delete' and e['node_id'] == n1)
        self.assertEqual(del_ev['target_name'], 'Node-Alpha')
        self.assertIn('TestCloud', del_ev['detail'])

        # Consecutive login failures trigger async security alert when Telegram alerts are enabled
        bot_tok = '123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi'
        _req(
            self.base_url,
            '/api/admin/alerts',
            method='POST',
            cookie=self.cookie,
            body={'enabled': True, 'telegram': {'enabled': True, 'bot_token': bot_tok, 'chat_id': '100010001'}},
        )
        self.sink.requests.clear()
        for _ in range(5):
            _req(self.base_url, '/api/admin/session', method='POST', body={'username': 'admin', 'password': 'bad-password'})
        self.srv.alert_dispatcher.flush(timeout=5.0)
        self.assertTrue(any('连续登录失败' in str(r['json'].get('text', '')) for r in self.sink.requests))  # type: ignore[union-attr]

    def test_public_nodes_live_pulse_endpoint(self) -> None:
        pub_id, pub_tok = self._create_enrolled_node('Live-Pub', version='2.8.0', last_seen_offset=0, pub_v4='203.0.113.77')
        unpub_id, _ = self._create_enrolled_node('Live-Hidden', version='2.8.0', last_seen_offset=0, pub_v4='203.0.113.88')
        _req(self.base_url, f'/api/admin/nodes/{pub_id}/publish', method='POST', cookie=self.cookie, body={'published': True})
        hb_code, _, _ = _req(
            self.base_url,
            '/api/agent/heartbeat',
            method='POST',
            token=pub_tok,
            body={
                'hostname': 'secret-host.internal',
                'os': 'Debian 13',
                'agent_version': '2.8.0',
                'ipv6_configured': True,
                'metrics': {
                    'cpu_percent': 31.4,
                    'memory_used_bytes': 1024 * 1024 * 512,
                    'memory_total_bytes': 1024 * 1024 * 1024,
                    'rx_bytes_per_second': 102400.0,
                    'tx_bytes_per_second': 204800.0,
                },
            },
        )
        self.assertEqual(hb_code, 200)

        code, hdrs, raw = _req(self.base_url, '/api/nodes/live')
        self.assertEqual(code, 200)
        txt = raw.decode('utf-8')
        self.assertNotIn('203.0.113.', txt)
        self.assertNotIn('secret-host.internal', txt)
        self.assertNotIn('public_ipv4', txt)
        payload = json.loads(txt)
        self.assertEqual([n['id'] for n in payload['nodes']], [pub_id])
        self.assertNotIn(unpub_id, [n['id'] for n in payload['nodes']])
        item = payload['nodes'][0]
        self.assertEqual(item['status'], 'online')
        self.assertAlmostEqual(item['metrics']['cpu_percent'], 31.4)
        self.assertAlmostEqual(item['metrics']['rx_bytes_per_second'], 102400.0)
        self.assertAlmostEqual(item['metrics']['tx_bytes_per_second'], 204800.0)
        self.assertIn('traffic_summary', item)

        etag = hdrs.get('etag', '')
        self.assertTrue(etag.startswith('W/"'))
        # The payload carries the current second, so the tag only repeats within one second: retry if a boundary fell in between.
        for _ in range(3):
            req_304 = urllib.request.Request(self.base_url + '/api/nodes/live', headers={'If-None-Match': etag})
            try:
                with urllib.request.urlopen(req_304, timeout=10) as resp:
                    code_304 = resp.status
                    etag = resp.headers.get('etag', etag)
            except urllib.error.HTTPError as err:
                code_304 = err.code
            if code_304 == 304:
                break
        self.assertEqual(code_304, 304)

    def test_instant_node_and_target_delete_with_background_reaper_and_restart_recovery(self) -> None:
        del_id, _ = self._create_enrolled_node('Fast-Delete-Node', version='2.12.0', last_seen_offset=0, pub_v4='203.0.113.55')
        keep_id, _ = self._create_enrolled_node('Keep-Node', version='2.12.0', last_seen_offset=0, pub_v4='203.0.113.56')
        _req(self.base_url, f'/api/admin/nodes/{del_id}/publish', method='POST', cookie=self.cookie, body={'published': True})
        _req(self.base_url, f'/api/admin/nodes/{keep_id}/publish', method='POST', cookie=self.cookie, body={'published': True})

        code_t1, _, raw_t1 = _req(
            self.base_url,
            '/api/admin/targets',
            method='POST',
            cookie=self.cookie,
            body={'name': '成都移动快测', 'category': 'custom', 'target': '223.5.5.5:443', 'protocol': 'tcp', 'interval_sec': 5, 'node_ids': [del_id, keep_id]},
        )
        self.assertEqual(code_t1, 201)
        tid1 = json.loads(raw_t1)['id']

        now = int(time.time()) // 3600 * 3600
        with self.srv.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            sample_rows = [
                (del_id, tid1, 'ipv4', now - idx * 60, now - idx * 60 + 2, 'ok', 28.5, 3, 0)
                for idx in range(6000)
            ] + [
                (keep_id, tid1, 'ipv4', now - idx * 60, now - idx * 60 + 2, 'ok', 31.0, 3, 0)
                for idx in range(150)
            ]
            c.executemany(
                'INSERT INTO latency_samples(node_id,target_id,family,bucket,measured_at,status,rtt_ms,sent,lost) VALUES(?,?,?,?,?,?,?,?,?)',
                sample_rows,
            )
            c.executemany(
                'INSERT INTO latency_rollup_5m(target_id,node_id,family,bucket,measured_at,status,rtt_ms,sent,lost,samples) VALUES(?,?,?,?,?,?,?,?,?,?)',
                [(tid1, del_id, 'ipv4', now - idx * 300, now - idx * 300 + 60, 'ok', 28.5, 15, 0, 5) for idx in range(400)],
            )

        t0 = time.monotonic()
        code_del, _, _ = _req(
            self.base_url,
            f'/api/admin/nodes/{del_id}/delete',
            method='POST',
            cookie=self.cookie,
            body={'confirm': True},
        )
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        self.assertEqual(code_del, 200)
        self.assertLess(elapsed_ms, 800.0)

        # Public and admin views drop the deleted node immediately before or during background reaping.
        _, _, pub_raw = _req(self.base_url, '/api/nodes')
        self.assertEqual([n['id'] for n in json.loads(pub_raw)['nodes']], [keep_id])
        self.assertTrue(wait_for_latency_purge(self.srv))
        with self.srv.connection() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM latency_samples WHERE node_id=?', (del_id,)).fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT count(*) FROM latency_rollup_5m WHERE node_id=?', (del_id,)).fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT count(*) FROM latency_samples WHERE node_id=?', (keep_id,)).fetchone()[0], 150)

        # Target deletion never reuses the deleted target ID and drains background samples cleanly.
        code_td, _, _ = _req(
            self.base_url,
            f'/api/admin/targets/{tid1}/delete',
            method='POST',
            cookie=self.cookie,
            body={},
        )
        self.assertEqual(code_td, 200)
        code_t2, _, raw_t2 = _req(
            self.base_url,
            '/api/admin/targets',
            method='POST',
            cookie=self.cookie,
            body={'name': '成都联通快测', 'category': 'custom', 'target': '119.29.29.29:443', 'protocol': 'tcp', 'interval_sec': 5, 'node_ids': [keep_id]},
        )
        self.assertEqual(code_t2, 201)
        tid2 = json.loads(raw_t2)['id']
        self.assertGreater(tid2, tid1)
        self.assertTrue(wait_for_latency_purge(self.srv))
        with self.srv.connection() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM latency_samples WHERE target_id=?', (tid1,)).fetchone()[0], 0)

        # Simulate interrupted purge across process restart: a fresh HopServer auto-resumes draining on startup.
        ghost_nid = 999991
        with self.srv.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            c.executemany(
                'INSERT INTO latency_samples(node_id,target_id,family,bucket,measured_at,status,rtt_ms,sent,lost) VALUES(?,?,?,?,?,?,?,?,?)',
                [(ghost_nid, tid2, 'ipv4', now - idx * 60, now - idx * 60 + 1, 'ok', 15.0, 1, 0) for idx in range(300)],
            )
            c.execute(
                "INSERT INTO latency_purge_queue(kind,entity_id,max_measured_at,queued_at) VALUES('node',?,NULL,?)",
                (ghost_nid, now),
            )
        self.srv.shutdown()
        self.srv.server_close()
        self.srv_thread.join(timeout=2)

        self.srv = HopServer(
            ('127.0.0.1', 0),
            self.db_path,
            None,
            'http://127.0.0.1',
            auto_seed_cn=False,
            telegram_api_base=self.sink_url,
        )
        self.srv_thread = Thread(target=self.srv.serve_forever, args=(0.01,), daemon=True)
        self.srv_thread.start()
        self.assertTrue(wait_for_latency_purge(self.srv))
        with self.srv.connection() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM latency_samples WHERE node_id=?', (ghost_nid,)).fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT count(*) FROM latency_purge_queue').fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
