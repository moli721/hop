import sys
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.request

from hop.paths import AGENT_DIR

sys.path.insert(0, str(AGENT_DIR))
import agent
from hop.checks.ipquality import normalize_ipquality
from hop.server import HopServer


class TestQuality(unittest.TestCase):
    def test_public_schema(self):
        raw = {
            'Head': {'Time': '2026-01-15 09:31:25 UTC', 'Version': 'v2026-01-15', 'IP': '8.8.*.*', 'Command': 'SENTINEL'},
            'Info': {'ASN': 'AS3462', 'Organization': 'Example Network', 'Region': {'Code': 'TW'}, 'Map': 'https://example.test/private'},
            'Score': {'IP2LOCATION': '0', 'ipapi': '0.47%', 'DBIP': 'null', 'private': 'SENTINEL'},
            'Factor': {'Proxy': {'IPinfo': False, 'ipapi': None}},
            'Media': {'Netflix': {'Status': 'Yes', 'Region': 'TW'}},
            'Mail': {'Port25': False, 'DNSBlacklist': {'Total': 439, 'Blacklisted': 0}},
        }
        r = normalize_ipquality(raw, 'ipv4')
        blob = json.dumps(r)
        self.assertEqual(r['source'], 'IPQuality')
        self.assertEqual(r['info']['asn'], 3462)
        self.assertEqual(r['scores']['IP2LOCATION']['value'], 0)
        self.assertEqual(r['scores']['ipapi'], {'value': 0.47, 'unit': '%'})
        self.assertIsNone(r['scores']['DBIP'])
        self.assertIs(r['factors']['Proxy']['IPinfo'], False)
        self.assertIs(r['mail']['Port25'], False)
        self.assertEqual(r['dns_blacklist']['Blacklisted'], 0)
        for x in ('SENTINEL', 'example.test', '8.8.*.*'):
            self.assertNotIn(x, blob)
        with self.assertRaises(ValueError):
            normalize_ipquality(raw, 'ipv6')
        raw['Head'].update(IP='2001:db8::1', Time='2026-01-15T09:31:25Z')
        self.assertEqual(normalize_ipquality(raw, 'ipv6')['family'], 'ipv6')
        raw['Head']['Time'] = '2026-01-15 09:31:25'
        with self.assertRaises(ValueError):
            normalize_ipquality(raw, 'ipv6')

    def test_hop_agent_extended_schema(self):
        raw = {
            'Head': {'Source': 'HopAgent', 'Time': '2026-12-08T04:50:00Z', 'Version': 'HopAgent-1.8.0'},
            'Info': {
                'ASN': 'AS402629',
                'Organization': 'TAIPEI101 NETWORK LLC',
                'Region': {'Code': 'US'},
                'RegisteredRegion': {'Code': 'US'},
                'City': {'Name': 'El Segundo'},
                'Type': 'Hosting',
            },
            'Type': {'Usage': {'IPinfo': 'Hosting', 'ProxyCheck': 'Hosting'}, 'Company': {'IPinfo': 'ISP'}},
            'Score': {'SCAMALYTICS': 0, 'ProxyCheck': 12},
            'Factor': {
                'Proxy': {'IPinfo': False, 'SCAMALYTICS': False},
                'Server': {'IPinfo': True, 'SCAMALYTICS': False},
                'CountryCode': {'IPinfo': 'US', 'DBIP': 'US'},
            },
            'Geo': {
                'IPinfo': {'Country': 'US', 'City': 'El Segundo'},
                'DBIP': {'Country': 'US', 'City': 'Charlotte'},
                'IP2LOCATION': {'Country': 'US', 'City': '1.2.3.4'},
            },
            'Media': {
                'Netflix': {'Status': 'OriginalsOnly', 'Region': 'US', 'Type': 'Native'},
                'ChatGPT': {'Status': 'Yes', 'Region': 'US', 'Type': 'Native'},
                'GoogleSearch': {'Status': 'NoCaptcha'},
            },
            'LocalMedia': {
                'Hulu': {'Name': 'Hulu', 'Status': 'Yes', 'Region': 'US'},
                'Evil': {'Name': 'Bad', 'Status': 'Yes'},
            },
            'Platform': {
                'Apple': 'US',
                'Steam': 'USD',
                'NetflixCDN': '洛杉矶 LAX',
                'Bing': 'https://evil.example/ip',
            },
            'Mail': {'Port25': False, 'DNSBlacklist': {'Total': 64, 'Clean': 62, 'Marked': 0, 'Blacklisted': 0}},
        }
        norm = normalize_ipquality(raw, 'ipv4')
        blob = json.dumps(norm, ensure_ascii=False)
        self.assertEqual(norm['source'], 'HopAgent')
        self.assertEqual(norm['scores']['SCAMALYTICS']['value'], 0)
        self.assertEqual(norm['scores']['ProxyCheck']['value'], 12)
        self.assertEqual(norm['media']['GoogleSearch']['status'], 'NoCaptcha')
        self.assertIn('Hulu', norm['local_media'])
        self.assertNotIn('Evil', norm['local_media'])
        self.assertEqual(norm['platform_regions']['Steam'], 'USD')
        self.assertEqual(norm['platform_regions']['NetflixCDN'], '洛杉矶 LAX')
        self.assertNotIn('Bing', norm['platform_regions'])
        self.assertEqual(norm['geo_sources']['IPinfo'], {'country': 'US', 'city': 'El Segundo'})
        self.assertIsNone(norm['geo_sources']['IP2LOCATION']['city'])
        self.assertNotIn('1.2.3.4', blob)
        self.assertNotIn('evil.example', blob)

    def test_agent_helpers(self):
        sample_html = (
            '<pre>{"score":"14","risk":"low","is_blacklisted_external": false}</pre>'
            '<tr><th>Anonymizing VPN</th><td><div class="risk no">No</div></td></tr>'
            '<tr><th>Server</th><td><div class="risk yes">Yes</div></td></tr>'
            '<tr><th>Country Code</th><td>US</td></tr>'
            '<tr><th>City</th><td>Los Angeles</td></tr>'
        )
        parsed = agent._ipq_parse_scamalytics(sample_html)
        self.assertEqual(parsed['score'], 14)
        self.assertIs(parsed['factors']['VPN'], False)
        self.assertIs(parsed['factors']['Server'], True)
        self.assertIs(parsed['factors']['Abuser'], False)
        self.assertEqual(parsed['country'], 'US')
        self.assertEqual(parsed['city'], 'Los Angeles')
        self.assertEqual(agent._ipq_reverse_for_dnsbl('1.2.3.4', 'ipv4'), '4.3.2.1')
        self.assertEqual(
            agent._ipq_reverse_for_dnsbl('2001:db8::1', 'ipv6'),
            '1.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.8.b.d.0.1.0.0.2',
        )
        self.assertEqual(agent._ipq_norm_type('datacenter'), 'Hosting')
        self.assertEqual(agent._ipq_norm_type('Fixed Line ISP'), 'ISP')
        self.assertIsNone(agent._ipq_clean_text('192.0.2.1'))
        self.assertIsNone(agent._ipq_clean_text('2001:db8::1'))
        # DNS A-record parser distinguishes 127.0.0.2 (listed) from 127.255.255.254 (rate-limited)
        q = b'\x01a\x04test\x00\x00\x01\x00\x01'
        pkt_listed = b'\x12\x34\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00' + q + b'\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04\x7f\x00\x00\x02'
        pkt_limit = b'\x12\x34\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00' + q + b'\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04\x7f\xff\xff\xfe'
        self.assertEqual(agent._ipq_parse_dns_a_answers(pkt_listed), [(127, 0, 0, 2)])
        self.assertEqual(agent._ipq_parse_dns_a_answers(pkt_limit), [(127, 255, 255, 254)])

    def test_agent_upload_and_admin_trigger_flow(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / 'hop.sqlite3'
            admin_key = 'A' * 43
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
                _, _, created = call('/api/admin/nodes', {'name': 'node-ipq', 'location': '美国'}, {'Cookie': cookie})
                nid = created['id']
                _, _, enr = call(f'/api/admin/nodes/{nid}/enrollment', {}, {'Cookie': cookie})
                _, _, enrolled = call('/api/agent/enroll', {'token': enr['token'], 'hostname': 'vps-1'})
                agent_tok = enrolled['token']
                _, _, hb1 = call('/api/agent/heartbeat', {'hostname': 'vps-1'}, {'Authorization': f'Bearer {agent_tok}'})
                self.assertIn('ipquality_config', hb1)
                self.assertEqual(hb1['ipquality_config']['trigger_at'], 0)

                _, _, trig = call(f'/api/admin/nodes/{nid}/ipquality/trigger', {}, {'Cookie': cookie})
                self.assertTrue(trig['ok'])
                _, _, hb2 = call('/api/agent/heartbeat', {'hostname': 'vps-1'}, {'Authorization': f'Bearer {agent_tok}'})
                self.assertEqual(hb2['ipquality_config']['trigger_at'], trig['trigger_at'])

                call(f'/api/admin/nodes/{nid}/publish', {'published': True}, {'Cookie': cookie})
                now_iso = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
                report = {
                    'Head': {'Source': 'HopAgent', 'Time': now_iso, 'Version': 'HopAgent-1.8.0'},
                    'Info': {'ASN': 'AS402629', 'Organization': 'TestNet', 'Region': {'Code': 'US'}, 'RegisteredRegion': {'Code': 'US'}},
                    'Score': {'SCAMALYTICS': 0},
                    'Factor': {'Proxy': {'IPinfo': False}, 'Server': {'IPinfo': True}},
                    'Geo': {'IPinfo': {'Country': 'US', 'City': 'Los Angeles'}},
                    'Media': {'Netflix': {'Status': 'Yes', 'Region': 'US', 'Type': 'Native'}},
                    'Platform': {'Apple': 'US', 'Steam': 'USD'},
                    'Mail': {'Port25': False, 'DNSBlacklist': {'Total': 64, 'Clean': 64, 'Marked': 0, 'Blacklisted': 0}},
                }
                st, _, up = call('/api/agent/ipquality', {'family': 'ipv4', 'report': report}, {'Authorization': f'Bearer {agent_tok}'})
                self.assertEqual(st, 200)
                self.assertTrue(up['ok'])

                _, _, pub = call(f'/api/nodes/{nid}/reports')
                self.assertEqual(len(pub['reports']), 1)
                d = pub['reports'][0]['data']
                self.assertEqual(d['source'], 'HopAgent')
                self.assertEqual(d['platform_regions']['Steam'], 'USD')
                self.assertEqual(d['geo_sources']['IPinfo']['city'], 'Los Angeles')
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == '__main__':
    unittest.main()
