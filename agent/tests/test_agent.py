"""Repeatable tests for local counters and the enrolled-origin probe."""
import contextlib
import json
import pathlib
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest.mock import Mock, patch

import agent


class _CountingServer(HTTPServer):
    def __init__(self):
        super().__init__(('127.0.0.1', 0), _PostHandler)
        self.accepted_tcp_connections = 0
        self.closed = threading.Event()
        self.requests = []

    def get_request(self):
        sock, addr = super().get_request()
        self.accepted_tcp_connections += 1
        return sock, addr

    def close_request(self, request):
        super().close_request(request)
        self.closed.set()


class _PostHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.requests.append((self.path, self.headers, payload))
        status = int(self.path[1:]) if self.path[1:].isdigit() else 200
        body = b'{"ok":true}'
        if status == 302:
            body = b''
        elif self.path == '/large':
            body = b'x' * (agent.MAX_JSON + 2)
        elif self.path == '/invalid':
            body = b'{'
        elif self.path == '/array':
            body = b'[]'
        self.send_response(status)
        if status == 302:
            self.send_header('Location', '/unexpected')
        if self.path == '/close':
            self.send_header('Connection', 'keep-alive, ClOsE')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        if self.path == '/idle':
            # Simulate a server silently expiring an idle socket without a close header.
            self.close_connection = True


class PersistentTransportTests(unittest.TestCase):
    def setUp(self):
        self.server = _CountingServer()
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(agent.close_persistent_connections)

    def test_reuse_and_per_request_headers(self):
        for index, token in enumerate(('first', None, 'last')):
            payload = {'tick': index}
            self.assertEqual(agent.post(self.url, '/ok', payload, token), {'ok': True})
            path, headers, received = self.server.requests[-1]
            self.assertEqual((path, received), ('/ok', payload))
            self.assertEqual(headers.get('Authorization'), 'Bearer ' + token if token else None)
            self.assertEqual(headers['User-Agent'], 'HopAgent/' + agent.VERSION)
            self.assertEqual(headers['Content-Type'], 'application/json')
            self.assertEqual(headers['Accept'], 'application/json')
            self.assertEqual(headers['Connection'], 'keep-alive')
        self.assertEqual(self.server.accepted_tcp_connections, 1)

    def test_idle_disconnect_reconnects_once(self):
        agent.post(self.url, '/idle', {})
        self.assertTrue(self.server.closed.wait(2))
        self.assertEqual(agent.post(self.url, '/ok', {}), {'ok': True})
        self.assertEqual(self.server.accepted_tcp_connections, 2)
        self.assertEqual(len(self.server.requests), 2)

    def test_close_header_and_explicit_cleanup(self):
        agent.post(self.url, '/close', {})
        self.assertTrue(self.server.closed.wait(2))
        agent.post(self.url, '/ok', {})
        other = threading.Thread(target=agent.close_persistent_connections)
        other.start()
        other.join()
        agent.post(self.url, '/ok', {})
        self.assertEqual(self.server.accepted_tcp_connections, 2)
        agent.close_persistent_connections()
        agent.post(self.url, '/ok', {})
        self.assertEqual(self.server.accepted_tcp_connections, 3)

    def test_failed_reconnect_does_not_retry_fresh_socket(self):
        agent.post(self.url, '/idle', {})
        self.assertTrue(self.server.closed.wait(2))
        with patch.object(agent.http.client, 'HTTPConnection', side_effect=TimeoutError) as connect:
            with self.assertRaises(agent.AgentError) as caught:
                agent.post(self.url, '/ok', {})
        connect.assert_called_once()
        self.assertTrue(caught.exception.retry)
        self.assertEqual(str(caught.exception), 'Connection failed or timed out contacting the server.')

    def test_redirect_and_oversize_discard_socket(self):
        with patch.object(agent, 'MAX_JSON', 32):
            for path, message in (
                ('/302', 'HTTP 302: redirect blocked; configure the final server HTTPS origin.'),
                ('/large', 'Server response exceeded the size limit.'),
            ):
                with self.subTest(path=path):
                    self.server.closed.clear()
                    with self.assertRaises(agent.AgentError) as caught:
                        agent.post(self.url, path, {})
                    self.assertEqual(str(caught.exception), message)
                    self.assertFalse(caught.exception.retry)
                    self.assertTrue(self.server.closed.wait(2))
                    self.assertEqual(agent.post(self.url, '/ok', {}), {'ok': True})
        self.assertEqual(self.server.accepted_tcp_connections, 3)
        self.assertEqual([r[0] for r in self.server.requests], ['/302', '/ok', '/large', '/ok'])

    def test_http_and_json_errors(self):
        for path, message, retry in (
            ('/401', 'HTTP 401: enrollment token or stored agent credential was rejected.', False),
            ('/403', 'HTTP 403: server denied this agent or enrollment request.', False),
            ('/407', 'HTTP 407: outbound proxy requires authentication.', False),
            ('/429', 'HTTP 429: server rejected the request.', True),
            ('/503', 'HTTP 503: server rejected the request.', True),
            ('/invalid', 'Server returned invalid JSON.', False),
            ('/array', 'Server returned an unexpected response.', False),
        ):
            with self.subTest(path=path):
                with self.assertRaises(agent.AgentError) as caught:
                    agent.post(self.url, path, {})
                self.assertEqual(str(caught.exception), message)
                self.assertIs(caught.exception.retry, retry)


