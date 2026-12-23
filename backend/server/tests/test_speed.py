"""Unit and integration tests for single-thread speedtests and route ASN inference."""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from hop.paths import AGENT_DIR

sys.path.insert(0, str(AGENT_DIR))
import agent
from hop.monitoring import observations
from hop import server
from hop.cli import main
from hop.schema import SCHEMA
from hop.catalogs import speed as speed_catalog


class SpeedCatalogTests(unittest.TestCase):
    def test_validate_speed_batch_normalizes_and_strips_outbound_retrans(self):
        now = 1_750_000_000
        body = {
            'round_at': now,
            'family': 'ipv4',
            'items': [
                {
                    'target': '北京电信',
                    'direction': 'return',
                    'status': 'ok',
                    'per_sec': [18.2, 27.9, 35.4, 29.1],
                    'tcp_rtt_ms': 56.2,
                    'retrans_pkt': 3342,
                    'measured_at': now,
                },
                {
                    'target': '北京电信',
                    'direction': 'outbound',
                    'status': 'ok',
                    'per_sec': [5.1, 6.2, 11.0],
                    'tcp_rtt_ms': 53.0,
                    'retrans_pkt': 999,
                    'measured_at': now,
                },
                {
                    'target': '不存在的节点',
                    'direction': 'return',
                    'status': 'ok',
                    'per_sec': [10.0],
                },
            ],
        }
        ra, fam, items = speed_catalog.validate_speed_batch(body, now)
        self.assertEqual(ra, now)
        self.assertEqual(fam, 'ipv4')
        self.assertEqual(len(items), 2)
        ret = next(i for i in items if i['direction'] == 'return')
        out = next(i for i in items if i['direction'] == 'outbound')
        self.assertEqual(ret['avg_mbps'], 27.65)
        self.assertEqual(ret['max_mbps'], 35.4)
        self.assertEqual(ret['retrans_pkt'], 3342)
        self.assertIsNone(out['retrans_pkt'])

    def test_validate_speed_batch_rejects_invalid(self):
        with self.assertRaises(ValueError):
            speed_catalog.validate_speed_batch({'family': 'ipv5', 'items': []}, 1_750_000_000)
        with self.assertRaises(ValueError):
            speed_catalog.validate_speed_batch({
                'family': 'ipv4',
                'items': [{'target': '北京电信', 'direction': 'sideways', 'status': 'ok', 'per_sec': [1.0]}],
            }, 1_750_000_000)

    def test_agent_hop_asn_and_route_label_inference(self):
        self.assertEqual(agent._infer_hop_asn('AS4809', '1.2.3.4'), 4809)
        self.assertEqual(agent._infer_hop_asn('AS???', '59.43.182.1'), 4809)
        self.assertEqual(agent._infer_hop_asn('', '202.97.12.5'), 4134)
        self.assertEqual(agent._infer_hop_asn('', '219.158.3.1'), 4837)
        self.assertEqual(agent._infer_hop_asn('', '218.105.2.1'), 9929)
        self.assertEqual(agent._infer_hop_asn('', '223.120.2.1'), 58453)
        self.assertEqual(agent._infer_hop_asn('', '223.120.129.1'), 58807)
        self.assertEqual(agent._infer_hop_asn('', '223.121.3.9'), 58453)
        self.assertIsNone(agent._infer_hop_asn('AS???', '???'))

        # First carrier entered wins (163 handed off to Unicom stays 163)
        hops_handoff = [{'asn': 2914}, {'asn': 4134}, {'asn': 4837}]
        self.assertEqual(observations.infer_route_label(hops_handoff), '163')
        self.assertEqual(observations.infer_route_label([{'asn': 4809}, {'asn': 4809}]), 'CN2 GIA')
        self.assertEqual(observations.infer_route_label([{'asn': 4134}, {'asn': 4809}]), 'CN2 GT')
        self.assertEqual(observations.infer_route_label([{'asn': 58807}, {'asn': 9808}]), 'CMIN2')
        through_cmi = [{'asn': agent._infer_hop_asn('', ip)} for ip in ('223.121.3.9', '223.120.22.65', '221.183.89.182')]
        self.assertEqual(observations.infer_route_label(through_cmi), 'CMI')

    def test_hop_geo_formatting_and_route_change_recovery(self):
        geo = agent._format_hop_geo_entry({
            'countryCode': 'CN', 'regionName': '广东省', 'city': '广州市',
            'org': 'Chinanet BB', 'as': 'AS4134 CHINANET BACKBONE',
        })
        self.assertEqual(geo['country_code'], 'CN')
        self.assertEqual(geo['location'], '广东 广州')
        self.assertEqual(geo['asn'], 4134)

        conn = sqlite3.connect(':memory:')
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        target = {'id': 1, 'region': '上海', 'carrier': '电信'}
        conn.execute(
            "INSERT INTO observation_targets(id,name,category,region,carrier,host,port,trace_enabled,enabled,created_at) "
            "VALUES(1,'上海电信','cn','上海','电信','sh-ct-v4.ip.zstaticcdn.com',80,1,1,100)"
        )
        t0 = 1_750_000_000
        # 1st trace: CN2 GIA
        observations.record_route_trace(conn, 1, target, {
            'direction': 'return', 'protocol': 'tcp', 'family': 'ipv4',
            'route_label': 'CN2 GIA', 'measured_at': t0,
            'hops': [{'hop': 1, 'asn': 4809, 'country_code': 'CN', 'location': '上海'}],
        })
        self.assertEqual(len(observations.build_node_route_changes(conn, 1)), 0)
        # 2nd trace: degrades to 163 -> records change
        observations.record_route_trace(conn, 1, target, {
            'direction': 'return', 'protocol': 'tcp', 'family': 'ipv4',
            'route_label': '163', 'measured_at': t0 + 3600,
            'hops': [{'hop': 1, 'asn': 4134, 'country_code': 'CN', 'location': '上海'}],
        })
        changes = observations.build_node_route_changes(conn, 1)
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]['old_label'], 'CN2 GIA')
        self.assertEqual(changes[0]['new_label'], '163')
        self.assertIsNone(changes[0]['recovered_at'])
        # 3rd trace: recovers to CN2 GIA -> marks recovered_at
        observations.record_route_trace(conn, 1, target, {
            'direction': 'return', 'protocol': 'tcp', 'family': 'ipv4',
            'route_label': 'CN2 GIA', 'measured_at': t0 + 7200,
            'hops': [{'hop': 1, 'asn': 4809, 'country_code': 'CN', 'location': '上海'}],
        })
        changes2 = observations.build_node_route_changes(conn, 1)
        self.assertEqual(len(changes2), 1)
        self.assertEqual(changes2[0]['recovered_at'], t0 + 7200)
        conn.close()


class SpeedtestApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.admin_key = 'A' * 43
        self.srv = server.HopServer(
            ('127.0.0.1', 0),
            Path(self.tmp.name) / 'speed.sqlite3',
            self.admin_key,
            'http://127.0.0.1',
            auto_seed_cn=False,
        )
        self.base = f'http://127.0.0.1:{self.srv.server_port}'
        self.srv.public_url = self.base
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.thread = threading.Thread(target=self.srv.serve_forever, args=(0.01,), daemon=True)
        self.thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None, headers: dict | None = None):
        hdrs = {'Origin': self.base}
        if headers:
            hdrs.update(headers)
        data = None
        if body is not None:
            data = json.dumps(body).encode('utf-8')
            hdrs['Content-Type'] = 'application/json'
        req = urllib.request.Request(self.base + path, data=data, headers=hdrs, method=method)
        with self.opener.open(req, timeout=5) as resp:
            return resp.status, dict(resp.headers), json.loads(resp.read().decode('utf-8'))

    def test_speedtest_upload_query_and_admin_trigger(self):
        _, hdrs, _ = self._req('POST', '/api/admin/session', {'username': 'admin', 'password': self.admin_key})
        cookie = hdrs['Set-Cookie'].split(';', 1)[0]
        admin_h = {'Cookie': cookie, 'X-Requested-With': 'HopAdmin'}

        _, _, created = self._req('POST', '/api/admin/nodes', {
            'name': '测速测试机', 'provider': 'Test', 'location': 'US', 'specs': '', 'price': '', 'tests_config': {'speedtest': True},
        }, admin_h)
        nid = created['id']
        _, _, enr = self._req('POST', f'/api/admin/nodes/{nid}/enrollment', {}, admin_h)
        _, _, enrolled = self._req('POST', '/api/agent/enroll', {'token': enr['token'], 'hostname': 'spd-vps'})
        agent_h = {'Authorization': 'Bearer ' + enrolled['token']}

        # Heartbeat exposes speed_config (default Sichuan + Chongqing = 6 targets)
        _, _, hb = self._req('POST', '/api/agent/heartbeat', {'hostname': 'spd-vps', 'uptime_seconds': 10}, agent_h)
        self.assertIn('speed_config', hb)
        self.assertEqual(hb['speed_config']['targets'], [])
        self.assertFalse(hb['speed_config']['enabled'])
        self.assertEqual(hb['speed_config']['trigger_at'], 0)

        # Admin speed config GET & POST (neutral administrative ordering + empty-save support + trigger_all)
        _, _, scfg = self._req('GET', '/api/admin/speed/config', headers=admin_h)
        self.assertEqual(len(scfg['provinces']), 31)
        self.assertEqual(scfg['provinces'][:2], ['北京', '天津'])
        self.assertEqual(scfg['config']['targets'], [])
        _, _, saved = self._req('POST', '/api/admin/speed/config', {
            'targets': ['浙江电信', '四川电信', '北京电信'],
            'interval': 43200,
            'enabled': True,
            'trigger_all': True,
        }, admin_h)
        self.assertEqual(saved['config']['targets'], ['北京电信', '浙江电信', '四川电信'])
        self.assertEqual(saved['triggered'], 1)
        _, _, hb_cfg = self._req('POST', '/api/agent/heartbeat', {'hostname': 'spd-vps', 'uptime_seconds': 12}, agent_h)
        self.assertEqual([t['name'] for t in hb_cfg['speed_config']['targets']], ['北京电信', '浙江电信', '四川电信'])
        self.assertGreater(hb_cfg['speed_config']['trigger_at'], 0)

        # Clearing targets to [] persists empty list and does not trigger nodes
        _, _, cleared = self._req('POST', '/api/admin/speed/config', {
            'targets': [],
            'interval': 43200,
            'enabled': True,
            'trigger_all': True,
        }, admin_h)
        self.assertEqual(cleared['config']['targets'], [])
        self.assertEqual(cleared['triggered'], 0)
        # Re-select for subsequent trigger test
        self._req('POST', '/api/admin/speed/config', {
            'targets': ['北京电信', '浙江电信', '四川电信'],
            'interval': 43200,
            'enabled': True,
        }, admin_h)

        # Admin triggers immediate speedtest
        _, _, trig = self._req('POST', f'/api/admin/nodes/{nid}/speedtest/trigger', {}, admin_h)
        self.assertGreater(trig['trigger_at'], 0)
        _, _, hb2 = self._req('POST', '/api/agent/heartbeat', {'hostname': 'spd-vps', 'uptime_seconds': 15}, agent_h)
        self.assertEqual(hb2['speed_config']['trigger_at'], trig['trigger_at'])

        # Submit two rounds of speedtest
        now = int(time.time())
        for idx, ra in enumerate((now - 600, now)):
            _, _, res = self._req('POST', '/api/agent/speedtests', {
                'round_at': ra,
                'family': 'ipv4',
                'items': [
                    {
                        'target': '北京电信',
                        'direction': 'return',
                        'status': 'ok',
                        'per_sec': [20.0 + idx, 25.0 + idx, 30.0 + idx],
                        'tcp_rtt_ms': 55.5,
                        'retrans_pkt': 120 + idx,
                        'measured_at': ra + 10,
                    },
                    {
                        'target': '北京电信',
                        'direction': 'outbound',
                        'status': 'ok',
                        'per_sec': [10.0 + idx, 14.0 + idx, 18.0 + idx],
                        'tcp_rtt_ms': 52.0,
                        'measured_at': ra + 20,
                    },
                ],
            }, agent_h)
            self.assertEqual(res['accepted'], 2)

        # Unpublished node returns 404
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._req('GET', f'/api/nodes/{nid}/speedtests')
        self.assertEqual(ctx.exception.code, 404)

        # Publish and verify public API
        self._req('POST', f'/api/admin/nodes/{nid}/publish', {'published': True}, admin_h)
        _, _, pub = self._req('GET', f'/api/nodes/{nid}/speedtests?family=ipv4')
        self.assertEqual(len(pub['rounds']), 2)
        latest = pub['rounds'][-1]
        self.assertEqual(latest['return'][0]['target'], '北京电信')
        self.assertEqual(latest['return'][0]['retrans_pkt'], 121)
        self.assertIsNone(latest['outbound'][0]['retrans_pkt'])

        # Verify 24-round pruning helper
        with self.srv.connection() as conn:
            for k in range(30):
                t = now - (30 - k) * 60
                conn.execute(
                    'INSERT OR REPLACE INTO speed_samples(node_id,round_at,family,target_name,region,carrier,direction,status,avg_mbps,max_mbps,tcp_rtt_ms,retrans_pkt,per_sec_json,measured_at) '
                    'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (nid, t, 'ipv4', '上海电信', '上海', '电信', 'return', 'ok', 50.0, 60.0, 40.0, 10, '[50.0]', t),
                )
            speed_catalog.prune_speed_rounds(conn, nid, 'ipv4', now)
            kept = conn.execute(
                'SELECT COUNT(DISTINCT round_at) FROM speed_samples WHERE node_id=? AND family=?',
                (nid, 'ipv4'),
            ).fetchone()[0]
            self.assertEqual(kept, speed_catalog.SPEED_MAX_ROUNDS)

    def test_fallback_endpoints_cover_all_targets(self):
        self.assertEqual(len(speed_catalog.ALL_SPEED_TARGETS), 93)
        for target in speed_catalog.ALL_SPEED_TARGETS:
            eps = speed_catalog.SPEED_FALLBACK_ENDPOINTS.get(target['name'])
            self.assertTrue(eps, f"missing fallback endpoints for {target['name']}")
            for ip_s, port in eps:
                self.assertTrue(isinstance(ip_s, str) and ip_s)
                self.assertTrue(1 <= port <= 65535)
        payload = speed_catalog.speed_targets_payload(['四川电信', '重庆移动'])
        self.assertEqual(len(payload), 2)
        self.assertTrue(payload[0].get('endpoints'))
        self.assertTrue(payload[1].get('endpoints'))

    def test_speed_schedule_persistence_failover_and_ipv6_egress(self):
        from unittest import mock

        # 1. _compute_initial_due_mono skips rerun when last_run_at is within 24h interval
        due_recent = agent._compute_initial_due_mono(
            now_mono=100.0, now_epoch=1_800_003_600, startup_delay=45, interval=86400,
            last_run_at=1_800_000_000, stagger_sec=120,
        )
        self.assertEqual(due_recent, 100.0 + (86400 - 3600) + 120)

        # Overdue node honors startup_delay + stagger_sec so 22 nodes never collide on the same second
        due_overdue = agent._compute_initial_due_mono(
            now_mono=100.0, now_epoch=1_800_100_000, startup_delay=45, interval=86400,
            last_run_at=1_800_000_000, stagger_sec=210,
        )
        self.assertEqual(due_overdue, 100.0 + 45 + 210)

        # 2. Automatic failover when primary carrier speedtest endpoint queue is full
        target_def = {'name': '四川电信', 'region': '四川', 'city': '成都', 'carrier': '电信'}
        with mock.patch.object(
            agent, '_speed_match_candidates',
            return_value=[('182.151.203.2', 65499, 185.0), ('125.68.168.106', 65499, 192.0)],
        ), mock.patch.object(
            agent, '_speed_enqueue',
            side_effect=[None, 'VALID_KEY_2'],
        ) as m_enq, mock.patch.object(
            agent, '_speed_run_upload',
            return_value={'status': 'ok', 'per_sec': [118.0, 122.0], 'avg_mbps': 120.0, 'max_mbps': 122.0, 'tcp_rtt_ms': 190.0, 'retrans_pkt': 4},
        ), mock.patch.object(
            agent, '_speed_run_download',
            return_value={'status': 'ok', 'per_sec': [95.0, 105.0], 'avg_mbps': 100.0, 'max_mbps': 105.0, 'tcp_rtt_ms': 191.0, 'retrans_pkt': None},
        ), mock.patch.object(agent, '_speed_dequeue') as m_deq:
            measured = agent._speed_measure_target(target_def, duration=5, family='ipv4')
            self.assertEqual(m_enq.call_count, 2)
            m_deq.assert_called_once_with('125.68.168.106', 65499, 'VALID_KEY_2')
            self.assertEqual(measured[0]['status'], 'ok')
            self.assertEqual(measured[0]['avg_mbps'], 120.0)
            self.assertEqual(measured[1]['status'], 'ok')
            self.assertEqual(measured[1]['avg_mbps'], 100.0)

        # 3. Heartbeat last_run_at tracking & sanitized ipv6_egress flag (zero IP leakage)
        _, hdrs, _ = self._req('POST', '/api/admin/session', {'username': 'admin', 'password': self.admin_key})
        cookie = hdrs['Set-Cookie'].split(';', 1)[0]
        admin_h = {'Cookie': cookie, 'X-Requested-With': 'HopAdmin'}

        _, _, n_v4 = self._req('POST', '/api/admin/nodes', {
            'name': 'LocalV6-NoPublic', 'provider': 'Test', 'location': 'US', 'specs': '', 'price': '免费',
        }, admin_h)
        nid = n_v4['id']
        _, _, enr = self._req('POST', f'/api/admin/nodes/{nid}/enrollment', {}, admin_h)
        _, _, enrolled = self._req('POST', '/api/agent/enroll', {'token': enr['token'], 'hostname': 'miaomiao2-sim'})
        agent_h = {'Authorization': 'Bearer ' + enrolled['token']}

        # Local interface has IPv6 configured, but public_ips probe found only IPv4 (no public IPv6 egress)
        _, _, hb0 = self._req('POST', '/api/agent/heartbeat', {
            'hostname': 'miaomiao2-sim',
            'uptime_seconds': 60,
            'ipv6_configured': True,
            'public_ips': {'ipv4': '1.1.1.1', 'ipv6': None},
        }, agent_h)
        self.assertEqual(hb0['speed_config']['last_run_at'], 0)
        self._req('POST', f'/api/admin/nodes/{nid}/publish', {'published': True}, admin_h)

        now_ts = int(time.time())
        self._req('POST', '/api/agent/speedtests', {
            'round_at': now_ts,
            'family': 'ipv4',
            'items': [{'target': '四川电信', 'direction': 'return', 'status': 'ok', 'per_sec': [88.0], 'measured_at': now_ts}],
        }, agent_h)
        _, _, hb1 = self._req('POST', '/api/agent/heartbeat', {'hostname': 'miaomiao2-sim', 'uptime_seconds': 65, 'ipv6_configured': True}, agent_h)
        self.assertEqual(hb1['speed_config']['last_run_at'], now_ts)

        _, _, pub_nodes = self._req('GET', '/api/nodes')
        _, _, live_nodes = self._req('GET', '/api/nodes/live')
        raw_dump = json.dumps(pub_nodes) + json.dumps(live_nodes)
        self.assertNotIn('1.1.1.1', raw_dump)
        p_item = next(x for x in pub_nodes['nodes'] if x['id'] == nid)
        l_item = next(x for x in live_nodes['nodes'] if x['id'] == nid)
        self.assertTrue(p_item['ipv6_configured'])
        self.assertIs(p_item['ipv6_egress'], False)
        self.assertIs(l_item['ipv6_egress'], False)

        # Once public IPv6 becomes reachable, ipv6_egress flips to True without exposing the IPv6 literal
        self._req('POST', '/api/agent/heartbeat', {
            'hostname': 'miaomiao2-sim',
            'uptime_seconds': 70,
            'ipv6_configured': True,
            'public_ips': {'ipv4': '1.1.1.1', 'ipv6': '2001:4860:4860::8844'},
        }, agent_h)
        _, _, pub_nodes2 = self._req('GET', '/api/nodes')
        self.assertNotIn('2001:4860:4860', json.dumps(pub_nodes2))
        p_item2 = next(x for x in pub_nodes2['nodes'] if x['id'] == nid)
        self.assertIs(p_item2['ipv6_egress'], True)

        # 4. Persistent global OTA trigger queues upgrade across restarts until agent reaches latest_agent_version
        main(['upgrade-agents', '--db', str(Path(self.tmp.name) / 'speed.sqlite3')])
        _, _, hb_ota = self._req('POST', '/api/agent/heartbeat', {
            'hostname': 'miaomiao2-sim', 'uptime_seconds': 75, 'agent_version': '2.11.0', 'ipv6_configured': True,
        }, agent_h)
        self.assertIn('agent_upgrade', hb_ota)
        self.assertEqual(hb_ota['agent_upgrade']['target_version'], agent.VERSION)
        _, _, hb_done = self._req('POST', '/api/agent/heartbeat', {
            'hostname': 'miaomiao2-sim', 'uptime_seconds': 80, 'agent_version': agent.VERSION, 'ipv6_configured': True,
        }, agent_h)
        self.assertNotIn('agent_upgrade', hb_done)


if __name__ == '__main__':
    unittest.main()
