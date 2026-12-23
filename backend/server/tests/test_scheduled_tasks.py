"""Regression tests for targeted manual runs and scheduled one-shot tasks."""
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
from hop.accounts import secret
from hop.server import HopServer


def _req(
    base: str,
    path: str,
    *,
    body: dict[str, object] | None = None,
    token: str | None = None,
) -> tuple[int, dict[str, object]]:
    """Issue a JSON HTTP request against the local test server."""
    data = None if body is None else json.dumps(body).encode('utf-8')
    headers: dict[str, str] = {'Accept': 'application/json'}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    if token:
        headers['Authorization'] = f'Bearer {token}'
    request = urllib.request.Request(
        base + path,
        data=data,
        headers=headers,
        method='GET' if data is None else 'POST',
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode('utf-8'))


def _enroll_node(base: str, admin_key: str, name: str) -> tuple[int, str]:
    """Enroll a simulated agent node and send its initial heartbeat."""
    code, res = _req(base, '/api/admin/enrollments', body={'name': name, 'auto_publish': False}, token=admin_key)
    assert code == 200, res
    code, enrolled = _req(base, '/api/agent/enroll', body={'token': res['token'], 'hostname': name})
    assert code == 200, enrolled
    nid = int(enrolled['id'])  # type: ignore[arg-type]
    tok = str(enrolled['token'])
    code, hb = _req(base, '/api/agent/heartbeat', body={'hostname': name, 'os': 'Linux 6.1', 'agent_version': '2.4.0'}, token=tok)
    assert code == 200 and hb.get('ok') is True, hb
    return nid, tok


