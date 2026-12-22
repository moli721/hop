"""What the agent sends for each kind of check, with the outside world played back from captured answers."""
import contextlib
import email.message
import hashlib
import io
import json
import os
import pathlib
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

import agent

HOME = '8.8.4.4'  # the address the machine under test sees itself with; documentation ranges are not public


class Answer(io.BytesIO):
    """One HTTP answer, as urllib hands it out."""

    def __init__(self, body=b'', status=200, url='', headers=()):
        super().__init__(body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode())
        self.status = self.code = status
        self.url = url
        self.headers = email.message.Message()
        for name, value in dict(headers).items():
            self.headers[name] = value

    def geturl(self):
        return self.url


@contextlib.contextmanager
def web(routes):
    """Answer every outgoing request with the first route whose text is part of the address."""
    asked = []

    def answer(_opener, request, data=None, timeout=None):
        request = urllib.request.Request(request) if isinstance(request, str) else request
        url = request.full_url
        asked.append((url, request.data))
        for part, result in routes.items():
            if part in url:
                if callable(result):
                    result = result(request)
                if not isinstance(result, Answer):
                    result = Answer(result)
                page = Answer(result.getvalue(), result.status, result.url or url, result.headers)
                if page.status >= 400:
                    raise urllib.error.HTTPError(page.url, page.status, 'refused', page.headers, page)
                return page
        raise urllib.error.URLError('no route for ' + url)

    with patch.object(urllib.request.OpenerDirector, 'open', answer):
        yield asked


class Finished(BaseException):
    pass


def run_agent(config, wanted, url='https://hop.example.com', once=False):
    """Give agent.run() one configuration; return [(path, payload)] once `wanted` reports have arrived."""
    sent = []
    arrived = threading.Semaphore(0)

    def panel(_url, path, payload, token=None):
        assert token == 'secret'
        if path != '/api/agent/heartbeat':
            sent.append((path, json.loads(json.dumps(payload))))
            arrived.release()
            return {'ok': True}
        if not any(p == path for p, _ in sent):
            sent.append((path, payload))
            return {'ok': True, 'targets': [], 'rev': 'r1', 'hb_interval': 1, **config}
        for _ in range(wanted):
            assert arrived.acquire(timeout=20), f'only got {sent}'
        for thread in threading.enumerate():
            if thread.name.startswith('hop-'):
                thread.join(20)
        raise Finished

    sleep = time.sleep
    with (patch.object(agent, 'post', panel),
          patch.object(agent, 'load_state', return_value=(url, 'secret')),
          patch.object(agent.sys, 'platform', 'linux'),
          patch.object(agent.threading, 'stack_size'),
          patch.object(agent.os, 'geteuid', return_value=0),
          patch.object(agent.time, 'sleep', lambda seconds: sleep(min(seconds, 0.01)))):
        if once:
            with contextlib.redirect_stdout(io.StringIO()):
                agent.run(pathlib.Path('unused'), once=True)
        else:
            try:
                agent.run(pathlib.Path('unused'), once=False)
            except Finished:
                pass
    return sent


def due(**config):
    return {'enabled': True, 'interval': 604800, 'trigger_at': 1, 'last_run_at': 0, 'stagger_sec': 0, **config}


@contextlib.contextmanager
def commands(outputs):
    """Answer external programs with canned output: {program name: text or function(command)}."""
    ran = []

    def run(cmd, **options):
        ran.append(cmd)
        output = outputs[os.path.basename(cmd[0])]
        output = output(cmd) if callable(output) else output
        code = 0 if output else 1
        return subprocess.CompletedProcess(cmd, code, output if options.get('text') else output.encode(), '' if options.get('text') else b'')

    with (patch.object(agent.subprocess, 'run', run),
          patch.object(agent.shutil, 'which', lambda name: f'/usr/bin/{name}' if name in outputs else None)):
        yield ran


@contextlib.contextmanager
def listener():
    """A local port that accepts connections."""
    with socket.create_server(('127.0.0.1', 0), backlog=64) as server:
        yield server.getsockname()[1]


PING = 'bytes from x: icmp_seq=1 ttl=50 time=10.5 ms\nicmp_seq=2 time=12.1 ms\nicmp_seq=3 time=11 ms\n3 packets transmitted, 3 received, {}% packet loss, time 402ms\n'


class HeartbeatTests(unittest.TestCase):
    def test_first_heartbeat_describes_the_machine(self):
        routes = {
            'ipinfo.io/json': Answer('rate limited', 429),
            'ipwho.is/': {'success': True, 'ip': HOME, 'country': 'Germany', 'country_code': 'DE', 'region': 'Hesse',
                          'city': ' Frankfurt  am Main', 'latitude': 50.11092, 'longitude': 8.68213},
            'api4.ipify.org': '<html>not an address</html>',
            'ipv4.icanhazip.com': HOME + '\n',
            'api6.ipify.org': '2001:4860:4860::8844',
        }
        with (web(routes), patch.object(agent, 'detect_public_ipv6', return_value=True),
              patch.object(agent.socket, 'getaddrinfo', side_effect=socket.gaierror(socket.EAI_NONAME, 'unknown'))):
            [(path, beat)] = run_agent({}, 0, once=True)
        self.assertEqual(path, '/api/agent/heartbeat')
        self.assertEqual(beat['geo'], {'country_code': 'DE', 'country': 'Germany', 'region': 'Hesse',
                                       'city': 'Frankfurt am Main', 'lat': 50.1109, 'lon': 8.6821})
        self.assertEqual(beat['public_ips'], {'ipv4': HOME, 'ipv6': '2001:4860:4860::8844'})
        self.assertEqual(beat['management_probe'], {'ipv4': {'status': 'failed', 'rtt_ms': None},
                                                    'ipv6': {'status': 'failed', 'rtt_ms': None}})
        self.assertEqual(set(beat), {'agent_version', 'uptime_seconds', 'ipv6_configured', 'hostname', 'hardware', 'os',
                                     'metrics', 'geo', 'public_ips', 'management_probe'})


