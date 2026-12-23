import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.request

from hop.checks.benchmark import normalize_benchmark_payload
from hop.checks.ipquality import normalize_ipquality
from hop.server import HopServer


class BenchmarkAndIpqConfigTests(unittest.TestCase):
    def test_benchmark_normalization(self):
        now = int(time.time())
        ts, data = normalize_benchmark_payload({
            'measured_at': now,
            'geekbench5': {'single': 561, 'multi': 1104},
            'sysbench': {'single': 914.8, 'multi': 1834.7, 'tool': 'sysbench'},
            'memory': {'read_mibs': 19662, 'write_mibs': 16274.7, 'tool': 'sysbench'},
            'disk': {
                'tool': 'fio',
                '4k': {'read_mbs': 78, 'write_mbs': 78, 'read_iops': 20000, 'write_iops': 20000},
                '1m': {'read_mbs': 512, 'write_mbs': 490, 'read_iops': 512, 'write_iops': 490},
            },
        }, now)
        self.assertEqual(ts, now)
        self.assertEqual(data['geekbench5']['multi'], 1104.0)
        self.assertEqual(data['disk']['4k']['total_mbs'], 156.0)
        self.assertEqual(data['disk']['4k']['total_iops'], 40000.0)
        with self.assertRaises(ValueError):
            normalize_benchmark_payload({'measured_at': now}, now)

    def test_ipquality_extra_blacklist_hits(self):
        raw = {
            'Head': {'Source': 'HopAgent', 'Time': '2026-12-08T12:00:00Z', 'Version': 'HopAgent-1.9.0'},
            'Info': {'ASN': 'AS402629', 'Organization': 'Test', 'Region': {'Code': 'US'}},
            'Extra': {
                'timezone': 'America/Los_Angeles',
                'as_domain': 'example.net',
                'rir': 'ARIN',
                'anycast': False,
                'total_reports': 0,
                'blacklist_hits': [
                    {'name': 'Spamhaus', 'listed': False},
                    {'name': 'SpamCop', 'listed': True},
                    {'name': '1.2.3.4', 'listed': True},
                ],
            },
        }
        norm = normalize_ipquality(raw, 'ipv4')
        self.assertEqual(norm['extra']['timezone'], 'America/Los_Angeles')
        self.assertEqual(norm['extra']['rir'], 'ARIN')
        self.assertEqual(len(norm['extra']['blacklist_hits']), 2)
        self.assertNotIn('1.2.3.4', json.dumps(norm))

    def test_end_to_end_benchmark_and_ipq_keys(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / 'hop.sqlite3'
            admin_key = 'B' * 43
            srv = HopServer(('127.0.0.1', 0), db, admin_key, 'http://127.0.0.1', auto_seed_cn=False)
            base = f'http://127.0.0.1:{srv.server_port}'
            srv.public_url = base
            t = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
            t.start()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                def call(path, data=None, headers=None):
                    hdr = {'Origin': base}
                    if headers:
                        hdr.update(headers)
                    raw = None
                    if data is not None:
                        raw = json.dumps(data).encode('utf-8')
                        hdr['Content-Type'] = 'application/json'
                    req = urllib.request.Request(base + path, data=raw, headers=hdr)
                    with opener.open(req, timeout=5) as resp:
                        return resp.status, dict(resp.headers), json.loads(resp.read().decode('utf-8'))

                _, hdrs, _ = call('/api/admin/session', {'username': 'admin', 'password': admin_key})
                cookie = hdrs['Set-Cookie'].split(';', 1)[0]
                _, _, created = call('/api/admin/nodes', {'name': 'bench-node', 'location': '美国', 'tests_config': {'ipquality': True}}, {'Cookie': cookie})
                nid = created['id']
                _, _, enr = call(f'/api/admin/nodes/{nid}/enrollment', {}, {'Cookie': cookie})
                _, _, enrolled = call('/api/agent/enroll', {'token': enr['token'], 'hostname': 'b1'})
                atok = enrolled['token']
                call('/api/agent/heartbeat', {'hostname': 'b1'}, {'Authorization': f'Bearer {atok}'})
                call(f'/api/admin/nodes/{nid}/publish', {'published': True}, {'Cookie': cookie})

                # 1. Free API keys config save, mask, and clear
                _, _, saved = call('/api/admin/ipquality/config', {
                    'interval': 43200,
                    'keys': {'abuseipdb': 'ab1234567890wxyz', 'ip2location': 'ip2loc_secret_9999'},
                    'trigger_all': True,
                }, {'Cookie': cookie})
                self.assertTrue(saved['ok'])
                self.assertEqual(saved['triggered'], 1)
                self.assertTrue(saved['config']['keys']['abuseipdb']['configured'])
                self.assertEqual(saved['config']['keys']['abuseipdb']['preview'], 'ab12****wxyz')
                self.assertNotIn('ab1234567890wxyz', json.dumps(saved))

                _, _, cleared = call('/api/admin/ipquality/config', {
                    'interval': 43200,
                    'clear_keys': ['abuseipdb'],
                }, {'Cookie': cookie})
                self.assertFalse(cleared['config']['keys']['abuseipdb']['configured'])
                self.assertTrue(cleared['config']['keys']['ip2location']['configured'])

                # 2. Benchmark trigger + incremental same-day merge + public 30-day query
                _, _, btrig = call(f'/api/admin/nodes/{nid}/benchmark/trigger', {'include_geekbench': True}, {'Cookie': cookie})
                self.assertTrue(btrig['ok'])
                _, _, hb = call('/api/agent/heartbeat', {'hostname': 'b1'}, {'Authorization': f'Bearer {atok}'})
                self.assertEqual(hb['benchmark_config']['trigger_at'], btrig['trigger_at'])
                self.assertTrue(hb['benchmark_config']['include_geekbench'])

                now = int(time.time())
                call('/api/agent/benchmarks', {
                    'measured_at': now,
                    'sysbench': {'single': 914.8, 'multi': 1834.7, 'tool': 'sysbench'},
                    'memory': {'read_mibs': 19662, 'write_mibs': 16274.7, 'tool': 'sysbench'},
                    'disk': {'tool': 'fio', '4k': {'read_mbs': 78, 'write_mbs': 78, 'read_iops': 19968, 'write_iops': 19968}},
                }, {'Authorization': f'Bearer {atok}'})
                # Second upload on same day adds geekbench5 & geekbench6 without wiping sysbench/memory/disk
                call('/api/agent/benchmarks', {
                    'measured_at': now + 5,
                    'geekbench5': {'single': 561, 'multi': 1104},
                    'geekbench6': {'single': 720, 'multi': 1450},
                }, {'Authorization': f'Bearer {atok}'})

                _, _, pub = call(f'/api/nodes/{nid}/benchmarks')
                self.assertEqual(len(pub['series']), 1)
                self.assertEqual(pub['latest']['geekbench5']['multi'], 1104.0)
                self.assertEqual(pub['latest']['geekbench6']['multi'], 1450.0)
                self.assertEqual(pub['latest']['sysbench']['single'], 914.8)
                self.assertEqual(pub['latest']['memory']['read_mibs'], 19662.0)
                self.assertEqual(pub['latest']['disk']['4k']['total_mbs'], 156.0)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == '__main__':
    unittest.main()
