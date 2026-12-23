"""Machines with forwarding: joining, setting up over SSH, editing, repairing and deleting."""
import io
import json
import os
import shlex
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from fake_engine import HopWithEngine
from hop import static_files
from hop.accounts import digest
from hop.cli import main
from hop.forwarding.engine import Engine
from hop.monitoring.traffic_ledger import TEST_KEYS
from hop.nodes.agents import REGISTER_SECONDS
from hop.nodes.enrollment import build_monitor_install_shell

AUTO = {'host': '', 'ssh_user': 'root', 'ssh_port': 0, 'port_start': 10000, 'port_end': 65535,
        'via_node_id': None, 'skip_udp_probe': False}
TICKET = {'token': 'forward-ticket', 'expires_at': '2026-12-23T10:00:00Z'}
SECRET = 'a-login-nobody-may-see'
SSH = {'host': 'nat.example.test', 'ssh_port': 2222, 'auth_type': 'password', 'secret': SECRET}


class JoiningTests(HopWithEngine):
    def setUp(self) -> None:
        super().setUp()
        self.fake.answers['POST /api/enroll/tickets'] = TICKET

    def join(self, token, **extra):
        return self.request('/api/agent/enroll', {'token': token, 'hostname': 'box'}, **extra)

    def test_one_command_installs_both(self):
        issued = self.request('/api/admin/enrollments', {'name': '东京', 'forwarding_config': {'port_start': 20000}})
        self.assertEqual(issued['access_mode'], 'full')
        self.assertEqual(issued['command'], build_monitor_install_shell(self.url, issued['token']))
        self.assertEqual(self.fake.calls(), [])
        joined = self.join(issued['token'])
        self.assertEqual(joined['forward_token'], TICKET['token'])
        self.assertEqual(self.fake.last('POST /api/enroll/tickets').body, {'node_id': joined['id'], **AUTO, 'port_start': 20000})
        self.join(issued['token'], status=401)

    def test_the_preset_can_change_after_the_command_was_copied(self):
        issued = self.request('/api/admin/enrollments', {'access_mode': 'probe_only'})
        self.assertNotIn('forwarding_config', issued['preset'])
        jump = self.add_machine('跳板')
        change = {'token': issued['token'], 'name': '大阪', 'access_mode': 'full', 'forwarding_config': {'via_node_id': jump}}
        self.assertEqual(self.request('/api/admin/enrollments/preset', change)['access_mode'], 'full')
        # Without a mode the last choice stays.
        change.pop('access_mode')
        self.request('/api/admin/enrollments/preset', change)
        nid = self.join(issued['token'])['id']
        self.assertEqual(self.fake.last('POST /api/enroll/tickets').body, {'node_id': nid, **AUTO, 'via_node_id': jump})
        self.assertEqual(next(n for n in self.request('/api/admin/nodes')['nodes'] if n['id'] == nid)['name'], '大阪')

    def test_the_probe_joins_without_forwarding(self):
        issued = self.request('/api/admin/enrollments', {'access_mode': 'probe_only'})
        self.assertNotIn('forward_token', self.join(issued['token']))
        issued = self.request('/api/admin/enrollments', {})
        self.fake.answers['POST /api/enroll/tickets'] = 500, {'error': '坏了'}
        with self.assertLogs(level='WARNING'):
            self.assertNotIn('forward_token', self.join(issued['token']))
        self.app.engine = Engine()
        issued = self.request('/api/admin/enrollments', {})
        self.assertEqual(issued['access_mode'], 'probe_only')
        self.assertNotIn('forward_token', self.join(issued['token']))
        self.request('/api/admin/enrollments', {'access_mode': 'full'}, 400)

    def test_wrong_settings_leave_nothing_behind(self):
        plain = self.add_machine(forwarding=False)
        for config in ({'host': 'a b'}, {'ssh_port': 70000}, {'port_start': 9, 'port_end': 8}, {'via_node_id': 99},
                       {'via_node_id': plain}, {'skip_udp_probe': 1}, 'x'):
            with self.subTest(config=config):
                self.request('/api/admin/enrollments', {'forwarding_config': config}, 400)
        self.request('/api/admin/enrollments', {'access_mode': 'combined'}, 400)
        with self.app.connection() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM quick_enrollments').fetchone()[0], 0)

    def test_reinstalling_brings_forwarding_back_too(self):
        for forwarding in (True, False):
            nid = self.add_machine(forwarding=forwarding)
            issued = self.request(f'/api/admin/nodes/{nid}/enrollment', {})
            self.assertEqual(shlex.split(issued['command'])[-2:], [issued['token'], '--reinstall'])
            joined = self.join(issued['token'])
            self.assertEqual((joined['id'], 'forward_token' in joined), (nid, forwarding))

    def test_turning_it_on_later(self):
        nid = self.add_machine(forwarding=False)
        answer = self.request(f'/api/admin/nodes/{nid}/forwarding/enroll', {'forwarding_config': {'port_end': 30000}})
        self.assertEqual(shlex.split(answer['command']), [
            'curl', '-fsSL', f'{self.url}/forwarding.sh', '|', 'sh', '-s', '--', self.url, TICKET['token']])
        self.assertEqual(answer['expires_at'], TICKET['expires_at'])
        asked = self.fake.last('POST /api/enroll/tickets')
        self.assertEqual(asked.body, {'node_id': nid, **AUTO, 'port_end': 30000})
        self.assertEqual(asked.headers['X-Hop-Actor'], 'admin')
        self.request(f'/api/admin/nodes/{self.add_machine()}/forwarding/enroll', {}, 409)
        self.request('/api/admin/nodes/999/forwarding/enroll', {}, 404)
        self.assertIn('hop', self.request('/forwarding.sh'))
        self.assertIn('hop', self.request('/uninstall-forwarding.sh'))


