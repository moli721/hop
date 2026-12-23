import io
import ipaddress
import json
import unittest
import urllib.error
from unittest.mock import Mock, patch

from hop.checks.bgp import BGPSourceError, MAX_BODY, MAX_PATHS, _NoRedirect, _fetch, collect_bgp

ADDRESS = '8.8.8.8'
PREFIX = '8.8.8.0/24'
TIME = '2026-01-15T09:31:25Z'
PEER = '1.2.3.4'


class TestSource(unittest.TestCase):
    def test_multiorigin_and_sanitization(self):
        peer = lambda path, prefix=PREFIX: {'as_path': path, 'prefix': prefix, 'peer': PEER,
                                           'next_hop': PEER, 'latest_time': TIME}
        glass = {'rrcs': [
            {'rrc': 'RRC00', 'peers': [peer([64496, 15169]), peer([64496, 15169]),
                                       peer('64497 AS3356'), peer([64498, 42]), peer([64499, 15169], '8.8.0.0/16')]},
            {'rrc': 'rrc01', 'peers': [peer([64496, 15169]), peer([True, 15169]), peer([PEER, 15169])]},
            {'rrc': PEER, 'peers': [peer([1, 15169])]},
        ], 'query': ADDRESS}
        calls = []

        def source(name, params):
            calls.append((name, params))
            data = {'network-info': {'prefix': PREFIX, 'asns': ['AS15169', 3356, '15169', True], 'resource': ADDRESS},
                    'looking-glass': glass,
                    'rpki-validation': {'status': 'valid', 'resource': params['resource'], 'prefix': PREFIX}}[name]
            return {'data': data, 'status': 'ok'}

        result = collect_bgp(ADDRESS, source)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['family'], 'ipv4')
        self.assertEqual(result['origins'], [3356, 15169])
        self.assertEqual(result['collectors'], ['rrc00', 'rrc01'])
        self.assertEqual([p['as_path'] for p in result['paths']], [[64496, 15169], [64497, 3356], [64496, 15169]])
        self.assertEqual(result['rpki'], {'3356': 'valid', '15169': 'valid'})
        self.assertEqual(result['observed_at'], 1768469485)
        self.assertEqual(result['top_asns'][0], {'asn': 15169, 'path_count': 2})
        self.assertEqual(calls[0][1]['resource'], ADDRESS)
        self.assertEqual(calls[1][1]['resource'], PREFIX)
        self.assertNotIn(ADDRESS, json.dumps(result))
        self.assertNotIn(PEER, json.dumps(result))

    def test_invalid_global_addresses_never_query(self):
        get = Mock()
        for ip in (None, 123, 'https://x.com', '8.8.8.8:443', '0.0.0.0', '100.64.0.3', '10.9.8.7',
                   '224.0.0.1', '192.0.2.4', '198.18.2.25', '::', '::1', 'ff02::1', 'fe80::1%eth0',
                   '::ffff:8.8.8.8', '2001:db8::1', '3fff::1', 'fec0::1', 'fd00::1'):
            with self.subTest(ip=ip), self.assertRaises(ValueError):
                collect_bgp(ip, get)
        get.assert_not_called()

    def test_ipv6_prefix_only_and_rpki_failure(self):
        addr = '2001:4860:4860::8888'
        net = '2001:4860::/32'

        def get(name, params):
            if name == 'network-info':
                self.assertIn(ipaddress.ip_address(params['resource']), ipaddress.ip_network(net))
                return {'data': {'asns': [15169], 'prefix': net}}
            if name == 'looking-glass':
                self.assertEqual(params['resource'], net)
                return {'data': {'rrcs': []}}
            raise TimeoutError('leaked '+addr)

        r = collect_bgp(addr, get)
        self.assertEqual((r['family'], r['status'], r['prefix'], r['origins']), ('ipv6', 'partial', net, [15169]))
        self.assertEqual(r['paths'], [])
        self.assertEqual(r['rpki'], {'15169': 'unavailable'})
        self.assertIsNone(r['observed_at'])
        self.assertNotIn(addr, json.dumps(r))

    def test_mismatched_or_unrouted_resource(self):
        for prefix in ('9.0.0.0/8', '0.0.0.0/0', '2001:4860::/32', '8.8.8.5/24', ADDRESS):
            get = Mock(return_value={'data': {'asns': ['15169'], 'prefix': prefix}})
            self.assertEqual(collect_bgp(ADDRESS, get)['status'], 'unavailable')
            get.assert_called_once()
        get = Mock(side_effect=TimeoutError(ADDRESS))
        self.assertEqual(collect_bgp(ADDRESS, get)['warnings'], ['network_info_unavailable'])
        get.assert_called_once()

    def test_host_route_masks_full_public_address(self):
        def get(name, params):
            net = ADDRESS + '/32'
            if name == 'network-info':
                return {'data': {'asns': [15169], 'prefix': net}}
            if name == 'looking-glass':
                return {'data': {'rrcs': [{'rrc': 'rrc00', 'peers': [{'prefix': net, 'as_path': [3356, 15169]}]}]}}
            return {'data': {'prefix': net, 'status': 'unknown'}}

        result = collect_bgp(ADDRESS, get)
        self.assertIsNone(result['prefix'])
        self.assertEqual(result['prefix_length'], 32)
        self.assertEqual(result['paths'][0]['as_path'], [3356, 15169])
        self.assertIn('host_prefix_redacted', result['warnings'])
        self.assertNotIn(ADDRESS, json.dumps(result))

    def test_bounded_paths_and_origins(self):
        def get(name, params):
            if name == 'network-info':
                return {'data': {'asns': [15169, *range(15170, 15200)], 'prefix': PREFIX}}
            if name == 'looking-glass':
                return {'data': {'rrcs': [{'rrc': 'rrc00', 'peers': [{'prefix': PREFIX, 'as_path': [a, 15169]} for a in range(1, 1000)]}]}}
            return {'data': {'status': 'unknown'}}

        result = collect_bgp(ADDRESS, get)
        self.assertEqual(len(result['origins']), 8)
        self.assertEqual(len(result['paths']), MAX_PATHS)
        self.assertTrue(result['truncated'])

    @patch('hop.checks.bgp.urllib.request.build_opener')
    def test_http_policy_and_limits(self, factory):
        opener = factory.return_value
        response = Mock(status=200)
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.headers = {'Content-Length': '18'}
        response.geturl.return_value = 'https://stat.ripe.net/data/network-info/data.json?resource=8.8.8.8'
        response.read1 = io.BytesIO(b'{"data":{}}').read
        opener.open.return_value = response
        self.assertEqual(_fetch('network-info', {'resource': ADDRESS}), {'data': {}})
        self.assertTrue(any(isinstance(arg, _NoRedirect) for arg in factory.call_args.args))
        req = opener.open.call_args.args[0]
        self.assertEqual(req.full_url, response.geturl.return_value)
        self.assertGreater(opener.open.call_args.kwargs['timeout'], 0)
        with self.assertRaises(BGPSourceError):
            _fetch('https://other.invalid', {'resource': ADDRESS})
        response.headers = {'Content-Length': str(MAX_BODY + 1)}
        response.read1 = Mock(side_effect=AssertionError('Read oversize body'))
        with self.assertRaisesRegex(BGPSourceError, 'too large'):
            _fetch('network-info', {'resource': ADDRESS})
        response.headers = {}
        response.geturl.return_value = 'https://other.invalid'
        with self.assertRaises(BGPSourceError):
            _fetch('network-info', {'resource': ADDRESS})
        opener.open.side_effect = urllib.error.HTTPError(req.full_url, 302, 'redirect', {}, io.BytesIO())
        with self.assertRaisesRegex(BGPSourceError, 'request failed'):
            _fetch('network-info', {'resource': ADDRESS})

    def test_normalize_bgp_report_and_host_redaction(self):
        from hop.checks.bgp import normalize_bgp_report

        norm = normalize_bgp_report({
            'prefix': '198.51.100.0/24',
            'origins': [64512, 'AS64512'],
            'paths': [
                {'collector': 'RRC00', 'as_path': [3356, 64512], 'observed_at': 1700000000},
                {'collector': 'bad', 'as_path': [3356, 64512], 'observed_at': 1700000000},
                {'collector': 'rrc01', 'as_path': [174, 99999], 'observed_at': 1700000000},
            ],
            'rpki': {'64512': 'valid', '99999': 'invalid_asn'},
            'host_ip': '198.51.100.42',
        }, 'ipv4')
        self.assertEqual(norm['prefix'], '198.51.100.0/24')
        self.assertEqual(norm['origins'], [64512])
        self.assertEqual(len(norm['paths']), 1)
        self.assertEqual(norm['rpki'], {'64512': 'valid'})
        self.assertNotIn('198.51.100.42', json.dumps(norm))

        host_only = normalize_bgp_report({
            'prefix': '198.51.100.42/32',
            'origins': [64512],
            'paths': [],
            'rpki': {'64512': 'unknown'},
        }, 'ipv4')
        self.assertIsNone(host_only['prefix'])
        self.assertEqual(host_only['prefix_length'], 32)
        self.assertIn('host_prefix_redacted', host_only['warnings'])

    def test_agent_bgp_upload_and_admin_trigger(self):
        import os
        import tempfile
        import threading
        from hop import server

        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, 'hop.sqlite3')
            admin_key = 'A' * 43
            srv = server.HopServer(('127.0.0.1', 0), db, admin_key, 'https://demo.example', auto_seed_cn=False)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
            t.start()
            try:
                base = f'http://127.0.0.1:{port}'
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                def call(path, data=None, hdrs=None):
                    h = {'Origin': 'https://demo.example'}
                    if hdrs:
                        h.update(hdrs)
                    raw = None
                    if data is not None:
                        raw = json.dumps(data).encode('utf-8')
                        h['Content-Type'] = 'application/json'
                    req = urllib.request.Request(base + path, data=raw, headers=h)
                    with opener.open(req, timeout=5) as r:
                        return r.status, dict(r.headers), json.loads(r.read().decode('utf-8'))

                _, h_ses, _ = call('/api/admin/session', {'username': 'admin', 'password': admin_key})
                cookie = h_ses['Set-Cookie'].split(';', 1)[0]
                _, _, created = call('/api/admin/nodes', {'name': 'n1', 'location': 'US', 'tests_config': {'bgp': True}}, {'Cookie': cookie})
                nid = created['id']
                _, _, enr = call(f'/api/admin/nodes/{nid}/enrollment', {}, {'Cookie': cookie})
                _, _, enrolled = call('/api/agent/enroll', {'token': enr['token'], 'hostname': 'h1'})
                atok = enrolled['token']
                _, _, hb = call('/api/agent/heartbeat', {'hostname': 'h1', 'agent_version': '2.2.0'}, {'Authorization': f'Bearer {atok}'})
                self.assertTrue(hb['bgp_config']['enabled'])
                self.assertEqual(hb['bgp_config']['interval'], 86400)

                call(f'/api/admin/nodes/{nid}/publish', {'published': True}, {'Cookie': cookie})
                _, _, trig = call(f'/api/admin/nodes/{nid}/bgp/trigger', {}, {'Cookie': cookie})
                self.assertTrue(trig['ok'])

                _, _, hb2 = call('/api/agent/heartbeat', {'hostname': 'h1', 'agent_version': '2.2.0'}, {'Authorization': f'Bearer {atok}'})
                self.assertEqual(hb2['bgp_config']['trigger_at'], trig['trigger_at'])

                snap = {
                    'prefix': '198.51.100.0/24',
                    'origins': [64512],
                    'paths': [{'collector': 'rrc00', 'as_path': [3356, 64512], 'observed_at': 1700000000}],
                    'rpki': {'64512': 'valid'},
                }
                _, _, up = call('/api/agent/bgp', {'family': 'ipv4', 'report': snap}, {'Authorization': f'Bearer {atok}'})
                self.assertTrue(up['ok'])
                self.assertEqual(up['paths'], 1)

                _, _, rep = call(f'/api/nodes/{nid}/reports')
                bgp_rows = [r for r in rep['reports'] if r['kind'] == 'bgp' and r['family'] == 'ipv4']
                self.assertEqual(len(bgp_rows), 1)
                self.assertEqual(bgp_rows[0]['data']['rpki'], {'64512': 'valid'})
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == '__main__':
    unittest.main()
