"""Unit and integration tests for observation targets, latency stats, routes and mesh matrix."""
from __future__ import annotations

import sys
import json
import os
import secrets
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

from hop.paths import AGENT_DIR

sys.path.insert(0, str(AGENT_DIR))
import agent
from hop.monitoring import observations
from hop.monitoring.latency_settings import save_cn_latency_display
from hop.monitoring.latency_rollup import PEAK_HOURS, WM_1H_KEY, WM_5M_KEY, tiered_samples
from hop.schema import SCHEMA
from hop.server import HopServer


class ObservationUnitTests(unittest.TestCase):
    def test_custom_family_precedence_and_markers(self):
        infer = observations.infer_custom_target_family
        self.assertEqual(infer('1.1.1.1', '移动V6', has_v6=True), 'ipv4')
        self.assertEqual(infer('2606:4700:4700::1111', has_v4=True), 'ipv6')
        self.assertEqual(infer('example.com', '电信V6', has_v4=True), 'ipv4')
        self.assertEqual(infer('example.com', has_v6=True), 'ipv6')
        self.assertEqual(infer('sc-cm-v6.ip.zstaticcdn.com'), 'ipv6')
        for name in ('成都电信V6', 'FAC-TW-v6', '四川移动IPv6'):
            self.assertEqual(infer(None, name, has_v4=True, has_v6=True), 'ipv6')
        for name in ('V6VPS-HK', 'rev6', 'v60', None):
            self.assertEqual(infer(None, name), 'ipv4')

    def test_chart_tier_and_hourly_compaction(self):
        self.assertEqual(observations._chart_tier(6 * 3600), 'raw')
        self.assertEqual(observations._chart_tier(6 * 3600 + 1), '5m')
        self.assertEqual(observations._chart_tier(7 * 86400), '5m')
        self.assertEqual(observations._chart_tier(7 * 86400 + 1), '1h')
        rows = [(1, 1, 'ipv4', i * 300, 3, 1, 12.5, 1) for i in range(768)]
        self.assertEqual(len(observations._chart_points(rows[:750], 30 * 86400, packed=False)), 750)
        self.assertEqual(len(observations._chart_points(rows, 7 * 86400, packed=False)), 128)
        hourly = observations._chart_points(rows, 30 * 86400, packed=False)
        self.assertEqual(len(hourly), 64)
        self.assertEqual(sum(p['sent'] for p in hourly), 3 * len(rows))
        self.assertEqual(sum(p['lost'] for p in hourly), len(rows))

    def test_host_and_target_validation_blocks_private_addresses(self):
        for bad in ('127.0.0.1', '10.0.0.1', '192.168.1.1', '169.254.169.254', '::1', 'fe80::1', 'localhost', 'box.local', 'intranet'):
            with self.assertRaises(ValueError, msg=f'Should reject {bad}'):
                observations.validate_host(bad)
        self.assertEqual(observations.validate_host('1.1.1.1'), '1.1.1.1')
        self.assertEqual(observations.validate_host('Example.COM.'), 'example.com')
        self.assertEqual(observations.validate_host('127.0.0.1', allow_loopback=True), '127.0.0.1')

        cfg = observations.validate_target({
            'name': '广东电信', 'category': 'cn', 'region': '广东', 'carrier': '电信',
            'host': '1.1.1.1', 'port': 443, 'trace_enabled': True,
        })
        self.assertEqual(cfg['trace_enabled'], 1)
        with self.assertRaises(ValueError):
            observations.validate_target({'name': '坏运营商', 'category': 'cn', 'region': '广东', 'carrier': '未知', 'host': '1.1.1.1'})
        with self.assertRaises(ValueError):
            observations.validate_target({'name': '缺节点', 'category': 'mesh', 'host': '1.1.1.1'})

    def test_trace_normalization_strips_ips_and_infers_route_label(self):
        norm = observations.normalize_trace_payload({
            'protocol': 'tcp',
            'family': 'ipv4',
            'hops': [
                {'hop': 1, 'asn': 'AS23764', 'org': 'CTGNet 59.43.1.1', 'location': 'HKG 203.0.113.9', 'loss_pct': 0, 'last_ms': 2.1, 'avg_ms': 2.2, 'best_ms': 1.9, 'wrst_ms': 2.5},
                {'hop': 2, 'asn': 4809, 'org': 'CN2', 'location': '上海', 'loss_pct': 0, 'last_ms': 28.4, 'avg_ms': 29.0, 'best_ms': 27.9, 'wrst_ms': 30.2},
            ],
        })
        self.assertEqual(norm['route_label'], 'CTGGIA')
        self.assertNotIn('59.43.1.1', json.dumps(norm))
        self.assertNotIn('203.0.113.9', json.dumps(norm))

        mtr_norm = observations.normalize_trace_payload({
            'protocol': 'icmp',
            'family': 'ipv4',
            'report': {'hubs': [{'count': 1, 'host': '1.2.3.4', 'Loss%': 0.0, 'Last': 12.3, 'Avg': 12.5, 'Best': 11.9, 'Wrst': 13.1}]},
        })
        self.assertEqual(mtr_norm['hops'][0]['avg_ms'], 12.5)
        self.assertNotIn('1.2.3.4', json.dumps(mtr_norm))

    def test_stats_and_peak_window_cst(self):
        with sqlite3.connect(':memory:') as c:
            # 2026-01-15 21:00 and 15:00, 20:00, 19:59:59, 00:59:59 and 01:00 the next day, all UTC+8.
            for at, peak in ((1768482000, 1), (1768460400, 0), (1768478400, 1), (1768478399, 0),
                             (1768496399, 1), (1768496400, 0)):
                self.assertEqual(c.execute(f'SELECT {PEAK_HOURS} FROM (SELECT ? AS measured_at)', (at,)).fetchone()[0], peak)

        def stats(*samples):
            """Statistics of raw samples (status, rtt_ms, sent, lost) as the pages read them."""
            with sqlite3.connect(':memory:') as c:
                c.executescript(SCHEMA)
                c.executemany('INSERT INTO latency_samples VALUES(1,1,?,?,?,?,?,?,?)', [
                    ('ipv4', at, at, *sample) for at, sample in zip(range(60, 6000, 60), samples)
                ])
                return observations.compute_stats(tiered_samples(c, 'raw', 0, [1], [1])[1, 1, 'ipv4'])

        st = stats(('ok', 20.0, 1, 0), ('ok', 30.0, 1, 0), ('ok', 40.0, 1, 0), ('failed', None, 1, 1), ('unavailable', None, 0, 0))
        self.assertEqual(st['median_ms'], 30.0)
        self.assertEqual(st['avg_ms'], 30.0)
        self.assertEqual(st['fail_rate'], 25.0)
        self.assertEqual(st['sample_count'], 4)
        self.assertEqual(st['last_at'], 240)

        # Komari-style packet loss: multi-probe samples weight by sent/lost and
        # SYN-retransmitted connects (>= 1 s) count as loss, not latency spikes.
        st2 = stats(('ok', 100.0, 3, 0), ('ok', 200.0, 3, 2), ('failed', None, 3, 3), ('ok', 7071.0, 1, 0))
        self.assertEqual(st2['sent'], 10)
        self.assertEqual(st2['lost'], 6)
        self.assertEqual(st2['fail_rate'], 60.0)
        self.assertEqual(st2['avg_ms'], 125.0)
        self.assertEqual(st2['max_ms'], 200.0)
        self.assertEqual(st2['last_ms'], 200.0)

    def test_end_to_end_observation_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'obs.sqlite3'
            admin = secrets.token_urlsafe(32)
            with HopServer(('127.0.0.1', 0), db, admin, 'http://127.0.0.1') as srv:
                url = f'http://127.0.0.1:{srv.server_port}'
                srv.public_url = url
                th = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
                th.start()
                try:
                    def api(path, body=None, key=None, status=200):
                        headers = {} if key is None else {'Authorization': 'Bearer ' + key}
                        if body is not None:
                            headers['Content-Type'] = 'application/json'
                        req = urllib.request.Request(url + path, None if body is None else json.dumps(body).encode(), headers)
                        try:
                            resp = urllib.request.urlopen(req, timeout=5)
                        except urllib.error.HTTPError as ex:
                            resp = ex
                        with resp as r:
                            payload = json.loads(r.read())
                            self.assertEqual(r.code, status, (path, r.code, payload))
                            return payload

                    # Create & enroll two nodes (HK relay + JP landing)
                    tokens = []
                    node_ids = []
                    for name, loc in (('HK-Relay', 'HK'), ('JP-Land', 'JP')):
                        en = api('/api/admin/enrollments', {}, admin)['token']
                        res = api('/api/agent/enroll', {'token': en, 'hostname': name})
                        nid, tok = res['id'], res['token']
                        api(f'/api/admin/nodes/{nid}/edit', {'name': name, 'location': loc}, admin)
                        api('/api/agent/heartbeat', {'hostname': name, 'agent_version': '1.3.0'}, tok)
                        api(f'/api/admin/nodes/{nid}/publish', {'published': True}, admin)
                        node_ids.append(nid)
                        tokens.append(tok)

                    hk_id, jp_id = node_ids
                    hk_tok, jp_tok = tokens

                    # Add cn, intl and mesh targets
                    cn_id = api('/api/admin/targets', {
                        'name': '广东电信测试', 'category': 'cn', 'region': '广东', 'carrier': '电信',
                        'host': '127.0.0.1', 'port': srv.server_port, 'trace_enabled': True,
                    }, admin, 201)['id']
                    intl_id = api('/api/admin/targets', {
                        'name': 'AWS 东京', 'category': 'intl', 'region': '亚洲', 'carrier': 'AWS',
                        'host': '127.0.0.1', 'port': srv.server_port,
                    }, admin, 201)['id']
                    mesh_id = api('/api/admin/targets', {
                        'name': '到日本落地', 'category': 'mesh', 'peer_node_id': jp_id,
                        'host': '127.0.0.1', 'port': srv.server_port,
                    }, admin, 201)['id']

                    api('/api/admin/latency/cn-display', {'items': ['广东电信'], 'node_ids': [hk_id]}, admin)
                    # Heartbeat returns targets excluding self-mesh
                    hb_hk = api('/api/agent/heartbeat', {'hostname': 'HK-Relay'}, hk_tok)
                    hb_jp = api('/api/agent/heartbeat', {'hostname': 'JP-Land'}, jp_tok)
                    self.assertIn(mesh_id, [t['id'] for t in hb_hk['targets']])
                    self.assertNotIn(mesh_id, [t['id'] for t in hb_jp['targets']])

                    # Warm the empty batch and verify that an agent upload invalidates it immediately.
                    batch = f'/api/compare/latency?nodes={hk_id},{jp_id}&region=' + urllib.parse.quote('广东')
                    self.assertEqual(api(batch)['nodes'][str(hk_id)][0]['points'], [])

                    # Upload real latencies & route trace (plus an unavailable sample that must be accepted without bloating DB)
                    now = int(time.time())
                    obs_res = api('/api/agent/observations', {
                        'latencies': [
                            {'target_id': cn_id, 'family': 'ipv4', 'status': 'ok', 'rtt_ms': 12.5, 'measured_at': now},
                            {'target_id': cn_id, 'family': 'ipv6', 'status': 'unavailable', 'rtt_ms': None, 'measured_at': now},
                            {'target_id': intl_id, 'family': 'ipv4', 'status': 'ok', 'rtt_ms': 46.2, 'measured_at': now},
                            {'target_id': mesh_id, 'family': 'ipv4', 'status': 'ok', 'rtt_ms': 33.8, 'measured_at': now},
                        ],
                        'traces': [{
                            'target_id': cn_id, 'protocol': 'tcp', 'family': 'ipv4', 'measured_at': now,
                            'hops': [{'hop': 1, 'asn': 4809, 'org': 'CN2', 'location': '广州', 'loss_pct': 0, 'last_ms': 12.5, 'avg_ms': 12.5, 'best_ms': 12.1, 'wrst_ms': 13.0}],
                        }],
                    }, hk_tok)
                    self.assertEqual(obs_res['accepted_latencies'], 4)
                    updated = api(batch)['nodes']
                    self.assertEqual(updated[str(hk_id)][0]['points'], [[now, 12.5, 1, 0]])
                    self.assertEqual(updated[str(jp_id)][0]['points'], [])
                    with srv.connection() as c:
                        unavail_cnt = c.execute("SELECT count(*) FROM latency_samples WHERE status='unavailable'").fetchone()[0]
                    self.assertEqual(unavail_cnt, 0)

                    nodes = api('/api/nodes')['nodes']
                    hk_node = next(n for n in nodes if n['id'] == hk_id)
                    cn_slot = hk_node['network_summary']['cn']['广东']['电信']['ipv4']
                    self.assertEqual(cn_slot['all']['median_ms'], 12.5)
                    self.assertEqual(cn_slot['route_label'], 'CN2 GIA')

                    lat = api(f'/api/nodes/{hk_id}/latency?range=24h&family=ipv4')
                    self.assertEqual(lat['province_map']['广东']['综合']['median_ms'], 12.5)
                    self.assertEqual(lat['intl_groups']['AWS'][0]['stats']['median_ms'], 46.2)

                    intl_path = f'/api/nodes/{hk_id}/latency?range=24h&family=ipv4&scope=intl&fmt=v2'
                    summary = api(intl_path + '&points=0')['intl_groups']['AWS'][0]
                    self.assertEqual(summary['stats'], lat['intl_groups']['AWS'][0]['stats'])
                    self.assertEqual((summary['points'], summary['recent']), ([], []))
                    full = api(intl_path + '&points=1')['intl_groups']['AWS'][0]
                    self.assertEqual(full['points'], [[now, 46.2, 1, 0]])
                    self.assertEqual(full['recent'], full['points'])
                    self.assertEqual(api(intl_path)['intl_groups']['AWS'][0], full)
                    self.assertEqual(api(intl_path + '&points=0')['intl_groups']['AWS'][0], summary)
                    api(intl_path + '&points=2', status=400)
                    api(intl_path + '&points=1&points=0', status=400)

                    cn = api(f'/api/nodes/{hk_id}/latency?scope=cn&points=0')['cn_targets'][0]
                    self.assertEqual(cn['stats']['median_ms'], 12.5)
                    self.assertEqual(cn['points'], [])

                    routes = api(f'/api/nodes/{hk_id}/routes')['routes']
                    self.assertEqual(len(routes), 1)
                    self.assertEqual(routes[0]['route_label'], 'CN2 GIA')

                    matrix = api('/api/network/matrix')
                    self.assertEqual(matrix['origin_to_node']['广东']['电信'][str(hk_id)]['ipv4']['rtt_ms'], 12.5)
                    self.assertEqual(matrix['node_to_node'][f'{hk_id}->{jp_id}']['ipv4']['rtt_ms'], 33.8)
                finally:
                    srv.shutdown()
                    th.join(5)

    def test_on_demand_peer_probe_and_tcp_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'peer.sqlite3'
            admin = secrets.token_urlsafe(32)
            with HopServer(('127.0.0.1', 0), db, admin, 'http://127.0.0.1') as srv:
                url = f'http://127.0.0.1:{srv.server_port}'
                srv.public_url = url
                th = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
                th.start()
                try:
                    def api(path, body=None, key=None, status=200):
                        headers = {} if key is None else {'Authorization': 'Bearer ' + key}
                        if body is not None:
                            headers['Content-Type'] = 'application/json'
                        req = urllib.request.Request(url + path, None if body is None else json.dumps(body).encode(), headers)
                        try:
                            resp = urllib.request.urlopen(req, timeout=5)
                        except urllib.error.HTTPError as ex:
                            resp = ex
                        with resp as r:
                            payload = json.loads(r.read())
                            self.assertEqual(r.code, status, (path, r.code, payload))
                            return payload

                    # Enroll 3 published nodes: A (2.6.0, IPv4), B (2.6.0, IPv4 only), C (2.5.1 legacy)
                    info = {}
                    for name, ver, ips, v6 in (
                        ('HK-A', '2.6.0', {'ipv4': '127.0.0.1'}, False),
                        ('SG-B', '2.6.0', {'ipv4': '127.0.0.1'}, False),
                        ('OLD-C', '2.5.1', None, False),
                    ):
                        en = api('/api/admin/enrollments', {}, admin)['token']
                        res = api('/api/agent/enroll', {'token': en, 'hostname': name})
                        nid, tok = res['id'], res['token']
                        api(f'/api/admin/nodes/{nid}/edit', {'name': name, 'location': 'HK'}, admin)
                        hb_body = {'hostname': name, 'agent_version': ver, 'ipv6_configured': v6}
                        if ips:
                            hb_body['public_ips'] = ips
                        api('/api/agent/heartbeat', hb_body, tok)
                        api(f'/api/admin/nodes/{nid}/publish', {'published': True}, admin)
                        info[name] = (nid, tok)

                    a_id, a_tok = info['HK-A']
                    b_id, b_tok = info['SG-B']
                    c_id, _ = info['OLD-C']

                    # Public and admin node payloads must never leak stored public IPs.
                    pub_dump = json.dumps(api('/api/nodes'))
                    adm_dump = json.dumps(api('/api/admin/nodes', key=admin))
                    self.assertNotIn('public_ipv4', pub_dump)
                    self.assertNotIn('public_ipv4', adm_dump)
                    self.assertNotIn('127.0.0.1', pub_dump)

                    # Legacy agent & missing IPv6 fail fast with clear Chinese reason.
                    bad = api('/api/network/probe', {
                        'pairs': [
                            {'src_id': c_id, 'dst_id': b_id, 'family': 'ipv4'},
                            {'src_id': a_id, 'dst_id': b_id, 'family': 'ipv6'},
                        ],
                    })['results']
                    self.assertEqual(bad[f'{c_id}->{b_id}:ipv4']['state'], 'error')
                    self.assertIn('升级', bad[f'{c_id}->{b_id}:ipv4']['reason'])
                    self.assertEqual(bad[f'{a_id}->{b_id}:ipv6']['state'], 'error')
                    self.assertIn('IPv6', bad[f'{a_id}->{b_id}:ipv6']['reason'])

                    # Trigger live probe A -> B (ipv4)
                    r1 = api('/api/network/probe', {
                        'pairs': [{'src_id': a_id, 'dst_id': b_id, 'family': 'ipv4'}],
                    })['results']
                    self.assertEqual(r1[f'{a_id}->{b_id}:ipv4']['state'], 'probing')
                    pid = r1[f'{a_id}->{b_id}:ipv4']['probe_id']

                    # Poll GET while in flight
                    g1 = api(f'/api/network/probe?pairs={a_id}-{b_id}-ipv4')['results']
                    self.assertEqual(g1[f'{a_id}->{b_id}:ipv4']['state'], 'probing')

                    # Heartbeat delivers task to source agent A (not B)
                    hb_b = api('/api/agent/heartbeat', {'hostname': 'SG-B', 'agent_version': '2.6.0'}, b_tok)
                    self.assertEqual(hb_b.get('peer_probes'), [])
                    hb_a = api('/api/agent/heartbeat', {'hostname': 'HK-A', 'agent_version': '2.6.0'}, a_tok)
                    self.assertEqual(len(hb_a.get('peer_probes', [])), 1)
                    task = hb_a['peer_probes'][0]
                    self.assertEqual(task['probe_id'], pid)
                    self.assertEqual(task['dst_id'], b_id)
                    self.assertEqual(task['ip'], '127.0.0.1')
                    self.assertEqual(task['tcp_ports'], [443, 80, 22])

                    # Agent reports back measured RTT
                    api('/api/agent/peer-probe', {
                        'results': [{
                            'probe_id': pid, 'dst_id': b_id, 'family': 'ipv4',
                            'status': 'ok', 'rtt_ms': 30.3, 'loss_pct': 0.0, 'method': 'icmp', 'error': '',
                        }],
                    }, a_tok)

                    # Poll GET and cached POST both return ready immediately (90s cache)
                    g2 = api(f'/api/network/probe?pairs={a_id}-{b_id}-ipv4')['results']
                    self.assertEqual(g2[f'{a_id}->{b_id}:ipv4']['state'], 'ready')
                    self.assertEqual(g2[f'{a_id}->{b_id}:ipv4']['rtt_ms'], 30.3)
                    self.assertEqual(g2[f'{a_id}->{b_id}:ipv4']['method'], 'icmp')

                    # Matrix endpoint also exposes fresh live peer result + safe node_caps
                    mx = api('/api/network/matrix')
                    self.assertEqual(mx['node_to_node'][f'{a_id}->{b_id}']['ipv4']['rtt_ms'], 30.3)
                    self.assertTrue(mx['node_to_node'][f'{a_id}->{b_id}']['ipv4']['live'])
                    self.assertTrue(mx['node_caps'][str(a_id)]['peer_probe'])
                    self.assertFalse(mx['node_caps'][str(c_id)]['peer_probe'])

                    # Verify agent TCP fallback when ICMP fails: listen on a local ephemeral TCP port.
                    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv_sock:
                        srv_sock.bind(('127.0.0.1', 0))
                        srv_sock.listen(8)
                        lport = srv_sock.getsockname()[1]
                        stop_ev = threading.Event()

                        def accept_loop():
                            srv_sock.settimeout(0.2)
                            while not stop_ev.is_set():
                                try:
                                    conn, _ = srv_sock.accept()
                                    conn.close()
                                except OSError:
                                    continue

                        ath = threading.Thread(target=accept_loop, daemon=True)
                        ath.start()
                        old_env = os.environ.get('HOP_TEST_FORCE_TCP_FALLBACK')
                        os.environ['HOP_TEST_FORCE_TCP_FALLBACK'] = '1'
                        try:
                            tcp_res = agent.measure_peer_probe(
                                '127.0.0.1', 'ipv4', tcp_ports=(lport,), allow_loopback=True,
                            )
                            self.assertEqual(tcp_res['status'], 'ok')
                            self.assertEqual(tcp_res['method'], 'tcp')
                            self.assertIsNotNone(tcp_res['rtt_ms'])
                        finally:
                            stop_ev.set()
                            ath.join(2)
                            if old_env is None:
                                os.environ.pop('HOP_TEST_FORCE_TCP_FALLBACK', None)
                            else:
                                os.environ['HOP_TEST_FORCE_TCP_FALLBACK'] = old_env
                finally:
                    srv.shutdown()
                    th.join(5)

    def test_split_admin_hides_front_entrance(self):
        """With a separate admin address the public page drops its way into the admin."""
        with tempfile.TemporaryDirectory() as tmp:
            pub = Path(tmp) / 'public'
            pub.mkdir()
            (pub / 'index.html').write_text('<a class="live-admin" data-live-admin href="/admin">管理后台</a>', encoding='utf-8')
            for admin_url, shown in ((None, True), ('https://kx.example.com:8443', False)):
                with mock.patch.dict(os.environ, {'HOP_SERVE_PUBLIC_DIR': str(pub)}), HopServer(
                    ('127.0.0.1', 0), Path(tmp) / f'front-{shown}.sqlite3', secrets.token_urlsafe(32),
                    'https://kx.example.com', auto_seed_cn=False, admin_url=admin_url,
                ) as srv:
                    self.assertEqual(b'data-live-admin href="/admin"' in srv.assets['/'], shown)

    def test_split_admin_origin_and_public_links(self):
        """Split admin origin enforces strict Origin checks and rewrites public links."""
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'split.sqlite3'
            admin_key = secrets.token_urlsafe(32)
            with HopServer(
                ('127.0.0.1', 0), db, admin_key,
                'https://kx.example.com',
                auto_seed_cn=False,
                admin_url='https://kx.example.com:8443',
            ) as srv:
                th = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
                th.start()
                base = f'http://127.0.0.1:{srv.server_port}'
                try:
                    with urllib.request.urlopen(base + '/admin', timeout=5) as resp:
                        html = resp.read().decode('utf-8')
                    self.assertIn('data-public-front href="https://kx.example.com/"', html)
                    self.assertNotIn('data-public-front href="/"', html)

                    # Login from public frontend origin must be rejected (403).
                    bad_req = urllib.request.Request(
                        base + '/api/admin/session',
                        data=json.dumps({'username': 'admin', 'password': admin_key}).encode(),
                        headers={'Content-Type': 'application/json', 'Origin': 'https://kx.example.com'},
                        method='POST',
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(bad_req, timeout=5)
                    self.assertEqual(ctx.exception.code, 403)

                    # Login from dedicated admin origin succeeds and sets Secure cookie.
                    ok_req = urllib.request.Request(
                        base + '/api/admin/session',
                        data=json.dumps({'username': 'admin', 'password': admin_key}).encode(),
                        headers={'Content-Type': 'application/json', 'Origin': 'https://kx.example.com:8443'},
                        method='POST',
                    )
                    with urllib.request.urlopen(ok_req, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        cookie = resp.headers.get('Set-Cookie', '')
                        self.assertIn('hop_admin=', cookie)
                        self.assertIn('Secure', cookie)
                finally:
                    srv.shutdown()
                    th.join(5)

    def test_custom_latency_tasks_e2e_and_privacy(self):
        """Custom TCP/ICMP latency tasks dispatch only to selected nodes and hide target addresses publicly."""
        from hop.monitoring.observations import parse_target_spec
        self.assertEqual(parse_target_spec('1.1.1.1:22022', 'tcp'), ('1.1.1.1', 22022))
        self.assertEqual(parse_target_spec('example.com', 'tcp'), ('example.com', 80))
        self.assertEqual(parse_target_spec('[2404:3881:100:1::1]:443', 'tcp'), ('2404:3881:100:1::1', 443))
        self.assertEqual(parse_target_spec('2404:3881:100:1::1', 'icmp'), ('2404:3881:100:1::1', 0))
        with self.assertRaises(ValueError):
            parse_target_spec('10.0.0.1:443', 'tcp')
        with self.assertRaises(ValueError):
            parse_target_spec('https://example.com', 'tcp')

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'custom.sqlite3'
            admin = secrets.token_urlsafe(32)
            with HopServer(('127.0.0.1', 0), db, admin, 'http://127.0.0.1', auto_seed_cn=False) as srv:
                url = f'http://127.0.0.1:{srv.server_port}'
                srv.public_url = url
                th = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
                th.start()
                try:
                    def api(path, body=None, key=None, status=200):
                        headers = {} if key is None else {'Authorization': 'Bearer ' + key}
                        if body is not None:
                            headers['Content-Type'] = 'application/json'
                        req = urllib.request.Request(url + path, None if body is None else json.dumps(body).encode(), headers)
                        try:
                            resp = urllib.request.urlopen(req, timeout=5)
                        except urllib.error.HTTPError as ex:
                            resp = ex
                        with resp as r:
                            self.assertEqual(r.status, status, f'{path} -> {r.status}')
                            return json.loads(r.read())

                    def enroll(name):
                        en = api('/api/admin/enrollments', {'name': name, 'auto_publish': True}, admin)
                        reg = api('/api/agent/enroll', {'token': en['token'], 'hostname': name})
                        api('/api/agent/heartbeat', {'hostname': name, 'agent_version': '2.7.0', 'public_ips': {'ipv4': '127.0.0.1'}}, reg['token'])
                        return reg['id'], reg['token']

                    a_id, a_tok = enroll('HK-Node')
                    b_id, b_tok = enroll('JP-Node')

                    # Create two custom tasks: TCP only on A, ICMP on both A & B.
                    t_tcp = api('/api/admin/targets', {
                        'name': 'FAC-TW', 'category': 'custom', 'protocol': 'tcp',
                        'target': '127.0.0.1:21345', 'interval_sec': 30, 'sort_order': 1, 'node_ids': [a_id],
                    }, admin, status=201)['id']
                    t_icmp = api('/api/admin/targets', {
                        'name': 'V6VPS-HK', 'category': 'custom', 'protocol': 'icmp',
                        'target': '2404:3881:100:1::1', 'interval_sec': 60, 'sort_order': 2, 'node_ids': [a_id, b_id],
                    }, admin, status=201)['id']

                    # Admin listing returns node_ids and node_endpoints for quick fill.
                    adm_t = api('/api/admin/targets', None, admin)
                    by_id = {t['id']: t for t in adm_t['targets']}
                    self.assertEqual(by_id[t_tcp]['node_ids'], [a_id])
                    self.assertEqual(by_id[t_tcp]['protocol'], 'tcp')
                    self.assertEqual(by_id[t_tcp]['interval_sec'], 30)
                    self.assertEqual(by_id[t_icmp]['protocol'], 'icmp')
                    self.assertEqual(by_id[t_icmp]['port'], 0)
                    self.assertTrue(any(ep['id'] == a_id and ep['ipv4'] == '127.0.0.1' for ep in adm_t['node_endpoints']))

                    # Heartbeat delivers custom targets strictly to assigned nodes.
                    hb_a = api('/api/agent/heartbeat', {'hostname': 'HK-Node', 'agent_version': '2.7.0'}, a_tok)
                    hb_b = api('/api/agent/heartbeat', {'hostname': 'JP-Node', 'agent_version': '2.7.0'}, b_tok)
                    self.assertEqual({t['id'] for t in hb_a['targets']}, {t_tcp, t_icmp})
                    self.assertEqual({t['id'] for t in hb_b['targets']}, {t_icmp})

                    # Per-node assignment API updates bindings cleanly.
                    api(f'/api/admin/nodes/{b_id}/custom-targets', {'target_ids': [t_tcp, t_icmp]}, admin)
                    hb_b2 = api('/api/agent/heartbeat', {'hostname': 'JP-Node', 'agent_version': '2.7.0'}, b_tok)
                    self.assertEqual({t['id'] for t in hb_b2['targets']}, {t_tcp, t_icmp})

                    # Node A reports samples (TCP IPv4 + ICMP IPv6).
                    now = int(time.time())
                    api('/api/agent/observations', {
                        'latencies': [
                            {'target_id': t_tcp, 'family': 'ipv4', 'status': 'ok', 'rtt_ms': 28.6, 'sent': 3, 'lost': 0, 'measured_at': now - 90},
                            {'target_id': t_tcp, 'family': 'ipv4', 'status': 'ok', 'rtt_ms': 29.4, 'sent': 3, 'lost': 0, 'measured_at': now - 30},
                            {'target_id': t_icmp, 'family': 'ipv6', 'status': 'ok', 'rtt_ms': 149.2, 'sent': 3, 'lost': 1, 'measured_at': now - 60},
                        ],
                        'traces': [],
                    }, a_tok)

                    # Public /api/nodes includes custom summary without exposing target IP or port.
                    pub_nodes = api('/api/nodes')
                    pub_dump = json.dumps(pub_nodes, ensure_ascii=False)
                    self.assertNotIn('21345', pub_dump)
                    self.assertNotIn('2404:3881', pub_dump)
                    self.assertNotIn('127.0.0.1', pub_dump)
                    node_a = next(n for n in pub_nodes['nodes'] if n['id'] == a_id)
                    c_sum = node_a['network_summary']['custom']
                    self.assertEqual([x['name'] for x in c_sum], ['FAC-TW', 'V6VPS-HK'])
                    self.assertAlmostEqual(c_sum[0]['last_ms'], 29.4, places=1)
                    self.assertEqual(c_sum[1]['protocol'], 'icmp')
                    self.assertEqual(c_sum[1]['family'], 'ipv6')

                    # Public /api/nodes/<id>/latency?scope=custom&fmt=v2 returns both IPv4 & IPv6 series without target host/port.
                    det = api(f'/api/nodes/{a_id}/latency?range=4h&scope=custom&fmt=v2')
                    det_dump = json.dumps(det, ensure_ascii=False)
                    self.assertNotIn('21345', det_dump)
                    self.assertNotIn('2404:3881', det_dump)
                    self.assertEqual(len(det['custom_targets']), 2)
                    self.assertEqual(det['custom_targets'][0]['name'], 'FAC-TW')
                    self.assertEqual(len(det['custom_targets'][0]['points']), 2)
                    self.assertEqual(det['custom_targets'][1]['name'], 'V6VPS-HK')
                    self.assertEqual(det['custom_targets'][1]['family'], 'ipv6')
                    self.assertEqual(det['custom_targets'][1]['protocol'], 'icmp')
                    summary = api(f'/api/nodes/{a_id}/latency?range=4h&scope=custom&fmt=v2&points=0')
                    self.assertEqual(summary['custom_targets'], [dict(t, points=[]) for t in det['custom_targets']])

                    # Admin sets Node A's overview latency card to display custom IPv6 target only
                    ov_set = api(f'/api/admin/nodes/{a_id}/overview-latency', {'mode': 'custom', 'target_ids': [t_icmp]}, admin)
                    self.assertEqual(ov_set['overview_latency'], {'mode': 'custom', 'target_ids': [t_icmp]})
                    pub_nodes_ov = api('/api/nodes')
                    pub_ov_dump = json.dumps(pub_nodes_ov, ensure_ascii=False)
                    self.assertNotIn('2404:3881', pub_ov_dump)
                    self.assertNotIn('21345', pub_ov_dump)
                    node_a_ov = next(n for n in pub_nodes_ov['nodes'] if n['id'] == a_id)
                    self.assertEqual(node_a_ov['overview_latency'], {'mode': 'custom', 'target_ids': [t_icmp]})

                    # Unbinding t_icmp from Node A gracefully falls back overview_latency to cn
                    api(f'/api/admin/nodes/{a_id}/custom-targets', {'target_ids': [t_tcp]}, admin)
                    node_a_fb = next(n for n in api('/api/nodes')['nodes'] if n['id'] == a_id)
                    self.assertEqual(node_a_fb['overview_latency'], {'mode': 'cn', 'target_ids': []})

                    # Creating a custom target with set_as_overview=True pins it on selected nodes
                    t_v6_pin = api('/api/admin/targets', {
                        'name': 'HK-V6-Pin', 'category': 'custom', 'protocol': 'icmp',
                        'target': '2404:3881:100:2::1', 'interval_sec': 60, 'sort_order': 3,
                        'node_ids': [a_id], 'set_as_overview': True,
                    }, admin, status=201)['id']

                    def overview_a():
                        return next(n['overview_latency'] for n in api('/api/nodes')['nodes'] if n['id'] == a_id)

                    edit_pin = f'/api/admin/targets/{t_v6_pin}/edit'
                    edit_tcp = f'/api/admin/targets/{t_tcp}/edit'
                    pinned = {'mode': 'custom', 'target_ids': [t_v6_pin]}
                    self.assertEqual(overview_a(), pinned)
                    api(edit_pin, {'interval_sec': 30}, admin)
                    self.assertEqual(overview_a(), pinned)
                    api(edit_pin, {'set_as_overview': None}, admin)
                    self.assertEqual(overview_a(), pinned)

                    api(edit_tcp, {'set_as_overview': True}, admin)
                    self.assertEqual(overview_a(), {'mode': 'custom', 'target_ids': [t_v6_pin, t_tcp]})
                    api(edit_pin, {'set_as_overview': False}, admin)
                    self.assertEqual(overview_a(), {'mode': 'custom', 'target_ids': [t_tcp]})
                    api(edit_tcp, {'set_as_overview': False}, admin)
                    self.assertEqual(overview_a(), {'mode': 'cn', 'target_ids': []})

                    # An empty custom list means all bound tasks, so unpinning must materialize the rest.
                    api(f'/api/admin/nodes/{a_id}/overview-latency', {'mode': 'custom', 'target_ids': []}, admin)
                    self.assertEqual(overview_a(), {'mode': 'custom', 'target_ids': []})
                    api(edit_pin, {'node_ids': [a_id], 'set_as_overview': False}, admin)
                    self.assertEqual(overview_a(), {'mode': 'custom', 'target_ids': [t_tcp]})
                finally:
                    srv.shutdown()
                    th.join(5)

    def test_block_check_verdicts_api_and_privacy(self):
        """Verify 6-level hop-forwarder block verdicts, config API, agent probe, and public IP masking."""
        import socket as sock_mod
        import tempfile
        import threading
        import time
        import urllib.error
        import urllib.request
        from pathlib import Path
        import agent as hop_agent
        from hop.checks import block
        from hop import server

        # 1. Verify all 6 verdict branches of judge_block_family
        v_ok = block.judge_block_family(4, [
            {'name': '成都电信', 'icmp_loss': 0, 'tcp_ok': 4, 'tcp_total': 4},
            {'name': '成都联通', 'icmp_loss': 100, 'tcp_ok': 4, 'tcp_total': 4},
        ])
        self.assertEqual(v_ok['kind'], block.BLOCK_NONE)
        self.assertEqual(v_ok['note'], '')

        v_ok_noping = block.judge_block_family(4, [
            {'name': '成都电信', 'icmp_loss': 100, 'tcp_ok': 4, 'tcp_total': 4},
        ])
        self.assertEqual(v_ok_noping['kind'], block.BLOCK_NONE)
        self.assertIn('不影响结论', v_ok_noping['note'])

        v_partial = block.judge_block_family(4, [
            {'name': '成都电信', 'icmp_loss': 0, 'tcp_ok': 4, 'tcp_total': 4},
            {'name': '成都联通', 'icmp_loss': 0, 'tcp_ok': 0, 'tcp_total': 4},
        ])
        self.assertEqual(v_partial['kind'], block.BLOCK_PARTIAL)
        self.assertIn('成都联通', v_partial['note'])

        v_tcp_blk = block.judge_block_family(4, [
            {'name': '成都电信', 'icmp_loss': 0, 'tcp_ok': 0, 'tcp_total': 4},
            {'name': '成都联通', 'icmp_loss': 100, 'tcp_ok': 0, 'tcp_total': 4},
        ])
        self.assertEqual(v_tcp_blk['kind'], block.BLOCK_TCP)

        v_ip_blk = block.judge_block_family(4, [
            {'name': '成都电信', 'icmp_loss': 100, 'tcp_ok': 0, 'tcp_total': 4},
            {'name': '成都联通', 'icmp_loss': 100, 'tcp_ok': 0, 'tcp_total': 4},
        ])
        self.assertEqual(v_ip_blk['kind'], block.BLOCK_IP)

        v_tcp_down = block.judge_block_family(4, [
            {'name': '成都电信', 'icmp_loss': None, 'tcp_ok': 0, 'tcp_total': 4},
        ])
        self.assertEqual(v_tcp_down['kind'], block.BLOCK_TCP_UNKNOWN)

        v_no_tool = block.judge_block_family(4, [
            {'name': '成都电信', 'icmp_loss': None, 'tcp_ok': 0, 'tcp_total': 0},
        ])
        self.assertEqual(v_no_tool['kind'], block.BLOCK_NO_TOOL)

        # 2. Verify config validation constraints
        current = {'enabled': True, 'interval': 21600, 'targets': []}
        too_many = [
            {'name': f'T{i}', 'host': f'198.51.100.{i + 1}', 'port': 443, 'enabled': True, 'enabled_v6': False}
            for i in range(13)
        ]
        with self.assertRaises(ValueError):
            block.validate_block_config({'interval': 21600, 'targets': too_many}, existing=current)
        with self.assertRaises(ValueError):
            block.validate_block_config({'interval': 12345}, existing=current)

        # 3. Full server + Agent API + privacy & scheduled-task integration
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / 'hop.sqlite3'
            admin = 'block-test-admin-key-9876543210abcdef123456'
            with server.HopServer(('127.0.0.1', 0), db, admin, 'http://127.0.0.1:18082') as srv:
                port = srv.server_address[1]
                srv.public_url = f'http://127.0.0.1:{port}'
                th = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
                th.start()
                try:
                    def api(path, body=None, token=None, status=200):
                        headers = {'Accept': 'application/json'}
                        if token:
                            headers['Authorization'] = f'Bearer {token}'
                        data = None
                        if body is not None:
                            data = json.dumps(body).encode()
                            headers['Content-Type'] = 'application/json'
                        req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=data, headers=headers)
                        try:
                            resp = urllib.request.urlopen(req, timeout=5)
                        except urllib.error.HTTPError as ex:
                            resp = ex
                        with resp as r:
                            self.assertEqual(r.status, status, f'{path} -> {r.status}')
                            return json.loads(r.read())

                    en = api('/api/admin/enrollments', {'name': 'BlockTest-US', 'auto_publish': True}, admin)
                    reg = api('/api/agent/enroll', {'token': en['token'], 'hostname': 'BlockTest-US'})
                    nid, tok = reg['id'], reg['token']

                    hb1 = api('/api/agent/heartbeat', {'hostname': 'BlockTest-US', 'agent_version': '2.8.0', 'ipv6_configured': True}, tok)
                    bcfg = hb1['block_config']
                    self.assertTrue(bcfg['enabled'])
                    self.assertEqual(bcfg['interval'], 21600)
                    self.assertEqual(len(bcfg['targets_v4']), 3)
                    self.assertEqual(len(bcfg['targets_v6']), 3)

                    # Admin saves custom target & triggers immediately
                    custom_list = block.block_presets() + [{
                        'name': '杭州电信自定义', 'host': '127.0.0.1', 'host_v6': '',
                        'port': port, 'enabled': True, 'enabled_v6': False, 'preset': False,
                    }]
                    cfg_res = api('/api/admin/block/config', {
                        'enabled': True, 'interval': 10800, 'targets': custom_list, 'trigger_all': True,
                    }, admin)
                    self.assertEqual(cfg_res['triggered'], 1)
                    hb2 = api('/api/agent/heartbeat', {'hostname': 'BlockTest-US', 'agent_version': '2.8.0', 'ipv6_configured': True}, tok)
                    self.assertGreater(hb2['block_config']['trigger_at'], 0)
                    self.assertEqual(hb2['block_config']['interval'], 10800)
                    self.assertTrue(any(t['name'] == '杭州电信自定义' for t in hb2['block_config']['targets_v4']))

                    # Live local loopback probe via agent helper
                    live_res = hop_agent._probe_block_point(
                        'LocalTCP', '127.0.0.1', port, 4, allow_loopback=True,
                    )
                    self.assertEqual(live_res['tcp_total'], hop_agent.BLOCK_PROBES)
                    self.assertEqual(live_res['tcp_ok'], hop_agent.BLOCK_PROBES)
                    self.assertEqual(live_res['ip'], '127.0.0.1')

                    # Agent reports dual-stack block check (v4 tcp_blocked + v6 ok)
                    rep = api('/api/agent/block-check', {
                        'families': [
                            {
                                'family': 4,
                                'targets': [
                                    {'name': '成都电信', 'ip': '198.51.100.77', 'port': 44321, 'icmp_loss': 0, 'tcp_ok': 0, 'tcp_total': 4},
                                    {'name': '成都联通', 'ip': '198.51.100.78', 'port': 44321, 'icmp_loss': 0, 'tcp_ok': 0, 'tcp_total': 4},
                                ],
                            },
                            {
                                'family': 6,
                                'targets': [
                                    {'name': '四川电信', 'ip': '2001:db8::55', 'port': 80, 'icmp_loss': 0, 'tcp_ok': 4, 'tcp_total': 4},
                                ],
                            },
                        ],
                    }, tok)
                    self.assertEqual([(f['family'], f['kind']) for f in rep['families']], [(4, 'tcp_blocked'), (6, 'ok')])

                    # Admin overview exposes full target IPs and ports
                    ov = api('/api/admin/block/overview', None, admin)
                    ov_node = ov['blocks'][str(nid)]
                    self.assertEqual(ov_node[0]['kind'], 'tcp_blocked')
                    self.assertEqual(ov_node[0]['targets'][0]['ip'], '198.51.100.77')
                    self.assertEqual(ov_node[0]['targets'][0]['port'], 44321)

                    # Public /api/nodes exposes sanitized verdicts & counters but NEVER target IP or port
                    pub = api('/api/nodes')
                    pub_dump = json.dumps(pub, ensure_ascii=False)
                    self.assertNotIn('198.51.100.77', pub_dump)
                    self.assertNotIn('2001:db8::55', pub_dump)
                    self.assertNotIn('44321', pub_dump)
                    pnode = next(n for n in pub['nodes'] if n['id'] == nid)
                    self.assertEqual([(b['family'], b['kind']) for b in pnode['block_summary']], [(4, 'tcp_blocked'), (6, 'ok')])
                    self.assertNotIn('ip', pnode['block_summary'][0]['targets'][0])
                    self.assertNotIn('port', pnode['block_summary'][0]['targets'][0])

                    # Scheduled block task works seamlessly
                    sched = api('/api/admin/scheduled-tasks', {
                        'kind': 'block', 'node_ids': [nid], 'run_at': int(time.time()) + 600,
                    }, admin, status=201)
                    self.assertEqual(sched['created'], 1)
                finally:
                    srv.shutdown()
                    th.join(5)

    def test_public_monitor_fields_redaction_and_pulses(self):
        from hop.nodes.view import public_os_label
        from hop.server import HopServer
        self.assertEqual(public_os_label('Debian 13 (6.12.113+deb13-amd64)'), 'Debian 13')
        self.assertEqual(public_os_label('Ubuntu 24.04.1 LTS (6.8.0-45-generic)'), 'Ubuntu 24.04')
        self.assertEqual(public_os_label('Alpine 3.24 (7.0.14-26-pve)'), 'Alpine 3.24')
        self.assertEqual(public_os_label('Linux 6.6.12-custom-host'), 'Linux')

        import secrets
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'monitor.sqlite3'
            admin = secrets.token_urlsafe(32)
            with HopServer(('127.0.0.1', 0), db_path, admin, 'http://127.0.0.1', auto_seed_cn=False) as srv:
                port = srv.server_port
                srv.public_url = f'http://127.0.0.1:{port}'
                th = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
                th.start()
                try:
                    def api(path, body=None, token=None, status=None):
                        headers = {}
                        if token:
                            headers['Authorization'] = 'Bearer ' + token
                        data = None
                        if body is not None:
                            headers['Content-Type'] = 'application/json'
                            data = json.dumps(body).encode('utf-8')
                        req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data, headers)
                        try:
                            resp = urllib.request.urlopen(req, timeout=5)
                        except urllib.error.HTTPError as err:
                            resp = err
                        with resp as r:
                            raw = r.read()
                            if status is None:
                                self.assertIn(r.status, (200, 201), f'{path} -> {r.status}: {raw}')
                            else:
                                self.assertEqual(r.status, status, f'{path} -> {r.status}: {raw}')
                            return json.loads(raw)

                    en = api('/api/admin/enrollments', {'name': 'Komari-HK', 'auto_publish': True}, admin)
                    reg = api('/api/agent/enroll', {'token': en['token'], 'hostname': 'secret-host-hk'})
                    nid, tok = reg['id'], reg['token']
                    api(f'/api/admin/nodes/{nid}/edit', {
                        'name': 'Komari-HK',
                        'location': 'HK',
                        'price': '¥35 / 月',
                        'expires_at': '2027-06-18',
                        'traffic_config': {'limit_gb': 500, 'mode': 'sum', 'reset_mode': 'day', 'reset_day': 15},
                    }, admin)

                    t_sc = api('/api/admin/targets', {
                        'name': '四川电信', 'category': 'cn', 'region': '四川', 'carrier': '电信', 'host': '127.0.0.1', 'port': port,
                    }, admin)
                    t_js = api('/api/admin/targets', {
                        'name': '江苏联通', 'category': 'cn', 'region': '江苏', 'carrier': '联通', 'host': '127.0.0.1', 'port': port,
                    }, admin)
                    api('/api/admin/latency/cn-display', {'items': ['四川电信', '江苏联通'], 'node_ids': [nid]}, admin)
                    t_ct = api('/api/admin/targets', {
                        'name': 'DE-Peer', 'category': 'custom', 'protocol': 'tcp', 'target': f'127.0.0.1:{port}',
                        'interval_sec': 60, 'node_ids': [nid], 'enabled': True,
                    }, admin)

                    api('/api/agent/heartbeat', {
                        'hostname': 'secret-host-hk',
                        'os': 'Debian 13 (6.12.113+deb13-amd64)',
                        'agent_version': '2.11.0',
                        'uptime_seconds': 172800,
                        'ipv6_configured': True,
                        'metrics': {
                            'cpu_percent': 12.4,
                            'load_1': 0.36,
                            'memory_used_bytes': 256 * 1024 * 1024,
                            'memory_total_bytes': 1024 * 1024 * 1024,
                            'root_disk_used_bytes': 4 * 1024**3,
                            'root_disk_total_bytes': 20 * 1024**3,
                            'rx_bytes_per_second': 12800,
                            'tx_bytes_per_second': 6400,
                        },
                    }, tok)

                    now = int(time.time())
                    api('/api/agent/observations', {
                        'latencies': [
                            {'target_id': t_sc['id'], 'family': 'ipv4', 'status': 'ok', 'rtt_ms': 41.2, 'sent': 3, 'lost': 0, 'measured_at': now - 120},
                            {'target_id': t_sc['id'], 'family': 'ipv4', 'status': 'failed', 'rtt_ms': None, 'sent': 3, 'lost': 3, 'measured_at': now - 60},
                            {'target_id': t_sc['id'], 'family': 'ipv4', 'status': 'ok', 'rtt_ms': 43.8, 'sent': 3, 'lost': 1, 'measured_at': now},
                            {'target_id': t_js['id'], 'family': 'ipv4', 'status': 'ok', 'rtt_ms': 55.6, 'sent': 4, 'lost': 1, 'measured_at': now},
                            {'target_id': t_ct['id'], 'family': 'ipv4', 'status': 'ok', 'rtt_ms': 168.4, 'sent': 3, 'lost': 0, 'measured_at': now},
                        ],
                    }, tok)

                    pub = api('/api/nodes')
                    pub_str = json.dumps(pub, ensure_ascii=False)
                    self.assertNotIn('2027-06-18', pub_str)
                    self.assertNotIn('expires_at', pub_str)
                    self.assertNotIn('secret-host-hk', pub_str)
                    self.assertNotIn('6.12.113', pub_str)

                    pn = pub['nodes'][0]
                    self.assertEqual(pn['os'], 'Debian 13')
                    self.assertEqual(pn['uptime_seconds'], 172800)
                    self.assertAlmostEqual(pn['metrics']['load_1'], 0.36)
                    self.assertIsNotNone(pn['traffic_quota'])
                    self.assertEqual(pn['traffic_quota']['limit_bytes'], 500 * 1024**3)
                    self.assertIsInstance(pn['traffic_quota']['days_left'], int)

                    sc_pulses = pn['network_summary']['cn']['四川']['电信']['ipv4']['pulses']
                    self.assertEqual(sc_pulses, [[41.2, 0], [None, 100], [43.8, 33]])
                    ct_pulses = pn['network_summary']['custom'][0]['pulses']
                    self.assertEqual(ct_pulses, [[168.4, 0]])
                    self.assertEqual(pn['network_summary']['cn']['江苏']['联通']['ipv4']['pulses'], [[55.6, 25]])

                    live = api('/api/nodes/live')
                    ln = live['nodes'][0]
                    self.assertEqual(ln['uptime_seconds'], 172800)
                    self.assertEqual(ln['traffic_quota']['limit_bytes'], 500 * 1024**3)
                    self.assertEqual(ln['live_latency']['cn']['四川']['电信']['ipv4']['loss'], 33)

                    # Verify pulse lookup query plan hits PRIMARY KEY reverse scan without TEMP B-TREE
                    with srv.connection() as conn:
                        plan_rows = conn.execute(
                            "EXPLAIN QUERY PLAN SELECT measured_at, status, rtt_ms, sent, lost "
                            "FROM latency_samples "
                            "WHERE node_id=? AND target_id=? AND family=? AND bucket>=? AND status!='unavailable' "
                            "ORDER BY bucket DESC LIMIT ?",
                            (nid, t_sc['id'], 'ipv4', now - 7200, 36),
                        ).fetchall()
                        plan_txt = ' | '.join(str(r[3]) for r in plan_rows)
                        self.assertIn('sqlite_autoindex_latency_samples_1', plan_txt)
                        self.assertNotIn('TEMP B-TREE', plan_txt)
                finally:
                    srv.shutdown()
                    th.join(5)


class CustomTargetOrderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.admin = secrets.token_urlsafe(32)
        self.srv = HopServer(('127.0.0.1', 0), Path(tmp.name) / 'order.sqlite3',
                               self.admin, auto_seed_cn=False)
        self.addCleanup(self.srv.server_close)
        self.srv.public_url = f'http://127.0.0.1:{self.srv.server_port}'
        thread = threading.Thread(target=self.srv.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.srv.shutdown)
        with self.srv.connection() as c:
            c.execute("INSERT INTO nodes(id,name,provider,location,specs,price,published) "
                      "VALUES(1,'DATA-HK','','','','',1)")

    def api(self, path, body=None, status=200, *, admin=True):
        headers = {'Content-Type': 'application/json'}
        if admin:
            headers['Authorization'] = 'Bearer ' + self.admin
        request = urllib.request.Request(self.srv.public_url + path,
                                         None if body is None else json.dumps(body).encode(), headers)
        try:
            response = urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            data = json.load(response)
            self.assertEqual(response.code, status, (path, data))
            return data

    def create(self, name, target='example.com', **options):
        return self.api('/api/admin/targets', {
            'name': name, 'target': target, 'category': 'custom', 'node_ids': [1], **options,
        }, 201)['id']

    def check_public_order(self, names):
        node = self.api('/api/nodes', admin=False)['nodes'][0]
        detail = self.api('/api/nodes/1/latency?scope=custom', admin=False)
        for items in (node['network_summary']['custom'], detail['custom_targets']):
            self.assertEqual([t['name'] for t in items], names)
        return node

    def test_default_manual_and_grouped_order(self):
        v6m = self.create('四川移动V6', 'sc-cm-v6.ip.zstaticcdn.com')
        m, u, t, v6t, v6u = [self.create(n) for n in ('成都移动', '成都联通', '成都电信', '成都电信V6', '成都联通V6')]
        v4 = ['成都电信', '成都联通', '成都移动']
        v6 = ['成都电信V6', '成都联通V6', '四川移动V6']
        pins = [v6m, m, u, t, v6t, v6u]
        self.api('/api/admin/nodes/1/overview-latency', {'mode': 'custom', 'target_ids': pins})
        self.check_public_order(v4 + v6)
        tasks = self.api('/api/admin/targets')['targets']
        self.assertTrue(all(x['sort_order'] == 0 for x in tasks))
        self.assertEqual({x['id'] for x in tasks if x['family'] == 'ipv6'}, {v6m, v6t, v6u})

        endpoint = '/api/admin/targets/reorder'
        partial = self.api(endpoint, {'target_ids': [v6m, m, m, 99999]})
        self.assertEqual(partial['order'], [v6m, m, t, u, v6t, v6u])
        self.check_public_order([v6[2], v4[2], *v4[:2], *v6[:2]])
        manual = [m, t, u, v6u, v6m, v6t]
        self.assertEqual(self.api(endpoint, {'target_ids': manual})['order'], manual)
        peer = self.create('DATA-JP', sort_order=0)
        self.check_public_order([v4[2], *v4[:2], 'DATA-JP', v6[1], v6[2], v6[0]])
        home = self.create('上海家里电信')
        grouped = self.api(endpoint, {'mode': 'auto_group'})
        self.assertEqual(grouped['order'], [t, u, m, home, peer, v6t, v6u, v6m])
        node = self.check_public_order(v4 + ['上海家里电信', 'DATA-JP'] + v6)
        self.assertEqual(node['overview_latency']['target_ids'], pins)
        tasks = self.api('/api/admin/targets')['targets']
        self.assertEqual([x['sort_order'] for x in tasks], list(range(1, 9)))
        self.assertTrue(all(x['node_ids'] == [1] for x in tasks))

    def test_reorder_validation_and_family_insertion(self):
        endpoint = '/api/admin/targets/reorder'
        self.api(endpoint, {'mode': 'auto_group'}, 403, admin=False)
        for ids in (None, [], [True], [1.0], [0], [-1], ['1'], [1] * (observations.MAX_TARGETS + 1)):
            self.api(endpoint, {'target_ids': ids}, 400)
        self.create('联通V6', sort_order=7)
        self.create('电信')
        self.create('电信V6')
        self.create('移动V6', sort_order=-1)
        self.check_public_order(['移动V6', '电信', '联通V6', '电信V6'])

    def test_batch_toggle_is_for_international_nodes_only(self):
        t_cn1 = self.api('/api/admin/targets', {
            'name': '四川电信', 'category': 'cn', 'region': '四川', 'carrier': '电信', 'host': 'sc-ct-dualstack.ip.zstaticcdn.com', 'port': 80, 'enabled': True,
        }, 201)['id']
        t_cn2 = self.api('/api/admin/targets', {
            'name': '广东移动', 'category': 'cn', 'region': '广东', 'carrier': '移动', 'host': 'gd-cm-dualstack.ip.zstaticcdn.com', 'port': 80, 'enabled': False,
        }, 201)['id']
        t_intl = self.api('/api/admin/targets', {
            'name': '东京', 'category': 'intl', 'region': '亚洲', 'carrier': 'AWS', 'host': 's3.dualstack.ap-northeast-1.amazonaws.com', 'port': 443, 'enabled': True,
        }, 201)['id']
        t_custom = self.create('私有专线Custom', 'custom.example.com')

        endpoint = '/api/admin/targets/batch-toggle'
        self.api(endpoint, {'enable_ids': [t_cn2]}, 403, admin=False)
        for bad in (
            {'enable_ids': 'not-list'},
            {'disable_ids': [True]},
            {'enable_ids': [0]},
            {'disable_ids': [-5]},
        ):
            self.api(endpoint, bad, 400)

        # Only international nodes have this switch: provinces are picked on their card, custom tasks are edited.
        res = self.api(endpoint, {
            'enable_ids': [t_cn2],
            'disable_ids': [t_cn1, t_intl, t_custom],
        })
        self.assertEqual(res, {'ok': True, 'enabled': 0, 'disabled': 1})
        by_id = {t['id']: t for t in self.api('/api/admin/targets')['targets']}
        self.assertTrue(by_id[t_cn1]['enabled'])
        self.assertFalse(by_id[t_cn2]['enabled'])
        self.assertFalse(by_id[t_intl]['enabled'])
        self.assertTrue(by_id[t_custom]['enabled'])

    def test_cn_latency_display_config_and_public_sync(self):
        endpoint = '/api/admin/latency/cn-display'
        intl_ep = '/api/admin/latency/intl-config'
        self.api(endpoint, None, 401, admin=False)
        self.api(endpoint, {'items': ['江苏电信']}, 403, admin=False)
        self.api(intl_ep, None, 401, admin=False)
        self.api(intl_ep, {'node_ids': [1]}, 403, admin=False)
        self.api(intl_ep, {'node_ids': [], 'interval_sec': 7}, 400)

        init_cfg = self.api(endpoint)
        self.assertEqual(init_cfg['items'], [])
        self.assertEqual(init_cfg['node_ids'], [])
        self.assertEqual(init_cfg['interval_sec'], 60)
        self.assertEqual(init_cfg['max_fast_provinces'], 8)
        self.assertEqual(len(init_cfg['provinces']), 31)
        self.assertEqual(init_cfg['provinces'][:2], ['北京', '天津'])
        self.assertEqual(init_cfg['carriers'], ['电信', '联通', '移动'])

        intl_init = self.api(intl_ep)
        self.assertEqual((intl_init['node_ids'], intl_init['interval_sec']), ([], 300))

        pub0 = self.api('/api/nodes', admin=False)
        self.assertEqual(pub0['cn_display'], [])
        self.assertFalse(pub0['intl_enabled'])
        live0 = self.api('/api/nodes/live', admin=False)
        self.assertEqual(live0['cn_display'], [])
        self.assertFalse(live0['intl_enabled'])

        for bad in (
            {'items': 'not-a-list'},
            {'items': ['未知省电信']},
            {'items': [123]},
            {'node_ids': [999999]},
            {'interval_sec': 7},
            {'default_province': '未知省'},
        ):
            self.api(endpoint, bad, 400)
        for bad in ({'enabled': True}, {'node_ids': 'all'}, {'node_ids': [0]}, {'node_ids': [999999]}):
            self.api(intl_ep, bad, 400)

        nid = self.api('/api/admin/nodes')['nodes'][0]['id']
        saved = self.api(endpoint, {
            'items': ['江苏移动', '上海联通', '江苏电信', '江苏移动', '北京电信'],
            'node_ids': [nid],
            'interval_sec': 5,
        })
        self.assertEqual(saved, {
            'ok': True,
            'items': ['北京电信', '上海联通', '江苏电信', '江苏移动'],
            'node_ids': [nid],
            'interval_sec': 5,
            'default_province': '',
        })
        self.assertEqual(self.api(intl_ep, {'node_ids': [nid, nid]}), {'ok': True, 'node_ids': [nid], 'interval_sec': 300})
        pub1 = self.api('/api/nodes', admin=False)
        self.assertEqual(pub1['cn_display'], ['北京电信', '上海联通', '江苏电信', '江苏移动'])
        self.assertTrue(pub1['intl_enabled'])
        self.assertTrue(next(n for n in pub1['nodes'] if n['id'] == nid)['intl_enabled'])
        live1 = self.api('/api/nodes/live', admin=False)
        self.assertEqual(live1['cn_display'], ['北京电信', '上海联通', '江苏电信', '江苏移动'])
        self.assertTrue(live1['intl_enabled'])
        self.assertTrue(next(n for n in live1['nodes'] if n['id'] == nid)['intl_enabled'])

        # The default province comes first on the pages, and only as long as it is picked.
        self.assertEqual(self.api(endpoint, {'default_province': '江苏'})['default_province'], '江苏')
        for path in ('/api/nodes', '/api/nodes/live'):
            page = self.api(path, admin=False)
            self.assertEqual((page['cn_default'], page['cn_display']),
                             ('江苏', ['江苏电信', '江苏移动', '北京电信', '上海联通']))
        self.assertEqual(self.api(endpoint, {'items': ['北京电信', '上海联通']})['default_province'], '')
        self.assertEqual(self.api('/api/nodes', admin=False)['cn_default'], '')

        self.assertEqual(self.api(intl_ep, {'node_ids': []}), {'ok': True, 'node_ids': [], 'interval_sec': 300})
        cleared = self.api(endpoint, {'items': [], 'node_ids': [], 'interval_sec': 60})
        self.assertEqual(cleared, {'ok': True, 'items': [], 'node_ids': [], 'interval_sec': 60, 'default_province': ''})
        pub2 = self.api('/api/nodes', admin=False)
        self.assertEqual(pub2['cn_display'], [])
        self.assertFalse(pub2['intl_enabled'])


class CompareLatencyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.srv = HopServer(('127.0.0.1', 0), Path(tmp.name) / 'compare.sqlite3',
                               secrets.token_urlsafe(32), auto_seed_cn=False)
        self.addCleanup(self.srv.server_close)
        self.srv.public_url = f'http://127.0.0.1:{self.srv.server_port}'
        thread = threading.Thread(target=self.srv.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.srv.shutdown)

    def compare(self, status=200, **params):
        url = self.srv.public_url + '/api/compare/latency?' + urllib.parse.urlencode(params)
        try:
            response = urllib.request.urlopen(url, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            data = json.load(response)
            self.assertEqual(response.code, status, (params, data))
            return data

    def test_invalid_parameters(self):
        for nodes in ('', '0', '-1', '1,,2', '1,2,', '1,x', '1.5', '1,2,3,4,5,6', '9' * 30):
            with self.subTest(nodes=nodes):
                self.compare(400, nodes=nodes, region='四川')
        self.compare(400, region='四川')
        self.compare(400, nodes='1')
        self.compare(400, nodes='1', region='未知')
        self.compare(400, nodes='1', region='四川', family='ipv5')
        self.compare(400, nodes='1', region='四川', range='2d')

    def test_published_nodes_only_across_chart_tiers(self):
        # Distinct points in each tier make a missed bridge or duplicate tail visible.
        now = int(time.time())
        hour = now // 3600 * 3600 - 3600
        five = now // 300 * 300 - 300
        raw = [(now // 60 * 60 - 10800, 1), (five, 2), (five + 60, 3)]
        minutes = [(hour - 2 * 86400, 4), (hour - 3600, 5), (five - 300, 6)]
        hours = [(hour - 10 * 86400, 7), (hour - 3600, 8)]
        with self.srv.connection() as c:
            c.executemany("INSERT INTO nodes(id,name,provider,location,specs,price,published) "
                          "VALUES(?, '192.0.2.10','','','','',?)", [(i, i != 6) for i in range(1, 7)])
            c.executemany(
                "INSERT INTO observation_targets(id,name,category,region,carrier,enabled,host,port,created_at) "
                "VALUES(?,?,?,?,?,?,'203.0.113.9',12345,0)",
                [(1, '四川电信', 'cn', '四川', '电信', 1), (2, '四川联通', 'cn', '四川', '联通', 1),
                 (3, '江苏电信', 'cn', '江苏', '电信', 1), (4, '没勾选', 'cn', '四川', '移动', 1),
                 (5, '国际', 'intl', '四川', 'AWS', 1)],
            )
            save_cn_latency_display(c, {'items': ['四川电信', '四川联通', '江苏电信']})
            c.executemany('INSERT OR REPLACE INTO app_settings(key,value) VALUES(?,?)',
                          [(WM_1H_KEY, hour), (WM_5M_KEY, five)])
            for table, samples in (('latency_samples', raw), ('latency_rollup_5m', minutes),
                                   ('latency_rollup_1h', hours)):
                extra = ',samples' if table != 'latency_samples' else ''
                count = ',2' if extra else ''
                c.executemany(
                    f'INSERT INTO {table}(node_id,target_id,family,bucket,measured_at,status,rtt_ms,sent,lost{extra}) '
                    f"VALUES(?,?,?,?,?,'ok',?,3,?{count})",
                    [(nid, tid, family, at, at, nid * 100 + tid * 10 + offset + value, value % 2)
                     for nid in range(1, 7) for tid in range(1, 6)
                     for family, offset in (('ipv4', 0), ('ipv6', 50)) for at, value in samples],
                )

        tail = raw[1:]
        for family, offset in (('ipv4', 0), ('ipv6', 50)):
            for rng, series, ids in (('live', tail, '5,2'), ('4h', raw, '5,2,4'),
                                     ('24h', minutes[1:] + tail, '5,2,4,1'),
                                     ('7d', minutes + tail, '5,2,4,1,3'),
                                     ('30d', hours + minutes[-1:] + tail, '5,2,4,1,3,5')):
                with self.subTest(family=family, range=rng):
                    result = self.compare(nodes=ids, region='四川', family=family, range=rng)
                    self.assertEqual(set(result), {'range', 'family', 'region', 'now', 'window_seconds', 'point_format', 'nodes'})
                    self.assertEqual((result['range'], result['family'], result['region'], result['point_format']),
                                     (rng, family, '四川', 'v2'))
                    self.assertEqual(result['window_seconds'], observations.RANGE_WINDOWS[rng])
                    self.assertEqual(list(result['nodes']), list(dict.fromkeys(ids.split(','))))
                    for nid, targets in result['nodes'].items():
                        expected = []
                        for tid, carrier in ((1, '电信'), (2, '联通')):
                            base = int(nid) * 100 + tid * 10 + offset
                            points = [[at, base + value, 3, value % 2] for at, value in series]
                            stats = observations.compute_stats([
                                (int(nid), tid, family, at, sent, lost, rtt, 1) for at, rtt, sent, lost in points
                            ])
                            expected.append(dict(target_id=tid, name='四川' + carrier, region='四川',
                                                 carrier=carrier, stats=stats, points=points))
                        self.assertEqual(targets, expected)

        params = dict(nodes='2,6,1,99', region='四川')
        data = self.compare(**params)
        self.assertEqual((data['family'], data['range']), ('ipv4', '24h'))
        self.assertEqual(list(data['nodes']), ['2', '1'])
        with self.srv.connection() as c:
            c.execute('UPDATE nodes SET published=0 WHERE id=2')
        self.assertEqual(list(self.compare(**params)['nodes']), ['1'])
        self.assertEqual(self.compare(nodes='1', region='江苏')['nodes']['1'][0]['target_id'], 3)
        self.assertEqual(self.compare(nodes='1', region='北京')['nodes'], {'1': []})


if __name__ == '__main__':
    unittest.main()
