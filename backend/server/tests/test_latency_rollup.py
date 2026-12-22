"""Tests for latency rollup tiers, retention, tiered reads and summary equivalence."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from hop.monitoring.latency_rollup import (
    WM_1H_KEY,
    WM_5M_KEY,
    delete_target_samples,
    drain_latency_purge_queue,
    enqueue_latency_purge,
    ensure_rollup_schema,
    get_watermark,
    recent_sample_counts,
    run_latency_maintenance,
    tiered_rows,
)
from hop.monitoring.observations import build_network_summaries, build_node_latency_detail
from hop.server import ADMIN_SCHEMA, SCHEMA

NOW = 1_800_000_000 // 3600 * 3600 + 1800  # fixed, half past an hour


class RollupTests(unittest.TestCase):
    """Verify rollups match raw-sample statistics and keep reads complete."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / 'r.sqlite3')
        with self.connect() as c:
            c.executescript(SCHEMA)
            c.executescript(ADMIN_SCHEMA)
            for col, kind in (('sent', 'INTEGER NOT NULL DEFAULT 1'), ('lost', 'INTEGER NOT NULL DEFAULT 0')):
                cols = {r[1] for r in c.execute('PRAGMA table_info(latency_samples)')}
                if col not in cols:
                    c.execute(f'ALTER TABLE latency_samples ADD COLUMN {col} {kind}')
            ot_cols = {r[1] for r in c.execute('PRAGMA table_info(observation_targets)')}
            for col, ddl in (('protocol', "TEXT NOT NULL DEFAULT 'tcp'"), ('interval_sec', 'INTEGER NOT NULL DEFAULT 60'), ('sort_order', 'INTEGER NOT NULL DEFAULT 0')):
                if col not in ot_cols:
                    c.execute(f'ALTER TABLE observation_targets ADD COLUMN {col} {ddl}')
            ensure_rollup_schema(c)
            c.execute("INSERT INTO nodes(id,name,provider,location,specs,price,published) VALUES (1,'n','','','','',1)")
            c.execute("INSERT INTO observation_targets(id,name,category,region,carrier,host,port,created_at) VALUES (1,'上海电信','cn','上海','电信','sh.example.com',80,0)")
            c.execute("INSERT INTO observation_targets(id,name,category,region,carrier,host,port,created_at) VALUES (2,'北京联通','cn','北京','联通','bj.example.com',80,0)")
            rows = []
            # 3 days of one-minute samples for 2 targets x 2 families; every 7th sample fails.
            for i in range(3 * 1440):
                at = NOW - (3 * 86400) + i * 60
                for tid in (1, 2):
                    for fam, base in (('ipv4', 30.0), ('ipv6', 45.0)):
                        failed = (i + tid) % 7 == 0
                        rtt = None if failed else base + tid + (i % 10)
                        rows.append((1, tid, fam, at // 60 * 60, at, 'failed' if failed else 'ok', rtt, 3, 3 if failed else (1 if i % 11 == 0 else 0)))
            c.executemany(
                'INSERT INTO latency_samples(node_id,target_id,family,bucket,measured_at,status,rtt_ms,sent,lost) VALUES(?,?,?,?,?,?,?,?,?)',
                rows,
            )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.db, timeout=5)
        c.row_factory = sqlite3.Row
        try:
            with c:
                yield c
        finally:
            c.close()

    def test_rollup_preserves_packet_totals_and_purges_raw(self) -> None:
        with self.connect() as c:
            raw_sent, raw_lost = c.execute('SELECT sum(sent),sum(lost) FROM latency_samples WHERE bucket<?', (NOW // 300 * 300,)).fetchone()
            summary_before = build_network_summaries(c, [1], now=NOW)
        stats = run_latency_maintenance(self.connect, now=NOW, raw_retention=8 * 3600)
        self.assertGreater(stats['purged_raw'], 0)
        self.assertGreater(stats['rolled_5m'], 0)
        self.assertGreater(stats['rolled_1h'], 0)
        with self.connect() as c:
            wm5, wm1 = get_watermark(c, WM_5M_KEY), get_watermark(c, WM_1H_KEY)
            self.assertEqual(wm5, NOW // 300 * 300)
            self.assertEqual(wm1, NOW // 3600 * 3600)
            r_sent, r_lost, r_n = c.execute('SELECT sum(sent),sum(lost),sum(samples) FROM latency_rollup_5m').fetchone()
            self.assertEqual((r_sent, r_lost), (raw_sent, raw_lost))
            h_sent, h_lost = c.execute('SELECT sum(sent),sum(lost) FROM latency_rollup_1h WHERE bucket<?', (wm1,)).fetchone()
            f_sent, f_lost = c.execute('SELECT sum(sent),sum(lost) FROM latency_rollup_5m WHERE bucket<?', (wm1,)).fetchone()
            self.assertEqual((h_sent, h_lost), (f_sent, f_lost))
            self.assertGreater(r_n, 0)
            oldest_raw = c.execute('SELECT min(bucket) FROM latency_samples').fetchone()[0]
            self.assertEqual(oldest_raw, NOW - 8 * 3600)
            summary_after = build_network_summaries(c, [1], now=NOW)
        for region, carrier in (('上海', '电信'), ('北京', '联通')):
            for fam in ('ipv4', 'ipv6'):
                before = summary_before[1]['cn'][region][carrier][fam]
                after = summary_after[1]['cn'][region][carrier][fam]
                # Loss rate is exact; median of hourly averages stays within a few ms.
                self.assertAlmostEqual(before['all']['fail_rate'], after['all']['fail_rate'], delta=0.6)
                self.assertAlmostEqual(before['peak']['fail_rate'], after['peak']['fail_rate'], delta=0.6)
                self.assertLess(abs(before['all']['median_ms'] - after['all']['median_ms']), 3.0)
                self.assertLess(abs(before['peak']['median_ms'] - after['peak']['median_ms']), 3.0)
                self.assertAlmostEqual(before['all']['samples'], after['all']['samples'], delta=before['all']['samples'] * 0.02 + 5)

    def test_default_tier_retention_and_monthly_detail(self) -> None:
        # Seed watermarks before adding historical rows to avoid rolling a year of empty buckets.
        run_latency_maintenance(self.connect, now=NOW)
        raw_start = NOW - 3 * 86400
        five_start = NOW - 30 * 86400
        hour_start = NOW - 365 * 86400 + 1800  # first whole hour after the cutoff
        monthly_point = NOW - 29 * 86400 - 1800
        with self.connect() as c:
            c.execute(
                "INSERT INTO latency_samples(node_id,target_id,family,bucket,measured_at,status,rtt_ms,sent,lost) "
                "VALUES(1,1,'ipv4',?,?,'ok',12,3,0)",
                (raw_start - 60, raw_start - 60),
            )
            for table, buckets in (
                ('latency_rollup_5m', [five_start - 300, five_start]),
                ('latency_rollup_1h', [hour_start - 3600, hour_start, monthly_point]),
            ):
                c.executemany(
                    f"INSERT INTO {table}(node_id,target_id,family,bucket,measured_at,status,rtt_ms,sent,lost,samples) "
                    "VALUES(1,1,'ipv4',?,?,'ok',12,3,0,1)",
                    [(b, b) for b in buckets],
                )
        stats = run_latency_maintenance(self.connect, now=NOW)
        for key in ('purged_raw', 'purged_5m', 'purged_1h'):
            self.assertEqual(stats[key], 1, key)
        with self.connect() as c:
            for table, start in (
                ('latency_samples', raw_start),
                ('latency_rollup_5m', five_start),
                ('latency_rollup_1h', hour_start),
            ):
                self.assertEqual(c.execute(f'SELECT min(bucket) FROM {table}').fetchone()[0], start, table)
            detail = build_node_latency_detail(c, 1, range_name='30d', family='ipv4', now=NOW)
            self.assertEqual(detail['window_seconds'], 30 * 86400)
            points = next(t['points'] for t in detail['cn_targets'] if t['target_id'] == 1)
            self.assertEqual(points[0]['at'], monthly_point)
            self.assertEqual(points[-1]['at'], NOW - 60)
        stats = run_latency_maintenance(
            self.connect, now=NOW, rollup_5m_retention=29 * 86400, rollup_1h_retention=364 * 86400,
        )
        self.assertEqual((stats['purged_raw'], stats['purged_5m'], stats['purged_1h']), (0, 1, 1))

    def test_tiered_reads_cover_raw_tail_and_detail_ranges(self) -> None:
        run_latency_maintenance(self.connect, now=NOW)
        with self.connect() as c:
            c.execute(
                'INSERT INTO latency_samples(node_id,target_id,family,bucket,measured_at,status,rtt_ms,sent,lost) VALUES(1,1,?,?,?,?,?,3,0)',
                ('ipv4', NOW + 60, NOW + 61, 'ok', 12.5),
            )
            rows = list(tiered_rows(c, '5m', NOW - 3600, node_ids=[1], family='ipv4', target_ids=[1]))
            self.assertTrue(rows)
            self.assertEqual(rows[-1][3], NOW + 61)
            self.assertEqual([r[3] for r in rows], sorted(r[3] for r in rows))
            for rng in ('1h', '24h', '7d'):
                d = build_node_latency_detail(c, 1, rng, 'ipv4', now=NOW + 120)
                sh = next(t for t in d['cn_targets'] if t['target_id'] == 1)
                self.assertIsNotNone(sh['stats']['median_ms'], rng)
                self.assertTrue(sh['points'], rng)
                self.assertIsNotNone(sh['peak_stats']['median_ms'], rng)

    def test_counts_and_target_delete_cover_every_tier(self) -> None:
        with self.connect() as c:
            before = recent_sample_counts(c, NOW - 86400)
        run_latency_maintenance(self.connect, now=NOW)
        with self.connect() as c:
            after = recent_sample_counts(c, NOW - 86400)
            for tid in (1, 2):
                for fam in ('ipv4', 'ipv6'):
                    self.assertLessEqual(abs(before[tid][fam] - after[tid][fam]), 5)
            delete_target_samples(c, 1)
            for table in ('latency_samples', 'latency_rollup_5m', 'latency_rollup_1h'):
                self.assertEqual(c.execute(f'SELECT count(*) FROM {table} WHERE target_id=1').fetchone()[0], 0, table)
                self.assertGreater(c.execute(f'SELECT count(*) FROM {table} WHERE target_id=2').fetchone()[0], 0, table)
            plan = ' '.join(str(r[3]) for r in c.execute('EXPLAIN QUERY PLAN DELETE FROM latency_samples WHERE target_id=1'))
            self.assertIn('latency_target_idx', plan)

    def test_maintenance_is_idempotent(self) -> None:
        run_latency_maintenance(self.connect, now=NOW)
        with self.connect() as c:
            first = c.execute('SELECT count(*),sum(sent) FROM latency_rollup_5m').fetchone()
        run_latency_maintenance(self.connect, now=NOW)
        with self.connect() as c:
            second = c.execute('SELECT count(*),sum(sent) FROM latency_rollup_5m').fetchone()
        self.assertEqual(tuple(first), tuple(second))

    def test_1h_tier_bridges_through_5m_to_raw_tail_and_skips_unavailable(self) -> None:
        run_latency_maintenance(self.connect, now=NOW)
        with self.connect() as c:
            # NOW is half past the hour (:30). Advance 10 min (:40) so 5m buckets
            # between NOW and NOW+600 roll into 5m tier while 1h watermark stays at :00.
            extra = [
                (1, 1, 'ipv4', NOW + 300, NOW + 310, 'ok', 25.0, 3, 0),
                (1, 1, 'ipv4', NOW + 600, NOW + 610, 'ok', 27.0, 3, 0),
                (1, 1, 'ipv6', NOW + 600, NOW + 610, 'unavailable', None, 0, 0),
            ]
            c.executemany(
                'INSERT OR REPLACE INTO latency_samples(node_id,target_id,family,bucket,measured_at,status,rtt_ms,sent,lost) VALUES(?,?,?,?,?,?,?,?,?)',
                extra,
            )
        run_latency_maintenance(self.connect, now=NOW + 600)
        with self.connect() as c:
            rows_v4 = list(tiered_rows(c, '1h', NOW - 86400, node_ids=[1], family='ipv4', target_ids=[1]))
            rows_v6 = list(tiered_rows(c, '1h', NOW - 86400, node_ids=[1], family='ipv6', target_ids=[1]))
        self.assertTrue(any(r[3] == NOW + 310 for r in rows_v4))
        self.assertEqual(rows_v4[-1][3], NOW + 610)
        self.assertEqual([r[3] for r in rows_v4], sorted(r[3] for r in rows_v4))
        self.assertFalse(any(r[4] == 'unavailable' for r in rows_v6))

    def test_filtered_tiers_use_primary_key_ranges_and_match_broad_reads(self) -> None:
        since = NOW - 86400 + 1
        with self.connect() as c:
            filters = dict(node_ids=[1, 1], family='ipv4', target_ids=[2, 1, 2])
            raw = list(tiered_rows(c, 'raw', since, **filters))
            self.assertEqual(raw, list(tiered_rows(c, '1h', since, **filters)))
            self.assertTrue(all(row[3] >= since for row in raw))
            self.assertFalse(list(tiered_rows(c, 'raw', since, node_ids=[], family='ipv4', target_ids=[1])))
            self.assertFalse(list(tiered_rows(c, 'raw', since, node_ids=[1], family='ipv4', target_ids=[])))

        run_latency_maintenance(self.connect, now=NOW)
        with self.connect() as c:
            statements = []
            c.set_trace_callback(statements.append)
            rows = list(tiered_rows(c, '1h', since, **filters))
            c.set_trace_callback(None)
            self.assertEqual([r[3] for r in rows], sorted(r[3] for r in rows))
            self.assertCountEqual(rows, tiered_rows(c, '1h', since, node_ids=[1], family='ipv4'))
            reads = [sql for sql in statements if 'FROM latency_' in sql]
            self.assertEqual(len(reads), 6)  # Two targets, three tiers each.
            for sql in reads:
                plan = ' '.join(r[3] for r in c.execute('EXPLAIN QUERY PLAN ' + sql))
                self.assertIn('sqlite_autoindex_latency_samples_1' if 'FROM latency_samples' in sql
                              else 'PRIMARY KEY', plan)
                for column in ('node_id=', 'target_id=', 'family=', 'bucket>'):
                    self.assertIn(column, plan)
                self.assertNotIn('TEMP B-TREE', plan)

    def test_tail_query_uses_node_bucket_index_without_temp_btree(self) -> None:
        run_latency_maintenance(self.connect, now=NOW)
        with self.connect() as c:
            wm5 = get_watermark(c, WM_5M_KEY)
            self.assertIsNotNone(wm5)
            plan_rows = c.execute(
                "EXPLAIN QUERY PLAN SELECT node_id,target_id,family,measured_at,status,rtt_ms,sent,lost,1 "
                "FROM latency_samples WHERE bucket>=? AND +measured_at>=? AND status!='unavailable' AND node_id IN (1)",
                (wm5, NOW - 7 * 86400),
            ).fetchall()
            plan = ' | '.join(str(r[3]) for r in plan_rows)
            self.assertIn('latency_node_bucket_idx', plan)
            self.assertNotIn('latency_node_idx', plan)
            self.assertNotIn('TEMP B-TREE', plan)

    def test_async_purge_queue_micro_batches_and_target_cutoff_isolation(self) -> None:
        with self.connect() as c:
            c.execute("INSERT INTO nodes(id,name,provider,location,specs,price,published) VALUES (2,'n2','','','','',1)")
            c.executemany(
                'INSERT INTO latency_samples(node_id,target_id,family,bucket,measured_at,status,rtt_ms,sent,lost) '
                'VALUES(2,2,?,?,?,?,?,3,0)',
                [('ipv4', NOW - 7200 + idx * 60, NOW - 7200 + idx * 60 + 2, 'ok', 22.0) for idx in range(110)],
            )
        run_latency_maintenance(self.connect, now=NOW)
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            for table in ('latency_samples', 'latency_rollup_5m', 'latency_rollup_1h'):
                self.assertGreater(
                    c.execute(f'SELECT count(*) FROM {table} WHERE node_id=1').fetchone()[0], 0, table
                )
            enqueue_latency_purge(c, 'node', 1, now=NOW)
            self.assertEqual(
                c.execute('SELECT count(*) FROM latency_purge_queue').fetchone()[0], 1
            )

        removed_node = drain_latency_purge_queue(self.connect, batch_size=120, sleep_sec=0.0)
        self.assertGreater(removed_node, 200)
        with self.connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM latency_purge_queue').fetchone()[0], 0)
            for table in ('latency_samples', 'latency_rollup_5m', 'latency_rollup_1h'):
                self.assertEqual(
                    c.execute(f'SELECT count(*) FROM {table} WHERE node_id=1').fetchone()[0], 0, table
                )
                self.assertGreater(
                    c.execute(f'SELECT count(*) FROM {table} WHERE node_id=2').fetchone()[0], 0, table
                )

        # Target purge records max_measured_at and advances target_id_counter, never erasing newer rows.
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            enqueue_latency_purge(c, 'target', 2, now=NOW)
            counter_val = c.execute('SELECT last_id FROM target_id_counter WHERE id=1').fetchone()[0]
            self.assertGreaterEqual(counter_val, 2)
            # Simulate a post-cutoff row inserted with measured_at > NOW
            c.execute(
                'INSERT INTO latency_samples(node_id,target_id,family,bucket,measured_at,status,rtt_ms,sent,lost) '
                'VALUES(2,2,?,?,?,?,?,3,0)',
                ('ipv4', NOW + 120, NOW + 125, 'ok', 18.0),
            )
        removed_target = drain_latency_purge_queue(self.connect, batch_size=100, sleep_sec=0.0)
        self.assertGreater(removed_target, 0)
        with self.connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM latency_purge_queue').fetchone()[0], 0)
            rem = c.execute('SELECT measured_at FROM latency_samples WHERE target_id=2').fetchall()
            self.assertEqual([r[0] for r in rem], [NOW + 125])


if __name__ == '__main__':
    unittest.main()
