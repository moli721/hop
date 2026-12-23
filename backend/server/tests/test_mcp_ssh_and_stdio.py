"""Unit and integration tests for hop.mcp.ssh and hop.mcp.stdio."""
from __future__ import annotations

from contextlib import redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any
import unittest
from unittest.mock import patch

from fake_engine import FakeEngine
from hop.mcp import ssh as mcp_ssh
from hop.mcp import stdio as mcp_stdio


class TestSshCommandGuardrail(unittest.TestCase):
    """Verify high-risk command interception and zero false-positives on diagnostics."""

    def test_blocks_destructive_commands(self) -> None:
        blocked_cases = [
            'rm -rf /',
            'rm -rf /*',
            'sudo rm -fr /etc',
            '/bin/rm --no-preserve-root -rf /',
            'rm -rf /var/lib/hop',
            'rm -rf ~',
            'rm -rf $HOME/*',
            'find / -name "*.tmp" -delete',
            'mkfs.ext4 /dev/vda1',
            'sudo /sbin/mkfs -t xfs /dev/sdb',
            'wipefs -a /dev/sda',
            'shred -n 1 /dev/nvme0n1',
            'fdisk /dev/sda',
            'parted /dev/vda mklabel gpt',
            'dd if=/dev/zero of=/dev/sda bs=1M count=10',
            'echo boom > /dev/vda',
            'reboot',
            'sudo /sbin/poweroff',
            'shutdown -h now',
            'halt -f',
            'init 0',
            'telinit 6',
            'systemctl reboot',
            'systemctl emergency',
            'busybox reboot',
            'time -p reboot',
            '/usr/bin/time -o /tmp/t -f %e reboot',
            'setsid -f reboot',
            'nohup setsid --fork poweroff',
            'sh -c "reboot"',
            "sudo bash -c 'rm -rf /'",
            'echo $(poweroff)',
            'echo b > /proc/sysrq-trigger',
            ':(){ :|:& };:',
            'kill -9 -1',
            'kill -KILL 1',
            'pkill sshd',
            'killall hop-agent',
            'killall hop-forwarder-agent',
            'systemctl stop sshd',
            'systemctl disable ssh.service',
            'systemctl mask hop-agent',
            'systemctl stop hop-forwarder-agent',
            'service sshd stop',
            'passwd root',
            'echo "root:123456" | chpasswd',
            'rm -f ~/.ssh/authorized_keys',
            '> /root/.ssh/authorized_keys',
            'echo "bad" >> ~/.ssh/authorized_keys',
            "sed -i 's/PermitRootLogin.*/PermitRootLogin no/' /etc/ssh/sshd_config",
            'chmod 000 /etc/shadow',
            'tee /etc/sudoers',
            'chmod -R 000 /',
            'iptables -P INPUT DROP',
            'iptables -F',
            'nft flush ruleset',
            'ip link set eth0 down',
        ]
        for cmd in blocked_cases:
            with self.subTest(cmd=cmd):
                reason = mcp_ssh.check_ssh_command_guardrail(cmd)
                self.assertIsNotNone(reason, f'Expected command to be blocked: {cmd}')
                self.assertIn('高危命令拦截', str(reason))

    def test_allows_safe_diagnostic_and_ops_commands(self) -> None:
        safe_cases = [
            'last reboot',
            'last -n 10 shutdown reboot',
            'grep shutdown /var/log/syslog 2>/dev/null || true',
            'cat /etc/passwd',
            'head -n 5 /etc/passwd',
            'cat ~/.ssh/authorized_keys 2>/dev/null',
            'ls -la /root/.ssh/authorized_keys',
            'stat /etc/shadow',
            "grep -v '^#' /etc/sudoers",
            'systemctl status',
            'systemctl status sshd hop-agent',
            'systemctl restart realm',
            'systemctl restart hop-forwarder-relay@hk-line.service',
            'systemctl list-units --type=service --state=running',
            'journalctl -u sing-box -n 100 --no-pager',
            'ss -tulnp',
            'ip addr show',
            'ip -6 route show',
            'ip link show eth0',
            'curl -fsSI https://example.test',
            'ping -c 4 -W 2 203.0.113.1',
            'mtr -rwc 5 203.0.113.1',
            'docker ps -a && docker stats --no-stream',
            'iptables -L -n -v && iptables -t nat -S',
            'nft list ruleset',
            'ufw status verbose',
            'fdisk -l',
            'lsblk -f && df -h && free -m && uptime',
            'dd if=/dev/zero of=/dev/null bs=1M count=32',
            'rm -f /tmp/hop-diag-check.tmp',
            'command -v reboot && which shutdown',
            'time -p uptime',
            '/usr/bin/time -o reboot uptime',
            'setsid -f uptime',
        ]
        for cmd in safe_cases:
            with self.subTest(cmd=cmd):
                self.assertIsNone(
                    mcp_ssh.check_ssh_command_guardrail(cmd),
                    f'Safe command was falsely blocked: {cmd}',
                )


