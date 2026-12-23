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
        self.addCleanup(agent._transport.close)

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
        other = threading.Thread(target=agent.post, args=(self.url, '/ok', {}))
        other.start()
        other.join()
        agent.post(self.url, '/ok', {})
        self.assertEqual(self.server.accepted_tcp_connections, 2)
        agent._transport.close()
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

    def test_fetch_over_one_address_family(self):
        # Error pages are answers too; -1 means that there was none.
        self.assertEqual([agent._fetch(self.url + '/', family=family)[0] for family in (None, 'ipv4', 'ipv6')], [501, 501, -1])
        self.assertIsNone(agent._fetch_json(self.url + '/'))
        self.assertEqual(agent._fetch_json(self.url + '/ok', {'a': 1}, family='ipv4'), {'ok': True})
        self.assertEqual(self.server.requests[-1][2], {'a': 1})

    def test_http_and_json_errors(self):
        for path, message, retry in (
            ('/401', 'HTTP 401: enrollment token or stored agent credential was rejected.', False),
            ('/403', 'HTTP 403: server denied this agent or enrollment request.', False),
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

    def run_ticks(self, replies, times, *, hosts=None, geos=None, ips=None, probes=None):
        """Run one heartbeat per reply; return the stand-ins for the background work, the heartbeats and the pauses."""
        none = [None] * len(replies)
        lookups = {'hop-geo': geos or none, 'hop-public-ip': ips or none, 'hop-panel-probe': probes or none}
        checks = {}
        workers = SimpleNamespace(LatencyRunner=Mock(), PeerProbeRunner=Mock(), SelfUpgradeRunner=Mock())
        clock = Mock()
        clock.monotonic.side_effect = times
        clock.sleep.side_effect = [None] * (len(replies) - 1) + [StopIteration]
        with (patch.multiple(agent, **{name: Mock(return_value=worker) for name, worker in vars(workers).items()}),
              patch.object(agent, 'HostMetrics'),
              patch.object(agent, 'Refresher', lambda name, *args, **kwargs: Mock(current=Mock(side_effect=lookups[name]))),
              patch.object(agent, 'Check', lambda name, *args, **kwargs: checks.setdefault(name, Mock())),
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
        return vars(workers) | checks, heartbeat.call_args_list, [c.args[0] for c in clock.sleep.call_args_list]

    def test_slim_ack_reuses_schedules_but_not_one_shot_tasks(self):
        geo, ips = {'city': 'Taipei'}, {'ipv4': '192.0.2.1'}
        targets = [{'id': 7}]
        plan = {'enabled': True, 'interval': 86400, 'trigger_at': 0, 'last_run_at': 5, 'trigger_filter': {}, 'trace_targets': targets}
        full = {'ok': True, 'targets': targets, 'probe_interval': 15, 'rev': 'r1',
                'agent_upgrade': {'version': 'test'}, 'peer_probes': [{'id': 1}],
                'route_config': plan, 'speed_config': {'enabled': True}}
        slim = {'ok': True, 'rev': 'r1', 'hb_interval': 1}
        workers, calls, sleeps = self.run_ticks(
            [full, slim, {'ok': True, 'targets': [], 'rev': 'r2'}],
            [0, 0.25, 1, 1.25, 2, 2.25], geos=[geo] * 3, ips=[ips] * 3,
        )
        self.assertEqual(sleeps, [0.75] * 3)
        self.assertEqual(calls[0].args[3], {'geo': geo, 'public_ips': ips})
        self.assertEqual(calls[0].kwargs, {'config_rev': None, 'include_meta': True})
        self.assertEqual(calls[1].args[3], {})
        self.assertEqual(calls[1].kwargs, {'config_rev': 'r1', 'include_meta': False})
        self.assertEqual([c.args for c in workers['LatencyRunner'].poll.call_args_list], [(targets, 15)] * 2)
        self.assertEqual([c.args for c in workers['hop-route-trace'].poll.call_args_list], [(plan,)] * 2)
        self.assertEqual(workers['hop-speedtest'].poll.call_count, 2)
        workers['SelfUpgradeRunner'].maybe_upgrade.assert_called_once()
        workers['PeerProbeRunner'].start.assert_called_once()

    def test_route_plans(self):
        plan = {'enabled': True, 'interval': 0, 'trigger_at': 9, 'last_run_at': 5, 'stagger_sec': 47,
                'trigger_filter': {'regions': ['四川']}, 'trace_targets': [{'id': 7}]}
        new = dict(plan, last_run_at=0, trigger_filter={})
        workers, _, _ = self.run_ticks([{'ok': True, 'targets': [], 'route_config': p} for p in (plan, new)], [0] * 4)
        # A manual run for one province goes beside the schedule and leaves it alone.
        [scoped] = workers['hop-route-scoped'].poll.call_args_list
        self.assertEqual(scoped.args[0], dict(plan, enabled=False))
        full, first = [c.args[0] for c in workers['hop-route-trace'].poll.call_args_list]
        self.assertEqual(full, dict(plan, trigger_filter={}, trigger_at=0))
        # A machine that was never traced gets its first run even when the others are only on request.
        self.assertEqual(first, dict(new, interval=86400, stagger_sec=0))

    def test_invalid_settings_do_not_stop_the_heartbeat(self):
        _, calls, _ = self.run_ticks([{'ok': True, 'targets': [], 'route_config': {'trace_targets': [1]}}] * 2, [0] * 4)
        self.assertEqual(len(calls), 2)

    def test_panel_probe_is_sent_once(self):
        first, second = {'ipv4': {'status': 'ok', 'rtt_ms': 1}}, {'ipv4': {'status': 'ok', 'rtt_ms': 1}}
        full = {'ok': True, 'targets': [], 'need_meta': True}
        _, calls, _ = self.run_ticks([full] * 4, [0] * 8, probes=[None, first, first, second])
        self.assertEqual([c.args[3].get('management_probe') for c in calls], [None, first, None, second])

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
        self.assertEqual(calls[1].args[3], {'geo': geo})
        self.assertEqual(calls[3].args[3], {'public_ips': ips})
        self.assertEqual(calls[4].args[3], {'geo': geo, 'public_ips': ips})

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
                ('NAME="Alpine Linux"\nID=alpine\nVERSION_ID=3.24.3\nPRETTY_NAME="Alpine Linux v3.24"\n', 'Alpine 3.24'),
                ('PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\nNAME="Debian GNU/Linux"\nVERSION_ID="12"\nID=debian\n', 'Debian 12'),
                ('NAME="Rocky Linux"\nID="rocky"\nVERSION_ID="9.4"\nPRETTY_NAME="Rocky Linux 9.4 (Blue Onyx)"\n', 'Rocky Linux 9.4'),
                ("NAME='Arch Linux'\n# rolling\nPRETTY_NAME='Arch Linux'\nID=arch\n", 'Arch Linux'),
            ):
                with patch.object(agent, '_read', return_value=release), \
                        patch.object(agent.platform, 'release', return_value='7.0.14-26-pve'):
                    self.assertEqual(agent.detect_os_label(), label + ' (7.0.14-26-pve)')
            lavg = pathlib.Path(tmp) / 'loadavg'
            lavg.write_text('0.42 0.18 0.09 1/128 4321\n')
            self.assertEqual(agent.load_average_1m(lavg), 0.42)
            lavg.write_text('-1.0 0.0 0.0\n')
            self.assertIsNone(agent.load_average_1m(lavg))
            # In a container whose lxcfs has died, reading its files under /proc fails.
            with patch.object(agent, '_read', return_value=''), patch.object(agent.sys, 'platform', 'linux'), \
                    patch.object(agent.time, 'CLOCK_BOOTTIME', 7, create=True), \
                    patch.object(agent.time, 'clock_gettime', return_value=86400.7), \
                    patch.object(agent.os, 'getloadavg', return_value=(0.257, 0, 0)):
                self.assertEqual((agent.uptime_seconds(), agent.load_average_1m()), (86400, 0.26))
        info = SimpleNamespace(f_frsize=4096, f_bsize=8192, f_blocks=5, f_bfree=5, f_bavail=4)
        with patch.object(agent.os, 'statvfs', return_value=info, create=True) as stat:
            self.assertEqual(agent.root_disk_usage(), (0, 20480))
            stat.assert_called_once_with('/')

    def test_network_parser_and_per_direction_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / 'dev'
            p.write_text('header\nheader\nlo: 99 0 0 0 0 0 0 0 100\neth0: 200 0 0 0 0 0 0 0 300\n')
            self.assertEqual(agent.net_counters(p), {'eth0': (200, 300)})
            # What a container sends crosses its veth and the bridge before it leaves by the real card.
            p.write_text('header\nheader\n' + ''.join(f'{name}: {n} 0 0 0 0 0 0 0 {n}\n' for name, n in (
                ('eth0', 5), ('docker0', 3), ('veth1', 3), ('wg0', 2))))
            root = pathlib.Path(tmp) / 'net'
            for part in ('eth0', 'docker0/bridge', 'veth1/brport', 'wg0'):
                (root / part).mkdir(parents=True)
            self.assertEqual(agent.net_counters(p, root), {'eth0': (5, 5), 'wg0': (2, 2)})
            (root / 'eth0/device').mkdir()
            self.assertEqual(agent.net_counters(p, root), {'eth0': (5, 5)})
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


class ScheduleTests(unittest.TestCase):
    """Background work with a clock and threads the test controls."""

    def setUp(self):
        self.now = 1000.0
        self.started = []

        def thread(target, args, **_):
            run = Mock(is_alive=Mock(return_value=True))
            run.start = lambda: self.started.append((run, target, args))
            return run

        for patcher in (patch.object(agent.threading, 'Thread', thread),
                        patch.object(agent.time, 'monotonic', lambda: self.now),
                        patch.object(agent.time, 'time', lambda: 1_800_000_000.0)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def finish(self):
        """Run and end the thread started last."""
        run, target, args = self.started[-1]
        target(*args)
        run.is_alive.return_value = False

    def poll(self, check, now, **changes):
        self.now = now
        before = len(self.started)
        check.poll({'enabled': True, 'interval': 3600, 'trigger_at': 0, 'last_run_at': 0, 'stagger_sec': 0, **changes})
        return len(self.started) - before

    def test_check_follows_the_panels_schedule(self):
        check = agent.Check('test', Mock(), 'send', delay=60)
        self.assertEqual([self.poll(check, t) for t in (1000, 1059, 1060, 1061)], [0, 0, 1, 0])
        self.finish()
        check.job.assert_called_once_with('send', {'enabled': True, 'interval': 3600, 'trigger_at': 0, 'last_run_at': 0, 'stagger_sec': 0})
        self.assertEqual([self.poll(check, t) for t in (1062, 4659, 4660)], [0, 0, 1])
        # Still running: not started again, however long it takes.
        self.assertEqual(self.poll(check, 90000), 0)
        # The last run is known to the panel, so a restarted agent does not repeat it.
        check = agent.Check('test', Mock(), 'send', delay=60)
        ran = {'last_run_at': 1_800_000_000 - 3000, 'stagger_sec': 7}
        self.assertEqual([self.poll(check, t, **ran) for t in (1000, 1606, 1607)], [0, 0, 1])

    def test_check_on_request(self):
        check = agent.Check('test', Mock(), 'send', delay=60)
        only = {'interval': 0}
        self.assertEqual(self.poll(check, 1000, **only), 0)
        self.assertEqual(self.poll(check, 9999999, **only), 0)
        self.assertEqual(self.poll(check, 9999999, **only, trigger_at=5), 1)
        # Asked again while running: starts once that run is over.
        self.assertEqual(self.poll(check, 9999999, **only, trigger_at=6), 0)
        self.finish()
        self.assertEqual([self.poll(check, 9999999, **only, trigger_at=6) for _ in range(2)], [1, 0])
        self.finish()
        self.assertEqual(self.poll(check, 9999999, **only, trigger_at=6), 0)
        # A new interval counts from now on, without a restart.
        self.assertEqual([self.poll(check, t, trigger_at=6) for t in (20000000, 20000060)], [0, 1])

    def test_switched_off_check(self):
        off = {'enabled': False}
        for on_request in (False, True):
            check = agent.Check('test', Mock(), 'send', delay=60, on_request=on_request)
            self.assertEqual(self.poll(check, 1000, **off), 0)
            self.assertEqual(self.poll(check, 9000, **off), 0)
            self.assertEqual(self.poll(check, 9000, **off, trigger_at=5), int(on_request))

    def test_stuck_runs_are_replaced(self):
        check = agent.Check('test', Mock(), 'send', delay=0, patience=150)
        self.assertEqual([self.poll(check, t) for t in (1000, 1149, 1150, 1299)], [1, 0, 1, 0])
        # The first run coming back after all does not count as the end of the second.
        self.started[0][0].is_alive.return_value = False
        self.assertEqual(self.poll(check, 1299), 0)
        self.finish()
        self.assertEqual([self.poll(check, t) for t in (1301, 4750)], [0, 1])

    def test_refresher_keeps_the_last_answer(self):
        lookup = Mock(side_effect=[{'a': 1}, None, OSError('no network'), {'a': 2}])
        value = agent.Refresher('test', lookup, keep=100, retry=10)
        self.assertIsNone(value.current())
        self.assertIsNone(value.current())
        self.assertEqual(len(self.started), 1)  # a lookup that hangs is never doubled
        self.finish()
        self.assertEqual(value.current(), {'a': 1})
        for self.now, runs in ((1099, 1), (1100, 2)):
            self.assertEqual(value.current(), {'a': 1})
            self.assertEqual(len(self.started), runs)
        self.finish()
        for self.now, runs in ((1109, 2), (1110, 3)):
            self.assertEqual(value.current(), {'a': 1})
            self.assertEqual(len(self.started), runs)
        with self.assertRaises(OSError):
            self.finish()
        self.started[-1][0].is_alive.return_value = False
        self.now = 1119
        value.current()
        self.assertEqual(len(self.started), 3)
        self.now = 1120
        value.current()
        self.finish()
        self.assertEqual(value.current(), {'a': 2})

    def test_latency_targets_keep_their_own_rhythm(self):
        runner = agent.LatencyRunner(Mock(), True)
        targets = [{'id': id, 'host': 'a', 'protocol': 'tcp', 'port': port, 'interval_sec': interval}
                   for id, port, interval in ((1, 80, 60), (2, 80, 5), (3, 0, 5))]

        def poll(now, targets=targets):
            self.now = now
            before = len(self.started)
            runner.poll(targets, 60)
            if len(self.started) == before:
                return []
            self.started[-1][0].is_alive.return_value = False
            return [target['id'] for target in self.started[-1][2][0]]

        self.assertEqual(poll(1000), [1, 2])
        self.assertEqual([poll(t) for t in (1004, 1004.5, 1006, 1010, 1040, 1041)], [[], [2], [], [2], [2], []])
        self.assertEqual([poll(t) for t in (1045, 1059, 1060.2)], [[2], [2], [1]])
        self.assertEqual(poll(1061, [dict(targets[0], interval_sec=10)]), [1])

    def test_latency_round_that_hangs(self):
        runner = agent.LatencyRunner(Mock(), True)
        target = {'id': 1, 'host': 'a', 'protocol': 'tcp', 'port': 80, 'interval_sec': 60}
        for self.now, runs in ((1000, 1), (1149, 1), (1150, 2)):
            runner.poll([target], 60)
            self.assertEqual(len(self.started), runs)


class RunAllTests(unittest.TestCase):
    def test_leaves_out_what_fails_or_hangs(self):
        release = threading.Event()
        self.addCleanup(release.set)
        started = time.monotonic()
        jobs = {'hangs': lambda: release.wait(10), 'fails': lambda: 1 / 0, 'works': lambda: 5}
        self.assertEqual(dict(agent._run_all(jobs, workers=3, timeout=0.2)), {'works': 5})
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(dict(agent._run_all({}, workers=3, timeout=0.2)), {})

    def test_peer_probe_ids_are_free_again_after_a_timeout(self):
        runner = agent.PeerProbeRunner(Mock(), True)
        tasks = [{'probe_id': pid, 'dst_id': 1, 'ip': '127.0.0.1', 'family': 'ipv4', 'tcp_ports': [80]} for pid in ('fast', 'slow')]

        def measure(jobs, workers, timeout):
            self.assertEqual(runner.running, {'fast', 'slow'})
            self.assertEqual(timeout, 18)
            runner.start(tasks, wait=True)  # repeated by the panel meanwhile
            yield 'fast', {'status': 'ok'}

        with patch.object(agent, '_run_all', side_effect=measure) as run_all:
            runner.start(tasks, wait=True)
        run_all.assert_called_once()
        self.assertFalse(runner.running)
        runner.send.assert_called_once_with(
            '/api/agent/peer-probe', {'results': [{'probe_id': 'fast', 'dst_id': 1, 'family': 'ipv4', 'status': 'ok'}]}, attempts=1)


class ProbeTests(unittest.TestCase):
    def test_panel_probe_uses_the_first_record_per_family(self):
        info = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', (f'127.0.0.{i}', 9443)) for i in (1, 2)]
        info += [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('::1', 9443, 0, 0))]
        with (patch.object(agent.socket, 'getaddrinfo', return_value=info) as dns,
              patch.object(agent, '_tcp_rtt', side_effect=[1.23456, None]) as connect):
            result = agent.probe_panel('https://example.invalid:9443')
        self.assertEqual(result, {'ipv4': {'status': 'ok', 'rtt_ms': 1.235}, 'ipv6': {'status': 'failed', 'rtt_ms': None}})
        dns.assert_called_once_with('example.invalid', 9443, socket.AF_UNSPEC, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        self.assertEqual([c.args for c in connect.call_args_list], [('127.0.0.1', 9443, 2.5), ('::1', 9443, 2.5)])

    def test_failed_resolution_vs_missing_family(self):
        with patch.object(agent.socket, 'getaddrinfo', side_effect=socket.gaierror(socket.EAI_AGAIN, 'temporary DNS error')):
            self.assertTrue(all(x['status'] == 'failed' for x in agent.probe_panel('https://example.invalid').values()))
        with patch.object(agent.socket, 'getaddrinfo', return_value=[]):
            self.assertTrue(all(x['status'] == 'unavailable' for x in agent.probe_panel('https://example.invalid').values()))

    def test_real_loopback_tcp(self):
        with socket.create_server(('127.0.0.1', 0)) as listener:
            result = agent.probe_panel('http://127.0.0.1:' + str(listener.getsockname()[1]))
        self.assertEqual(result['ipv4']['status'], 'ok')
        self.assertGreaterEqual(result['ipv4']['rtt_ms'], 0)
        self.assertEqual(result['ipv6'], {'status': 'unavailable', 'rtt_ms': None})

    def test_detect_public_ipv6_handles_nat66_and_v4_only(self):
        ok_sock = Mock()
        with patch.object(agent.socket, 'socket', return_value=contextlib.nullcontext(ok_sock)):
            self.assertTrue(agent.detect_public_ipv6())
        ok_sock.connect.assert_called_once_with(('2606:4700:4700::1111', 443))
        fail_sock = Mock()
        fail_sock.connect.side_effect = OSError('Network is unreachable')
        with patch.object(agent.socket, 'socket', return_value=contextlib.nullcontext(fail_sock)):
            self.assertFalse(agent.detect_public_ipv6())

    def test_fetch_geo_info_parses_and_redacts_ip(self):
        answer = {'ip': '203.0.113.9', 'country': 'US', 'region': 'California', 'city': 'El Segundo', 'loc': '33.9192,-118.4165'}
        with patch.object(agent, '_fetch_json', return_value=answer):
            info = agent.fetch_geo_info()
        self.assertEqual(info['country_code'], 'US')
        self.assertEqual(info['city'], 'El Segundo')
        self.assertAlmostEqual(info['lat'], 33.9192)
        self.assertAlmostEqual(info['lon'], -118.4165)
        self.assertNotIn('ip', info)

    def test_stream_cn_probes_and_low_mem_guards(self):
        import io
        payload = (
            b'[{"version":"0.1","location":{"country":"US","city":"Dallas","asn":7018,"note":"brace {in} quote"}},'
            b'{"version":"0.1","location":{"country":"CN","city":"Chengdu","asn":4134}},'
            b'{"version":"0.1","location":{"country":"DE","city":"Frankfurt","asn":24940}},'
            b'{"version":"0.1","location":{"country":"CN","city":"Shanghai","asn":4837}}]'
        )
        # Feed in tiny 19-byte chunks to stress cross-boundary object streaming
        class ChunkStream(io.BytesIO):
            def read1(self, size=-1):
                return super().read1(19)

        cn = agent._read_cn_probes(ChunkStream(payload))
        self.assertEqual([p['location']['city'] for p in cn], ['Chengdu', 'Shanghai'])

        with tempfile.TemporaryDirectory() as tmp:
            st = pathlib.Path(tmp) / 'status'
            st.write_text('Name:\tpython3\nCapInh:\t0000000000000000\nCapPrm:\t0000000000002000\nCapEff:\t0000000000002000\nCapBnd:\t00000000800425fb\n')
            self.assertTrue(agent._has_cap_net_raw('CapEff', st))
            self.assertTrue(agent._has_cap_net_raw('CapBnd', st))
            st.write_text('Name:\tpython3\nCapEff:\t0000000000000000\nCapBnd:\t00000000800405fb\n')
            self.assertFalse(agent._has_cap_net_raw('CapEff', st))
            self.assertFalse(agent._has_cap_net_raw('CapBnd', st))
        with patch.object(agent.platform, 'machine', return_value='x86_64'), patch.object(agent, '_open') as download:
            with patch.object(agent, '_has_cap_net_raw', return_value=False):
                self.assertIsNone(agent._ensure_nexttrace())
            with patch.object(agent, '_has_cap_net_raw', return_value=True), patch.object(agent, '_TINY_MEM_HOST', True):
                self.assertIsNone(agent._ensure_nexttrace())
            download.assert_not_called()

        with (patch.object(agent, '_TINY_MEM_HOST', True),
              patch.object(agent, '_LOW_MEM_HOST', True),
              patch.object(agent.shutil, 'which', return_value=None)):
            mem_res = agent._bench_memory()
            self.assertEqual(mem_res['tool'], 'python')
            self.assertGreater(mem_res['write_mibs'], 0)


if __name__ == '__main__':
    unittest.main()
