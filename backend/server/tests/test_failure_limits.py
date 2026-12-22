"""What happens to someone who keeps guessing the admin password or an MCP key."""
from __future__ import annotations

import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from hop import server

ORIGIN = 'https://admin.example.test'
PASSWORD = 'AdminTestPassword123!'
WRONG_KEY = 'pmcp_' + '0' * 43


class FailureLimitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(tmp := tempfile.TemporaryDirectory())
        self.srv = server.HopServer(
            ('127.0.0.1', 0), Path(tmp.name) / 'hop.sqlite3', None, 'https://hop.example.test',
            admin_url=ORIGIN, admin_password=PASSWORD, auto_seed_cn=False,
        )
        worker = threading.Thread(target=self.srv.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.alerts: list[dict] = []
        self.srv.alert_dispatcher.enqueue = lambda **alert: self.alerts.append(alert)
        self.skipped = 0.0
        real_clock = time.monotonic
        self.enterContext(mock.patch.object(time, 'monotonic', lambda: real_clock() + self.skipped))

    def request(self, method: str, path: str, body: object = None, **headers: str) -> tuple[int, dict, http.client.HTTPMessage]:
        connection = http.client.HTTPConnection('127.0.0.1', self.srv.server_port, timeout=15)
        self.addCleanup(connection.close)
        raw = None if body is None else json.dumps(body)
        connection.request(method, path, raw, {
            'Host': 'admin.example.test', 'Content-Type': 'application/json',
            **{name.replace('_', '-'): value for name, value in headers.items()}})
        answer = connection.getresponse()
        text = answer.read()
        return answer.status, json.loads(text) if text else {}, answer.headers

    def sign_in(self, ip: str, password: object = 'wrong', username: object = 'admin') -> tuple[int, str]:
        code, answer, _ = self.request('POST', '/api/admin/session', {'username': username, 'password': password},
                                       Origin=ORIGIN, X_Real_IP=ip)
        return code, answer.get('error', '')

    def ping(self, ip: str, key: str = WRONG_KEY) -> tuple[int, str, str | None]:
        code, answer, headers = self.request('POST', '/api/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'},
                                             Authorization=f'Bearer {key}', X_Real_IP=ip)
        return code, answer.get('error', {}).get('message', ''), headers['Retry-After']

    def new_key(self) -> tuple[int, str, dict[str, str]]:
        _, _, headers = self.request('POST', '/api/admin/session', {'username': 'admin', 'password': PASSWORD}, Origin=ORIGIN)
        admin = {'Origin': ORIGIN, 'Cookie': headers['Set-Cookie'].split(';')[0]}
        _, answer, _ = self.request('POST', '/api/admin/mcp/tokens', {'name': 'key'}, **admin)
        return answer['item']['id'], answer['token'], admin

    def log(self, action: str) -> list[tuple]:
        with self.srv.connection() as c:
            return [tuple(row) for row in c.execute(
                'SELECT node_id, target_name, detail FROM audit_events WHERE action=? ORDER BY id', (action,))]

    def test_ten_wrong_passwords_close_the_door_for_one_address(self) -> None:
        for _ in range(10):
            self.assertEqual(self.sign_in('203.0.113.7'), (401, '账号或密码错误'))
        code, text = self.sign_in('203.0.113.7', PASSWORD)
        self.assertEqual(code, 429)
        self.assertRegex(text, r'^尝试次数过多，请 2\d\d 秒后再试$')
        self.assertEqual(self.sign_in('203.0.113.8', PASSWORD)[0], 200)
        self.skipped = 301
        self.assertEqual(self.sign_in('203.0.113.7', PASSWORD)[0], 200)

    def test_signing_in_forgets_earlier_wrong_passwords(self) -> None:
        for _ in range(2):
            for _ in range(9):
                self.assertEqual(self.sign_in('203.0.113.7')[0], 401)
            self.assertEqual(self.sign_in('203.0.113.7', PASSWORD)[0], 200)

    def test_thirty_wrong_passwords_from_anywhere_close_the_door_for_all(self) -> None:
        for number in range(30):
            self.assertEqual(self.sign_in(f'198.51.100.{number + 1}')[0], 401)
        self.assertEqual(self.sign_in('203.0.113.7', PASSWORD), (429, '系统登录保护已触发，请 60 秒后再试'))
        self.skipped = 270
        code, text = self.sign_in('203.0.113.7', PASSWORD)
        self.assertEqual(code, 429)
        self.assertRegex(text, r'请 [12]\d 秒后再试$')
        self.skipped = 301
        self.assertEqual(self.sign_in('203.0.113.7', PASSWORD)[0], 200)

    def test_wrong_passwords_are_logged_and_reported_now_and_then(self) -> None:
        self.assertEqual(self.sign_in('203.0.113.7', None, None), (401, '请输入账号和密码'))
        for _ in range(9):
            self.sign_in('203.0.113.7', username='root')
        self.sign_in('203.0.113.7', username='root')
        self.assertEqual(self.log('login_failed'), [
            (None, 'admin', '来源 IP 203.0.113.7 · 近 5 分钟失败 1 次'),
            (None, 'root', '来源 IP 203.0.113.7 · 近 5 分钟失败 5 次'),
            (None, 'root', '来源 IP 203.0.113.7 · 近 5 分钟失败 10 次'),
        ])
        self.assertEqual(self.alerts, [{
            'event_type': 'admin_login_bruteforce', 'rule_key': '', 'node_id': None, 'node_name': '',
            'title': '⚠️ 管理后台连续登录失败告警',
            'lines': [
                '来源地址：203.0.113.7',
                '尝试账号：root',
                '失败统计：该 IP 近 5 分钟连续失败 5 次（全局累计 5 次）',
                '系统已自动启用限流防爆破保护。若非本人操作，请检查管理端口访问情况。',
            ],
            'extra': {'ip': '203.0.113.7', 'ip_failures': 5, 'global_failures': 5},
        }])

    def test_password_alerts_pause_for_a_quarter_of_an_hour(self) -> None:
        for number in range(13):
            self.sign_in(f'198.51.100.{number + 1}', username='')
        self.assertEqual([alert['extra']['global_failures'] for alert in self.alerts], [12])
        self.assertEqual(self.alerts[0]['lines'][1], '尝试账号：未填写')
        for minutes, expected in ((14, 1), (16, 2)):
            self.skipped = minutes * 60
            for _ in range(5):
                self.sign_in(f'203.0.113.{minutes}')
            self.assertEqual(len(self.alerts), expected)

    def test_fifteen_wrong_keys_close_the_mcp_address_for_one_address(self) -> None:
        _, key, _ = self.new_key()
        for _ in range(15):
            self.assertEqual(self.ping('203.0.113.7'), (401, 'MCP 密钥无效或已停用', None))
        code, text, wait = self.ping('203.0.113.7', key)
        self.assertEqual(code, 429)
        self.assertEqual(text, f'MCP 鉴权失败次数过多，请 {wait} 秒后再试')
        self.assertIn(int(wait), range(280, 301))
        self.assertEqual(self.ping('203.0.113.8', key)[0], 200)
        self.assertEqual(self.sign_in('203.0.113.7', PASSWORD)[0], 200, 'keys and passwords are counted apart')
        self.skipped = 301
        self.assertEqual(self.ping('203.0.113.7', key)[0], 200)

    def test_sixty_wrong_keys_from_anywhere_close_the_mcp_address_for_all(self) -> None:
        _, key, _ = self.new_key()
        for number in range(60):
            self.assertEqual(self.ping(f'198.51.100.{number + 1}')[0], 401)
        self.assertEqual(self.ping('203.0.113.7', key), (429, 'MCP 全局防爆破保护已触发，请 60 秒后再试', '60'))

    def test_a_working_key_forgets_wrong_ones_and_a_missing_key_does_not_count(self) -> None:
        _, key, _ = self.new_key()
        for _ in range(2):
            for _ in range(14):
                self.assertEqual(self.ping('203.0.113.7')[0], 401)
            self.assertEqual(self.ping('203.0.113.7', key)[0], 200)
        for _ in range(20):
            code, answer, headers = self.request('POST', '/api/mcp', {}, X_Real_IP='203.0.113.9')
            self.assertEqual((code, answer['error']['message']), (401, '缺少 Authorization: Bearer pmcp_... 凭据'))
            self.assertEqual(headers['WWW-Authenticate'], 'Bearer realm="hop-mcp"')

    def test_wrong_keys_are_logged_and_reported_now_and_then(self) -> None:
        for _ in range(16):
            self.ping('203.0.113.7')
        self.assertEqual(self.log('mcp_auth_failed'), [
            (None, 'MCP 接口', f'来源 IP 203.0.113.7 · 近 5 分钟鉴权失败 {count} 次') for count in (1, 5, 15)
        ])
        self.assertEqual(self.alerts, [{
            'event_type': 'mcp_auth_bruteforce', 'rule_key': '', 'node_id': None, 'node_name': '',
            'title': '⚠️ MCP 接口连续鉴权失败告警',
            'lines': [
                '来源地址：203.0.113.7',
                '失败统计：该 IP 近 5 分钟连续失败 8 次（全局累计 8 次）',
                '系统已自动启用 MCP 独立防爆破限流保护。若非本人配置调试，请检查管理台「个人中心 → MCP 接入」密钥状态。',
            ],
            'extra': {'ip': '203.0.113.7', 'ip_failures': 8, 'global_failures': 8},
        }])

    def test_a_switched_off_key_counts_as_wrong(self) -> None:
        number, key, admin = self.new_key()
        self.request('POST', f'/api/admin/mcp/tokens/{number}/update', {'enabled': False}, **admin)
        self.assertEqual(self.ping('203.0.113.7', key), (401, 'MCP 密钥无效或已停用', None))
        self.assertEqual(len(self.log('mcp_auth_failed')), 1)

    def test_what_a_key_may_be(self) -> None:
        number, key, admin = self.new_key()

        def save(path: str, body: object) -> tuple[int, object]:
            code, answer, _ = self.request('POST', f'/api/admin/mcp/tokens{path}', body, **admin)
            return code, answer.get('error') or {k: answer['item'][k] for k in ('name', 'scope', 'allow_ssh', 'enabled')}

        plain = {'name': 'a', 'scope': 'read', 'allow_ssh': False, 'enabled': True}
        self.assertEqual(save('', {'name': ' a\n', 'enabled': False}), (201, plain))
        for body, error in (
            ({}, '密钥名称格式错误'), ({'name': 5}, '密钥名称格式错误'), ({'name': ' '}, '密钥名称长度须为 1–64 个字符'),
            ({'name': 'x' * 65}, '密钥名称长度须为 1–64 个字符'),
            ({'name': 'x', 'scope': 'admin'}, '权限范围仅支持 read（只读监控）或 write（读写编排）'),
            ({'name': 'x', 'allow_ssh': 1}, 'allow_ssh 须为布尔值'),
        ):
            self.assertEqual(save('', body), (400, error))
        for body, error in (
            ({'name': None}, '密钥名称格式错误'), ({'scope': None}, '权限范围仅支持 read 或 write'),
            ({'allow_ssh': 'true'}, 'allow_ssh 须为布尔值'), ({'enabled': 0}, 'enabled 须为布尔值'),
        ):
            self.assertEqual(save(f'/{number}/update', body), (400, error))
        self.assertEqual(save(f'/{number}/update', {}), (200, {**plain, 'name': 'key'}))
        self.assertEqual(save('/999/update', {'name': 5}), (404, 'MCP 密钥不存在'))

        sessions = self.srv.mcp_runtime.session_store

        def session_after(change: dict) -> bool:
            save(f'/{number}/update', {'scope': 'write', 'allow_ssh': True, 'enabled': True})
            _, _, headers = self.request('POST', '/api/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'},
                                         Authorization=f'Bearer {key}')
            save(f'/{number}/update', change)
            return sessions.get(headers['Mcp-Session-Id']) is not None

        self.assertTrue(session_after({'name': 'other'}))
        for lost in ({'scope': 'read'}, {'allow_ssh': False}, {'enabled': False}):
            self.assertFalse(session_after(lost), lost)

        code, answer, _ = self.request('POST', f'/api/admin/mcp/tokens/{number}/delete', **admin)
        self.assertEqual((code, answer), (200, {'ok': True, 'deleted_id': number}))
        self.assertEqual(self.ping('203.0.113.7', key)[0], 401)

    def test_rights_taken_away_during_a_request_no_longer_count(self) -> None:
        number, key, admin = self.new_key()
        change = f'/api/admin/mcp/tokens/{number}/update'
        limiter = self.srv.mcp_runtime.rate_limiter

        def call(tool: str, args: dict, lost: str) -> tuple[bool, str, str]:
            self.request('POST', change, {'scope': 'write', 'allow_ssh': True, 'enabled': True}, **admin)

            def take_away(_ip: str) -> None:
                with self.srv.connection() as c:
                    c.execute(f'UPDATE mcp_tokens SET {lost} WHERE id=?', (number,))

            # The key has just been accepted when its address is cleared.
            with mock.patch.object(limiter, 'clear_ip', take_away):
                _, answer, _ = self.request(
                    'POST', '/api/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                         'params': {'name': tool, 'arguments': args}}, Authorization=f'Bearer {key}')
            result = answer['result']
            return result['isError'], result['structuredContent'].get('code', ''), result['structuredContent'].get('error', '')

        create = ('hop_node_manage', {'action': 'create', 'name': 'never'})
        self.assertEqual(call('hop_cluster_overview', {}, 'enabled=0'), (True, 'token_revoked', '当前 MCP 密钥已被停用或吊销'))
        self.assertEqual(call(*create, "scope='read'"), (
            True, 'permission_denied', '当前密钥「key」为只读权限（scope=read），禁止调用写编排工具 hop_node_manage'))
        self.assertEqual(call('hop_ssh_exec', {'node_id': 1, 'command': 'id'}, 'allow_ssh=0'), (
            True, 'ssh_permission_denied',
            '当前密钥「key」未开启「允许节点 SSH」开关（allow_ssh=false），禁止执行远程节点命令'))
        with self.srv.connection() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM nodes').fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT call_count FROM mcp_tokens').fetchone()[0], 0)
        self.assertEqual(call(*create, 'name=name'), (False, '', ''))

    def test_who_may_download_the_stdio_script(self) -> None:
        number, key, admin = self.new_key()
        path = '/api/admin/mcp/stdio.py'

        def ask(method: str, **headers: str) -> tuple[int, str]:
            connection = http.client.HTTPConnection('127.0.0.1', self.srv.server_port, timeout=15)
            self.addCleanup(connection.close)
            connection.request(method, path, headers={'Host': 'admin.example.test', **headers})
            answer = connection.getresponse()
            return answer.status, answer.read().decode()

        for allowed in ({'Cookie': admin['Cookie']}, {'Authorization': f'Bearer {key}'}):
            code, script = ask('GET', **allowed)
            self.assertEqual((code, script[:22]), (200, '#!/usr/bin/env python3'))
            self.assertEqual(ask('HEAD', **allowed), (200, ''))
        self.assertEqual(ask('GET'), (401, '{"error":"请先登录管理台或提供有效的 Bearer pmcp_... 密钥"}'))
        self.assertEqual(ask('GET', Cookie='hop_admin=' + 'x' * 43)[0], 401)
        self.assertEqual(ask('GET', Cookie=admin['Cookie'], Authorization='Bearer nope'), (401, '{"error":"MCP 密钥无效或已停用"}'))
        self.assertEqual(ask('POST', Cookie=admin['Cookie'])[0], 405)


if __name__ == '__main__':
    unittest.main()