class SshTests(HopWithEngine):
    def deploy(self, status=200, **body):
        return self.request('/api/admin/nodes/ssh-deploy', body, status)

    def names(self):
        with self.app.connection() as c:
            return dict(c.execute('SELECT id,name FROM nodes').fetchall())

    def test_a_new_machine(self):
        def install(asked):
            # The probe registers while the engine is still busy, and must not get a second ticket.
            token = shlex.split(asked.body['probe_command'])[-1]
            joined = self.request('/api/agent/enroll', {'token': token, 'hostname': 'box'})
            self.assertEqual(sorted(joined), ['id', 'token'])
            self.assertEqual(joined['id'], asked.body['id'])
            return 201, {'node': {}, 'probe': {'facts': {'Hostname': 'tokyo-1'}}, 'probe_installed': True}

        self.fake.answers['POST /api/nodes'] = install
        done = self.deploy(forwarding_config=SSH)
        self.assertEqual((done['ok'], done['probe_installed']), (True, True))
        self.assertEqual(self.names(), {done['node_id']: 'tokyo-1'})
        sent = self.fake.last('POST /api/nodes').body
        self.assertEqual((sent['host'], sent['ssh_port'], sent['auth_type'], sent['secret'], sent['install_agent']),
                         ('nat.example.test', 2222, 'password', SECRET, True))

    def test_a_failure_leaves_no_machine_and_tells_no_secret(self):
        self.fake.answers['POST /api/nodes'] = 502, {'error': f'login with {SECRET} failed'}
        answer = self.deploy(502, name='新机', forwarding_config=SSH)
        self.assertNotIn(SECRET, json.dumps(answer))
        self.assertIn('SSH 部署失败', answer['error'])
        self.assertEqual(self.names(), {})
        self.assertEqual(self.app.ssh_deployments, set())

        def probe_only(asked):
            self.request('/api/agent/enroll', {'token': shlex.split(asked.body['probe_command'])[-1], 'hostname': 'box'})
            return 502, {'error': '转发没装上'}

        self.fake.answers['POST /api/nodes'] = probe_only
        self.deploy(502, name='新机', forwarding_config=SSH)
        self.assertEqual(list(self.names().values()), ['新机'])

    def test_a_machine_that_is_monitored_already(self):
        nid = self.add_machine(forwarding=False, ip='203.0.113.7')
        self.fake.answers['POST /api/nodes'] = 201, {'node': {}, 'probe_installed': False, 'warning': f'注意 {SECRET}'}
        done = self.deploy(node_id=nid, forwarding_config={'secret': SECRET})
        self.assertEqual(done['node_id'], nid)
        self.assertEqual(done['warning'], '注意 [已隐藏]')
        sent = self.fake.last('POST /api/nodes').body
        self.assertEqual((sent['id'], sent['host'], sent['probe_command']), (nid, '203.0.113.7', ''))
        self.deploy(409, node_id=self.add_machine(), forwarding_config=SSH)
        self.deploy(404, node_id=999, forwarding_config=SSH)
        self.deploy(400, node_id=nid, forwarding_config={**SSH, 'secret': ' '})
        self.deploy(400, node_id='1', forwarding_config=SSH)

    def test_editing_the_connection(self):
        nid = self.add_machine()
        self.fake.answers[f'PUT /api/nodes/{nid}'] = {'id': nid}
        edit = {'name': '新名字', 'forwarding_config': {**SSH, 'secret': '', 'ipv6_entry': '2001:db8::5'}}
        self.assertEqual(self.request(f'/api/admin/nodes/{nid}/edit', edit), {'ok': True})
        sent = self.fake.last(f'PUT /api/nodes/{nid}').body
        self.assertEqual((sent['host'], sent['secret'], sent['ipv6_entry']), ('nat.example.test', '', '2001:db8::5'))
        self.assertNotIn('name', sent)
        self.fake.answers[f'PUT /api/nodes/{nid}'] = 502, {'error': f'{SECRET} 登录失败'}
        edit = {'name': '又一个', 'forwarding_config': SSH}
        self.assertEqual(self.request(f'/api/admin/nodes/{nid}/edit', edit)['forwarding_warning'], '[已隐藏] 登录失败')
        self.assertEqual(self.names()[nid], '又一个')
        self.request(f'/api/admin/nodes/{nid}/edit', {'name': 'x', 'forwarding_config': {'host': ''}}, 400)
        self.assertEqual(self.names()[nid], '又一个')