class HeartbeatTests(unittest.TestCase):
    def test_default_and_slim_payloads(self):
        metrics = Mock()
        metrics.sample.return_value = {'cpu_percent': 0}
        with (patch.object(agent, 'post', return_value={'ok': True}) as post,
              patch.object(agent, 'uptime_seconds', return_value=42),
              patch.object(agent, 'ipv6_configured', return_value=False)):
            agent.heartbeat('https://example.org', 'test', metrics)
            agent.heartbeat('https://example.org', 'test', metrics, include_meta=False, config_rev='rev123')
        full, slim = [c.args[2] for c in post.call_args_list]
        common = {'agent_version': agent.VERSION, 'uptime_seconds': 42,
                  'ipv6_configured': False, 'metrics': {'cpu_percent': 0}}
        self.assertEqual(full, dict(common, hostname=socket.gethostname(), hardware=agent.HARDWARE, os=agent.OS_LABEL))
        self.assertEqual(slim, dict(common, config_rev='rev123'))

    def run_ticks(self, replies, times, *, hosts=None, geos=None, ips=None):
        names = ('HostMetrics', 'ManagementProbe', 'ObservationRunner', 'RouteTraceRunner',
                 'GeoDiscoverer', 'PublicIpWatcher', 'PeerProbeRunner', 'SpeedtestRunner',
                 'IpQualityRunner', 'BenchmarkRunner', 'BgpRunner', 'BlockCheckRunner', 'SelfUpgradeRunner')
        runners = SimpleNamespace(**{name: Mock() for name in names})
        runners.GeoDiscoverer.current.side_effect = geos or [None] * len(replies)
        runners.PublicIpWatcher.current.side_effect = ips or [None] * len(replies)
        clock = Mock()
        clock.monotonic.side_effect = times
        clock.sleep.side_effect = [None] * (len(replies) - 1) + [StopIteration]
        with (patch.multiple(agent, **{name: Mock(return_value=runner) for name, runner in vars(runners).items()}),
              patch.object(agent, 'load_state', return_value=('https://example.org', 'test')),
              patch.object(agent, 'heartbeat', side_effect=replies) as heartbeat,
              patch.object(agent.socket, 'gethostname', side_effect=hosts or ['node'] * len(replies)),
              patch.object(agent.threading, 'stack_size'),
              patch.object(agent, 'time', clock),
              patch.object(agent.sys, 'stderr'),
              self.assertRaises(StopIteration)):
            agent.run(None, once=False)
        self.assertEqual(heartbeat.call_count, len(replies))
        self.assertEqual(clock.sleep.call_count, len(replies))
        return runners, heartbeat.call_args_list, [c.args[0] for c in clock.sleep.call_args_list]

    def test_slim_ack_reuses_schedules_but_not_one_shot_tasks(self):
        geo, ips = {'city': 'Taipei'}, {'ipv4': '192.0.2.1'}
        targets = [{'id': 7}]
        full = {'ok': True, 'targets': targets, 'probe_interval': 15, 'rev': 'r1',
                'agent_upgrade': {'version': 'test'}, 'peer_probes': [{'id': 1}],
                'route_config': {'enabled': True}, 'speed_config': {'enabled': True}}
        slim = {'ok': True, 'rev': 'r1', 'hb_interval': 1}
        runners, calls, sleeps = self.run_ticks(
            [full, slim, {'ok': True, 'targets': [], 'rev': 'r2'}],
            [0, 0.25, 1, 1.25, 2, 2.25], geos=[geo] * 3, ips=[ips] * 3,
        )
        self.assertEqual(sleeps, [0.75] * 3)
        self.assertEqual(calls[0].args[4:], (geo, ips))
        self.assertEqual(calls[0].kwargs, {'config_rev': None, 'include_meta': True})
        self.assertEqual(calls[1].args[4:], (None, None))
        self.assertEqual(calls[1].kwargs, {'config_rev': 'r1', 'include_meta': False})
        observed = runners.ObservationRunner.run_if_due.call_args_list
        self.assertEqual(len(observed), 2)
        self.assertEqual(observed[1].args[2:], (targets, 15))
        routes = runners.RouteTraceRunner.run_if_due.call_args_list
        self.assertEqual(len(routes), 2)
        self.assertEqual(routes[1].kwargs['self_geo'], geo)
        self.assertEqual(routes[1].kwargs['route_cfg'], full['route_config'])
        self.assertEqual(runners.SpeedtestRunner.run_if_due.call_count, 2)
        runners.SelfUpgradeRunner.maybe_upgrade.assert_called_once()
        runners.PeerProbeRunner.run_tasks.assert_called_once()

    def test_resync_and_changed_watcher_values(self):
        first = {'ok': True, 'targets': [], 'rev': 'r1'}
        second = dict(first, rev='r2')
        geo = {'city': 'Taipei'}
        ips = {'ipv4': '192.0.2.2'}
        _, calls, _ = self.run_ticks(
            [first, {'ok': True, 'rev': 'r2'}, second, {'ok': True, 'need_meta': True}, second, second, second],
            [0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 304, 304, 305, 305],
            hosts=['a'] * 6 + ['b'], geos=[None] + [geo] * 6, ips=[None] * 3 + [ips] * 4,
        )
        self.assertEqual([c.kwargs['include_meta'] for c in calls], [True, False, True, False, True, True, True])
        self.assertEqual([c.kwargs['config_rev'] for c in calls], [None, 'r1', None, 'r2', None, None, None])
        self.assertEqual(calls[1].args[4:], (geo, None))
        self.assertEqual(calls[3].args[4:], (None, ips))
        self.assertEqual(calls[4].args[4:], (geo, ips))

    def test_backoff_resets_after_recovery_and_interval_changes(self):
        full = {'ok': True, 'targets': [], 'rev': 'r1', 'hb_interval': 5}
        failure = agent.AgentError('offline', retry=True)
        _, calls, sleeps = self.run_ticks(
            [full, failure, failure, dict(full, hb_interval=61), failure, dict(full, hb_interval=False)],
            [0, 0.5, 5, 10, 20, 20.25, 21, 23, 23.5],
        )
        self.assertEqual(sleeps, [4.5, 5, 10, 0.75, 2, 0.5])
        self.assertEqual([c.kwargs['include_meta'] for c in calls], [True, False, True, True, False, True])


