"""Unit tests for the built-in international latency catalog and sync."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import time
import unittest

from hop.catalogs.intl import (
    AWS_REGION_SPECS,
    CONTINENT_ORDER,
    builtin_intl_targets,
    intl_target_meta,
    sync_intl_targets,
)
from hop.monitoring.observations import build_node_latency_detail
from hop.server import HopServer


class IntlCatalogTests(unittest.TestCase):
    def test_builtin_catalog_counts_and_metadata(self) -> None:
        targets = builtin_intl_targets()
        aws = [t for t in targets if t['carrier'] == 'AWS']
        web = [t for t in targets if t['carrier'] == '网站']
        cdn = [t for t in targets if t['carrier'] == 'CDN']
        tg = [t for t in targets if t['carrier'] == 'Telegram']
        self.assertEqual(len(aws), len(AWS_REGION_SPECS))
        self.assertEqual(len(aws), 36)
        self.assertEqual(len(web), 12)
        self.assertEqual(len(cdn), 8)
        self.assertEqual(len(tg), 5)
        self.assertEqual(len(targets), 61)
        for t in aws:
            self.assertIn(t['region'], CONTINENT_ORDER)
            self.assertIn('s3.dualstack.', t['host'])
            meta = intl_target_meta(t['host'], t['region'])
            self.assertEqual(meta['continent'], t['region'])
            self.assertEqual(len(meta['country']), 2)
            self.assertTrue(meta['region_code'])

    def test_sync_idempotency_and_auto_seed_on_https(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, 'hop.sqlite3')
            srv = HopServer(('127.0.0.1', 0), db_path, 'A' * 43, 'https://demo.example')
            srv.server_close()
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            try:
                cnt = conn.execute("SELECT count(*) FROM observation_targets WHERE category='intl'").fetchone()[0]
                self.assertEqual(cnt, 61)
                second = sync_intl_targets(conn, builtin_intl_targets())
                self.assertEqual(second['created'], 0)
                self.assertEqual(second['updated'], 0)
                self.assertEqual(second['unchanged'], 61)

                # Seed sample data for one AWS target and verify latency detail response
                now = int(time.time())
                conn.execute(
                    "INSERT INTO nodes(id,name,provider,location,specs,price,published,agent_hash,last_seen) "
                    "VALUES(1,'Demo','P','US','1c','',1,'h1',?)",
                    (now,),
                )
                hk_id = conn.execute(
                    "SELECT id FROM observation_targets WHERE category='intl' AND name='香港'"
                ).fetchone()[0]
                for step in range(15):
                    ts = (now // 300) * 300 - (14 - step) * 300
                    conn.execute(
                        "INSERT INTO latency_samples(node_id,target_id,family,bucket,measured_at,status,rtt_ms) VALUES(?,?,?,?,?,?,?)",
                        (1, hk_id, 'ipv4', ts, ts, 'ok', 60.0 + step * 0.5),
                    )
                conn.commit()
                detail = build_node_latency_detail(conn, 1, '24h', 'ipv4', now=now)
                aws_items = detail['intl_groups'].get('AWS', [])
                self.assertEqual(len(aws_items), 36)
                hk = next(x for x in aws_items if x['name'] == '香港')
                self.assertEqual(hk['continent'], '亚洲')
                self.assertEqual(hk['country'], 'HK')
                self.assertEqual(hk['region_code'], 'ap-east-1')
                self.assertEqual(len(hk['points']), 15)
                self.assertEqual(len(hk['recent']), 10)
            finally:
                conn.close()


if __name__ == '__main__':
    unittest.main()