class MaintenanceTests(HopWithEngine):
    def test_what_the_admin_sees(self):
        jump = self.add_machine('跳板')
        nid = self.add_machine('落地', via_node_id=jump, udp_capable=1, skip_udp_probe=1)
        plain = self.add_machine('只监控', forwarding=False)
        with self.app.connection() as c:
            c.execute("INSERT INTO routes(id,name,target,protocol,created_at,updated_at) VALUES(1,'r','a:1','tcp','','')")
            c.executemany("INSERT INTO route_hops(route_id,hop_order,node_id,relay_port) VALUES(1,?,?,10000)", [(0, jump), (1, nid)])
        answer = self.request('/api/admin/nodes')
        self.assertEqual((answer['forwarding_enabled'], answer['forwarding_online']), (True, True))
        nodes = {node['id']: node for node in answer['nodes']}
        self.assertIsNone(nodes[plain]['forwarding'])
        shown = nodes[nid]['forwarding']
        self.assertEqual((shown['via_node_id'], shown['route_count'], shown['singbox_count']), (jump, 1, 0))
        self.assertEqual((shown['udp_capable'], shown['skip_udp_probe']), (True, True))
        self.assertEqual(shown['last_seen'], '2026-12-20T03:04:05Z')
        self.assertFalse({'auth_secret', 'host_key', 'secret'} & shown.keys())
        self.assertNotIn('forwarder', json.dumps(answer))

    def test_probe_and_repair(self):
        nid = self.add_machine()
        self.fake.answers |= {f'POST /api/nodes/{nid}/{part}': {'done': part} for part in ('probe', 'realm', 'agent')}
        self.assertEqual(self.request(f'/api/admin/nodes/{nid}/forwarding/probe', {}), {'ok': True, 'done': 'probe'})
        self.assertEqual(self.request(f'/api/admin/nodes/{nid}/forwarding/repair', {})['agent'], {'done': 'agent'})
        self.assertEqual(self.fake.calls(), [f'POST /api/nodes/{nid}/{part}' for part in ('probe', 'realm', 'agent')])
        self.request(f'/api/admin/nodes/{self.add_machine(forwarding=False)}/forwarding/probe', {}, 404)

    def test_deleting(self):
        def left():
            with self.app.connection() as c:
                return [r[0] for r in c.execute('SELECT id FROM nodes ORDER BY id')], c.execute(
                    'SELECT count(*) FROM forwarding_nodes').fetchone()[0]

        plain, nid = self.add_machine(forwarding=False), self.add_machine()
        path = f'/api/nodes/{nid}'
        self.request(f'/api/admin/nodes/{plain}/delete', {'confirm': True})
        self.assertEqual((self.fake.calls(), left()), ([], ([nid], 1)))
        self.request(f'/api/admin/nodes/{nid}/delete', {}, 400)

        self.fake.answers[f'DELETE {path}'] = 409, {'error': '有 1 条链路经过它', 'code': 'node_in_use'}
        self.assertEqual(self.request(f'/api/admin/nodes/{nid}/delete', {'confirm': True}, 409)['code'], 'node_in_use')
        self.fake.answers[f'DELETE {path}'] = 500, {'error': '写不进去'}
        self.assertIn('机器已保留', self.request(f'/api/admin/nodes/{nid}/delete', {'confirm': True}, 502)['error'])
        self.assertEqual(left(), ([nid], 1))

        # A machine that is gone for good only loses its records.
        self.fake.asked.clear()
        self.fake.answers[f'DELETE {path}'] = lambda asked: (
            {'ok': True} if asked.query else (409, {'error': '连不上', 'code': 'node_unreachable'}))
        self.request(f'/api/admin/nodes/{nid}/delete', {'confirm': True})
        self.assertEqual(self.fake.calls(), [f'DELETE {path}', f'DELETE {path}?force=1'])
        self.assertEqual(left(), ([], 0))

        for option in ({'cleanup_forwarding': False}, {'force_forwarding': True}):
            nid = self.add_machine()
            self.fake.asked.clear()
            self.fake.answers[f'DELETE /api/nodes/{nid}'] = 404, {'error': '没有'}
            self.request(f'/api/admin/nodes/{nid}/delete', {'confirm': True, **option})
            self.assertEqual(self.fake.calls(), [f'DELETE /api/nodes/{nid}?force=1'])
        self.assertEqual(left(), ([], 0))

    def test_deleting_with_forwarding_switched_off(self):
        jump = self.add_machine()
        nid = self.add_machine(via_node_id=jump)
        self.app.engine = Engine()
        self.assertEqual(self.request(f'/api/admin/nodes/{jump}/delete', {'confirm': True}, 409)['code'], 'node_in_use')
        self.request(f'/api/admin/nodes/{nid}/delete', {'confirm': True})
        self.request(f'/api/admin/nodes/{jump}/delete', {'confirm': True})
        with self.app.connection() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM forwarding_nodes').fetchone()[0], 0)

    def test_log_and_notifications(self):
        token = '123456789:' + 'A' * 35
        settings = {'settings': {'events': {}, 'telegram_control': False}, 'telegram_ready': False}
        self.fake.answers |= {'GET /api/audit': [{'id': 1, 'detail': f'x {token}'}], 'GET /api/alerts/settings': settings,
                              'PUT /api/alerts/settings': {'ok': True}, 'POST /api/alerts/test': {'ok': True}}
        self.assertNotIn(token, json.dumps(self.request('/api/admin/forwarding-audit')))
        self.assertEqual(self.request('/api/admin/forwarding-alerts'), settings)
        self.assertEqual(self.request('/api/admin/forwarding-alerts', {'daily_hour': 8}), settings)
        self.assertEqual(self.fake.last('PUT /api/alerts/settings').body, {'daily_hour': 8})
        self.assertEqual(self.request('/api/admin/forwarding-alerts/test', {}), {'ok': True})
        self.app.engine = Engine()
        self.request('/api/admin/forwarding-alerts', status=400)

    def test_landing_addresses_of_our_own_machines(self):
        asked = []
        self.app.geo_lookup_fn = lambda ip: asked.append(ip) or {'8.8.8.8': 'SG'}.get(ip, '')
        nid = self.add_machine('台湾', host='nat.example.test')
        other = self.add_machine('台湾二', forwarding=False, ip='1.1.1.1')
        with self.app.connection() as c:
            c.execute("UPDATE nodes SET geo_json=?, public_ipv6='2001:4860:4860::8888' WHERE id=?", ('{"country_code":"TW"}', other))
        hosts = ['1.1.1.1', '[2001:4860:4860:0:0:0:0:8888]', 'nat.example.test', '8.8.8.8', '10.0.0.5', '127.0.0.1']
        for _ in range(2):  # the second time from memory
            found = self.request('/api/admin/resolve-targets', {'hosts': hosts})['targets']
            self.assertEqual((found['1.1.1.1']['country_code'], found['1.1.1.1']['node_id']), ('TW', other))
            self.assertEqual(found['2001:4860:4860::8888']['node_id'], other)
            self.assertEqual(found['nat.example.test']['node_id'], nid)
            self.assertEqual(found['8.8.8.8'], {'country_code': 'SG'})
            self.assertFalse({'10.0.0.5', '127.0.0.1'} & found.keys())
        self.assertEqual(asked, ['8.8.8.8'])
        self.request('/api/admin/session/logout', {})
        self.request('/api/admin/resolve-targets', {'hosts': hosts}, 401)


