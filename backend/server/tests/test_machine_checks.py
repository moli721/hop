"""Each machine keeps one set of ticks. Its form and the cards of the checks read and write the same one."""
import json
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

from hop.database import prepare_database
from hop.monitoring.traffic_ledger import TEST_KEYS
from hop.schema import SCHEMA, SCHEMA_VERSION
from hop.server import HopServer

LIGHT = {'cn', 'route', 'block'}
HEAVY = set(TEST_KEYS) - LIGHT


def ticks(*on: str) -> dict[str, bool]:
    return {key: key in on for key in TEST_KEYS}


class MachineChecksTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.admin = secrets.token_urlsafe(32)
        # Speed tests, IP quality and BGP only run where the panel has https.
        self.srv = HopServer(('127.0.0.1', 0), Path(tmp.name) / 'hop.sqlite3', self.admin, 'https://hop.example.com')
        self.addCleanup(self.srv.server_close)
        thread = threading.Thread(target=self.srv.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.srv.shutdown)
        self.api('/api/admin/latency/cn-display', {'items': ['江苏电信']})
        self.api('/api/admin/speed/config', {'targets': ['江苏电信'], 'interval': 604800, 'enabled': True})
        self.api('/api/admin/route/config', {'targets': ['江苏:电信']})

    def api(self, path: str, body: dict | None = None, *, token: str = '', status: int = 200) -> dict:
        request = urllib.request.Request(
            f'http://127.0.0.1:{self.srv.server_port}{path}', None if body is None else json.dumps(body).encode(),
            {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + (token or self.admin)})
        try:
            response = urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            data = json.load(response)
        self.assertEqual(response.code, status, (path, data))
        return data

    def join(self, **preset) -> tuple[int, str]:
        ticket = self.api('/api/admin/enrollments', {'name': 'vps', 'auto_publish': True, **preset})
        joined = self.api('/api/agent/enroll', {'token': ticket['token']})
        return joined['id'], joined['token']

    def heartbeat(self, agent: str) -> dict:
        return self.api('/api/agent/heartbeat', {'hostname': 'vps', 'agent_version': '2.17.0'}, token=agent)

    def running(self, agent: str) -> set[str]:
        """What the agent is told to do by itself."""
        plan = self.heartbeat(agent)
        found = {target['category'] for target in plan['targets']}
        for key in TEST_KEYS:
            if plan.get({'speedtest': 'speed'}.get(key, key) + '_config', {}).get('enabled'):
                found.add(key)
        return found

    def ticks(self, nid: int) -> dict[str, bool]:
        return next(n['tests_config'] for n in self.api('/api/admin/nodes')['nodes'] if n['id'] == nid)

    def edit(self, nid: int, **changes) -> None:
        self.api(f'/api/admin/nodes/{nid}/edit', {'name': 'vps', 'tests_config': changes})

    def test_a_new_machine_starts_with_what_costs_little(self) -> None:
        nid, agent = self.join()
        self.assertEqual(self.ticks(nid), ticks(*LIGHT))
        self.assertEqual(self.running(agent), LIGHT)
        added = self.api('/api/admin/nodes', {'name': 'by hand'}, status=201)['id']
        self.assertEqual(self.ticks(added), ticks(*LIGHT))

        nothing, agent = self.join(tests_config=ticks())
        self.assertEqual((self.ticks(nothing), self.running(agent)), (ticks(), set()))
        everything, agent = self.join(tests_config=ticks(*TEST_KEYS))
        self.assertEqual((self.ticks(everything), self.running(agent)), (ticks(*TEST_KEYS), set(TEST_KEYS)))

    def test_every_check_follows_both_places(self) -> None:
        (one, first), (two, second) = self.join(tests_config=ticks()), self.join(tests_config=ticks())
        for key in TEST_KEYS:
            with self.subTest(key=key):
                # Ticked on the card: the form shows it and the agent does it.
                self.assertEqual(self.api('/api/admin/nodes/tests', {'test': key, 'on': [one]})['node_ids'], [one])
                self.assertEqual((self.ticks(one), self.ticks(two)), (ticks(key), ticks()))
                self.assertEqual((self.running(first), self.running(second)), ({key}, set()))
                # Unticked in the form: the card shows it and the agent stops.
                self.edit(one, **{key: False})
                self.assertEqual(self.running(first), set())
                # Ticked in the form, unticked on the card.
                self.edit(two, **{key: True})
                self.assertEqual(self.running(second), {key})
                saved = self.api('/api/admin/nodes/tests', {'test': key, 'on': [one], 'off': [two]})
                self.assertEqual((saved['node_ids'], self.running(first), self.running(second)), ([one], {key}, set()))
                self.api('/api/admin/nodes/tests', {'test': key, 'off': [one]})

    def test_a_change_leaves_everything_else_alone(self) -> None:
        nid, _ = self.join()
        other, _ = self.join()
        self.api('/api/admin/nodes/tests', {'test': 'speedtest', 'on': [nid]})
        # A form that was open before that only sends what was changed in it.
        self.edit(nid, block=False)
        self.assertEqual(self.ticks(nid), ticks('cn', 'route', 'speedtest'))
        self.api('/api/admin/nodes/tests', {'test': 'speedtest', 'on': [other, 999]})
        self.assertEqual((self.ticks(nid)['speedtest'], self.ticks(other)['speedtest']), (True, True))
        self.api(f'/api/admin/nodes/{nid}/edit', {'name': 'renamed'})
        self.assertEqual(self.ticks(nid), ticks('cn', 'route', 'speedtest'))

    def test_bad_requests(self) -> None:
        nid, _ = self.join()
        for body in ({}, {'test': 'custom', 'on': [nid]}, {'test': 'cn', 'on': nid}, {'test': 'cn', 'on': ['1']}, {'test': ['cn']}):
            self.api('/api/admin/nodes/tests', body, status=400)
        self.api(f'/api/admin/nodes/{nid}/edit', {'name': 'vps', 'tests_config': {'cn': 1}}, status=400)
        self.api('/api/admin/nodes/tests', {'test': 'cn', 'off': [nid]}, token='x', status=401)
        self.assertEqual(self.ticks(nid), ticks(*LIGHT))

    def test_open_pages_are_told(self) -> None:
        nid, _ = self.join()
        told = []
        self.srv.sse.emit = lambda channel, event, data: told.append((channel, data.get('kind') or data.get('scope')))
        self.api('/api/admin/nodes/tests', {'test': 'cn', 'off': [nid]})
        from_card, told[:] = set(told), []
        self.edit(nid, cn=True)
        self.assertEqual(from_card, set(told))
        self.assertLessEqual({('admin', 'node_changed'), ('admin', 'targets_changed'), ('public', 'nodes'), ('public', 'targets')}, from_card)

    def test_the_public_pages_follow(self) -> None:
        nid, _ = self.join()
        self.srv.public_nodes_cache = None

        def shown() -> list[tuple[bool, bool]]:
            return [(node['cn_enabled'], node['intl_enabled']) for path in ('/api/nodes', '/api/nodes/live')
                    for node in self.api(path)['nodes']]
        with self.srv.connection() as c:
            c.execute('UPDATE nodes SET published=1')
        self.srv.invalidate_public_nodes()
        self.assertEqual(shown(), [(True, False)] * 2)
        self.api('/api/admin/nodes/tests', {'test': 'cn', 'off': [nid]})
        self.api('/api/admin/nodes/tests', {'test': 'intl', 'on': [nid]})
        self.assertEqual(shown(), [(False, True)] * 2)

    def test_starting_on_the_ticked_machines(self) -> None:
        ticked, _ = self.join()
        self.join(tests_config=ticks())
        self.api('/api/admin/nodes', {'name': 'no agent yet', 'tests_config': ticks(*TEST_KEYS)}, status=201)
        for path, key in (('speed', 'speedtest'), ('ipquality', 'ipquality'), ('route', 'route'), ('block', 'block')):
            with self.subTest(key=key):
                self.api('/api/admin/nodes/tests', {'test': key, 'on': [ticked]})
                body = {'trigger_all': True, **({'targets': ['江苏电信']} if key == 'speedtest' else {})}
                self.assertEqual(self.api(f'/api/admin/{path}/config', body)['triggered'], 1)
        self.assertEqual(self.api('/api/admin/block/trigger', {})['triggered'], 1)

    def test_a_check_can_be_asked_for_without_a_tick(self) -> None:
        nid, agent = self.join(tests_config=ticks())
        for key in ('speedtest', 'ipquality', 'bgp', 'benchmark'):
            with self.subTest(key=key):
                config = {'speedtest': 'speed'}.get(key, key) + '_config'
                before = self.heartbeat(agent)[config]
                self.assertEqual((before['enabled'], before['trigger_at']), (False, 0))
                at = self.api(f'/api/admin/nodes/{nid}/{key}/trigger', {})['trigger_at']
                asked = self.heartbeat(agent)[config]
                # On, but without an interval: the agent runs it once.
                self.assertEqual((asked['enabled'], asked['interval'], asked['trigger_at']), (True, 0, at))
                self.srv.record_task_run(key, nid, at + 1)
                self.assertFalse(self.heartbeat(agent)[config]['enabled'])
        for key in ('route', 'block'):  # agents run these two on request even while they are off
            at = self.api(f'/api/admin/nodes/{nid}/{key}/trigger', {})['trigger_at']
            asked = self.heartbeat(agent)[f'{key}_config']
            self.assertEqual((asked['enabled'], asked['trigger_at']), (False, at))
        self.assertEqual(len(asked['targets_v4']) > 0, True)
        self.assertEqual(len(self.heartbeat(agent)['route_config']['trace_targets']), 1)
        self.assertEqual(self.ticks(nid), ticks())