class LatencyTests(unittest.TestCase):
    def test_tcp_ping_and_unreachable_targets(self):
        def resolve(host, port, family=0, *args):
            if host == 'nowhere.example':
                raise socket.gaierror(socket.EAI_NONAME, 'unknown')
            return lookup(host, port, family, *args)

        lookup = socket.getaddrinfo
        with (listener() as port, commands({'ping': PING.format(33)}) as ran,
              patch.object(agent.socket, 'getaddrinfo', resolve)):
            targets = [
                {'id': 1, 'host': '127.0.0.1', 'port': port, 'protocol': 'tcp', 'category': 'cn', 'interval_sec': 60},
                {'id': 2, 'host': '127.0.0.1', 'port': 0, 'protocol': 'icmp', 'category': 'custom', 'interval_sec': 30},
                {'id': 3, 'host': 'nowhere.example', 'port': 80, 'protocol': 'tcp', 'category': 'cn', 'interval_sec': 60},
                {'id': 4, 'host': '192.168.1.1', 'port': 80, 'protocol': 'tcp', 'category': 'cn', 'interval_sec': 60},
                {'id': 5, 'host': 'nowhere.example', 'port': 0, 'protocol': 'icmp', 'category': 'custom', 'interval_sec': 60},
                {'id': 6, 'host': '127.0.0.1', 'port': 1, 'protocol': 'tcp', 'category': 'cn', 'interval_sec': 60},
                {'id': 7, 'host': '127.0.0.1', 'port': 0, 'protocol': 'tcp', 'category': 'cn', 'interval_sec': 60},
            ]
            sent = run_agent({'targets': targets, 'probe_interval': 60}, 1, url='http://127.0.0.1')
        self.assertEqual([path for path, _ in sent[1:]], ['/api/agent/observations'])
        self.assertEqual(sent[1][1]['traces'], [])
        rows = {}
        for row in sent[1][1]['latencies']:
            self.assertAlmostEqual(row.pop('measured_at'), time.time(), delta=30)
            rows[row.pop('target_id'), row.pop('family')] = row
        rtt = rows[1, 'ipv4'].pop('rtt_ms')
        self.assertTrue(0 <= rtt < 1000)
        gone = {'status': 'unavailable', 'rtt_ms': None}
        down = {'status': 'failed', 'rtt_ms': None}
        self.assertEqual(rows, {
            (1, 'ipv4'): {'status': 'ok', 'sent': 3, 'lost': 0}, (1, 'ipv6'): gone,
            (2, 'ipv4'): {'status': 'ok', 'rtt_ms': 11.0, 'sent': 3, 'lost': 1}, (2, 'ipv6'): gone,
            (3, 'ipv4'): down, (3, 'ipv6'): down,
            (4, 'ipv4'): gone, (4, 'ipv6'): gone,
            (5, 'ipv4'): gone, (5, 'ipv6'): gone,
            (6, 'ipv4'): {**down, 'sent': 3, 'lost': 3}, (6, 'ipv6'): gone,
        })
        self.assertEqual(ran, [['/usr/bin/ping', '-4', '-n', '-c', '3', '-i', '0.2', '-W', '1', '127.0.0.1']])

    def test_machine_to_machine_probe(self):
        def ping(cmd):
            return PING.format(0) if cmd[-1] == '127.0.0.1' else ''

        with listener() as port, commands({'ping': ping}):
            tasks = [
                {'probe_id': 'ping', 'dst_id': 2, 'ip': '127.0.0.1', 'family': 'ipv4', 'tcp_ports': [port]},
                {'probe_id': 'bad', 'dst_id': 3, 'ip': '10.0.0.1', 'family': 'ipv4', 'tcp_ports': [port]},
            ]
            replies = run_agent({'peer_probes': tasks}, 1, url='http://127.0.0.1')
            with commands({}):
                fallback = run_agent({'peer_probes': tasks[:1]}, 1, url='http://127.0.0.1')
                closed = run_agent({'peer_probes': [dict(tasks[0], tcp_ports=[1])]}, 1, url='http://127.0.0.1')
        self.assertEqual(replies[1][0], '/api/agent/peer-probe')
        self.assertEqual({r['probe_id']: r for r in replies[1][1]['results']}, {
            'ping': {'probe_id': 'ping', 'dst_id': 2, 'family': 'ipv4', 'status': 'ok', 'rtt_ms': 11.0,
                     'loss_pct': 0.0, 'method': 'icmp', 'error': ''},
            'bad': {'probe_id': 'bad', 'dst_id': 3, 'family': 'ipv4', 'status': 'failed', 'rtt_ms': None,
                    'loss_pct': 100.0, 'method': '', 'error': '目标地址无效'},
        })
        [result] = fallback[1][1]['results']
        self.assertEqual((result['status'], result['method'], result['loss_pct']), ('ok', 'tcp', 0.0))
        [result] = closed[1][1]['results']
        self.assertEqual((result['status'], result['rtt_ms'], result['loss_pct'], result['error']),
                         ('failed', None, 100.0, '目标禁 Ping 或常用端口不可达'))

    def test_block_check(self):
        with listener() as port:
            points = [{'name': '通', 'host': '127.0.0.1', 'port': port}, {'name': '端口不通', 'host': '127.0.0.1', 'port': 1},
                      {'name': '内网', 'host': '10.0.0.1', 'port': 80}]
            config = {'block_config': due(interval=0, enabled=False, targets_v4=points, targets_v6=[])}
            with commands({'ping': PING.format('25.0')}):
                with_ping = run_agent(config, 1, url='http://127.0.0.1')
            with commands({}):
                without = run_agent(config, 1, url='http://127.0.0.1')
        expected = [{'name': '通', 'ip': '127.0.0.1', 'port': port, 'icmp_loss': 25, 'tcp_ok': 4, 'tcp_total': 4},
                    {'name': '端口不通', 'ip': '127.0.0.1', 'port': 1, 'icmp_loss': 25, 'tcp_ok': 0, 'tcp_total': 4},
                    {'name': '内网', 'ip': '10.0.0.1', 'port': 80, 'icmp_loss': 100, 'tcp_ok': 0, 'tcp_total': 4}]
        self.assertEqual(with_ping[1], ('/api/agent/block-check', {'families': [{'family': 4, 'targets': expected}]}))
        self.assertEqual([t['icmp_loss'] for t in without[1][1]['families'][0]['targets']], [None] * 3)