class MetricsTests(unittest.TestCase):
    def test_cpu_parser_and_deltas(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / 'stat'
            p.write_text('cpu 5 2 10 22 4 0 0 2 20 21\ncpu0 3 2 1 5\n')
            before = agent.cpu_times(p)
            self.assertEqual(before, (5, 2, 10, 22, 4, 0, 0, 2))
            self.assertIsNone(agent.cpu_breakdown(None, before)[0])
            self.assertIsNone(agent.cpu_breakdown(before, before)[0])
            self.assertEqual(agent.cpu_breakdown(before, (5, 2, 10, 25, 4, 0, 0, 2))[0], 0)
            self.assertEqual(agent.cpu_breakdown(before, (8, 2, 10, 24, 5, 0, 0, 2))[0], 50)
            self.assertIsNone(agent.cpu_breakdown(before, (8, 2, 10, 25, 3, 0, 0, 2))[0])
            self.assertEqual(agent.cpu_breakdown(before, (8, 2, 10, 24, 5, 0, 0, 4)), (62.5, 12.5, 25.0))

    def test_memory_and_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / 'meminfo'
            p.write_text('MemAvailable: 256 kB\nMemFree: 25 kB\nMemTotal: 1024 kB\n')
            self.assertEqual(agent.memory_usage(p), (768 * 1024, 1024 * 1024))
            p.write_text('MemTotal: 1024 kB\n')
            self.assertEqual(agent.memory_usage(p), (None, 1024 * 1024))
            # Container cgroup v2 cap overrides unvirtualized host /proc/meminfo
            cg = pathlib.Path(tmp) / 'cgroup2'
            cg.mkdir()
            p.write_text('MemTotal: 33554432 kB\nMemAvailable: 16777216 kB\n')
            (cg / 'memory.max').write_text(str(512 * 1024 * 1024) + '\n')
            (cg / 'memory.current').write_text(str(180 * 1024 * 1024) + '\n')
            (cg / 'memory.stat').write_text(f'anon {80 * 1024 * 1024}\ninactive_file {52 * 1024 * 1024}\n')
            self.assertEqual(agent.memory_usage(p, cgroup_root=cg), (128 * 1024 * 1024, 512 * 1024 * 1024))
            # Container with 'max' (e.g. lxcfs-virtualized LXC) keeps /proc/meminfo values
            (cg / 'memory.max').write_text('max\n')
            self.assertEqual(agent.memory_usage(p, cgroup_root=cg), (16777216 * 1024, 33554432 * 1024))
            # cgroup vCPU parsing & OS release formatting
            (cg / 'cpuset.cpus.effective').write_text('0-1,6\n')
            (cg / 'cpu.max').write_text('200000 100000\n')
            self.assertEqual(agent._cgroup_vcpu_limit(cg), 2)
            for release, label in (
                ({'NAME': 'Alpine Linux', 'ID': 'alpine', 'VERSION_ID': '3.24.3', 'PRETTY_NAME': 'Alpine Linux v3.24'}, 'Alpine 3.24'),
                ({'NAME': 'Debian GNU/Linux', 'ID': 'debian', 'VERSION_ID': '12', 'PRETTY_NAME': 'Debian GNU/Linux 12 (bookworm)'}, 'Debian 12'),
                ({'NAME': 'Rocky Linux', 'ID': 'rocky', 'VERSION_ID': '9.4', 'PRETTY_NAME': 'Rocky Linux 9.4 (Blue Onyx)'}, 'Rocky Linux 9.4'),
                ({'NAME': 'Arch Linux', 'ID': 'arch', 'PRETTY_NAME': 'Arch Linux'}, 'Arch Linux'),
            ):
                with (patch.object(agent.platform, 'freedesktop_os_release', return_value=release),
                      patch.object(agent.platform, 'release', return_value='7.0.14-26-pve')):
                    self.assertEqual(agent.detect_os_label(), label + ' (7.0.14-26-pve)')
            lavg = pathlib.Path(tmp) / 'loadavg'
            lavg.write_text('0.42 0.18 0.09 1/128 4321\n')
            self.assertEqual(agent.load_average_1m(lavg), 0.42)
            lavg.write_text('-1.0 0.0 0.0\n')
            self.assertIsNone(agent.load_average_1m(lavg))
        info = SimpleNamespace(f_frsize=4096, f_bsize=8192, f_blocks=5, f_bfree=5, f_bavail=4)
        with patch.object(agent.os, 'statvfs', return_value=info, create=True) as stat:
            self.assertEqual(agent.root_disk_usage(), (0, 20480))
            stat.assert_called_once_with('/')

    def test_network_parser_and_per_direction_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / 'dev'
            p.write_text('header\nheader\nlo: 99 0 0 0 0 0 0 0 100\neth0: 200 0 0 0 0 0 0 0 300\n')
            self.assertEqual(agent.net_counters(p), {'eth0': (200, 300)})
        self.assertEqual(agent.net_delta(None, {'eth0': (2, 3)}, 30), (None, None))
        self.assertEqual(agent.net_delta({'eth0': (100, 300), 'eth1': (0, 0)}, {'eth0': (100, 290), 'eth1': (30, 30)}, 30), (1, None))
        self.assertEqual(agent.net_delta({'eth0': (1, 1)}, {'eth0': (1, 1)}, 30), (0, 0))
        self.assertEqual(agent.net_delta({'eth0': (1, 1)}, {'eth1': (2, 2)}, 30), (None, None))

    def test_collector_preserves_null_and_zero(self):
        with (patch.object(agent, 'cpu_times', side_effect=[(0, 0, 0, 1, 0, 0, 0, 0), (0, 0, 0, 2, 0, 0, 0, 0)]),
              patch.object(agent, 'net_counters', return_value={'eth0': (1, 2)}),
              patch.object(agent.time, 'monotonic', side_effect=[1, 31]),
              patch.object(agent, 'memory_usage', return_value=(0, 1024)),
              patch.object(agent, 'root_disk_usage', return_value=(None, None)),
              patch.object(agent, 'load_average_1m', return_value=0.35)):
            collector = agent.HostMetrics()
            a, b = collector.sample(), collector.sample()
        self.assertEqual(a['load_1'], 0.35)
        self.assertEqual(b['load_1'], 0.35)
        self.assertIsNone(a['cpu_percent'])
        self.assertIsNone(a['cpu_iowait_percent'])
        self.assertIsNone(a['cpu_steal_percent'])
        self.assertIsNone(a['rx_bytes_per_second'])
        self.assertEqual(a['rx_total_bytes'], 1)
        self.assertEqual(a['tx_total_bytes'], 2)
        self.assertEqual(b['cpu_percent'], 0)
        self.assertEqual(b['cpu_iowait_percent'], 0)
        self.assertEqual(b['cpu_steal_percent'], 0)
        self.assertEqual(b['rx_bytes_per_second'], 0)
        self.assertEqual(b['tx_bytes_per_second'], 0)
        self.assertEqual(b['rx_total_bytes'], 1)
        self.assertEqual(b['tx_total_bytes'], 2)
        self.assertEqual(b['memory_used_bytes'], 0)
        self.assertIsNone(b['root_disk_total_bytes'])
        self.assertEqual(agent.SPEED_INTERVAL, 604800)
        self.assertEqual(agent.TRACE_INTERVAL, 86400)
        self.assertEqual(agent.BGP_INTERVAL, 86400)
        self.assertEqual(agent.BLOCK_INTERVAL, 21600)


class ProbeRunnerTests(unittest.TestCase):
    url = 'http://127.0.0.1'

    def test_observations_report_completed_target_without_waiting_for_stuck_worker(self):
        runner = agent.ObservationRunner(self.url)
        stuck = threading.Event()
        release = threading.Event()
        targets = [{'id': 1, 'host': 'slow', 'port': 443}, {'id': 2, 'host': 'fast', 'port': 443}]

        def probe(host, port, **kwargs):
            if host == 'slow':
                stuck.set()
                release.wait(10)
            return {
                'ipv4': {'status': 'ok', 'rtt_ms': 12.5},
                'ipv6': {'status': 'unavailable', 'rtt_ms': None},
            }, {'ipv4': '127.0.0.1'}

        as_completed = agent.concurrent.futures.as_completed
        try:
            with (patch.object(agent, '_probe_tcp_target', side_effect=probe),
                  patch.object(agent.concurrent.futures, 'as_completed',
                               side_effect=lambda futs, timeout: as_completed(futs, timeout=0.2)),
                  patch.object(agent, 'post') as post):
                start = time.monotonic()
                runner.run_if_due(self.url, 'token', targets, blocking=True)
                elapsed = time.monotonic() - start
            self.assertTrue(stuck.is_set())
            self.assertLess(elapsed, 1.5)
            self.assertFalse(runner._busy)
            self.assertEqual(runner._busy_since, 0.0)
            self.assertEqual(runner.snapshot_ips(), {2: {'ipv4': '127.0.0.1'}})
            post.assert_called_once()
            self.assertEqual(post.call_args.args[1], '/api/agent/observations')
            samples = post.call_args.args[2]['latencies']
            self.assertEqual([(s['target_id'], s['family'], s['rtt_ms']) for s in samples],
                             [(2, 'ipv4', 12.5), (2, 'ipv6', None)])
        finally:
            release.set()

    def test_watchdog_keeps_new_run_busy_when_old_run_returns(self):
        target = {'id': 1, 'name': 'test', 'host': 'localhost', 'port': 443}
        for runner, config in (
            (agent.ObservationRunner(self.url), [target]),
            (agent.BlockCheckRunner(self.url), {'targets_v4': [target]}),
        ):
            with self.subTest(runner=type(runner).__name__):
                start = time.monotonic()
                # A clock this test sets itself: worker threads left over from earlier tests may read
                # time.monotonic while it is patched, and must not use up the times meant for run_if_due.
                clock = [start]
                with (patch.object(agent.threading, 'Thread') as thread,
                      patch.object(agent.time, 'monotonic', side_effect=lambda: clock[0])):
                    runner.run_if_due(self.url, 'token', config)
                    first = thread.call_args.kwargs['args']
                    clock[0] = start + 149
                    runner.run_if_due(self.url, 'token', config)
                    self.assertEqual(thread.call_count, 1)
                    clock[0] = start + 150
                    runner.run_if_due(self.url, 'token', config)
                    self.assertEqual(thread.call_count, 2)
                    second = thread.call_args.kwargs['args']
                with (patch.object(agent, '_probe_tcp_target', side_effect=OSError),
                      patch.object(agent, '_probe_block_point', return_value={}),
                      patch.object(agent, 'post')):
                    runner._execute(*first)
                    self.assertTrue(runner._busy)
                    self.assertEqual(runner._busy_since, start + 150)
                    runner._execute(*second)
                    self.assertFalse(runner._busy)
                    self.assertEqual(runner._busy_since, 0.0)

    def test_peer_timeout_reports_partial_results_and_releases_ids(self):
        runner = agent.PeerProbeRunner(self.url)
        tasks = [{'probe_id': pid, 'dst_id': 1, 'ip': '127.0.0.1', 'family': 'ipv4'}
                 for pid in ('fast', 'slow')]

        def complete_first(futs, timeout):
            self.assertEqual(timeout, 18)
            yield futs[0]
            raise agent.concurrent.futures.TimeoutError

        with (patch.object(agent.concurrent.futures, 'ThreadPoolExecutor') as executor,
              patch.object(agent.concurrent.futures, 'as_completed', side_effect=complete_first),
              patch.object(agent, 'post') as post):
            pool = executor.return_value
            fast = Mock()
            fast.result.return_value = {'probe_id': 'fast', 'status': 'ok'}
            pool.submit.side_effect = [fast, Mock()]
            runner.run_tasks(self.url, 'token', tasks, blocking=True)
            pool.shutdown.assert_called_once_with(wait=False, cancel_futures=True)
            self.assertFalse(runner._inflight)
            self.assertEqual([item['probe_id'] for item in post.call_args.args[2]['results']], ['fast'])

    def test_block_checks_share_one_deadline(self):
        runner = agent.BlockCheckRunner(self.url)
        targets = [{'name': name, 'host': 'localhost'} for name in ('slow', 'fast')]
        slow, fast = Mock(), Mock()
        slow.result.side_effect = agent.concurrent.futures.TimeoutError
        fast.result.return_value = {'name': 'fast'}
        start = float(int(time.monotonic()) + 10)
        with (patch.object(agent.concurrent.futures, 'ThreadPoolExecutor') as executor,
              patch.object(agent.time, 'monotonic', side_effect=[start, start, start + 1, start + 35]),
              patch.object(agent, 'post') as post):
            pool = executor.return_value
            pool.submit.side_effect = [slow, fast]
            runner.run_if_due(self.url, 'token', {'targets_v4': targets}, blocking=True)
            slow.result.assert_called_once_with(timeout=34.0)
            fast.result.assert_called_once_with(timeout=0.1)
            pool.shutdown.assert_called_once_with(wait=False, cancel_futures=True)
            self.assertEqual(post.call_args.args[2]['families'], [{'family': 4, 'targets': [{'name': 'fast'}]}])
            self.assertFalse(runner._busy)


class ProbeTests(unittest.TestCase):
    def test_only_first_record_per_family_and_cadence(self):
        p = agent.ManagementProbe('https://example.invalid:9443')
        info = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', (f'127.0.0.{i}', 9443)) for i in (1, 2)]
        info += [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('::1', 9443, 0, 0))]
        v4, v6 = Mock(), Mock()
        v6.connect.side_effect = OSError()
        with (patch.object(agent, 'PROBE_TIMEOUT', 5),
              patch.object(agent.time, 'monotonic', return_value=1) as clock,
              patch.object(agent.socket, 'getaddrinfo', return_value=info) as dns,
              patch.object(agent.socket, 'socket', side_effect=[contextlib.nullcontext(v4), contextlib.nullcontext(v6)]) as factory):
            result = p.sample_if_due()
            self.assertEqual(result, {'ipv4': {'status': 'ok', 'rtt_ms': 0}, 'ipv6': {'status': 'failed', 'rtt_ms': None}})
            clock.return_value = 300
            self.assertIsNone(p.sample_if_due())
        dns.assert_called_once_with('example.invalid', 9443, socket.AF_UNSPEC, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        self.assertEqual(factory.call_count, 2)
        v4.connect.assert_called_once_with(('127.0.0.1', 9443))
        v6.connect.assert_called_once_with(('::1', 9443, 0, 0))
        v4.settimeout.assert_called_once_with(2.5)

    def test_failed_resolution_vs_missing_family(self):
        p = agent.ManagementProbe('https://example.invalid')
        with patch.object(agent.socket, 'getaddrinfo', side_effect=socket.gaierror(socket.EAI_AGAIN, 'temporary DNS error')):
            self.assertTrue(all(x['status'] == 'failed' for x in p.sample_if_due().values()))
        p = agent.ManagementProbe('https://example.invalid')
        with patch.object(agent.socket, 'getaddrinfo', return_value=[]):
            self.assertTrue(all(x['status'] == 'unavailable' for x in p.sample_if_due().values()))

    def test_dns_timeout_does_not_spawn_unbounded_resolvers(self):
        release = threading.Event()
        p = agent.ManagementProbe('https://example.invalid')
        with patch.object(agent.socket, 'getaddrinfo', side_effect=lambda *args: release.wait(1) and []) as dns:
            try:
                self.assertIsNone(p.resolve(0.01))
                self.assertIsNone(p.resolve(0.01))
            finally:
                release.set()
                p.resolver.join(1)
        self.assertEqual(dns.call_count, 1)

    def test_real_loopback_tcp(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            p = agent.ManagementProbe('http://127.0.0.1:' + str(listener.getsockname()[1]))
            result = p.sample_if_due()
            self.assertEqual(result['ipv4']['status'], 'ok')
            self.assertGreaterEqual(result['ipv4']['rtt_ms'], 0)
            self.assertEqual(result['ipv6'], {'status': 'unavailable', 'rtt_ms': None})
            self.assertIsNone(p.sample_if_due())

    def test_heartbeat_sends_only_new_probe(self):
        metrics, probe = Mock(), Mock()
        metrics.sample.return_value = {'cpu_percent': None}
        sample = {'ipv4': {'status': 'ok', 'rtt_ms': 1}}
        probe.sample_if_due.side_effect = [sample, None]
        with patch.object(agent, 'post', return_value={'ok': True}) as post:
            agent.heartbeat('http://127.0.0.1', 'test', metrics, probe)
            agent.heartbeat('http://127.0.0.1', 'test', metrics, probe)
        a, b = [c.args[2] for c in post.call_args_list]
        self.assertEqual(a['management_probe'], sample)
        self.assertNotIn('management_probe', b)
        self.assertEqual(b['metrics'], {'cpu_percent': None})

    def test_detect_public_ipv6_handles_nat66_and_v4_only(self):
        ok_sock = Mock()
        with patch.object(agent.socket, 'socket', return_value=contextlib.nullcontext(ok_sock)):
            self.assertTrue(agent.detect_public_ipv6(timeout=0.2))
        ok_sock.connect.assert_called_once_with(('2606:4700:4700::1111', 443, 0, 0))
        fail_sock = Mock()
        fail_sock.connect.side_effect = OSError('Network is unreachable')
        with patch.object(agent.socket, 'socket', return_value=contextlib.nullcontext(fail_sock)):
            self.assertFalse(agent.detect_public_ipv6(timeout=0.2))

    def test_fetch_geo_info_parses_and_redacts_ip(self):
        fake_resp = Mock()
        fake_resp.read.return_value = (
            b'{"ip":"203.0.113.9","country":"US","region":"California","city":"El Segundo","loc":"33.9192,-118.4165"}'
        )
        with patch.object(agent.urllib.request, 'urlopen', return_value=contextlib.nullcontext(fake_resp)):
            info = agent.fetch_geo_info(timeout=1.0)
        self.assertEqual(info['country_code'], 'US')
        self.assertEqual(info['city'], 'El Segundo')
        self.assertAlmostEqual(info['lat'], 33.9192)
        self.assertAlmostEqual(info['lon'], -118.4165)
        self.assertNotIn('ip', info)
        self.assertIsNone(agent.GeoDiscoverer('http://127.0.0.1:8080').current(blocking=True))

    def test_stream_cn_probes_and_low_mem_guards(self):
        import io
        payload = (
            b'[{"version":"0.1","location":{"country":"US","city":"Dallas","asn":7018,"note":"brace {in} quote"}},'
            b'{"version":"0.1","location":{"country":"CN","city":"Chengdu","asn":4134}},'
            b'{"version":"0.1","location":{"country":"DE","city":"Frankfurt","asn":24940}},'
            b'{"version":"0.1","location":{"country":"CN","city":"Shanghai","asn":4837}}]'
        )
        # Feed in tiny 19-byte chunks to stress cross-boundary object streaming
        class ChunkStream:
            def __init__(self, raw):
                self._bio = io.BytesIO(raw)
            def read(self, n=-1):
                return self._bio.read(min(19, n) if n > 0 else 19)

        cn = agent._extract_cn_probes_stream(ChunkStream(payload))
        self.assertEqual([p['location']['city'] for p in cn], ['Chengdu', 'Shanghai'])

        with tempfile.TemporaryDirectory() as tmp:
            st = pathlib.Path(tmp) / 'status'
            st.write_text('Name:\tpython3\nCapInh:\t0000000000000000\nCapPrm:\t0000000000002000\nCapEff:\t0000000000002000\nCapBnd:\t00000000800425fb\n')
            with patch.object(agent.sys, 'platform', 'linux'):
                self.assertTrue(agent._has_cap_net_raw(st))
                self.assertTrue(agent._cap_net_raw_bounded(st))
            st.write_text('Name:\tpython3\nCapEff:\t0000000000000000\nCapBnd:\t00000000800405fb\n')
            with patch.object(agent.sys, 'platform', 'linux'):
                self.assertFalse(agent._has_cap_net_raw(st))
                self.assertFalse(agent._cap_net_raw_bounded(st))
                with patch.object(agent, '_has_cap_net_raw', return_value=False):
                    self.assertIsNone(agent._ensure_nexttrace())
                with patch.object(agent, '_TINY_MEM_HOST', True):
                    self.assertIsNone(agent._ensure_nexttrace())

        with (patch.object(agent, '_TINY_MEM_HOST', True),
              patch.object(agent, '_LOW_MEM_HOST', True),
              patch.object(agent.shutil, 'which', return_value=None)):
            mem_res = agent._bench_memory()
            self.assertEqual(mem_res['tool'], 'python')
            self.assertGreater(mem_res['write_mibs'], 0)


if __name__ == '__main__':
    unittest.main()