class ExecuteOnNodeTests(unittest.TestCase):
    """What becomes of a command and of the engine's answer to it."""

    def setUp(self) -> None:
        self.fake = FakeEngine()
        self.addCleanup(self.fake.close)

    def run_command(self, command: str = 'uptime', node_id: int = 3, **options: Any) -> dict[str, Any]:
        return mcp_ssh.execute_node_ssh(self.fake.engine, node_id=node_id, node_name='东京', actor='mcp:排障', command=command, **options)

    def answer(self, **answer: Any) -> None:
        self.fake.answers['POST /api/nodes/3/exec'] = {
            'exit_code': 0, 'output': '', 'truncated': False, 'timed_out': False, 'error': '', **answer}

    def test_output_and_exit_code(self) -> None:
        self.answer(exit_code=7, output='\x1b[31mred\x1b[0m\r\n\x1b]0;title\x07end', truncated=True)
        result = self.run_command('ls -l', timeout_sec=9, max_output_bytes=2048)
        self.assertGreaterEqual(result.pop('duration_ms'), 0)
        self.assertEqual(result, {'ok': True, 'blocked': False, 'error': '', 'exit_code': 7, 'output': 'red\nend', 'truncated': True})
        asked = self.fake.last('POST /api/nodes/3/exec')
        self.assertEqual(asked.body, {'command': 'ls -l', 'timeout_sec': 9, 'max_output_bytes': 2048})
        self.assertEqual(asked.headers['X-Hop-Actor'].encode('latin-1').decode(), 'mcp:排障')

    def test_commands_that_did_not_end_well(self) -> None:
        self.answer(exit_code=None, output='half', timed_out=True)
        result = self.run_command('sleep 60', timeout_sec=3)
        self.assertEqual((result['ok'], result['exit_code'], result['output']), (False, None, 'half'))
        self.assertIn('超时（超过 3 秒）', result['error'])
        self.answer(exit_code=None, error='连接节点失败：connection refused')
        result = self.run_command()
        self.assertIn('连接节点失败', result['error'])
        self.assertFalse(result['blocked'])
        self.fake.answers['POST /api/nodes/3/exec'] = 409, {'error': '连不上这台机器'}
        result = self.run_command()
        self.assertEqual((result['ok'], result['exit_code']), (False, None))
        self.assertIn('连不上这台机器', result['error'])

    def test_refused_before_the_machine_hears_of_it(self) -> None:
        result = self.run_command('sudo reboot')
        self.assertEqual((result['ok'], result['blocked']), (False, True))
        result = self.run_command('echo ' + 'a' * 17000)
        self.assertEqual((result['ok'], result['blocked']), (False, False))
        self.assertIn('16384', result['error'])
        self.assertIn('UTF-8', self.run_command('echo \ud800')['error'])
        self.assertEqual(self.fake.calls(), [])

    def test_two_at_once_on_a_machine(self) -> None:
        release, busy = threading.Event(), threading.Semaphore(0)

        def slow(_asked: Any) -> dict[str, Any]:
            busy.release()
            release.wait(5)
            return {'exit_code': 0, 'output': ''}

        self.fake.answers |= {'POST /api/nodes/3/exec': slow, 'POST /api/nodes/4/exec': {'exit_code': 0, 'output': ''}}
        results: list[dict[str, Any]] = []
        running = [threading.Thread(target=lambda: results.append(self.run_command())) for _ in range(2)]
        for thread in running:
            thread.start()
            self.assertTrue(busy.acquire(timeout=5))
        with patch.object(mcp_ssh, 'SEM_ACQUIRE_TIMEOUT', 0.05):
            self.assertIn('单节点上限 2', self.run_command()['error'])
            self.assertTrue(self.run_command(node_id=4)['ok'])
        release.set()
        for thread in running:
            thread.join(5)
        self.assertEqual([r['ok'] for r in results], [True, True])
        self.assertTrue(self.run_command()['ok'])