class RouteTests(unittest.TestCase):
    TARGETS = [{'id': 5, 'category': 'cn', 'region': '四川', 'carrier': '电信', 'host': '218.6.200.139', 'port': 80, 'trace_enabled': True},
               {'id': 6, 'category': 'cn', 'region': '广东', 'carrier': '联通', 'host': '210.21.196.6', 'port': 80, 'trace_enabled': True}]
    ROUTERS = [
        {'status': 'success', 'query': '202.97.12.5', 'country': '中国', 'countryCode': 'CN', 'regionName': '四川省', 'city': '成都市',
         'isp': 'Chinanet', 'org': '', 'as': 'AS4134 CHINANET-BACKBONE', 'asname': 'CHINANET-BACKBONE'},
        {'status': 'success', 'query': '129.250.2.1', 'country': '美国', 'countryCode': 'US', 'regionName': 'California', 'city': 'San Jose',
         'isp': 'NTT', 'org': 'NTT America', 'as': 'AS2914 NTT', 'asname': 'NTT'},
        {'status': 'fail', 'query': '8.8.4.1'},
    ]

    def trace(self, *, tool, config=None, routes=None, wanted=1):
        config = {'protocols': ['tcp', 'icmp'], 'include_outbound': False, 'trigger_filter': {}, 'initial_delay': 600, **(config or {})}
        routes = {'ip-api.com/batch': self.ROUTERS, 'api4.ipify.org': HOME, **(routes or {})}
        with (web(routes) as asked, commands(tool) as ran,
              patch.object(agent, 'detect_public_ipv6', return_value=False),
              patch.object(agent, '_ensure_nexttrace', return_value='/opt/nexttrace' if 'nexttrace' in tool else None)):
            agent._HOP_GEO_CACHE.clear()
            sent = run_agent({'route_config': due(trace_targets=self.TARGETS, **config)}, wanted)
        traces = []
        for path, payload in sent[1:]:
            self.assertEqual((path, payload['latencies']), ('/api/agent/observations', []))
            for trace in payload['traces']:
                self.assertAlmostEqual(trace.pop('measured_at'), time.time(), delta=30)
                traces.append(trace)
        return sorted(traces, key=lambda t: (t['target_id'], t['protocol'])), ran, asked

    def test_nexttrace(self):
        def nexttrace(cmd):
            seen = {'IP': '202.97.12.5'}
            geo = {'asnumber': '4134', 'country': '中国', 'prov': '四川', 'city': '四川', 'owner': 'chinatelecom.cn', 'isp': '电信', 'whois': 'CHINANET'}
            if '-T' in cmd:
                return json.dumps({'Hops': [[{'Address': {'IP': '8.8.4.1'}, 'RTT': 1_000_000, 'Hostname': 'gw.example'}],
                                            [{'Address': seen, 'RTT': 30_000_000}, {'Address': None}]]})
            return 'banner {"x": 1}' + json.dumps({'Hops': [
                [{'Address': {'IP': '8.8.4.1'}, 'RTT': 2_000_000}], [{'Address': None}],
                [{'Address': seen, 'RTT': 31_000_000, 'Geo': geo}, {'Address': seen, 'RTT': 33_000_000}],
                [{'Address': None}, {'Address': None}],
            ]})

        traces, ran, _ = self.trace(tool={'nexttrace': nexttrace}, config={'trigger_filter': {'regions': ['四川']}})
        chengdu = {'ip': '202.97.12.5', 'asn': 4134, 'location': '中国 四川', 'country_code': 'CN', 'org': 'chinatelecom.cn', 'isp': '电信', 'whois': 'CHINANET'}
        common = {'target_id': 5, 'direction': 'return', 'family': 'ipv4'}
        self.assertEqual(traces, [
            {**common, 'protocol': 'icmp', 'hops': [
                {'hop': 1, 'loss_pct': 0.0, 'last_ms': 2.0, 'avg_ms': 2.0, 'best_ms': 2.0, 'wrst_ms': 2.0},
                {'hop': 2, 'loss_pct': 100.0},
                {'hop': 3, 'loss_pct': 0.0, 'last_ms': 33.0, 'avg_ms': 32.0, 'best_ms': 31.0, 'wrst_ms': 33.0, **chengdu}]},
            {**common, 'protocol': 'tcp', 'hops': [
                {'hop': 1, 'loss_pct': 0.0, 'last_ms': 1.0, 'avg_ms': 1.0, 'best_ms': 1.0, 'wrst_ms': 1.0},
                {'hop': 2, 'loss_pct': 50.0, 'last_ms': 30.0, 'avg_ms': 30.0, 'best_ms': 30.0, 'wrst_ms': 30.0, **chengdu}]},
        ])
        self.assertEqual(ran, [
            ['/opt/nexttrace', '-q', '3', '-m', '30', '-M', '-j', '--traceroute', '218.6.200.139'],
            ['/opt/nexttrace', '-T', '-p', '80', '-q', '3', '-m', '30', '-M', '-j', '-n', '-d', 'disable-geoip', '--traceroute', '218.6.200.139'],
        ])

    def test_mtr_when_nexttrace_is_missing(self):
        def mtr(cmd):
            if '-i' in cmd:
                return ''  # an mtr that refuses short intervals
            return json.dumps({'report': {'hubs': [
                {'count': 1, 'host': '???', 'Loss%': 100.0, 'Last': 0.0, 'Avg': 0.0, 'Best': 0.0, 'Wrst': 0.0},
                {'count': 2, 'host': '129.250.2.1', 'Loss%': 50, 'Last': 9.5, 'Avg': 9.1, 'Best': 9, 'Wrst': 9.5},
                {'count': 3, 'host': '202.97.12.5', 'Loss%': 0.0, 'Last': 30.0, 'Avg': 31.0, 'Best': 30.0, 'Wrst': 32.0}]}})

        traces, ran, _ = self.trace(tool={'mtr': mtr}, config={'protocols': ['tcp'], 'trigger_filter': {'carriers': ['联通']}})
        self.assertEqual(traces, [{'target_id': 6, 'direction': 'return', 'protocol': 'tcp', 'family': 'ipv4', 'hops': [
            {'hop': 1, 'loss_pct': 100.0, 'last_ms': 0.0, 'avg_ms': 0.0, 'best_ms': 0.0, 'wrst_ms': 0.0},
            {'hop': 2, 'loss_pct': 50.0, 'last_ms': 9.5, 'avg_ms': 9.1, 'best_ms': 9.0, 'wrst_ms': 9.5, 'ip': '129.250.2.1',
             'country_code': 'US', 'location': '美国 San Jose', 'org': 'NTT America', 'asn': 2914},
            {'hop': 3, 'loss_pct': 0.0, 'last_ms': 30.0, 'avg_ms': 31.0, 'best_ms': 30.0, 'wrst_ms': 32.0, 'ip': '202.97.12.5',
             'asn': 4134, 'country_code': 'CN', 'location': '四川 成都', 'org': 'Chinanet'}]}])
        self.assertEqual(ran, [
            ['/usr/bin/mtr', '-j', '-n', '-c', '2', '-i', '0.5', '-m', '20', '-T', '-P', '80', '-Z', '2', '-4', '210.21.196.6'],
            ['/usr/bin/mtr', '-j', '-n', '-c', '2', '-m', '20', '-T', '-P', '80', '-Z', '2', '-4', '210.21.196.6'],
        ])

    def test_outbound_from_mainland_probes(self):
        created = iter(range(1, 9))
        probe = {'country': 'CN', 'city': 'Chengdu', 'asn': 4134}
        result = {'status': 'finished', 'results': [
            {'probe': {**probe, 'city': 'Harbin'}, 'result': {'status': 'finished', 'hops': [{'resolvedAddress': '1.0.0.1'}]}},
            {'probe': probe, 'result': {'status': 'finished', 'hops': [
                {'resolvedAddress': '202.97.12.5', 'asn': [4134], 'stats': {'min': 3, 'avg': 4.5, 'max': 6, 'loss': 0}, 'timings': [{'rtt': 3}, {'rtt': 6.1234}]},
                {'resolvedAddress': None, 'asn': [], 'stats': {'loss': 100}, 'timings': []},
                {'resolvedAddress': HOME, 'asn': [15169], 'stats': {'min': 150, 'avg': 151, 'max': 152, 'loss': 0}, 'timings': []}]}},
        ]}
        routes = {
            'globalping.io/v1/probes': [{'location': {'country': 'US', 'city': 'Dallas', 'asn': 7018}}, {'location': probe},
                                        {'location': {**probe, 'asn': 4811}}, {'location': {**probe, 'city': 'Beijing'}}],
            'globalping.io/v1/measurements/': lambda _: result,
            'globalping.io/v1/measurements': lambda _: Answer({'id': f'm{next(created)}', 'probesCount': 1}, 202),
            'ipinfo.io/json': {'country': 'US', 'city': 'Los Angeles', 'region': 'California', 'loc': '34.05,-118.24'},
        }
        traces, _, asked = self.trace(tool={}, config={'include_outbound': True}, routes=routes)
        hops = [
            {'hop': 1, 'loss_pct': 0.0, 'last_ms': 6.123, 'avg_ms': 4.5, 'best_ms': 3.0, 'wrst_ms': 6.0, 'asn': 4134,
             'ip': '202.97.12.5', 'country_code': 'CN', 'location': '四川 成都', 'org': 'Chinanet'},
            {'hop': 2, 'loss_pct': 100.0, 'last_ms': None, 'avg_ms': None, 'best_ms': None, 'wrst_ms': None},
            {'hop': 3, 'loss_pct': 0.0, 'last_ms': 151.0, 'avg_ms': 151.0, 'best_ms': 150.0, 'wrst_ms': 152.0, 'asn': 15169},
        ]
        for trace in traces:
            for hop in trace['hops']:  # where the machine itself is comes from its own location, if that is known by then
                if hop['hop'] == 3:
                    self.assertEqual((hop.pop('country_code', 'US'), hop.pop('location', 'Los Angeles')), ('US', 'Los Angeles'))
        self.assertEqual(traces, [{'target_id': 5, 'direction': 'outbound', 'protocol': protocol, 'family': 'ipv4', 'hops': hops}
                                  for protocol in ('icmp', 'tcp')])
        orders = [json.loads(body) for url, body in asked if url.endswith('/v1/measurements')]
        where = [{'country': 'CN', 'city': 'Chengdu', 'asn': 4134, 'limit': 1}]
        self.assertEqual(orders, [
            {'type': 'mtr', 'target': HOME, 'inProgressUpdates': False, 'locations': where, 'measurementOptions': options}
            for options in ({'protocol': 'TCP', 'port': 443, 'packets': 3}, {'protocol': 'ICMP', 'packets': 3})])


