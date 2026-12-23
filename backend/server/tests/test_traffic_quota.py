#!/usr/bin/env python3
"""Unit and integration tests for permanent daily traffic ledger, quota circuit-breaker, and per-node test toggles."""

from __future__ import annotations

import datetime as dt
import http.server
import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from hop.monitoring import alerts
from hop import server
from hop.checks.route_settings import DEFAULT_ROUTE_CONFIG, load_route_config
from hop.schema import ADMIN_SCHEMA, SCHEMA
from hop.catalogs import speed as speed_catalog
from hop.monitoring import traffic_ledger


class _FakeTelegramHandler(http.server.BaseHTTPRequestHandler):
    messages: list[dict[str, object]] = []

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        ln = int(self.headers.get('Content-Length') or '0')
        raw = self.rfile.read(ln)
        _FakeTelegramHandler.messages.append(json.loads(raw.decode('utf-8')))
        body = b'{"ok":true}'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TrafficDeltaTests(unittest.TestCase):
    def test_counter_precision_reboots_and_sanity_ceiling(self) -> None:
        base = 2**60
        counters = {'rx_total_bytes': base + 1, 'tx_total_bytes': base + 50 * 1024**3}
        delta = traffic_ledger.compute_traffic_delta(base, base, 100, counters, 101)
        self.assertEqual((delta['delta_rx'], delta['delta_tx']), (1, 50 * 1024**3))
        self.assertTrue(delta['has_totals'])
        self.assertEqual(delta['next_rx_cursor'], base + 1)

        reset = {'rx_total_bytes': 23, 'tx_total_bytes': base + 200 * 1024**3}
        for uptime, expected in ((5, 23), (10000, 0), (None, 0)):
            with self.subTest(uptime=uptime):
                delta = traffic_ledger.compute_traffic_delta(base, base, 100, reset, 101, uptime)
                self.assertEqual((delta['delta_rx'], delta['delta_tx']), (expected, 0))
                self.assertEqual(delta['next_rx_cursor'], 23)

    def test_rate_only_and_first_counter_bridge(self) -> None:
        for totals in (False, True):
            metrics = {'rx_bytes_per_second': 13, 'tx_bytes_per_second': 7}
            if totals:
                metrics.update(rx_total_bytes=500, tx_total_bytes=700)
            for prev, span in ((None, 5), (80, 15), (99, 1), (100, 0), (101, 0)):
                with self.subTest(totals=totals, prev=prev):
                    delta = traffic_ledger.compute_traffic_delta(None, None, prev, metrics, 100)
                    self.assertEqual(delta['has_totals'], totals)
                    self.assertEqual((delta['delta_rx'], delta['delta_tx']), (13 * span, 7 * span))

    def test_pending_days_peaks_and_quotas_match_committed_ledger(self) -> None:
        c = sqlite3.connect(':memory:')
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        c.executescript(traffic_ledger.TRAFFIC_LEDGER_SCHEMA + """
            CREATE TABLE nodes(id INTEGER PRIMARY KEY, net_rx_cursor INTEGER,
                               net_tx_cursor INTEGER, net_cursor_at INTEGER);
            INSERT INTO nodes(id) VALUES(1);
        """)
        midnight = int(dt.datetime(2026, 12, 1, tzinfo=traffic_ledger.BEIJING_TZ).timestamp())
        now = midnight + 2
        row = {
            'id': 1, 'expires_at': '', 'net_rx_cursor': None, 'net_tx_cursor': None, 'net_cursor_at': None,
            'traffic_config_json': json.dumps({'limit_bytes': 100, 'mode': 'max', 'reset_mode': 'day', 'reset_day': 1}),
        }
        seed = {'rx_total_bytes': 1000, 'tx_total_bytes': 2000, 'rx_bytes_per_second': 100}
        self.assertEqual(traffic_ledger.record_heartbeat_traffic(c, row, seed, midnight - 2), (500, 0))
        c.commit()

        cursor = (1000, 2000, midnight - 2, True)
        daily = {}
        for offset, rx, tx, rx_rate, tx_rate in (
            (-1, 1010, 2010, 200, 200),
            (0, 1040, 2020, 30, 10),
            (1, 1080, 2080, 40, 60),
            (2, None, None, 40, 5),
        ):
            metrics = {'rx_total_bytes': rx, 'tx_total_bytes': tx,
                       'rx_bytes_per_second': rx_rate, 'tx_bytes_per_second': tx_rate}
            at = midnight + offset
            delta = traffic_ledger.compute_traffic_delta(*cursor[:3], metrics, at)
            cursor = traffic_ledger.accrue_traffic_delta(daily, delta, at)
        pending = {1: daily}
        before = traffic_ledger.build_ledger_traffic_summaries(c, [1], {}, now, pending_traffic=pending)[1]
        quota = traffic_ledger.evaluate_quotas_batch(c, [row], now, pending_traffic=pending)[1]
        self.assertEqual(before['days_recorded'], 2)
        self.assertEqual((before['total_rx_bytes'], before['total_tx_bytes']), (620, 85))
        self.assertEqual((before['period_rx_bytes'], before['period_tx_bytes']), (620, 85))
        self.assertEqual((before['today_rx_bytes'], before['today_tx_bytes']), (110, 75))
        self.assertEqual((before['peak_rx_bps'], before['peak_rx_at']), (40, midnight + 1))
        self.assertEqual((before['peak_tx_bps'], before['peak_tx_at']), (60, midnight + 1))
        self.assertEqual(quota['used_bytes'], 110)
        self.assertTrue(quota['exhausted'])
        self.assertEqual(c.execute('SELECT SUM(rx_bytes) FROM node_traffic_daily').fetchone()[0], 500)

        c.execute('BEGIN IMMEDIATE')
        traffic_ledger.flush_accrued_traffic(c, 1, cursor, daily)
        c.rollback()
        self.assertEqual(c.execute('SELECT net_cursor_at FROM nodes').fetchone()[0], midnight - 2)
        self.assertEqual(c.execute('SELECT SUM(rx_bytes) FROM node_traffic_daily').fetchone()[0], 500)
        with c:
            traffic_ledger.flush_accrued_traffic(c, 1, cursor, daily)
        self.assertEqual(tuple(c.execute('SELECT * FROM nodes').fetchone()), (1, 1080, 2080, now))
        self.assertEqual(before, traffic_ledger.build_ledger_traffic_summaries(c, [1], {}, now)[1])
        self.assertEqual(quota, traffic_ledger.evaluate_quotas_batch(c, [row], now)[1])