class UpgradeFrom31Tests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / 'hop.sqlite3'
        with closing(sqlite3.connect(self.db)) as c, c:
            c.executescript(SCHEMA + 'PRAGMA user_version=3;')

    def fill(self, machines: dict[int, object], **settings: object) -> None:
        with closing(sqlite3.connect(self.db)) as c, c:
            for nid, old in machines.items():
                raw = old if old is None or isinstance(old, str) else json.dumps(old)
                c.execute("INSERT INTO nodes(id,name,provider,location,specs,price,tests_config_json) VALUES(?,'n','','','','',?)", (nid, raw))
            for key, value in settings.items():
                c.execute('INSERT INTO app_settings VALUES(?,?)', (key, json.dumps(value)))

    def result(self) -> tuple[dict[int, dict], dict[str, object]]:
        prepare_database(self.db)
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute('PRAGMA user_version').fetchone(), (SCHEMA_VERSION,))
            return ({nid: json.loads(raw) for nid, raw in c.execute('SELECT id,tests_config_json FROM nodes')},
                    {key: json.loads(value) for key, value in c.execute('SELECT key,value FROM app_settings')})

    def test_every_machine_keeps_what_it_did(self) -> None:
        self.fill(
            {1: {'ipquality': False, 'bgp': False, 'block': True, 'benchmark': False}, 3: None, 4: 'broken',
             5: {'ipquality': False, 'bgp': False, 'block': False, 'benchmark': False}, 6: {'benchmark': False}},
            cn_latency_display={'items': ['江苏电信'], 'node_ids': [1, 3], 'interval_sec': 60, 'default_province': ''},
            intl_latency_config={'node_ids': [1, 2], 'interval_sec': 600},
            route_config={'enabled': True, 'interval': 86400, 'targets': ['江苏:电信'], 'node_ids': [3]},
        )
        machines, settings = self.result()
        self.assertEqual(machines, {
            1: ticks('cn', 'block', 'intl'),
            3: ticks('cn', 'route', 'block', 'ipquality', 'bgp', 'speedtest', 'benchmark'),
            4: ticks('block', 'ipquality', 'bgp', 'speedtest', 'benchmark'),
            5: ticks(),
            6: ticks('block', 'ipquality', 'bgp', 'speedtest'),
        })
        self.assertEqual(settings, {
            'cn_latency_display': {'items': ['江苏电信'], 'interval_sec': 60, 'default_province': ''},
            'intl_latency_config': {'interval_sec': 600},
            'route_config': {'enabled': True, 'interval': 86400, 'targets': ['江苏:电信']},
        })
        # Only once: what is ticked from now on stays.
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("UPDATE nodes SET tests_config_json=? WHERE id=3", (json.dumps(ticks('intl')),))
        self.assertEqual(self.result()[0][3], ticks('intl'))

    def test_a_setting_with_nothing_but_machines(self) -> None:
        self.fill({1: ticks()}, intl_latency_config={'node_ids': [1]})
        self.assertEqual(self.result(), ({1: ticks('intl')}, {'intl_latency_config': {}}))

    def test_without_settings(self) -> None:
        self.fill({1: None})
        self.assertEqual(self.result(), ({1: ticks('block', 'ipquality', 'bgp', 'speedtest', 'benchmark')}, {}))

    def test_a_failure_changes_nothing(self) -> None:
        self.fill({1: None}, cn_latency_display={'items': [], 'node_ids': [1]}, route_config={'node_ids': 7})
        with closing(sqlite3.connect(self.db)) as c:
            before = list(c.iterdump())
        with self.assertRaises(TypeError):
            prepare_database(self.db)
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual((list(c.iterdump()), c.execute('PRAGMA user_version').fetchone()), (before, (3,)))


if __name__ == '__main__':
    unittest.main()