class SpeedTests(unittest.TestCase):
    TARGET = {'name': '四川电信', 'region': '四川', 'city': '成都', 'carrier': '电信', 'endpoints': [['8.8.8.8', 8080]]}

    def test_measures_both_directions_against_a_carrier_server(self):
        clock = [1000.0]
        connections = []

        class Line:
            """A connection that moves 1 MB per 0.1 s."""
            def __init__(self, address, timeout=None):
                self.sent = b''
                self.first = True
                connections.append(self)

            def __enter__(self): return self
            def __exit__(self, *exc): return None
            def close(self): pass
            def setsockopt(self, *args): pass
            def settimeout(self, seconds): pass
            def getsockopt(self, *args): raise OSError('no TCP_INFO')
            def sendall(self, data): self.sent += data

            def send(self, data):
                clock[0] += 0.1
                return 1_000_000

            def recv(self, size):
                clock[0] += 0.1
                if self.first:
                    self.first = False
                    return b'HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\n' + b'x' * 1000
                return b'x' * 500_000

        nodes = [{'hostname': '重庆联通', 'hostip': '9.9.9.9', 'port': '80'}, {'hostname': '四川成都电信', 'hostip': '8.8.4.4', 'port': '8080'},
                 {'hostname': '四川电信', 'hostip': '10.1.1.1', 'port': '8080'}]
        keys = iter(['-1', '1,KEY'])
        routes = {
            'dlcv2.cnspeedtest.cn': Answer('busy', 503),
            'dlc.duoweisoft.com': nodes,
            '/speed/dovalid?key=&': lambda _: next(keys),
            '/speed/dovalid?key=KEY': 'ok',
        }
        with (web(routes) as asked, patch.object(agent.socket, 'create_connection', Line),
              patch.object(agent, '_tcp_rtt', lambda ip, port, timeout: None if ip == '8.8.4.4' else 20.0),
              patch.object(agent.time, 'monotonic', lambda: clock[0]), patch.object(agent.time, 'sleep')):
            rows = agent._speed_measure_target(self.TARGET, duration=3)
        for row in rows:
            self.assertAlmostEqual(row.pop('measured_at'), time.time(), delta=30)
            row['per_sec'] = [round(mbps) for mbps in row['per_sec']]
            row['avg_mbps'], row['max_mbps'] = round(row['avg_mbps']), round(row['max_mbps'])
        common = {'target': '四川电信', 'status': 'ok', 'tcp_rtt_ms': 20.0, 'retrans_pkt': None}
        self.assertEqual(rows, [
            {**common, 'direction': 'return', 'per_sec': [80, 80, 80], 'avg_mbps': 80, 'max_mbps': 80},
            {**common, 'direction': 'outbound', 'per_sec': [40, 40, 40], 'avg_mbps': 40, 'max_mbps': 40},
        ])
        validated = [url for url, _ in asked if 'dovalid' in url]
        self.assertEqual([url.split('/')[2] for url in validated], ['9.9.9.9:80', '8.8.8.8:8080', '8.8.8.8:8080'])
        self.assertRegex(validated[1], r'key=&flag=true&bandwidth=1000&model=Android&imei=86\d{13}&time=\d+&app=globalspeed&token=[0-9a-f]{32}&pkg=com\.cnspeedtest\.globalspeed$')
        upload, download = [c.sent.decode() for c in connections]
        self.assertTrue(upload.startswith('POST /speed/doAnalsLoad.do HTTP/1.1\r\n'))
        self.assertIn('\r\nKey: KEY\r\n', upload)
        self.assertRegex(download, r'^GET /speed/File\(1G\)\.dl\?r=\d+&key=KEY HTTP/1\.1\r\n')
        with web({}), patch.object(agent, '_tcp_rtt', return_value=None), patch.object(agent.time, 'sleep'):
            rows = agent._speed_measure_target(self.TARGET, duration=3)
        self.assertEqual([(r['direction'], r['status'], r['per_sec'], r['avg_mbps'], r['tcp_rtt_ms']) for r in rows],
                         [('return', 'failed', [], None, None), ('outbound', 'failed', [], None, None)])

    def test_reports_each_target_and_retries_a_lost_report(self):
        rows = [{'target': '四川电信', 'direction': 'return', 'status': 'ok'}]
        with web({}), patch.object(agent, '_speed_measure_target', return_value=rows) as measure:
            sent = run_agent({'speed_config': due(duration=5, targets=[self.TARGET, dict(self.TARGET, name='北京电信')])}, 2)
        self.assertEqual([c.args[0]['name'] for c in measure.call_args_list], ['四川电信', '北京电信'])
        self.assertEqual(measure.call_args.kwargs['duration'], 5)
        for path, payload in sent[1:]:
            self.assertEqual(path, '/api/agent/speedtests')
            self.assertAlmostEqual(payload.pop('round_at'), time.time(), delta=30)
            self.assertEqual(payload, {'family': 'ipv4', 'items': rows})


