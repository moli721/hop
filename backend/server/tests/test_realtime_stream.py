"""Real HTTP coverage for incremental heartbeats, live traffic and detached SSE."""

import hashlib
import json
import os
import secrets
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path
from unittest.mock import mock_open, patch

from hop import server


HEARTBEAT = '/api/agent/heartbeat'
# Above the exact-integer range of a double, so a float round-trip loses bytes.
RX_BASE, TX_BASE = 2**53 + 101, 2**53 + 211


def sample(n):
    return {
        'uptime_seconds': 3600 + n,
        'ipv6_configured': False,
        'metrics': {
            'cpu_percent': n,
            'rx_total_bytes': RX_BASE + 101 * n,
            'tx_total_bytes': TX_BASE + 53 * n,
            'rx_bytes_per_second': 10 * n,
            'tx_bytes_per_second': 7 * n,
        },
    }


class SQLiteSettingsTests(unittest.TestCase):
    def test_memory_detection(self):
        with patch.object(server.sys, 'platform', 'linux'):
            for kb, expected in ((3584 * 1024 - 1, False), (3584 * 1024, True)):
                with patch('builtins.open', mock_open(read_data=f'MemTotal: {kb} kB\n')):
                    self.assertEqual(server.high_memory_host(), expected)
        with patch.object(server.sys, 'platform', 'win32'):
            self.assertFalse(server.high_memory_host())

    def test_sqlite_pragmas_and_overrides(self):
        for high, env, mmap_mb, cache_kb in (
            (False, {}, 0, 8000),
            (True, {}, 2048, 131072),
            (False, {'HOP_SQLITE_MMAP_MB': '32', 'HOP_SQLITE_CACHE_KB': '4096'}, 32, 4096),
        ):
            with self.subTest(high=high, env=env), tempfile.TemporaryDirectory() as tmp:
                with patch.dict(os.environ), patch.object(server, 'high_memory_host', return_value=high):
                    for key in ('HOP_SQLITE_MMAP_MB', 'HOP_SQLITE_CACHE_KB'):
                        os.environ.pop(key, None)
                    os.environ.update(env)
                    with server.HopServer(('127.0.0.1', 0), Path(tmp) / 'test.db', auto_seed_cn=False) as srv:
                        self.assertEqual(srv._mmap_size, mmap_mb * 1024**2)
                        with srv.connection() as c:
                            for pragma, expected in (
                                ('cache_size', -cache_kb), ('busy_timeout', 25000), ('synchronous', 1),
                                ('journal_size_limit', (64 if high else 16) * 1024**2), ('temp_store', 2),
                            ):
                                self.assertEqual(c.execute(f'PRAGMA {pragma}').fetchone()[0], expected)
                            # SQLite builds can clamp the requested 2 GiB to a lower compile-time cap.
                            if not high:
                                self.assertEqual(c.execute('PRAGMA mmap_size').fetchone()[0], srv._mmap_size)