class TrafficQuotaAndTestControlTests(unittest.TestCase):
    def test_24h_defaults_and_legacy_21600_migration(self) -> None:
        self.assertEqual(speed_catalog.SPEED_INTERVAL, 604800)
        self.assertEqual(DEFAULT_ROUTE_CONFIG['interval'], 86400)

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'mig.sqlite3'
            c = sqlite3.connect(str(db_path))
            c.executescript(SCHEMA + ADMIN_SCHEMA)
            c.execute(
                'INSERT INTO app_settings(key,value) VALUES(?,?)',
                (speed_catalog.SPEED_CONFIG_SETTING_KEY, json.dumps({'enabled': True, 'interval': 21600, 'targets': ['四川电信']})),
            )
            c.execute(
                "INSERT INTO app_settings(key,value) VALUES('route_config',?)",
                (json.dumps({'enabled': True, 'interval': 21600, 'initial_delay': 600, 'protocols': ['tcp'], 'scope': 'all'}),),
            )
            c.commit()
            c.close()

            with server.HopServer(('127.0.0.1', 0), db_path, 'TestAdminPass123!', 'http://127.0.0.1:8080', auto_seed_cn=False) as srv:
                with srv.connection() as conn:
                    scfg = speed_catalog.load_speed_config(conn)
                    rcfg = load_route_config(conn)
                    self.assertEqual(scfg['interval'], 86400)
                    self.assertEqual(rcfg['interval'], 86400)

    def test_billing_modes_and_cycle_window_auto_reset(self) -> None:
        # 10 GB RX, 4 GB TX
        rx, tx = 10 * (1024**3), 4 * (1024**3)
        self.assertEqual(traffic_ledger.calc_billed_bytes(rx, tx, 'sum'), 14 * (1024**3))
        self.assertEqual(traffic_ledger.calc_billed_bytes(rx, tx, 'max'), 10 * (1024**3))
        self.assertEqual(traffic_ledger.calc_billed_bytes(rx, tx, 'out'), 4 * (1024**3))

        cfg = traffic_ledger.parse_traffic_config({'limit_bytes': 100 * (1024**3), 'mode': 'sum', 'reset_mode': 'auto'})
        # Expiry on 20th -> today Dec 14 means cycle is Nov 20 .. Dec 20
        c_start, n_reset, anchor = traffic_ledger.compute_billing_cycle_window(cfg, '2027-01-20', dt.date(2026, 12, 14))
        self.assertEqual((c_start, n_reset, anchor), ('2026-11-20', '2026-12-20', 20))
        # On Dec 20 itself -> rolls into Dec 20 .. Jan 20
        c_start2, n_reset2, _ = traffic_ledger.compute_billing_cycle_window(cfg, '2027-01-20', dt.date(2026, 12, 20))
        self.assertEqual((c_start2, n_reset2), ('2026-12-20', '2027-01-20'))

    def test_end_to_end_ledger_persistence_quota_pause_and_nat_test_selection(self) -> None:
        _FakeTelegramHandler.messages.clear()
        tg_srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _FakeTelegramHandler)
        tg_thread = threading.Thread(target=tg_srv.serve_forever, args=(0.01,), daemon=True)
        tg_thread.start()
        tg_base = f'http://127.0.0.1:{tg_srv.server_port}'

        try:
            with tempfile.TemporaryDirectory() as tmp:
                db_path = Path(tmp) / 'hop.sqlite3'
                with server.HopServer(
                    ('127.0.0.1', 0),
                    db_path,
                    'AdminPass123456!',
                    'https://hop.example.invalid',
                    auto_seed_cn=True,
                    telegram_api_base=tg_base,
                ) as srv:
                    t = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
                    t.start()
                    try:
                        base = f'http://127.0.0.1:{srv.server_port}'
                        cookie_hdr: dict[str, str] = {}

                        def req(path: str, body: dict | None = None, bearer: str | None = None, method: str | None = None):
                            headers = {'Accept': 'application/json'}
                            if bearer:
                                headers['Authorization'] = f'Bearer {bearer}'
                            else:
                                if body is not None:
                                    headers['Origin'] = 'https://hop.example.invalid'
                                if cookie_hdr:
                                    headers.update(cookie_hdr)
                            data = None
                            if body is not None:
                                data = json.dumps(body).encode('utf-8')
                                headers['Content-Type'] = 'application/json'
                            m = method or ('POST' if body is not None else 'GET')
                            request = urllib.request.Request(base + path, data=data, headers=headers, method=m)
                            with urllib.request.urlopen(request, timeout=10) as resp:
                                sc = resp.headers.get('Set-Cookie')
                                if sc and 'hop_admin=' in sc:
                                    cookie_hdr['Cookie'] = sc.split(';', 1)[0]
                                return json.loads(resp.read().decode('utf-8'))

                        req('/api/admin/session', {'username': 'admin', 'password': 'AdminPass123456!'})
                        req('/api/admin/alerts', {
                            'enabled': True,
                            'telegram': {'enabled': True, 'bot_token': '1234567:ABCDEFGHIJKLMNOPQRSTUVWX_123456', 'chat_id': '100010001'},
                            'rules': {'node_offline': True, 'expiry': True, 'block': True, 'route': True, 'traffic': True},
                        })

                        # 1. Create enrollment preset with 10 GB 'out' (outbound-only) quota & all 4 per-node probes disabled
                        self.assertEqual(traffic_ledger.TEST_KEYS, ('ipquality', 'bgp', 'block', 'benchmark'))
                        limit_10g = 10 * (1024**3)
                        nat_tests = {k: False for k in traffic_ledger.TEST_KEYS}
                        enr = req('/api/admin/enrollments', {
                            'name': 'NAT-SG-Tiny',
                            'provider': 'Legend',
                            'price': '$0.2 / 月',
                            'expires_at': '2027-01-15',
                            'auto_publish': True,
                            'traffic_config': {
                                'limit_bytes': limit_10g,
                                'mode': 'out',
                                'reset_mode': 'never',
                                'warn_pct': 85,
                            },
                            'tests_config': nat_tests,
                        })
                        enrolled = req('/api/agent/enroll', {'token': enr['token'], 'hostname': 'nat-sg'})
                        nid = enrolled['id']
                        atok = enrolled['token']

                        # Bind 1 custom latency task to this NAT node
                        ct = req('/api/admin/targets', {
                            'name': 'HK-Peer-V4',
                            'category': 'custom',
                            'target': '1.1.1.1:443',
                            'protocol': 'tcp',
                            'interval_sec': 60,
                            'node_ids': [nid],
                        })
                        self.assertTrue(ct['id'] > 0)

                        def mk_metrics(rx_tot: int, tx_tot: int, rx_bps: float = 1000.0, tx_bps: float = 1000.0) -> dict:
                            return {
                                'cpu_percent': 3.5,
                                'memory_used_bytes': 40 * 1024 * 1024,
                                'memory_total_bytes': 128 * 1024 * 1024,
                                'root_disk_used_bytes': 300 * 1024 * 1024,
                                'root_disk_total_bytes': 1024 * 1024 * 1024,
                                'rx_bytes_per_second': rx_bps,
                                'tx_bytes_per_second': tx_bps,
                                'rx_total_bytes': rx_tot,
                                'tx_total_bytes': tx_tot,
                            }

                        # 2. First heartbeat seeds NIC counter cursor; verify only custom target is returned and all heavy runners disabled!
                        hb1 = req('/api/agent/heartbeat', {
                            'hostname': 'nat-sg', 'os': 'Alpine 3.24', 'agent_version': '2.8.0',
                            'uptime_seconds': 500, 'ipv6_configured': False,
                            'metrics': mk_metrics(1_000_000, 2_000_000, 0.0, 0.0),
                        }, bearer=atok)
                        self.assertEqual([t['category'] for t in hb1['targets']], ['custom'])
                        for cfg_key in ('speed_config', 'route_config', 'ipquality_config', 'bgp_config', 'block_config', 'benchmark_config'):
                            self.assertFalse(hb1[cfg_key]['enabled'], cfg_key)
                        self.assertEqual(hb1['speed_config']['interval'], 604800)
                        self.assertEqual(hb1['route_config']['interval'], 86400)
                        self.assertEqual(hb1['bgp_config']['interval'], 86400)
                        self.assertEqual(hb1['block_config']['interval'], 21600)

                        # Public /api/nodes must hide expires_at while admin shows it
                        pub_node = next(n for n in req('/api/nodes')['nodes'] if n['id'] == nid)
                        self.assertNotIn('expires_at', pub_node)
                        adm_node = next(n for n in req('/api/admin/nodes')['nodes'] if n['id'] == nid)
                        self.assertEqual(adm_node['expires_at'], '2027-01-15')

                        # 3. Accrue 50 GB RX (ignored by 'out' mode!) + 9 GB TX (90% >= 85% warn_pct)
                        gb = 1024**3
                        hb2 = req('/api/agent/heartbeat', {
                            'hostname': 'nat-sg', 'os': 'Alpine 3.24', 'agent_version': '2.8.0',
                            'uptime_seconds': 505, 'ipv6_configured': False,
                            'metrics': mk_metrics(1_000_000 + 50 * gb, 2_000_000 + 9 * gb, 2048.0, 4096.0),
                        }, bearer=atok)
                        self.assertEqual(len(hb2['targets']), 1)

                        with srv.connection() as conn:
                            conn.execute('BEGIN IMMEDIATE')
                            q_res = alerts.evaluate_periodic_alerts(conn, srv.alert_dispatcher, online_seconds=95, server_started_at=0)
                            self.assertEqual(q_res['traffic_warn'], 1)
                            self.assertEqual(q_res['traffic_exhausted'], 0)
                            q_dup = alerts.evaluate_periodic_alerts(conn, srv.alert_dispatcher, online_seconds=95, server_started_at=0)
                            self.assertEqual(q_dup['traffic_warn'], 0)
                        srv.alert_dispatcher.flush()
                        self.assertTrue(any('流量即将耗尽预警' in str(m.get('text')) for m in _FakeTelegramHandler.messages))

                        # 4. Accrue another 2 GB TX -> total 11 GB TX (>= 10 GB limit!) -> HARD CIRCUIT BREAKER!
                        hb3 = req('/api/agent/heartbeat', {
                            'hostname': 'nat-sg', 'os': 'Alpine 3.24', 'agent_version': '2.8.0',
                            'uptime_seconds': 510, 'ipv6_configured': False,
                            'metrics': mk_metrics(1_000_000 + 50 * gb, 2_000_000 + 11 * gb, 1024.0, 2048.0),
                        }, bearer=atok)
                        self.assertEqual(hb3['targets'], [])
                        self.assertEqual(hb3['peer_probes'], [])
                        for cfg_key in ('speed_config', 'route_config', 'ipquality_config', 'bgp_config', 'block_config', 'benchmark_config'):
                            self.assertFalse(hb3[cfg_key]['enabled'], cfg_key)
                            self.assertEqual(hb3[cfg_key]['trigger_at'], 0, cfg_key)

                        with self.assertRaises(urllib.error.HTTPError) as ctx409:
                            req('/api/admin/tasks/run', {'kind': 'route', 'node_ids': [nid]})
                        self.assertEqual(ctx409.exception.code, 409)
                        ctx409.exception.close()

                        with srv.connection() as conn:
                            conn.execute('BEGIN IMMEDIATE')
                            q_exh = alerts.evaluate_periodic_alerts(conn, srv.alert_dispatcher, online_seconds=95, server_started_at=0)
                            self.assertEqual(q_exh['traffic_exhausted'], 1)
                        srv.alert_dispatcher.flush()
                        self.assertTrue(any('流量已耗尽并自动停测' in str(m.get('text')) for m in _FakeTelegramHandler.messages))

                        # 5. Reinstalling node preserves permanent traffic ledger!
                        re_enr = req(f'/api/admin/nodes/{nid}/enrollment', {})
                        re_res = req('/api/agent/enroll', {'token': re_enr['token'], 'hostname': 'nat-sg-reinstalled'})
                        atok2 = re_res['token']

                        ledger = req('/api/admin/traffic/daily?days=30')
                        self.assertGreaterEqual(ledger['total_rx_bytes'], 50 * gb)
                        self.assertGreaterEqual(ledger['total_tx_bytes'], 11 * gb)
                        self.assertIn(str(nid), ledger['node_daily'])

                        # 6. Admin resets current cycle usage (without erasing permanent ledger!) -> tests resume immediately!
                        req(f'/api/admin/nodes/{nid}/edit', {
                            'name': 'NAT-SG-Tiny',
                            'provider': 'Legend',
                            'price': '$0.2 / 月',
                            'expires_at': '2027-01-15',
                            'traffic_config': {
                                'limit_bytes': limit_10g,
                                'mode': 'out',
                                'reset_mode': 'never',
                                'warn_pct': 85,
                                'reset_cycle_now': True,
                            },
                            'tests_config': nat_tests,
                        })
                        hb4 = req('/api/agent/heartbeat', {
                            'hostname': 'nat-sg-reinstalled', 'os': 'Alpine 3.24', 'agent_version': '2.8.0',
                            'uptime_seconds': 30, 'ipv6_configured': False,
                            'metrics': mk_metrics(5000, 6000, 100.0, 100.0),
                        }, bearer=atok2)
                        self.assertEqual(len(hb4['targets']), 1)
                        ledger_after_reset = req('/api/admin/traffic/daily?days=30')
                        self.assertGreaterEqual(ledger_after_reset['total_tx_bytes'], 11 * gb)

                        # 7. Deleting the node finally purges its permanent traffic ledger
                        req(f'/api/admin/nodes/{nid}/delete', {'confirm': True})
                        ledger_after_del = req('/api/admin/traffic/daily?days=30')
                        self.assertEqual(ledger_after_del['total_rx_bytes'], 0)
                        self.assertEqual(ledger_after_del['total_tx_bytes'], 0)
                        self.assertNotIn(str(nid), ledger_after_del['node_daily'])
                    finally:
                        srv.shutdown()
        finally:
            tg_srv.shutdown()
            tg_srv.server_close()

    def test_cn_province_only_5s_high_freq_and_live_latency_push(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'fast_cn.sqlite3'
            with server.HopServer(
                ('127.0.0.1', 0),
                db_path,
                'AdminPass123456!',
                'https://hop.example.invalid',
                auto_seed_cn=True,
            ) as srv:
                t = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
                t.start()
                try:
                    base = f'http://127.0.0.1:{srv.server_port}'
                    cookie_hdr: dict[str, str] = {}

                    def req(path: str, body: dict | None = None, bearer: str | None = None):
                        headers = {'Accept': 'application/json'}
                        if bearer:
                            headers['Authorization'] = f'Bearer {bearer}'
                        else:
                            if body is not None:
                                headers['Origin'] = 'https://hop.example.invalid'
                            if cookie_hdr:
                                headers.update(cookie_hdr)
                        data = None
                        if body is not None:
                            data = json.dumps(body).encode('utf-8')
                            headers['Content-Type'] = 'application/json'
                        m = 'POST' if body is not None else 'GET'
                        request = urllib.request.Request(base + path, data=data, headers=headers, method=m)
                        with urllib.request.urlopen(request, timeout=10) as resp:
                            sc = resp.headers.get('Set-Cookie')
                            if sc and 'hop_admin=' in sc:
                                cookie_hdr['Cookie'] = sc.split(';', 1)[0]
                            return json.loads(resp.read().decode('utf-8'))

                    req('/api/admin/session', {'username': 'admin', 'password': 'AdminPass123456!'})

                    # Legacy latency/speed keys in tests_config must be silently ignored for backward compatibility
                    cleaned_legacy = traffic_ledger.validate_tests_config({
                        'route': True,
                        'block': False,
                        'latency_cn': False,
                        'cn_scope': 'provinces',
                        'cn_provinces': ['四川'],
                        'cn_interval': 5,
                    })
                    self.assertEqual(set(cleaned_legacy.keys()), set(traffic_ledger.TEST_KEYS))
                    self.assertFalse(cleaned_legacy['block'])

                    # Enroll two nodes: by default BOTH must have ZERO latency targets (no CN, no Intl, no Custom)
                    enr = req('/api/admin/enrollments', {'name': 'Fast-SC-Node', 'auto_publish': True})
                    enrolled = req('/api/agent/enroll', {'token': enr['token']})
                    nid, agent_tok = enrolled['id'], enrolled['token']

                    enr2 = req('/api/admin/enrollments', {'name': 'Idle-Node', 'auto_publish': True})
                    enrolled2 = req('/api/agent/enroll', {'token': enr2['token']})
                    nid2, agent_tok2 = enrolled2['id'], enrolled2['token']

                    hb0 = req('/api/agent/heartbeat', {
                        'hostname': 'fast-sc',
                        'os': 'Debian 13',
                        'agent_version': '2.10.0',
                        'uptime_seconds': 50,
                        'ipv6_configured': False,
                    }, bearer=agent_tok)
                    self.assertEqual(hb0['targets'], [])
                    self.assertFalse(hb0['speed_config']['enabled'])
                    # Newly enrolled nodes default to unchecked in route_config.node_ids until explicitly opted in
                    self.assertFalse(hb0['route_config']['enabled'])
                    self.assertNotIn('trace_targets', hb0['route_config'])

                    # Opt nid into route tracing with 2 specific targets (Jiangsu Telecom & Unicom)
                    rt_saved = req('/api/admin/route/config', {
                        'enabled': True,
                        'interval': 86400,
                        'initial_delay': 600,
                        'protocols': ['tcp', 'icmp'],
                        'include_outbound': True,
                        'targets': ['江苏:电信', '江苏:联通'],
                        'node_ids': [nid],
                    })
                    self.assertEqual(rt_saved['config']['node_ids'], [nid])
                    self.assertEqual(rt_saved['config']['targets'], ['江苏:电信', '江苏:联通'])

                    hb0_rt = req('/api/agent/heartbeat', {
                        'hostname': 'fast-sc',
                        'os': 'Debian 13',
                        'agent_version': '2.13.0',
                        'uptime_seconds': 55,
                        'ipv6_configured': False,
                    }, bearer=agent_tok)
                    self.assertEqual(hb0_rt['targets'], [])
                    self.assertTrue(hb0_rt['route_config']['enabled'])
                    self.assertEqual(len(hb0_rt['route_config']['trace_targets']), 2)
                    self.assertEqual(
                        {(t['region'], t['carrier']) for t in hb0_rt['route_config']['trace_targets']},
                        {('江苏', '电信'), ('江苏', '联通')},
                    )

                    pub0 = req('/api/nodes')
                    self.assertEqual(pub0['cn_display'], [])
                    self.assertFalse(pub0['intl_enabled'])
                    self.assertTrue(all(not n['cn_enabled'] for n in pub0['nodes']))

                    # Reject >8 provinces when interval_sec < 60 (anti-flood guardrail)
                    nine_provs = [f'{p}电信' for p in traffic_ledger.CN_PROVINCES[:9]]
                    with self.assertRaises(urllib.error.HTTPError) as ctx400:
                        req('/api/admin/latency/cn-display', {
                            'items': nine_provs,
                            'node_ids': [nid],
                            'interval_sec': 5,
                        })
                    self.assertEqual(ctx400.exception.code, 400)
                    ctx400.exception.close()

                    # Enable dual-track CN latency ONLY on nid: Sichuan 3-carrier @ 5s high-freq + remaining 90 national targets @ 60s silent fallback
                    cn_saved = req('/api/admin/latency/cn-display', {
                        'items': ['四川电信', '四川联通', '四川移动'],
                        'node_ids': [nid],
                        'interval_sec': 5,
                    })
                    self.assertEqual(cn_saved['items'], ['四川电信', '四川联通', '四川移动'])
                    self.assertEqual(cn_saved['node_ids'], [nid])
                    self.assertEqual(cn_saved['interval_sec'], 5)

                    # Create a 5-second custom latency task bound to nid
                    ct = req('/api/admin/targets', {
                        'name': '成都移动5s',
                        'category': 'custom',
                        'protocol': 'tcp',
                        'target': '1.1.1.1:443',
                        'interval_sec': 5,
                        'sort_order': 1,
                        'node_ids': [nid],
                    })
                    ct_id = ct['id']

                    # Heartbeat on nid delivers ALL 93 CN targets: Sichuan (3) @ 5s + other 30 provinces (90) @ 60s + 1 custom @ 5s, 0 intl
                    hb = req('/api/agent/heartbeat', {
                        'hostname': 'fast-sc',
                        'os': 'Debian 13',
                        'agent_version': '2.9.0',
                        'uptime_seconds': 60,
                        'ipv6_configured': False,
                    }, bearer=agent_tok)
                    cn_targets = [x for x in hb['targets'] if x['category'] == 'cn']
                    self.assertEqual(len(cn_targets), 93)
                    sc_targets = [x for x in cn_targets if x['region'] == '四川']
                    other_cn_targets = [x for x in cn_targets if x['region'] != '四川']
                    self.assertEqual(len(sc_targets), 3)
                    self.assertEqual(len(other_cn_targets), 90)
                    self.assertTrue(all(x['interval_sec'] == 5 for x in sc_targets))
                    self.assertTrue(all(int(x.get('interval_sec') or 60) == 60 for x in other_cn_targets))
                    self.assertEqual([x for x in hb['targets'] if x['category'] == 'intl'], [])
                    # Even when latency targets include all 93 CN items, route_config.trace_targets stays scoped to the 2 selected route items!
                    self.assertTrue(hb['route_config']['enabled'])
                    self.assertEqual(len(hb['route_config']['trace_targets']), 2)
                    ct_targets = [x for x in hb['targets'] if x['category'] == 'custom']
                    self.assertEqual(len(ct_targets), 1)
                    self.assertEqual(ct_targets[0]['interval_sec'], 5)

                    # Unchecked nid2 must still receive ZERO observation targets
                    hb_idle = req('/api/agent/heartbeat', {
                        'hostname': 'idle-node',
                        'os': 'Debian 13',
                        'agent_version': '2.10.0',
                        'uptime_seconds': 60,
                        'ipv6_configured': False,
                    }, bearer=agent_tok2)
                    self.assertEqual(hb_idle['targets'], [])

                    # Choose nid2 for international latency -> it receives the 61 intl targets; clearing the choice -> 0
                    intl_on = req('/api/admin/latency/intl-config', {'node_ids': [nid2]})
                    self.assertEqual((intl_on['node_ids'], intl_on['interval_sec']), ([nid2], 300))
                    intl_on = req('/api/admin/latency/intl-config', {'node_ids': [nid2], 'interval_sec': 1800})
                    # A save that says nothing about the interval leaves it as it is.
                    self.assertEqual(req('/api/admin/latency/intl-config', {'node_ids': [nid2]})['interval_sec'], 1800)
                    hb_intl = req('/api/agent/heartbeat', {
                        'hostname': 'idle-node',
                        'os': 'Debian 13',
                        'agent_version': '2.10.0',
                        'uptime_seconds': 62,
                        'ipv6_configured': False,
                    }, bearer=agent_tok2)
                    self.assertEqual([x['interval_sec'] for x in hb_intl['targets'] if x['category'] == 'intl'], [1800] * 61)
                    pub_intl = req('/api/nodes')
                    self.assertTrue(pub_intl['intl_enabled'])
                    self.assertEqual({n['id']: n['intl_enabled'] for n in pub_intl['nodes']}, {nid: False, nid2: True})
                    req('/api/admin/latency/intl-config', {'node_ids': []})
                    self.assertFalse(req('/api/nodes')['intl_enabled'])

                    # Report 3 samples 5s apart within the same minute for Sichuan (5s buckets) AND Guangdong (60s silent bucket)
                    sc_ct_tid = next(x['id'] for x in sc_targets if x['carrier'] == '电信')
                    gd_ct_tid = next(x['id'] for x in other_cn_targets if x['region'] == '广东' and x['carrier'] == '电信')
                    now_base = (int(time.time()) // 60) * 60 + 5
                    for idx, rtt in enumerate((151.2, 148.6, 145.4)):
                        at_ts = now_base + idx * 5
                        req('/api/agent/observations', {
                            'latencies': [
                                {'target_id': sc_ct_tid, 'family': 'ipv4', 'status': 'ok', 'rtt_ms': rtt, 'measured_at': at_ts, 'sent': 3, 'lost': 0},
                                {'target_id': gd_ct_tid, 'family': 'ipv4', 'status': 'ok', 'rtt_ms': 36.5 + idx, 'measured_at': at_ts, 'sent': 3, 'lost': 0},
                                {'target_id': ct_id, 'family': 'ipv4', 'status': 'ok', 'rtt_ms': rtt - 10.0, 'measured_at': at_ts, 'sent': 3, 'lost': 0},
                            ],
                            'traces': [],
                        }, bearer=agent_tok)

                    # /api/nodes/live must carry real-time latest RTT (145.4 ms) without leaking any host/IP
                    live_resp = req('/api/nodes/live')
                    live_raw = json.dumps(live_resp)
                    self.assertNotIn('1.1.1.1', live_raw)
                    self.assertNotIn('zstaticcdn', live_raw)
                    live_node = next(x for x in live_resp['nodes'] if x['id'] == nid)
                    self.assertTrue(live_node['cn_enabled'])
                    self.assertEqual(live_node['cn_probe_interval'], 5)
                    self.assertAlmostEqual(live_node['live_latency']['cn']['四川']['电信']['ipv4']['last_ms'], 145.4)
                    self.assertAlmostEqual(live_node['live_latency']['custom'][str(ct_id)]['last_ms'], 135.4)

                    # /api/nodes exposes cn_enabled=True, cn_probe_interval=5 on nid, and cn_enabled=False on nid2
                    pub_nodes = req('/api/nodes')['nodes']
                    pub_node = next(x for x in pub_nodes if x['id'] == nid)
                    pub_idle = next(x for x in pub_nodes if x['id'] == nid2)
                    self.assertTrue(pub_node['cn_enabled'])
                    self.assertEqual(pub_node['cn_probe_interval'], 5)
                    self.assertFalse(pub_idle['cn_enabled'])
                    self.assertNotIn('cn_probe_interval', pub_idle)
                    self.assertAlmostEqual(pub_node['network_summary']['cn']['四川']['电信']['ipv4']['all']['last_ms'], 145.4)
                    # Unchecked Guangdong province ALSO has real silent-fallback data ready for temporary switching!
                    self.assertAlmostEqual(pub_node['network_summary']['cn']['广东']['电信']['ipv4']['all']['last_ms'], 38.5)

                    # /api/nodes/<id>/latency?range=1h&scope=cn keeps 3 distinct 5s points for Sichuan and 1 coalesced 60s bucket for Guangdong
                    lat_detail = req(f'/api/nodes/{nid}/latency?range=1h&family=ipv4&scope=cn')
                    sc_ct_series = next(
                        s for s in lat_detail['cn_targets']
                        if s['region'] == '四川' and s['carrier'] == '电信'
                    )
                    gd_ct_series = next(
                        s for s in lat_detail['cn_targets']
                        if s['region'] == '广东' and s['carrier'] == '电信'
                    )
                    self.assertEqual(len(sc_ct_series['points']), 3)
                    self.assertEqual(len(gd_ct_series['points']), 1)

                    # Verify remote OTA Agent upgrade trigger endpoint & heartbeat delivery + auto-clear
                    upg_res = req('/api/admin/nodes/upgrade-agent', {'node_ids': [nid]})
                    self.assertIn(nid, upg_res['queued_ids'])
                    self.assertIn(nid, upg_res['legacy_ids'])  # 2.9.0 < 2.10.0

                    hb_ota = req('/api/agent/heartbeat', {
                        'hostname': 'fast-sc',
                        'os': 'Debian 13',
                        'agent_version': '2.9.0',
                        'uptime_seconds': 65,
                        'ipv6_configured': False,
                    }, bearer=agent_tok)
                    self.assertIn('agent_upgrade', hb_ota)
                    self.assertEqual(hb_ota['agent_upgrade']['target_version'], srv.latest_agent_version)
                    self.assertEqual(hb_ota['agent_upgrade']['sha256'], srv.latest_agent_sha256)

                    # Once Agent reports the latest version, the upgrade trigger auto-clears
                    hb_done = req('/api/agent/heartbeat', {
                        'hostname': 'fast-sc',
                        'os': 'Debian 13',
                        'agent_version': srv.latest_agent_version,
                        'uptime_seconds': 70,
                        'ipv6_configured': False,
                    }, bearer=agent_tok)
                    self.assertNotIn('agent_upgrade', hb_done)
                finally:
                    srv.shutdown()

    def test_manual_cycle_used_calibration_and_cycle_rollover(self) -> None:
        gb = 1024**3
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'calibrate.sqlite3'
            with server.HopServer(
                ('127.0.0.1', 0),
                db_path,
                'AdminPass123456!',
                'https://hop.example.invalid',
                auto_seed_cn=True,
            ) as srv:
                t = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
                t.start()
                try:
                    base = f'http://127.0.0.1:{srv.server_port}'
                    cookie_hdr: dict[str, str] = {}

                    def req(path: str, body: dict | None = None, bearer: str | None = None):
                        headers = {'Accept': 'application/json'}
                        if bearer:
                            headers['Authorization'] = f'Bearer {bearer}'
                        else:
                            if body is not None:
                                headers['Origin'] = 'https://hop.example.invalid'
                            if cookie_hdr:
                                headers.update(cookie_hdr)
                        data = None
                        if body is not None:
                            data = json.dumps(body).encode('utf-8')
                            headers['Content-Type'] = 'application/json'
                        m = 'POST' if body is not None else 'GET'
                        request = urllib.request.Request(base + path, data=data, headers=headers, method=m)
                        with urllib.request.urlopen(request, timeout=10) as resp:
                            sc = resp.headers.get('Set-Cookie')
                            if sc and 'hop_admin=' in sc:
                                cookie_hdr['Cookie'] = sc.split(';', 1)[0]
                            return json.loads(resp.read().decode('utf-8'))

                    req('/api/admin/session', {'username': 'admin', 'password': 'AdminPass123456!'})

                    # 1. Enrollment preset with initial used traffic (10.5 GB / 500 GB)
                    init_used = round(10.5 * gb)
                    limit_500g = 500 * gb
                    enr = req('/api/admin/enrollments', {
                        'name': 'JP-Pro-Node',
                        'provider': 'ExampleCloud',
                        'price': '$21.9 / 月',
                        'expires_at': '2027-01-08',
                        'auto_publish': True,
                        'traffic_config': {
                            'limit_bytes': limit_500g,
                            'mode': 'sum',
                            'reset_mode': 'auto',
                            'warn_pct': 85,
                            'set_used_bytes': init_used,
                        },
                    })
                    enrolled = req('/api/agent/enroll', {'token': enr['token'], 'hostname': 'jp-pro'})
                    nid = enrolled['id']
                    atok = enrolled['token']

                    def mk_metrics(rx_tot: int, tx_tot: int) -> dict:
                        return {
                            'cpu_percent': 2.0,
                            'memory_used_bytes': 100 * 1024 * 1024,
                            'memory_total_bytes': 1024 * 1024 * 1024,
                            'root_disk_used_bytes': 2 * gb,
                            'root_disk_total_bytes': 20 * gb,
                            'rx_bytes_per_second': 0.0,
                            'tx_bytes_per_second': 0.0,
                            'rx_total_bytes': rx_tot,
                            'tx_total_bytes': tx_tot,
                        }

                    req('/api/agent/heartbeat', {
                        'hostname': 'jp-pro', 'os': 'Debian 13', 'agent_version': '2.12.1',
                        'uptime_seconds': 100, 'ipv6_configured': True,
                        'metrics': mk_metrics(1000, 2000),
                    }, bearer=atok)
                    adm_n0 = next(x for x in req('/api/admin/nodes')['nodes'] if x['id'] == nid)
                    self.assertEqual(adm_n0['traffic_quota']['used_bytes'], init_used)

                    # 2. Agent accrues 38.3 GB raw traffic -> calibrate manually to 61.01 GB
                    raw_38_3 = round(38.3 * gb)
                    rx_part = round(20.0 * gb)
                    tx_part = raw_38_3 - rx_part
                    req('/api/agent/heartbeat', {
                        'hostname': 'jp-pro', 'os': 'Debian 13', 'agent_version': '2.12.1',
                        'uptime_seconds': 200, 'ipv6_configured': True,
                        'metrics': mk_metrics(1000 + rx_part, 2000 + tx_part),
                    }, bearer=atok)

                    target_61_01 = round(61.01 * gb)
                    req(f'/api/admin/nodes/{nid}/edit', {
                        'name': 'JP-Pro-Node',
                        'provider': 'ExampleCloud',
                        'price': '$21.9 / 月',
                        'expires_at': '2027-01-08',
                        'traffic_config': {
                            'limit_bytes': limit_500g,
                            'mode': 'sum',
                            'reset_mode': 'auto',
                            'warn_pct': 85,
                            'set_used_bytes': target_61_01,
                        },
                    })

                    adm_n1 = next(x for x in req('/api/admin/nodes')['nodes'] if x['id'] == nid)
                    pub_n1 = next(x for x in req('/api/nodes')['nodes'] if x['id'] == nid)
                    self.assertEqual(adm_n1['traffic_quota']['used_bytes'], target_61_01)
                    self.assertEqual(pub_n1['traffic_quota']['used_bytes'], target_61_01)
                    self.assertEqual(pub_n1['traffic_quota']['remaining_bytes'], limit_500g - target_61_01)

                    # Permanent daily ledger remains untouched at 38.3 GB
                    ledger = req('/api/admin/traffic/daily?days=30')
                    self.assertEqual(ledger['total_rx_bytes'] + ledger['total_tx_bytes'], raw_38_3)

                    # 3. Subsequent edit without set_used_bytes preserves the calibrated offset
                    req(f'/api/admin/nodes/{nid}/edit', {
                        'name': 'JP-Pro-Node-Renamed',
                        'provider': 'ExampleCloud',
                        'price': '$21.9 / 月',
                        'expires_at': '2027-01-08',
                        'traffic_config': {
                            'limit_bytes': limit_500g,
                            'mode': 'sum',
                            'reset_mode': 'auto',
                            'warn_pct': 85,
                        },
                    })
                    adm_n2 = next(x for x in req('/api/admin/nodes')['nodes'] if x['id'] == nid)
                    self.assertEqual(adm_n2['traffic_quota']['used_bytes'], target_61_01)

                    # 4. Enable a latency task, calibrate upward to 500 GB -> triggers pause; then calibrate downward to 12.5 GB -> resumes!
                    req('/api/admin/latency/intl-config', {'node_ids': [nid]})
                    req(f'/api/admin/nodes/{nid}/edit', {
                        'name': 'JP-Pro-Node-Renamed',
                        'provider': 'ExampleCloud',
                        'price': '$21.9 / 月',
                        'expires_at': '2027-01-08',
                        'traffic_config': {
                            'limit_bytes': limit_500g,
                            'mode': 'sum',
                            'reset_mode': 'auto',
                            'warn_pct': 85,
                            'set_used_bytes': limit_500g,
                        },
                    })
                    hb_paused = req('/api/agent/heartbeat', {
                        'hostname': 'jp-pro', 'os': 'Debian 13', 'agent_version': '2.12.1',
                        'uptime_seconds': 210, 'ipv6_configured': True,
                        'metrics': mk_metrics(1000 + rx_part, 2000 + tx_part),
                    }, bearer=atok)
                    self.assertEqual(hb_paused['targets'], [])

                    target_12_5 = round(12.5 * gb)
                    req(f'/api/admin/nodes/{nid}/edit', {
                        'name': 'JP-Pro-Node-Renamed',
                        'provider': 'ExampleCloud',
                        'price': '$21.9 / 月',
                        'expires_at': '2027-01-08',
                        'traffic_config': {
                            'limit_bytes': limit_500g,
                            'mode': 'sum',
                            'reset_mode': 'auto',
                            'warn_pct': 85,
                            'set_used_bytes': target_12_5,
                        },
                    })
                    hb_resumed = req('/api/agent/heartbeat', {
                        'hostname': 'jp-pro', 'os': 'Debian 13', 'agent_version': '2.12.1',
                        'uptime_seconds': 220, 'ipv6_configured': True,
                        'metrics': mk_metrics(1000 + rx_part, 2000 + tx_part),
                    }, bearer=atok)
                    self.assertGreater(len(hb_resumed['targets']), 0)
                    adm_n3 = next(x for x in req('/api/admin/nodes')['nodes'] if x['id'] == nid)
                    self.assertEqual(adm_n3['traffic_quota']['used_bytes'], target_12_5)

                    # 5. Next billing cycle rollover automatically drops previous cycle's manual offset
                    next_reset_str = adm_n3['traffic_quota']['next_reset']
                    y, m, d = (int(p) for p in next_reset_str.split('-'))
                    future_ts = int(dt.datetime(y, m, d, 12, 0, tzinfo=traffic_ledger.BEIJING_TZ).timestamp())
                    with srv.connection() as conn:
                        nrow = conn.execute('SELECT * FROM nodes WHERE id=?', (nid,)).fetchone()
                        q_future = traffic_ledger.evaluate_quotas_batch(conn, [nrow], now_ts=future_ts)[nid]
                        self.assertEqual(q_future['used_bytes'], 0)
                finally:
                    srv.shutdown()


if __name__ == '__main__':
    unittest.main()