class _MockMcpHttpServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int] = ('127.0.0.1', 0)) -> None:
        self.requests: list[tuple[str, dict[str, str], bytes]] = []
        self.delete_called = threading.Event()
        super().__init__(address, _MockMcpHttpHandler)


class _MockMcpHttpHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt: str, *args: object) -> None:
        """Silence noisy HTTP test logs."""

    def do_POST(self) -> None:
        srv: _MockMcpHttpServer = self.server  # type: ignore[assignment]
        length = int(self.headers.get('Content-Length') or '0')
        raw = self.rfile.read(length) if length > 0 else b''
        hdr_copy = {k.lower(): v for k, v in self.headers.items()}
        srv.requests.append(('POST', hdr_copy, raw))

        msg = json.loads(raw.decode('utf-8'))
        method = msg.get('method') if isinstance(msg, dict) else ''

        if method == 'initialize':
            # Return multi-line pretty JSON to verify stdio bridge compacts it to single-line LF!
            pretty = json.dumps(
                {
                    'jsonrpc': '2.0',
                    'id': msg['id'],
                    'result': {
                        'protocolVersion': '2025-06-18',
                        'serverInfo': {'name': 'hop', 'version': '2.2.0'},
                        'capabilities': {'tools': {'listChanged': False}},
                    },
                },
                indent=2,
            ).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Mcp-Session-Id', 'sess_hop_test_12345')
            self.send_header('Content-Length', str(len(pretty)))
            self.end_headers()
            self.wfile.write(pretty)
            return

        if method == 'notifications/initialized':
            self.send_response(202)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return

        if method == 'notifications/fail_500':
            err = b'{"error":"internal failure with token pmcp_secret_unit_test_token_999999"}'
            self.send_response(500)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(err)))
            self.end_headers()
            self.wfile.write(err)
            return

        if method == 'tools/fail_401':
            err = b'{"error":"invalid token pmcp_secret_unit_test_token_999999"}'
            self.send_response(401)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(err)))
            self.end_headers()
            self.wfile.write(err)
            return

        if method == 'tools/streamed':
            events = f'event: message\ndata: {{"jsonrpc":"2.0",\ndata: "id":{msg["id"]},"result":{{}}}}\n\n: ping\n\n'.encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(events)))
            self.end_headers()
            self.wfile.write(events)
            return

        out = json.dumps(
            {
                'jsonrpc': '2.0',
                'id': msg.get('id'),
                'result': {'tools': [{'name': 'hop_cluster_overview'}]},
            },
            ensure_ascii=False,
        ).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_DELETE(self) -> None:
        srv: _MockMcpHttpServer = self.server  # type: ignore[assignment]
        hdr_copy = {k.lower(): v for k, v in self.headers.items()}
        srv.requests.append(('DELETE', hdr_copy, b''))
        srv.delete_called.set()
        self.send_response(204)
        self.send_header('Content-Length', '0')
        self.end_headers()