class RealtimeTests(unittest.TestCase):
    def start(self, *, fast_lane=True, https=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / 'hop.sqlite3'
        self.admin = secrets.token_urlsafe(32)
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        # Stay away from the next five-minute bucket and the Beijing day boundary.
        self.now = int(time.time()) // 300 * 300 + 60
        clock = patch('hop.server.time.time', lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        origin = 'https://hop.example.invalid' if https else 'http://127.0.0.1'
        self.srv = server.HopServer(
            ('127.0.0.1', 0), self.db, self.admin, origin, auto_seed_cn=False, fast_lane=fast_lane,
        )
        self.url = f'http://127.0.0.1:{self.srv.server_port}'
        self.thread = threading.Thread(target=self.srv.serve_forever, args=(0.02,), daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        if self.thread.is_alive():
            self.srv.shutdown()
            self.thread.join(2)
            self.srv.server_close()
            self.assertFalse(self.thread.is_alive())

    def request(self, path, body=None, token=None, **headers):
        if token:
            headers['Authorization'] = 'Bearer ' + token
        if body is not None:
            headers['Content-Type'] = 'application/json'
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data, headers)
        return self.http.open(req, timeout=4)

    def api(self, path, body=None, token=None):
        with self.request(path, body, token) as response:
            return json.load(response)

    def enroll(self, name='Source', limit=10**9):
        preset = self.api('/api/admin/enrollments', {
            'name': name, 'auto_publish': True,
            'traffic_config': {'limit_bytes': limit, 'mode': 'sum', 'warn_pct': 75, 'reset_mode': 'never'},
        }, self.admin)
        node = self.api('/api/agent/enroll', {'token': preset['token']})
        return node['id'], node['token']

    def seed(self, token):
        return self.api(HEARTBEAT, {
            **sample(0), 'hardware': {'vcpu': 2}, 'hostname': 'secret-host',
            'os': 'Linux Test', 'agent_version': '2.11.0', 'public_ips': {'ipv4': '8.8.8.8'},
        }, token)

    def target(self, nid):
        return self.api('/api/admin/targets', {
            'name': 'Private target', 'category': 'custom', 'target': '1.1.1.1:443',
            'protocol': 'tcp', 'interval_sec': 60, 'node_ids': [nid],
        }, self.admin)['id']

    def assert_revision(self, reply):
        cfg = {key: reply[key] for key in (
            'targets', 'probe_interval', 'speed_config', 'ipquality_config', 'benchmark_config',
            'bgp_config', 'route_config', 'block_config', 'agent_upgrade',
        ) if key in reply}
        encoded = json.dumps(cfg, sort_keys=True, separators=(',', ':')).encode()
        self.assertEqual(reply['rev'], hashlib.sha256(encoded).hexdigest()[:16])

    def test_config_delta_and_immediate_invalidation(self):
        self.start(fast_lane=None, https=True)
        self.assertTrue(self.srv.fast_lane)
        nid, token = self.enroll()
        first = self.seed(token)
        self.assertIn('targets', first)
        self.assertEqual(first['hb_interval'], 3)
        self.assert_revision(first)
        self.now += 1
        with self.request(HEARTBEAT, {**sample(1), 'config_rev': first['rev']}, token) as response:
            raw = response.read()
        self.assertLess(len(raw), 80)
        self.assertEqual(json.loads(raw), {'ok': True, 'rev': first['rev'], 'hb_interval': 3})

        tid = self.target(nid)
        changed = self.api(HEARTBEAT, {'config_rev': first['rev']}, token)
        self.assertNotEqual(changed['rev'], first['rev'])
        self.assertIn(tid, [t['id'] for t in changed['targets']])
        self.assert_revision(changed)
        trigger = self.api(f'/api/admin/nodes/{nid}/speedtest/trigger', {}, self.admin)
        speed = self.api(HEARTBEAT, {'config_rev': changed['rev']}, token)
        self.assertNotEqual(speed['rev'], changed['rev'])
        self.assertEqual(speed['speed_config']['trigger_at'], trigger['trigger_at'])
        self.assert_revision(speed)
        self.api('/api/admin/nodes/upgrade-agent', {'node_ids': [nid]}, self.admin)
        ota = self.api(HEARTBEAT, {'config_rev': speed['rev']}, token)
        self.assertNotEqual(ota['rev'], speed['rev'])
        self.assertEqual(ota['agent_upgrade']['target_version'], self.srv.latest_agent_version)
        self.assert_revision(ota)

    def test_http_metadata_request_and_explicit_empty_hostname(self):
        self.start(fast_lane=None)
        self.assertFalse(self.srv.fast_lane)
        _, token = self.enroll()
        first = self.api(HEARTBEAT, {}, token)
        self.assertTrue(first['need_meta'])
        retry = self.api(HEARTBEAT, {'config_rev': first['rev']}, token)
        self.assertTrue(retry['need_meta'])
        self.assertIn('targets', retry)
        full = self.seed(token)
        slim = self.api(HEARTBEAT, {'config_rev': full['rev']}, token)
        self.assertEqual(slim, {'ok': True, 'rev': full['rev'], 'hb_interval': 3})
        row = self.api('/api/admin/nodes', token=self.admin)['nodes'][0]
        self.assertEqual((row['hostname'], row['os'], row['agent_version']), ('secret-host', 'Linux Test', '2.11.0'))
        self.api(HEARTBEAT, {'hostname': ''}, token)
        self.assertEqual(self.api('/api/admin/nodes', token=self.admin)['nodes'][0]['hostname'], '')

    def assert_persisted(self, nid, n):
        with closing(sqlite3.connect(self.db)) as c:
            total = c.execute(
                'SELECT COALESCE(SUM(rx_bytes),0), COALESCE(SUM(tx_bytes),0) FROM node_traffic_daily WHERE node_id=?',
                (nid,),
            ).fetchone()
            row = c.execute(
                'SELECT net_rx_cursor,net_tx_cursor,hostname,os,agent_version FROM nodes WHERE id=?', (nid,),
            ).fetchone()
        self.assertEqual(total, (101 * n, 53 * n))
        self.assertEqual(row, (RX_BASE + 101 * n, TX_BASE + 53 * n, 'secret-host', 'Linux Test', '2.11.0'))

    def assert_live(self, row, n):
        self.assertEqual(row['last_seen'], self.now)
        self.assertEqual(row['metrics_at'], self.now)
        self.assertEqual(row['metrics']['cpu_percent'], n)
        self.assertEqual(row['uptime_seconds'], 3600 + n)
        self.assertEqual(row['traffic_quota']['used_bytes'], 154 * n)
        summary = row['traffic_summary']
        self.assertEqual(summary['today_rx_bytes'], 101 * n)
        self.assertEqual(summary['total_tx_bytes'], 53 * n)
        self.assertEqual(summary['peak_rx_bps'], 10 * n)

    def test_memory_only_traffic_overlay_flush_and_close(self):
        self.start(https=True)
        nid, token = self.enroll()
        rev = self.seed(token)['rev']
        for n in range(1, 6):
            self.now += 1
            with patch.object(self.srv, 'connection', wraps=self.srv.connection) as db:
                ack = self.api(HEARTBEAT, {**sample(n), 'config_rev': rev}, token)
                db.assert_not_called()
            self.assertEqual(ack, {'ok': True, 'rev': rev, 'hb_interval': 3})
            for path in ('/api/nodes/live', '/api/nodes', '/api/admin/nodes'):
                with self.subTest(second=n, path=path):
                    key = self.admin if path == '/api/admin/nodes' else None
                    self.assert_live(self.api(path, token=key)['nodes'][0], n)
        self.assert_persisted(nid, 0)
        history = self.api(f'/api/nodes/{nid}/metrics?range=live')
        self.assertEqual(history['step_seconds'], 1)
        self.assertEqual([p['seen_at'] for p in history['samples']], list(range(self.now - 5, self.now + 1)))
        self.srv.flush_dirty_heartbeats(force=True)
        self.srv.flush_dirty_heartbeats(force=True)
        self.assert_persisted(nid, 5)
        self.assert_live(self.api('/api/nodes/live')['nodes'][0], 5)
        self.now += 1
        self.api(HEARTBEAT, sample(6), token)
        self.assert_persisted(nid, 5)
        self.stop()
        self.assert_persisted(nid, 6)

    def test_quota_crossings_flush_pending_bytes_and_slow_down(self):
        self.start()
        nid, token = self.enroll(limit=1000)
        rev = self.seed(token)['rev']
        self.now += 1
        self.api(HEARTBEAT, sample(3), token)
        self.srv.flush_dirty_heartbeats(force=True)
        # Both the committed bytes and subsequent pending deltas count towards 75% and 100%.
        for n, persisted in ((4, 3), (5, 5), (6, 5), (7, 7)):
            self.now += 1
            reply = self.api(HEARTBEAT, {**sample(n), 'config_rev': rev}, token)
            self.assert_persisted(nid, persisted)
            self.assertEqual(reply['hb_interval'], 5 if n == 7 else 3)
        self.assertEqual(reply['targets'], [])
        self.assertNotEqual(reply['rev'], rev)

    def test_failed_multi_node_flush_preserves_pending_bytes_for_retry(self):
        self.start()
        nodes = [self.enroll(name) for name in ('First', 'Second')]
        for _, token in nodes:
            self.seed(token)
        self.now += 1
        for _, token in nodes:
            self.api(HEARTBEAT, sample(1), token)
        with self.srv.connection() as c:
            c.execute("""
                CREATE TRIGGER fail_second BEFORE INSERT ON node_traffic_daily
                WHEN EXISTS (SELECT 1 FROM node_traffic_daily WHERE rx_bytes > 0)
                BEGIN SELECT RAISE(ABORT, 'test flush failure'); END
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'test flush failure'):
            self.srv.flush_dirty_heartbeats(force=True)
        with self.srv.connection() as c:
            c.execute('DROP TRIGGER fail_second')
        for nid, _ in nodes:
            self.assert_persisted(nid, 0)
        for row in self.api('/api/nodes/live')['nodes']:
            self.assert_live(row, 1)
        self.srv.flush_dirty_heartbeats(force=True)
        for nid, _ in nodes:
            self.assert_persisted(nid, 1)

    def test_interval_flush_and_revocation_do_not_lose_buffered_bytes(self):
        self.start()
        nid, token = self.enroll()
        self.seed(token)
        self.now += 14
        self.api(HEARTBEAT, sample(1), token)
        self.srv.flush_dirty_heartbeats()
        self.assert_persisted(nid, 0)
        self.now += 1
        self.api(HEARTBEAT, sample(2), token)
        self.assert_persisted(nid, 2)
        self.now += 1
        self.api(HEARTBEAT, sample(3), token)
        self.assert_persisted(nid, 2)
        self.api(f'/api/admin/nodes/{nid}/revoke', {}, self.admin)
        with self.assertRaises(urllib.error.HTTPError) as denied:
            self.request(HEARTBEAT, sample(4), token)
        with denied.exception as error:
            self.assertEqual(error.code, 401)
        self.assert_persisted(nid, 3)

    def test_due_task_and_bucket_boundary_force_sync(self):
        self.start()
        self.now = self.now // 300 * 300 + 295
        nid, token = self.enroll()
        rev = self.seed(token)['rev']
        self.api('/api/admin/scheduled-tasks', {
            'kind': 'speedtest', 'node_ids': [nid], 'run_at': self.now + 3,
        }, self.admin)
        for n in range(1, 6):
            self.now += 1
            reply = self.api(HEARTBEAT, {**sample(n), 'config_rev': rev}, token)
            if n == 3:
                self.assertEqual(reply['speed_config']['trigger_at'], self.now)
                self.assertNotEqual(reply['rev'], rev)
                rev = reply['rev']
            else:
                self.assertEqual(reply, {'ok': True, 'rev': rev, 'hb_interval': 3})
            self.assert_persisted(nid, (1, 1, 3, 3, 5)[n - 1])
        with self.srv.connection() as c:
            for table in ('heartbeats', 'telemetry_history'):
                buckets = c.execute(f'SELECT bucket FROM {table} WHERE node_id=? ORDER BY bucket', (nid,))
                self.assertEqual([row[0] for row in buckets], [self.now - 300, self.now])

    def test_load_history_keeps_averages_and_peaks(self):
        self.start()
        self.now = start = self.now // 300 * 300 + 300
        nid, token = self.enroll()
        # A calm minute with one spike, then a minute at another level.
        for cpu in (10, 10, 90, 10) + (40,) * 4:
            self.api(HEARTBEAT, {'metrics': {'cpu_percent': cpu, 'memory_used_bytes': 100, 'memory_total_bytes': 200}}, token)
            self.now += 15
        read = lambda period: [
            (s['seen_at'], s['metrics']['cpu_percent'], s['metrics'].get('peak', {}).get('cpu_percent'))
            for s in self.api(f'/api/nodes/{nid}/metrics?range={period}')['samples']]
        self.assertEqual(read('1h'), [(start, 30, 90), (start + 60, 40, 40)])
        self.assertEqual(len(read('live')), 8)
        self.srv.flush_dirty_heartbeats(force=True)
        self.assertEqual(read('4h'), [(self.now - 15, 35, 90)])
        # A restarted server has nothing in memory; the hour falls back to what is stored.
        self.srv.live_telemetry.clear()
        self.assertEqual(read('1h'), [(self.now - 15, 35, 90)])

    def test_thirty_day_history_covers_both_ends(self):
        self.start()
        nid, token = self.enroll()
        self.seed(token)
        latency = self.api(f'/api/nodes/{nid}/latency?range=30d')
        self.assertEqual((latency['range'], latency['window_seconds']), ('30d', 30 * 86400))
        end = self.now // 300 * 300
        begin = end - 30 * 86400
        with self.srv.connection() as c:
            c.executemany(
                'INSERT INTO telemetry_history(node_id,bucket,metrics_at,metrics_json) VALUES(?,?,?,?)',
                ((nid, t, t, '{}') for t in range(begin, end, 300)),
            )
        for days in (7, 30):
            result = self.api(f'/api/nodes/{nid}/metrics?range={days}d')
            timestamps = [row['seen_at'] for row in result['samples']]
            cutoff = self.now - days * 86400
            self.assertGreaterEqual(timestamps[0], cutoff)
            self.assertLess(timestamps[0], cutoff + 1800)
            self.assertGreater(timestamps[-1], self.now - 1800)
            self.assertEqual(timestamps, sorted(set(timestamps)))
            self.assertLessEqual(max(b - a for a, b in zip(timestamps, timestamps[1:])), 1800)

    def stream(self, path, **headers):
        response = self.request(path, **headers)
        self.addCleanup(response.close)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers['Content-Type'], 'text/event-stream; charset=utf-8')
        self.assertEqual(response.headers['Cache-Control'], 'no-cache, no-transform')
        self.assertEqual(response.headers['X-Accel-Buffering'], 'no')
        self.assertEqual(response.headers['Connection'], 'close')
        self.assertNotIn('Content-Length', response.headers)
        self.assertNotIn('Content-Encoding', response.headers)
        self.assertEqual(response.readline(), b'retry: 2000\n')
        return response

    def event(self, stream, expected, *, kind=None, node_id=None):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            line = stream.readline()
            self.assertTrue(line, f'stream closed while waiting for {expected}')
            if line.startswith(b':'):
                self.assertEqual(stream.readline(), b'\n')
                continue
            self.assertTrue(line.startswith(b'event: '), line)
            name = line.decode().strip().split(' ', 1)[1]
            raw = stream.readline()
            self.assertTrue(raw.startswith(b'data: '))
            self.assertEqual(stream.readline(), b'\n')
            if stream is self.public:
                self.assertIn(name, ('live', 'latency', 'peer_probe', 'invalidate'))
                for private in (b'public_ipv4', b'public_ipv6', b'hostname', b'agent_hash', b'expires_at',
                                b'secret-host', b'8.8.8.8', b'1.1.1.1'):
                    self.assertNotIn(private, raw)
            payload = json.loads(raw[6:])
            if name != expected or (kind and payload.get('kind') != kind):
                continue
            if node_id is None or payload.get('node_id') == node_id:
                return payload
        self.fail(f'timed out waiting for {expected} {kind}')

    def test_dual_stream_detachment_events_and_shutdown(self):
        self.start()
        with self.assertRaises(urllib.error.HTTPError) as denied:
            self.request('/api/admin/stream')
        with denied.exception as error:
            self.assertEqual(error.code, 401)
        with self.request('/api/admin/session', {'username': 'admin', 'password': self.admin},
                          Origin=self.srv.admin_url) as login:
            cookie = login.headers['Set-Cookie'].split(';', 1)[0]
        nid, token = self.enroll()
        tid = self.target(nid)
        rev = self.seed(token)['rev']
        self.public = self.stream('/api/nodes/stream', **{'Accept-Encoding': 'gzip'})
        self.assertEqual(self.event(self.public, 'live'), self.api('/api/nodes/live'))
        admin = self.stream('/api/admin/stream', Cookie=cookie)
        initial = self.event(admin, 'admin_live')
        self.assertEqual(initial['latest_agent_version'], self.srv.latest_agent_version)
        self.assertTrue({
            'id', 'status', 'last_seen', 'uptime_seconds', 'agent_version', 'agent_outdated', 'ota_capable',
            'published', 'connected', 'ipv6_configured', 'ipv6_egress', 'metrics', 'metrics_at',
            'management_probe', 'management_probe_at', 'traffic_summary', 'traffic_quota', 'bw_point',
        } <= initial['nodes'][0].keys())
        # Header delivery can narrowly precede the pool worker's finally block.
        deadline = time.monotonic() + 1
        while self.srv._http_inflight and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual(self.srv._http_inflight, 0)
        self.now += 1
        self.api(HEARTBEAT, {**sample(1), 'config_rev': rev}, token)
        self.assert_live(self.event(self.public, 'live')['nodes'][0], 1)
        updated = self.event(admin, 'admin_live')['nodes'][0]
        self.assert_live(updated, 1)
        self.assertEqual(updated['bw_point'], [self.now, 10, 7])

        # Two arrivals inside one broadcast period should produce only the latest snapshot.
        previous = time.monotonic()
        for n in (2, 3):
            self.now += 1
            self.api(HEARTBEAT, {**sample(n), 'config_rev': rev}, token)
        self.assert_live(self.event(self.public, 'live')['nodes'][0], 3)
        self.assert_live(self.event(admin, 'admin_live')['nodes'][0], 3)
        self.assertAlmostEqual(time.monotonic() - previous, 1.0, delta=0.6)

        started = time.monotonic()
        self.api('/api/agent/observations', {'latencies': [{
            'target_id': tid, 'family': 'ipv4', 'status': 'ok', 'rtt_ms': 28.6,
            'sent': 3, 'lost': 0, 'measured_at': self.now,
        }], 'traces': []}, token)
        latency = self.event(self.public, 'latency')
        # Allow scheduling jitter, but discrete events should not wait for the next live tick.
        self.assertLess(time.monotonic() - started, 0.8)
        self.assertEqual(latency['node_id'], nid)
        self.assertEqual(latency['live_latency']['custom'][str(tid)]['last_ms'], 28.6)
        self.assertEqual(self.event(admin, 'admin_event', kind='observations_done')['node_id'], nid)
        dst, other = self.enroll('Destination')
        self.assertEqual(self.event(admin, 'admin_event', kind='agent_enrolled')['node_id'], dst)
        self.seed(other)
        self.api('/api/network/probe', {'pairs': [{'src_id': nid, 'dst_id': dst, 'family': 'ipv4'}]})
        job = self.api(HEARTBEAT, {'config_rev': rev}, token)['peer_probes'][0]
        started = time.monotonic()
        self.api('/api/agent/peer-probe', {'results': [{
            'probe_id': job['probe_id'], 'dst_id': dst, 'family': 'ipv4', 'status': 'failed',
            'method': 'tcp', 'loss_pct': 100, 'ip': job['ip'], 'error': 'timeout at ' + job['ip'],
        }]}, token)
        peer = self.event(self.public, 'peer_probe')
        self.assertLess(time.monotonic() - started, 0.8)
        self.assertEqual(peer['src_id'], nid)
        result = peer['results'][0]
        self.assertEqual((result['dst_id'], result['probe_id']), (dst, job['probe_id']))
        self.assertEqual(set(result), {'dst_id', 'family', 'status', 'rtt_ms', 'loss_pct', 'method', 'error', 'probe_id'})
        self.api(f'/api/admin/nodes/{nid}/publish', {'published': False}, self.admin)
        self.assertIn('scope', self.event(self.public, 'invalidate', node_id=nid))
        self.stop()
        for stream in (self.public, admin):
            stream.read()
            self.assertTrue(stream.isclosed())


if __name__ == '__main__':
    unittest.main()