class IpQualityTests(unittest.TestCase):
    maxDiff = None
    ROUTES = {
        'api4.ipify.org': HOME,
        'ipinfo.io/widget/demo/8.8.4.4': {'data': {
            'city': 'Mountain View', 'country': 'US', 'timezone': 'America/Los_Angeles', 'is_anycast': True,
            'asn': {'asn': 'AS15169', 'name': 'Google LLC', 'domain': 'google.com', 'type': 'hosting'},
            'company': {'name': 'Google LLC', 'type': 'business'},
            'privacy': {'vpn': False, 'proxy': False, 'tor': False, 'hosting': True}}},
        'scamalytics.com/ip/': '<pre>{"score":"37","is_blacklisted_external": true}</pre>'
                               '<tr><th>Anonymizing VPN</th><td><div class="risk no">No</div></td></tr>'
                               '<tr><th>Tor Exit Node</th><td><div class="risk no">No</div></td></tr>'
                               '<tr><th>Server</th><td><div class="risk yes">Yes</div></td></tr>'
                               '<tr><th>Public Proxy</th><td><div class="risk no">No</div></td></tr>'
                               '<tr><th>Web Proxy</th><td><div class="risk yes">Yes</div></td></tr>'
                               '<tr><th>Country Code</th><td>US</td></tr><tr><th>City</th><td>Los Angeles</td></tr>',
        'api.db-ip.com': {'ipAddress': HOME, 'countryCode': 'CA', 'city': 'Toronto'},
        'api.ip2location.io': {'country_code': 'US', 'city_name': 'Mountain View', 'asn': '15169', 'as': 'Google LLC', 'is_proxy': False,
                               'fraud_score': 3, 'usage_type': 'DCH', 'as_info': {'as_usage_type': 'SES'},
                               'proxy': {'is_tor': False, 'is_vpn': True, 'is_data_center': True, 'is_spammer': False, 'is_scanner': False}},
        'api.abuseipdb.com': {'data': {'countryCode': 'US', 'usageType': 'Content Delivery Network', 'isp': 'Google', 'domain': 'google.com',
                                       'isTor': False, 'abuseConfidenceScore': 25, 'totalReports': 7}},
        'ip-api.com/json': {'status': 'success', 'countryCode': 'US', 'city': 'Ashburn', 'timezone': 'America/New_York', 'isp': 'Google LLC',
                            'org': 'Google Public DNS', 'as': 'AS15169 Google LLC', 'hosting': False, 'proxy': False, 'mobile': True},
        'ipwho.is/8.8.4.4': {'success': True, 'country_code': 'US', 'city': 'Mountain View', 'connection': {'asn': 15169, 'domain': 'google.com'},
                             'timezone': {'id': 'America/Los_Angeles'}},
        'api.ipapi.is': {'is_datacenter': True, 'is_tor': False, 'is_proxy': False, 'is_vpn': False, 'is_abuser': True, 'is_crawler': False,
                         'company': {'type': 'hosting', 'abuser_score': '0.0039 (Low)'}, 'asn': {'asn': 15169, 'org': 'Google LLC', 'type': 'hosting'},
                         'location': {'country_code': 'US', 'city': 'Mountain View', 'timezone': 'America/Los_Angeles'}},
        'proxycheck.io': {'status': 'ok', HOME: {'asn': 'AS15169', 'provider': 'Google LLC', 'isocode': 'US', 'city': None, 'proxy': 'no',
                                                 'type': 'Business', 'risk': 33}},
        'stat.ripe.net/data/whois': {'data': {'authorities': ['arin'], 'records': [[{'key': 'NetRange', 'value': '8.8.4.0'}]], 'irr_records': []}},
        'rdap.org/ip/': {'entities': [{'vcardArray': ['vcard', [['version', {}, 'text', '4.0'],
                                                                ['adr', {}, 'text', ['', '', '1600 Amphitheatre Parkway', 'CA', '94043', 'US']]]]}]},
        'netflix.com/title/81280792': Answer('', 404),
        'netflix.com/title/80018499': Answer('ok', headers={'X-Originating-URL': 'https://www.netflix.com/us-en/title/80018499'}),
        'tiktok.com': '{"region":"JP"}',
        'disneyplus.com': Answer('Disney "countryCode":"US"', url='https://www.disneyplus.com/en-gb'),
        'youtube.com/premium': '"countryCode":"US"',
        'primevideo.com': '"currentTerritory":"US"',
        'reddit.com': Answer('blocked by network security', 403),
        'chatgpt.com/cdn-cgi/trace': 'ip=8.8.4.4\nloc=US\n',
        'api.openai.com': {},
        'claude.ai/cdn-cgi/trace': 'loc=US\n',
        'claude.ai/login': Answer('App unavailable in region', 403),
        'gemini.google.com': 'sign in',
        'google.com/search': Answer('unusual traffic', 429),
        'gspe1-ssl.ls.apple.com': 'US',
        'iq.com': 'mod=ntw&lang=en',
        'bing.com': 'Region:"US"',
        'play.google.com': 'nothing useful',
        'steampowered.com': '<meta itemprop="priceCurrency" content="USD">',
        'api.fast.com': {'targets': [{'url': 'https://ipv4-c001-lax009-ix.1.oca.nflxvideo.net/speedtest', 'location': {'city': 'Los Angeles', 'country': 'US'}}]},
        'hulu.com': 'watch', 'max.com': 'Not yet available', 'paramountplus.com': Answer('', 451),
    }

    def report(self, routes, keys=None):
        def blocklist(name, server, timeout=1.5):
            return None if 'sorbs' in name else 'listed' if name == '4.4.8.8.bl.spamcop.net' else 'clean'

        def resolve(host, port, *args, **kwargs):
            if host != 'gmail-smtp-in.l.google.com':
                raise socket.gaierror(socket.EAI_NONAME, 'unknown')
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', mail))]

        with (listener() as mail, web(routes) as asked,
              patch.object(agent, 'detect_public_ipv6', return_value=False),
              patch.object(agent, '_ipq_dns_query_a', blocklist),
              patch.object(agent.socket, 'getaddrinfo', resolve)):
            [_, (path, payload)] = run_agent({'ipquality_config': due(keys=keys or {})}, 1)
        self.assertEqual((path, payload['family']), ('/api/agent/ipquality', 'ipv4'))
        head = payload['report'].pop('Head')
        self.assertRegex(head.pop('Time'), r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
        self.assertEqual(head, {'Source': 'HopAgent', 'Version': 'HopAgent-' + agent.VERSION})
        return payload['report'], asked

    def test_full_report(self):
        report, asked = self.report(self.ROUTES, {'abuseipdb': 'k1', 'ip2location': 'k&2', 'ipapi_is': 'k3'})
        hits = report['Extra'].pop('blacklist_hits')
        self.assertEqual([h['name'] for h in hits], ['Spamhaus', 'Barracuda', 'SpamCop', 'UCEPROTECT', 'DroneBL', '0spam', 'Mailspike',
                                                     'Blocklist.de', 'NordSpam', 'SpamRATS', 'PSBL', 'AbuseIPDB'])
        self.assertEqual([h['name'] for h in hits if h['listed']], ['SpamCop', 'AbuseIPDB'])
        native = {'Status': 'Yes', 'Region': 'US', 'Type': 'Native'}
        self.assertEqual(report, {
            'Info': {'ASN': 'AS15169', 'Organization': 'Google LLC', 'Region': {'Code': 'US'}, 'RegisteredRegion': {'Code': 'US'},
                     'City': {'Name': 'Mountain View'}, 'Type': 'Hosting'},
            'Type': {'Usage': {'IPinfo': 'Hosting', 'IP2LOCATION': 'Hosting', 'AbuseIPDB': 'Content Delivery Network', 'ipapi': 'Hosting',
                               'ProxyCheck': 'Business', 'ip-api': 'Mobile', 'SCAMALYTICS': 'Hosting'},
                     'Company': {'IPinfo': 'Business', 'IP2LOCATION': 'SES', 'ipapi': 'Hosting'}},
            'Score': {'IP2LOCATION': 3, 'AbuseIPDB': 25, 'SCAMALYTICS': 37, 'ipapi': '0.39%', 'ProxyCheck': 33},
            'Factor': {
                'Proxy': {'IPinfo': False, 'SCAMALYTICS': True, 'IP2LOCATION': False, 'ipapi': False, 'ip-api': False, 'ProxyCheck': False},
                'Tor': {'IPinfo': False, 'SCAMALYTICS': False, 'IP2LOCATION': False, 'AbuseIPDB': False, 'ipapi': False},
                'VPN': {'IPinfo': False, 'SCAMALYTICS': False, 'IP2LOCATION': True, 'ipapi': False, 'ProxyCheck': False},
                'Server': {'IPinfo': True, 'SCAMALYTICS': True, 'IP2LOCATION': True, 'ipapi': True, 'ip-api': False, 'ProxyCheck': True},
                'Abuser': {'SCAMALYTICS': True, 'IP2LOCATION': False, 'AbuseIPDB': True, 'ipapi': True},
                'Robot': {'IP2LOCATION': False, 'ipapi': False},
                'CountryCode': {'IPinfo': 'US', 'SCAMALYTICS': 'US', 'DBIP': 'CA', 'IP2LOCATION': 'US', 'AbuseIPDB': 'US', 'ip-api': 'US',
                                'IPWHOIS': 'US', 'ipapi': 'US', 'ProxyCheck': 'US'}},
            'Geo': {'IPinfo': {'Country': 'US', 'City': 'Mountain View'}, 'SCAMALYTICS': {'Country': 'US', 'City': 'Los Angeles'},
                    'DBIP': {'Country': 'CA', 'City': 'Toronto'}, 'IP2LOCATION': {'Country': 'US', 'City': 'Mountain View'},
                    'AbuseIPDB': {'Country': 'US', 'City': None}, 'ip-api': {'Country': 'US', 'City': 'Ashburn'},
                    'IPWHOIS': {'Country': 'US', 'City': 'Mountain View'}, 'ipapi': {'Country': 'US', 'City': 'Mountain View'},
                    'ProxyCheck': {'Country': 'US', 'City': None}},
            'Extra': {'timezone': 'America/Los_Angeles', 'as_domain': 'google.com', 'rir': 'ARIN', 'anycast': True, 'total_reports': 7},
            'Media': {'Netflix': {'Status': 'OriginalsOnly', 'Region': 'US', 'Type': 'Native'},
                      'TikTok': {'Status': 'Yes', 'Region': 'JP', 'Type': 'DNS'},
                      'DisneyPlus': {'Status': 'Yes', 'Region': 'GB', 'Type': None}, 'YouTube': native, 'AmazonPrimeVideo': native,
                      'Reddit': {'Status': 'Block', 'Region': None, 'Type': None}, 'ChatGPT': native,
                      'Claude': {'Status': 'No', 'Region': 'US', 'Type': None}, 'Gemini': {'Status': 'Yes', 'Region': 'US', 'Type': None},
                      'GoogleSearch': {'Status': 'Captcha', 'Region': None, 'Type': None}},
            'LocalMedia': {'Hulu': {'Name': 'Hulu', 'Status': 'Yes', 'Region': 'US'}, 'Max': {'Name': 'Max', 'Status': 'No', 'Region': None},
                           'ParamountPlus': {'Name': 'Paramount+', 'Status': 'No', 'Region': None}},
            'Platform': {'Apple': 'US', 'iQIYI': 'TW', 'Bing': 'US', 'GooglePlay': 'US', 'Steam': 'USD', 'NetflixCDN': '洛杉矶 LAX', 'YouTube': 'US'},
            'Mail': {'Gmail': True, 'Outlook': False, 'Apple': False, 'Port25': True,
                     'DNSBlacklist': {'Total': 64, 'Clean': 55, 'Marked': 0, 'Blacklisted': 1}},
        })
        urls = [url for url, _ in asked]
        self.assertIn(f'https://api.ip2location.io/?ip={HOME}&key=k%262', urls)
        self.assertIn(f'https://api.ipapi.is/?q={HOME}&key=k3', urls)

    def test_ipapi_answers_in_another_format_without_a_key(self):
        flat = {'ip': HOME, 'is_bogon': False, 'company': 'Google LLC', 'asn': 'AS15169 Google LLC', 'city': 'Mountain View',
                'region': 'California', 'country': 'United States', 'lat': 37.38, 'lon': -122.08, 'timezone': 'America/Los_Angeles'}
        report, _ = self.report({'api4.ipify.org': HOME, 'api.ipapi.is': flat})
        self.assertEqual(report['Geo'], {'ipapi': {'Country': None, 'City': 'Mountain View'}})
        self.assertEqual((report['Type'], report['Score']), ({'Usage': {}, 'Company': {}}, {}))
        report, _ = self.report({'api4.ipify.org': HOME, 'api.ipapi.is': {**flat, 'country_code': 'US'}})
        self.assertEqual(report['Geo'], {'ipapi': {'Country': 'US', 'City': 'Mountain View'}})
        self.assertEqual(report['Info']['Region'], {'Code': 'US'})

    def test_report_when_nearly_everything_is_unreachable(self):
        report, asked = self.report({'api4.ipify.org': HOME, 'ip-api.com/json': {'status': 'fail'}, 'stat.ripe.net': 'oops',
                                     'rdap.org/ip/': {'country': 'NL'}})
        self.assertFalse(any('abuseipdb' in url for url, _ in asked))  # asked only with a key
        report['Extra'].pop('blacklist_hits')
        self.assertEqual(report, {
            'Info': {'ASN': None, 'Organization': None, 'Region': {}, 'RegisteredRegion': {'Code': 'NL'}, 'City': {}, 'Type': None},
            'Type': {'Usage': {}, 'Company': {}}, 'Score': {},
            'Factor': {k: {} for k in ('Proxy', 'Tor', 'VPN', 'Server', 'Abuser', 'Robot', 'CountryCode')},
            'Geo': {}, 'Extra': {}, 'Media': {}, 'LocalMedia': {}, 'Platform': {},
            'Mail': {'Gmail': True, 'Outlook': False, 'Apple': False, 'Port25': True,
                     'DNSBlacklist': {'Total': 64, 'Clean': 55, 'Marked': 0, 'Blacklisted': 1}},
        })


class BgpTests(unittest.TestCase):
    def test_report(self):
        paths = [
            {'prefix': '8.8.4.0/24', 'as_path': '3333 15169', 'latest_time': '2026-01-02T03:04:05'},
            {'prefix': '8.8.4.0/24', 'as_path': [3333, 15169]},
            {'prefix': '8.8.4.0/24', 'as_path': '3333 64500'},
            {'prefix': '8.0.0.0/9', 'as_path': '3333 15169'},
            {'prefix': '8.8.4.0/24', 'as_path': '1299 {1} 15169'},
        ]
        routes = {
            'api4.ipify.org': HOME,
            'network-info': {'status': 'ok', 'data': {'prefix': '8.8.4.0/24', 'asns': ['15169', 'x']}},
            'looking-glass': {'status': 'ok', 'data': {'latest_time': '2026-01-01T00:00:00Z', 'rrcs': [
                {'rrc': 'RRC00', 'peers': paths}, {'rrc': 'rrc1', 'peers': paths}, {'rrc': 'rrc21', 'peers': paths[:1]}]}},
            'rpki-validation': {'status': 'ok', 'data': {'status': 'valid'}},
        }
        with web(routes) as asked:
            [_, (path, payload)] = run_agent({'bgp_config': due(interval=86400)}, 1)
        self.assertEqual((path, payload['family']), ('/api/agent/bgp', 'ipv4'))
        report = payload['report']
        self.assertAlmostEqual(report.pop('fetched_at'), time.time(), delta=30)
        seen = {'as_path': [3333, 15169], 'observed_at': 1767323045}
        self.assertEqual(report, {
            'source': 'RIPEstat / RIS', 'family': 'ipv4', 'status': 'ok', 'prefix': '8.8.4.0/24', 'prefix_length': 24, 'origins': [15169],
            'paths': [{**seen, 'collector': 'rrc00'}, {**seen, 'collector': 'rrc21'}],
            'rpki': {'15169': 'valid'}, 'observed_at': 1767323045, 'collectors': ['rrc00', 'rrc21'], 'truncated': False, 'warnings': [],
        })
        self.assertIn('https://stat.ripe.net/data/rpki-validation/data.json?resource=15169&prefix=8.8.4.0%2F24', [url for url, _ in asked])
        # A prefix of one address would give the machine away.
        routes['network-info'] = {'data': {'prefix': '8.8.4.4/32', 'asns': [15169]}}
        routes['looking-glass'] = Answer('', 500)
        routes['rpki-validation'] = {'status': 'ok', 'data': {'status': 'odd'}}
        with web(routes):
            [_, (_, payload)] = run_agent({'bgp_config': due(interval=86400)}, 1)
        report = payload['report']
        self.assertEqual((report['status'], report['prefix'], report['prefix_length'], report['paths'], report['rpki']),
                         ('partial', None, 32, [], {'15169': 'unavailable'}))
        self.assertIn('host_prefix_redacted', report['warnings'])
        self.assertIn('rpki_partial', report['warnings'])


class BenchmarkTests(unittest.TestCase):
    def test_with_the_usual_tools(self):
        def sysbench(cmd):
            if 'cpu' in cmd:
                return f'    events per second:  {3900 if "--threads=1" not in cmd else 1000.456}\n'
            return f'4096.00 MiB transferred ({21000.55 if "--memory-oper=read" in cmd else 15000.0} MiB/sec)\n'

        def fio(cmd):
            if '--direct=1' in cmd and '--bs=4k' in cmd:
                return ''  # a file system without direct I/O
            return json.dumps({'jobs': [{'read': {'bw_bytes': 1234567, 'iops': 301.44}, 'write': {'bw_bytes': 7654321, 'iops': 1868.7}}]})

        with web({}), commands({'sysbench': sysbench, 'fio': fio}) as ran, patch.object(agent.os, 'cpu_count', return_value=2):
            [_, (path, payload)] = run_agent({'benchmark_config': due(include_geekbench=False)}, 1)
        self.assertEqual(path, '/api/agent/benchmarks')
        self.assertAlmostEqual(payload.pop('measured_at'), time.time(), delta=30)
        row = {'read_mbs': 1.23, 'write_mbs': 7.65, 'total_mbs': 8.88, 'read_iops': 301.4, 'write_iops': 1868.7, 'total_iops': 2170.1}
        self.assertEqual(payload, {
            'sysbench': {'single': 1000.46, 'multi': 3900.0, 'tool': 'sysbench'},
            'memory': {'read_mibs': 21000.5, 'write_mibs': 15000.0, 'tool': 'sysbench'},
            'disk': {'4k': row, '64k': row, '512k': row, '1m': row, 'tool': 'fio'},
        })
        self.assertEqual([[a for a in cmd if a.startswith(('--direct', '--bs'))] for cmd in ran if 'fio' in cmd[0]],
                         [['--direct=1', '--bs=4k']] + [['--direct=0', f'--bs={size}'] for size in ('4k', '64k', '512k', '1m')])

    def test_without_tools(self):
        with web({}), commands({}):
            [_, (_, payload)] = run_agent({'benchmark_config': due(include_geekbench=True)}, 1)
        self.assertEqual({k: v['tool'] for k, v in payload.items() if k != 'measured_at'},
                         {'sysbench': 'python', 'memory': 'python', 'disk': 'python'})
        self.assertEqual(set(payload['disk']), {'4k', '64k', '512k', '1m', 'tool'})
        for numbers in (payload['sysbench'], payload['memory'], payload['disk']['4k'], payload['disk']['1m']):
            self.assertTrue(all(v > 0 for v in numbers.values() if v != 'python'), numbers)


class UpgradeTests(unittest.TestCase):
    def upgrade(self, source, version='99.0.0', digest=None):
        """Offer `source` as the new agent; return what is installed afterwards, the folder's files and the restart command."""
        with tempfile.TemporaryDirectory() as tmp:
            script = pathlib.Path(tmp).resolve() / 'agent.py'
            shutil.copy(agent.__file__, script)
            offer = {'target_version': version, 'sha256': digest or hashlib.sha256(source).hexdigest(), 'trigger_at': 1}
            restarted = []

            def restart(_program, args):
                restarted.extend(args)
                raise Finished

            with (web({'https://hop.example.com/agent.py': Answer(source)}), patch.object(agent, '__file__', str(script)),
                  patch.object(agent, 'load_state', return_value=('https://hop.example.com', 'secret')),
                  patch.object(agent, 'heartbeat', side_effect=[{'ok': True, 'targets': [], 'agent_upgrade': offer}, Finished]),
                  patch.object(agent.sys, 'platform', 'linux'), patch.object(agent.threading, 'stack_size'),
                  patch.object(agent.time, 'sleep'), patch.object(agent.os, 'execv', restart), contextlib.redirect_stderr(io.StringIO()),
                  self.assertRaises(Finished)):
                (script.parent / 'state').mkdir()
                agent.run(script.parent / 'state' / 'agent.json', once=False)
            files = sorted(str(p.relative_to(script.parent)) for p in script.parent.rglob('*') if p.is_file())
            return script.read_bytes(), files, restarted[1:], script

    def test_replaces_itself_and_restarts(self):
        current = pathlib.Path(agent.__file__).read_bytes()
        newer = current.replace(f'VERSION = "{agent.VERSION}"'.encode(), b'VERSION = "99.0.0"')
        installed, files, command, script = self.upgrade(newer)
        self.assertEqual(installed, newer)
        self.assertEqual(files, ['agent.py', 'state/agent.py.previous'])
        self.assertEqual(command, ['-B', str(script), 'run', '--state', str(script.parent / 'state' / 'agent.json')])
        for source, offered in (
            (newer, dict(digest='0' * 64)),            # not the file the panel meant
            (newer, dict(version='98.0.0')),           # says it is another version
            (current, dict(version=agent.VERSION)),    # nothing newer
            (newer.replace(b'import argparse\n', b'import argparse, nowhere\n'), {}),  # does not start
            (newer + b'\nif:\n', {}),                  # is not Python
        ):
            with self.subTest(offered=offered):
                installed, files, command, _ = self.upgrade(source, **offered)
                self.assertEqual((installed, files, command), (current, ['agent.py'], []))


if __name__ == '__main__':
    unittest.main()