def run_tests() -> None:
    """Execute end-to-end assertions for targeted runs and scheduled tasks."""
    admin_key = secret()
    with tempfile.TemporaryDirectory(prefix='hop-sched-') as tmp:
        db_path = Path(tmp) / 'hop.sqlite3'
        server = HopServer(('127.0.0.1', 0), db_path, admin_key, 'http://127.0.0.1', auto_seed_cn=False)
        base = f'http://127.0.0.1:{server.server_port}'
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            n1, tok1 = _enroll_node(base, admin_key, 'Node-Alpha')
            n2, tok2 = _enroll_node(base, admin_key, 'Node-Beta')

            # 1. Targeted immediate run triggers ONLY selected node
            code, res = _req(base, '/api/admin/tasks/run', body={'kind': 'speedtest', 'node_ids': [n1]}, token=admin_key)
            assert code == 200 and res['triggered'] == 1, res
            _, hb1 = _req(base, '/api/agent/heartbeat', body={'hostname': 'Node-Alpha'}, token=tok1)
            _, hb2 = _req(base, '/api/agent/heartbeat', body={'hostname': 'Node-Beta'}, token=tok2)
            assert int(hb1['speed_config']['trigger_at']) > 0, hb1  # type: ignore[index]
            assert int(hb2['speed_config']['trigger_at']) == 0, hb2  # type: ignore[index]

            # Rapid second trigger strictly increases trigger_at even in the same second
            prev_trig = int(hb1['speed_config']['trigger_at'])  # type: ignore[index]
            code, res2 = _req(base, '/api/admin/tasks/run', body={'kind': 'speedtest', 'node_ids': [n1]}, token=admin_key)
            assert code == 200 and int(res2['trigger_at']) > prev_trig, res2

            # 2. Validation rejects past times, invalid kinds, and unknown nodes
            now = int(time.time())
            code, _ = _req(base, '/api/admin/scheduled-tasks', body={'kind': 'route', 'node_ids': [n2], 'run_at': now - 300}, token=admin_key)
            assert code == 400
            code, _ = _req(base, '/api/admin/scheduled-tasks', body={'kind': 'unknown', 'node_ids': [n2], 'run_at': now + 600}, token=admin_key)
            assert code == 400
            code, _ = _req(base, '/api/admin/scheduled-tasks', body={'kind': 'route', 'node_ids': [9999], 'run_at': now + 600}, token=admin_key)
            assert code == 404

            # 3. Future scheduled task does NOT fire early
            future_at = now + 1800
            code, cr = _req(base, '/api/admin/scheduled-tasks', body={'kind': 'route', 'node_ids': [n2], 'run_at': future_at}, token=admin_key)
            assert code == 201 and cr['created'] == 1, cr
            # Deduplicate within +/-60s updates existing pending row instead of duplicating
            code, cr_dup = _req(base, '/api/admin/scheduled-tasks', body={'kind': 'route', 'node_ids': [n2], 'run_at': future_at + 20}, token=admin_key)
            assert code == 201 and cr_dup['created'] == 0 and cr_dup['updated'] == 1, cr_dup
            _, hb2_early = _req(base, '/api/agent/heartbeat', body={'hostname': 'Node-Beta'}, token=tok2)
            assert int(hb2_early['route_config']['trigger_at']) == 0, hb2_early  # type: ignore[index]

            # 4. Due scheduled task fires ONLY for target node on heartbeat and transitions to dispatched
            due_at = now - 5
            code, cr_due = _req(base, '/api/admin/scheduled-tasks', body={'kind': 'ipquality', 'node_ids': [n2], 'run_at': due_at}, token=admin_key)
            assert code == 201 and cr_due['created'] == 1, cr_due
            _, hb1_check = _req(base, '/api/agent/heartbeat', body={'hostname': 'Node-Alpha'}, token=tok1)
            assert int(hb1_check['ipquality_config']['trigger_at']) == 0, hb1_check  # type: ignore[index]
            _, hb2_fire = _req(base, '/api/agent/heartbeat', body={'hostname': 'Node-Beta'}, token=tok2)
            assert int(hb2_fire['ipquality_config']['trigger_at']) > 0, hb2_fire  # type: ignore[index]
            _, listed = _req(base, '/api/admin/scheduled-tasks', token=admin_key)
            by_id = {t['id']: t for t in listed['tasks']}  # type: ignore[union-attr]
            due_tid = cr_due['task_ids'][0]  # type: ignore[index]
            assert by_id[due_tid]['status'] == 'dispatched', by_id[due_tid]
            assert by_id[due_tid]['dispatched_at'] is not None

            # 5. Overdue task beyond 30-min grace window expires automatically
            conn = sqlite3.connect(db_path)
            try:
                cur = conn.execute(
                    "INSERT INTO scheduled_tasks(kind,node_id,run_at,status,created_at) VALUES('speedtest',?,?,'pending',?)",
                    (n2, now - 3600, now - 4000),
                )
                expired_tid = cur.lastrowid
                conn.commit()
            finally:
                conn.close()
            _, listed2 = _req(base, '/api/admin/scheduled-tasks', token=admin_key)
            by_id2 = {t['id']: t for t in listed2['tasks']}  # type: ignore[union-attr]
            assert by_id2[expired_tid]['status'] == 'expired', by_id2[expired_tid]

            # 6. Cancel pending task and delete task record
            future_tid = cr['task_ids'][0]  # type: ignore[index]
            code, _ = _req(base, f'/api/admin/scheduled-tasks/{future_tid}/cancel', body={}, token=admin_key)
            assert code == 200
            code, _ = _req(base, f'/api/admin/scheduled-tasks/{future_tid}/cancel', body={}, token=admin_key)
            assert code == 409
            code, _ = _req(base, f'/api/admin/scheduled-tasks/{future_tid}/delete', body={}, token=admin_key)
            assert code == 200

            # 7. Deleting node cascades scheduled_tasks cleanup
            code, cr_del = _req(base, '/api/admin/scheduled-tasks', body={'kind': 'route', 'node_ids': [n1], 'run_at': now + 3600}, token=admin_key)
            assert code == 201, cr_del
            code, _ = _req(base, f'/api/admin/nodes/{n1}/delete', body={'confirm': True}, token=admin_key)
            assert code == 200
            _, listed3 = _req(base, '/api/admin/scheduled-tasks', token=admin_key)
            assert all(t['node_id'] != n1 for t in listed3['tasks']), listed3  # type: ignore[union-attr]

            # 8. A save can start the check at once, on the machines that are ticked for it
            assert _req(base, '/api/admin/nodes/tests', body={'test': 'route', 'on': [n2]}, token=admin_key) == (200, {'ok': True, 'node_ids': [n2]})
            code, cfg_res = _req(
                base,
                '/api/admin/route/config',
                body={'enabled': True, 'interval': 21600, 'initial_delay': 600, 'protocols': ['tcp', 'icmp'], 'scope': 'all', 'include_outbound': True, 'trigger_all': True},
                token=admin_key,
            )
            assert code == 200 and cfg_res['triggered'] == 1, cfg_res
            _, hb2_cfg = _req(base, '/api/agent/heartbeat', body={'hostname': 'Node-Beta'}, token=tok2)
            assert int(hb2_cfg['route_config']['trigger_at']) > 0, hb2_cfg  # type: ignore[index]
            assert hb2_cfg['route_config']['trigger_filter'] == {}, hb2_cfg  # type: ignore[index]

            code, cfg_new = _req(
                base,
                '/api/admin/route/config',
                body={
                    'enabled': True,
                    'interval': 86400,
                    'initial_delay': 300,
                    'protocols': ['tcp'],
                    'include_outbound': True,
                    'targets': ['江苏:电信', '浙江:移动'],
                    'trigger_all': False,
                },
                token=admin_key,
            )
            assert code == 200 and cfg_new['triggered'] == 0, cfg_new
            assert cfg_new['config']['targets'] == ['江苏:电信', '浙江:移动'], cfg_new  # type: ignore[index]

            # 9. Scoped quick route test (provinces / carriers / protocol) reaches only the target node
            code, scoped = _req(
                base,
                '/api/admin/tasks/run',
                body={'kind': 'route', 'node_ids': [n2], 'options': {'regions': ['四川', '浙江'], 'carriers': ['移动'], 'protocols': ['tcp']}},
                token=admin_key,
            )
            assert code == 200 and scoped['options'] == {'regions': ['四川', '浙江'], 'carriers': ['移动'], 'protocols': ['tcp']}, scoped
            _, hb2_scoped = _req(base, '/api/agent/heartbeat', body={'hostname': 'Node-Beta'}, token=tok2)
            assert hb2_scoped['route_config']['trigger_filter'] == scoped['options'], hb2_scoped  # type: ignore[index]
            code, _ = _req(base, '/api/admin/tasks/run', body={'kind': 'route', 'node_ids': [n2], 'options': {'regions': ['<script>']}}, token=admin_key)
            assert code == 400
            code, _ = _req(base, '/api/admin/tasks/run', body={'kind': 'route', 'node_ids': [n2], 'options': {'carriers': ['外星']}}, token=admin_key)
            assert code == 400

            # 10. Scheduled scoped route task carries its options into the dispatch
            code, sc_task = _req(
                base,
                '/api/admin/scheduled-tasks',
                body={'kind': 'route', 'node_ids': [n2], 'run_at': int(time.time()) - 2, 'options': {'regions': ['四川']}},
                token=admin_key,
            )
            assert code == 201, sc_task
            _, hb2_sched = _req(base, '/api/agent/heartbeat', body={'hostname': 'Node-Beta'}, token=tok2)
            assert hb2_sched['route_config']['trigger_filter'] == {'regions': ['四川']}, hb2_sched  # type: ignore[index]
            _, listed4 = _req(base, '/api/admin/scheduled-tasks', token=admin_key)
            sc_row = next(t for t in listed4['tasks'] if t['id'] == sc_task['task_ids'][0])  # type: ignore[union-attr,index]
            assert sc_row['options'] == {'regions': ['四川']} and sc_row['status'] == 'dispatched', sc_row

            # 11. Hop rows keep public router IPs / hostnames, drop private ones
            from hop.monitoring.observations import normalize_hops
            hops = normalize_hops([
                {'hop': 1, 'ip': '10.0.0.1', 'hostname': 'gw.local'},
                {'hop': 2, 'ip': '223.120.141.69', 'hostname': 'core1.cmi.net', 'asn': 58807, 'whois': 'CMI-INT', 'isp': '中国移动'},
                {'hop': 2, 'ip': '223.120.141.70', 'asn': 58807},
            ])
            assert 'ip' not in hops[0] and 'hostname' not in hops[0], hops[0]
            assert hops[1]['ip'] == '223.120.141.69' and hops[1]['hostname'] == 'core1.cmi.net' and hops[1]['whois'] == 'CMI-INT', hops[1]
            assert hops[2]['hop'] == 2 and hops[2]['ip'] == '223.120.141.70', hops[2]

            # 12. Agent NextTrace JSON parser merges passes by TTL and keeps ECMP routers
            sys.path.insert(0, str(AGENT_DIR))
            import agent as agent_mod
            sample = (
                'noise {"Hops":[[{"Address":{"IP":"223.120.141.69"},"Hostname":"","RTT":5000000,'
                '"Geo":{"asnumber":"58807","country":"中国","prov":"广东","city":"广州","owner":"chinamobileltd.com  移动","isp":"中国移动","whois":"CMI"}},'
                '{"Address":null,"RTT":0},{"Address":{"IP":"223.120.141.70"},"RTT":6000000}],'
                '[{"Address":null},{"Address":null},{"Address":null}],'
                '[{"Address":{"IP":"111.24.4.126"},"RTT":33000000,"Geo":{"asnumber":"AS9808","country":"中国","prov":"四川","city":"成都"}}]]}'
            )
            rows = agent_mod._parse_nexttrace_output(sample)
            assert rows is not None and [r['hop'] for r in rows] == [1, 1, 2, 3], rows
            assert rows[0]['_ip'] == '223.120.141.69' and rows[0]['asn'] == 58807 and rows[0]['org'] == 'chinamobileltd.com 移动', rows[0]
            assert rows[0]['location'] == '中国 广东 广州' and rows[0]['country_code'] == 'CN' and rows[0]['avg_ms'] == 5.0, rows[0]
            assert rows[1]['_ip'] == '223.120.141.70' and abs(rows[1]['loss_pct'] - 33.3) < 0.1, rows[1]
            assert '_ip' not in rows[2] and rows[2]['loss_pct'] == 100.0, rows[2]
            assert rows[3]['asn'] == 9808 and rows[3]['location'] == '中国 四川 成都', rows[3]
            nets = agent_mod._self_networks('45.76.1.9')
            assert not agent_mod._hop_ip_publishable('45.76.1.1', nets)
            assert agent_mod._hop_ip_publishable('223.120.141.69', nets)
            assert not agent_mod._hop_ip_publishable('192.168.1.1', nets)

            print('PASS targeted manual runs, scheduled task lifecycle, expiry, cancel/delete and node cascade')
        finally:
            server.shutdown()
            server.server_close()


class ScheduledTasksTest(unittest.TestCase):
    def test_everything(self) -> None:
        run_tests()