class CommandLineTests(HopWithEngine):
    def cli(self, *args: str) -> dict:
        output = io.StringIO()
        with (patch.dict(os.environ, {'HOP_DB': str(self.app.db), 'HOP_PUBLIC_URL': self.url}),
              redirect_stdout(output), redirect_stderr(io.StringIO())):
            main(list(args))
        return json.loads(output.getvalue())

    def test_issue_enrollment(self):
        public = 'https://hop.example.com'
        before = int(time.time())
        result = self.cli('issue-enrollment', '--db', str(self.app.db), '--public-url', public + '/', '--name', 'AWS-SG',
                          '--provider', 'AWS', '--group', 'Asia', '--no-auto-publish', '--disable-tests', 'bgp, block,benchmark')
        token = shlex.split(result['command'])[-1]
        with self.app.connection() as c:
            row = c.execute('SELECT * FROM quick_enrollments').fetchone()
            event = c.execute("SELECT detail FROM audit_events WHERE action='enrollment'").fetchone()
        self.assertEqual(result, {'ok': True, 'command': build_monitor_install_shell(public, token),
                                  'expires_at': row['expires'], 'auto_publish': False})
        self.assertTrue(before <= row['expires'] - REGISTER_SECONDS <= int(time.time()))
        self.assertEqual((row['hash'], row['auto_publish']), (digest(token), 0))
        self.assertEqual(event[0], 'CLI 签发接入令牌')
        preset = json.loads(row['preset_json'])
        self.assertEqual((preset['name'], preset['provider'], preset['group_name']), ('AWS-SG', 'AWS', 'Asia'))
        for key in TEST_KEYS:
            self.assertIs(preset['tests_config'][key], key in ('cn', 'route'))

    def test_defaults_and_refusals(self):
        for args in (('--disable-tests', 'typo'), ('--public-url', 'http://example.test'), ('--group', 'g' * 81)):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.cli('issue-enrollment', *args)
        result = self.cli('issue-enrollment')
        self.assertIs(result['auto_publish'], True)
        self.assertIn(self.url + '/enroll.sh', result['command'])
        with self.app.connection() as c:
            row, = c.execute('SELECT auto_publish, preset_json FROM quick_enrollments')
        self.assertEqual(tuple(row), (1, None))


