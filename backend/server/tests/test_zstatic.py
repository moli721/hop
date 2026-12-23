"""Unit and integration tests for Zstatic CDN 31-province 3-carrier catalog and sync."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from hop.monitoring.latency_settings import ALL_CN_DISPLAY_ITEMS, save_cn_latency_display
from hop.monitoring.observations import build_node_latency_detail, validate_observation_batch
from hop.schema import SCHEMA
from hop.server import HopServer
from hop.catalogs.zstatic import (
    BUILTIN_PROVINCE_CODES,
    builtin_zstatic_targets,
    parse_zstatic_catalog,
    sync_zstatic_targets,
)


class ZstaticCatalogTests(unittest.TestCase):
    def test_builtin_catalog_covers_all_31_provinces_x_3_carriers(self) -> None:
        targets = builtin_zstatic_targets('dualstack')
        self.assertEqual(len(BUILTIN_PROVINCE_CODES), 31)
        self.assertEqual(len(targets), 93)
        provinces = {t['region'] for t in targets}
        self.assertEqual(len(provinces), 31)
        for t in targets:
            self.assertEqual(t['category'], 'cn')
            self.assertIn(t['carrier'], ('电信', '联通', '移动'))
            self.assertTrue(t['host'].endswith('-dualstack.ip.zstaticcdn.com'))
            self.assertEqual(t['port'], 80)
            self.assertEqual(t['trace_enabled'], 1)

    def test_parse_zstatic_catalog_and_mode_rewrite(self) -> None:
        sample = {
            'UpdatedAt': '2026-11-29T11:22:24Z',
            'ProvinceNodes': [
                {
                    'province': '广东',
                    'carriers': {
                        'telecom': 'gd-ct-v4.ip.zstaticcdn.com:80',
                        'unicom': 'gd-cu-v4.ip.zstaticcdn.com:80',
                        'mobile': 'gd-cm-v4.ip.zstaticcdn.com:80',
                    },
                },
                {
                    'province': '恶意省',
                    'carriers': {
                        'telecom': '127.0.0.1:80',
                        'unicom': 'evil.example.com:80',
                    },
                },
            ],
        }
        parsed, updated = parse_zstatic_catalog(sample, mode='dualstack')
        self.assertEqual(updated, '2026-11-29T11:22:24Z')
        self.assertEqual(len(parsed), 3)
        self.assertEqual({t['host'] for t in parsed}, {
            'gd-ct-dualstack.ip.zstaticcdn.com',
            'gd-cu-dualstack.ip.zstaticcdn.com',
            'gd-cm-dualstack.ip.zstaticcdn.com',
        })
        parsed_v6, _ = parse_zstatic_catalog(sample, mode='ipv6')
        self.assertTrue(all(t['host'].endswith('-v6.ip.zstaticcdn.com') for t in parsed_v6))

    def test_sync_idempotency_and_mode_switch(self) -> None:
        conn = sqlite3.connect(':memory:')
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        first = sync_zstatic_targets(conn, builtin_zstatic_targets('dualstack'))
        self.assertEqual(first, {'total': 93, 'created': 93, 'updated': 0, 'unchanged': 0})
        second = sync_zstatic_targets(conn, builtin_zstatic_targets('dualstack'))
        self.assertEqual(second, {'total': 93, 'created': 0, 'updated': 0, 'unchanged': 93})
        switched = sync_zstatic_targets(conn, builtin_zstatic_targets('ipv4'))
        self.assertEqual(switched, {'total': 93, 'created': 0, 'updated': 93, 'unchanged': 0})
        conn.close()

    def test_large_batch_93_targets_x_dualstack_validation_and_peak_map(self) -> None:
        conn = sqlite3.connect(':memory:')
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        sync_zstatic_targets(conn, builtin_zstatic_targets('dualstack'))
        rows = [dict(r) for r in conn.execute("SELECT id,category,region,carrier,trace_enabled FROM observation_targets")]
        valid = {r['id']: r for r in rows}
        now = 1765112400  # 2025-12-07 21:00 UTC+8 (peak hour)
        lat_in = []
        for idx, r in enumerate(rows):
            for fam in ('ipv4', 'ipv6'):
                lat_in.append({
                    'target_id': r['id'],
                    'family': fam,
                    'status': 'ok',
                    'rtt_ms': round(35.0 + (idx % 31) * 4.5 + (0 if fam == 'ipv4' else 6.0), 1),
                    'measured_at': now,
                })
        self.assertEqual(len(lat_in), 186)
        lats, traces = validate_observation_batch({'latencies': lat_in, 'traces': []}, valid, now=now)
        self.assertEqual(len(lats), 186)
        self.assertEqual(traces, [])
        for item in lats:
            conn.execute(
                'INSERT INTO latency_samples(node_id,target_id,family,bucket,measured_at,status,rtt_ms) VALUES(?,?,?,?,?,?,?)',
                (1, item['target_id'], item['family'], now // 300 * 300, item['measured_at'], item['status'], item['rtt_ms']),
            )
        save_cn_latency_display(conn, {'items': ALL_CN_DISPLAY_ITEMS})
        detail = build_node_latency_detail(conn, 1, '24h', 'ipv4', now=now)
        self.assertEqual(len(detail['cn_targets']), 93)
        self.assertEqual(len(detail['province_map']), 31)
        self.assertIsNotNone(detail['province_map']['广东']['综合']['median_ms'])
        self.assertIsNotNone(detail['province_map']['广东']['综合']['peak_median_ms'])
        self.assertIsNotNone(detail['province_map']['西藏']['电信']['peak_median_ms'])
        conn.close()

    def test_server_auto_seed_and_sync_endpoint(self) -> None:
        admin_key = 'A' * 43
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'hop.sqlite3'
            srv = HopServer(('127.0.0.1', 0), db, admin_key, 'http://127.0.0.1:1', auto_seed_cn=True)
            t = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
            t.start()
            base = f'http://127.0.0.1:{srv.server_port}'
            try:
                req = urllib.request.Request(
                    base + '/api/admin/targets',
                    headers={'Authorization': 'Bearer ' + admin_key},
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    data = json.loads(r.read())
                cn_targets = [x for x in data['targets'] if x['category'] == 'cn']
                intl_targets = [x for x in data['targets'] if x['category'] == 'intl']
                self.assertEqual(len(cn_targets), 93)
                self.assertEqual(len(intl_targets), 61)

                sync_req = urllib.request.Request(
                    base + '/api/admin/targets/sync-zstatic',
                    data=json.dumps({'mode': 'dualstack', 'source': 'builtin'}).encode('utf-8'),
                    headers={
                        'Authorization': 'Bearer ' + admin_key,
                        'Content-Type': 'application/json',
                    },
                    method='POST',
                )
                with urllib.request.urlopen(sync_req, timeout=5) as r:
                    res = json.loads(r.read())
                self.assertTrue(res['ok'])
                self.assertEqual(res['source'], 'builtin')
                self.assertEqual(res['total'], 93)
                self.assertEqual(res['unchanged'], 93)
            finally:
                srv.shutdown()
                srv.server_close()

            # Provinces that an older version had switched off can be measured again after a restart.
            with sqlite3.connect(db) as c:
                c.execute("UPDATE observation_targets SET enabled=0 WHERE region='广东' OR category='intl'")
            HopServer(('127.0.0.1', 0), db, admin_key, 'http://127.0.0.1:1').server_close()
            with sqlite3.connect(db) as c:
                self.assertEqual(c.execute('SELECT category,sum(enabled) FROM observation_targets GROUP BY 1 ORDER BY 1').fetchall(),
                                 [('cn', 93), ('intl', 0)])


if __name__ == '__main__':
    unittest.main()