class TestHopMcpStdioBridge(unittest.TestCase):
    """Subprocess end-to-end tests of mcp_stdio.py binary UTF-8 line protocol."""

    def setUp(self) -> None:
        self.http_srv = _MockMcpHttpServer()
        self.thread = threading.Thread(target=self.http_srv.serve_forever, args=(0.01,), daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.http_srv.server_port}/api/admin/mcp'
        self.secret_tok = 'pmcp_secret_unit_test_token_999999'

    def tearDown(self) -> None:
        self.http_srv.shutdown()
        self.http_srv.server_close()

    def test_hop_goes_away_and_comes_back(self) -> None:
        bridge = mcp_stdio.StdioMcpBridge(self.url, self.secret_tok, timeout=5, no_proxy=True, insecure=False)
        ask = b'{"jsonrpc":"2.0","id":%d,"method":"tools/list"}\n'
        with redirect_stderr(io.StringIO()):
            bridge.handle_line(b'{"jsonrpc":"2.0","id":1,"method":"initialize"}')
            self.http_srv.shutdown()
            self.http_srv.server_close()
            refused = bridge.handle_line(ask % 2)
            silent = bridge.handle_line(b'{"jsonrpc":"2.0","method":"notifications/initialized"}')
            address = self.http_srv.server_address
            self.http_srv = _MockMcpHttpServer(address)
            threading.Thread(target=self.http_srv.serve_forever, daemon=True).start()
            answered = bridge.handle_line(ask % 3)
        self.assertEqual((refused[0]['id'], refused[0]['error']['code']), (2, -32000))
        self.assertIn('连接远端 MCP 服务失败', refused[0]['error']['message'])
        self.assertEqual(silent, [])
        self.assertEqual(answered[0]['id'], 3)
        self.assertIn('result', answered[0])
        self.assertEqual(self.http_srv.requests[0][1]['mcp-session-id'], 'sess_hop_test_12345')

    def test_an_answer_wrapped_in_an_event_stream(self) -> None:
        bridge = mcp_stdio.StdioMcpBridge(self.url, self.secret_tok, timeout=5, no_proxy=True, insecure=False)
        self.assertEqual(
            bridge.handle_line(b'{"jsonrpc":"2.0","id":4,"method":"tools/streamed"}'),
            [{'jsonrpc': '2.0', 'id': 4, 'result': {}}])

    def test_stdio_subprocess_session_notifications_errors_redaction_and_eof_delete(self) -> None:
        env = dict(os.environ)
        env['HOP_MCP_URL'] = self.url
        env['HOP_MCP_TOKEN'] = self.secret_tok
        env['HOP_MCP_NO_PROXY'] = '1'

        proc = subprocess.Popen(
            [sys.executable, '-B', mcp_stdio.__file__],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

        try:
            # 1. initialize -> must compact multi-line HTTP JSON into single-line LF without \r\n
            init_req = b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}\n'
            proc.stdin.write(init_req)
            proc.stdin.flush()

            line1 = proc.stdout.readline()
            self.assertTrue(line1.endswith(b'\n'))
            self.assertFalse(line1.endswith(b'\r\n'))
            self.assertNotIn(b'\n', line1[:-1])
            parsed1 = json.loads(line1.decode('utf-8'))
            self.assertEqual(parsed1['id'], 1)
            self.assertEqual(parsed1['result']['serverInfo']['version'], '2.2.0')

            # 2. notifications/initialized (202) + notifications/fail_500 (500) + tools/list (200)
            # Neither notification may emit any line or blank line to stdout!
            proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
            proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/fail_500"}\n')
            proc.stdin.write(b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n')
            proc.stdin.flush()

            line2 = proc.stdout.readline()
            parsed2 = json.loads(line2.decode('utf-8'))
            self.assertEqual(parsed2['id'], 2)
            self.assertEqual(parsed2['result']['tools'][0]['name'], 'hop_cluster_overview')

            # 3. Request encountering HTTP 401 -> must synthesize single-line JSON-RPC error with redacted token
            proc.stdin.write(b'{"jsonrpc":"2.0","id":99,"method":"tools/fail_401"}\n')
            proc.stdin.flush()

            line3 = proc.stdout.readline()
            self.assertFalse(line3.endswith(b'\r\n'))
            parsed3 = json.loads(line3.decode('utf-8'))
            self.assertEqual(parsed3['id'], 99)
            self.assertIn('error', parsed3)
            self.assertNotIn(self.secret_tok, line3.decode('utf-8'))

            # 4. Close stdin -> bridge must send DELETE with Mcp-Session-Id and exit 0
            proc.stdin.close()
            rc = proc.wait(timeout=5.0)
            stderr_text = proc.stderr.read().decode('utf-8', errors='replace')
            proc.stdout.close()
            proc.stderr.close()

            self.assertEqual(rc, 0)
            self.assertNotIn(self.secret_tok, stderr_text)
            self.assertIn('REDACTED', stderr_text)
            self.assertTrue(self.http_srv.delete_called.wait(timeout=2.0))

            # Verify Mcp-Session-Id was propagated on post-initialize calls and DELETE
            self.assertEqual(self.http_srv.requests[1][1].get('mcp-session-id'), 'sess_hop_test_12345')
            self.assertEqual(self.http_srv.requests[-1][0], 'DELETE')
            self.assertEqual(self.http_srv.requests[-1][1].get('mcp-session-id'), 'sess_hop_test_12345')
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_owned_files_use_pure_lf_line_endings(self) -> None:
        for fname in (mcp_ssh.__file__, mcp_stdio.__file__, __file__):
            raw = Path(fname).read_bytes()
            self.assertNotIn(b'\r', raw, f'{fname} must use pure LF (\\n) line endings')


if __name__ == '__main__':
    unittest.main()