class BuiltPagesTests(unittest.TestCase):
    def test_with_and_without_a_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp)
            with patch.object(static_files, 'FORWARDING_DIST', dist):
                empty = static_files.load_static_files('https://hop.example.com', 'https://hop.example.com')
                self.assertNotIn('/telegram', empty.files)
                (dist / 'assets').mkdir()
                (dist / 'assets' / 'chart-1a2b.js').write_text('1')
                (dist / 'forwarding.js').write_text('export {}')
                (dist / 'telegram.html').write_text('<!doctype html>')
                built = static_files.load_static_files('https://hop.example.com', 'https://hop.example.com')
        version = built.versions['/forwarding/forwarding.js']
        self.assertIn(f'/forwarding/forwarding.js?v={version}"'.encode(), built.files['/admin'])
        self.assertNotIn(b'__HOP_', empty.files['/admin'])
        self.assertEqual(built.files['/telegram'], b'<!doctype html>')
        self.assertEqual(built.bundle['/forwarding/assets/chart-1a2b.js'][0], b'1')


class TelegramPageTests(HopWithEngine):
    def test_it_may_be_opened_inside_telegram(self):
        self.app.assets['/telegram'] = b'<!doctype html>'
        self.request('/api/admin/session/logout', {})
        self.assertEqual(self.request('/telegram'), '<!doctype html>')
        self.assertIn('frame-ancestors https://web.telegram.org https://*.telegram.org', self.headers['Content-Security-Policy'])
        self.assertTrue(self.headers['Content-Type'].startswith('text/html'))
        self.assertIsNone(self.headers['X-Frame-Options'])


if __name__ == '__main__':
    unittest.main()
