"""Unit and integration tests for hop.mcp.ssh and hop.mcp.stdio."""
from __future__ import annotations

import base64
from contextlib import closing, redirect_stderr
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import unittest

from hop.forwarding.bridge import ForwarderBridgeClient
from hop.mcp import ssh as mcp_ssh
from hop.mcp import stdio as mcp_stdio

BRIDGE_SECRET = 'test-mcp-ssh-bridge-secret-0123456789abcdef'


def _ws_encode_server_frame(opcode: int, payload: bytes, *, fin: bool = True) -> bytes:
    """Encode an unmasked server -> client RFC 6455 frame."""
    first = (0x80 if fin else 0x00) | (opcode & 0x0F)
    length = len(payload)
    if length < 126:
        head = struct.pack('!BB', first, length)
    elif length < 65536:
        head = struct.pack('!BBH', first, 126, length)
    else:
        head = struct.pack('!BBQ', first, 127, length)
    return head + payload


def _ws_read_client_frame(sock: socket.socket) -> tuple[int, bool, bytes] | None:
    """Read and unmask one client -> server RFC 6455 frame, returning (opcode, masked, payload)."""
    def read_exact(n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise EOFError
            buf.extend(chunk)
        return bytes(buf)

    try:
        head = read_exact(2)
    except (EOFError, OSError):
        return None
    b0, b1 = head[0], head[1]
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    if length == 126:
        (length,) = struct.unpack('!H', read_exact(2))
    elif length == 127:
        (length,) = struct.unpack('!Q', read_exact(8))
    mask_key = read_exact(4) if masked else b''
    payload = read_exact(length) if length > 0 else b''
    if masked and payload:
        payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    return opcode, masked, payload


class _MockForwarderServer(ThreadingHTTPServer):
    """Loopback mock of the forwarder's HMAC bridge, SQLite sessions table, and WebSSH PTY."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, fwd_db_path: Path | None) -> None:
        self.fwd_db_path = fwd_db_path
        self.lock = threading.Lock()
        self.issued_tokens: list[str] = []
        self.revoked_tokens: list[str] = []
        self.received_resizes: list[dict[str, int]] = []
        self.received_ctrl_c = threading.Event()
        self.pong_payloads: list[bytes] = []
        self.mode = 'normal'
        self.custom_output = b'hello from node\r\n'
        self.custom_exit_code = 0
        self.fragment_frames = False
        self.send_ping_first = False
        self.fail_reason = '连接节点失败：dial tcp 203.0.113.10:22: connection refused'

        if self.fwd_db_path is not None:
            self.fwd_db_path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(str(self.fwd_db_path), isolation_level=None)) as c:
                c.execute('PRAGMA journal_mode=WAL')
                c.execute(
                    'CREATE TABLE sessions ('
                    'token TEXT PRIMARY KEY, '
                    'user_id INTEGER NOT NULL, '
                    'expires_at DATETIME NOT NULL, '
                    'created_at DATETIME NOT NULL, '
                    'console_unlocked_at DATETIME'
                    ')'
                )

        super().__init__(('127.0.0.1', 0), _MockForwarderHandler)


class _MockForwarderHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt: str, *args: object) -> None:
        """Silence noisy HTTP test logs."""

    def _reply_json(self, code: int, obj: dict[str, Any]) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:
        srv: _MockForwarderServer = self.server  # type: ignore[assignment]
        length = int(self.headers.get('Content-Length') or '0')
        body = self.rfile.read(length) if length > 0 else b''

        if self.path == '/api/internal/sso/issue':
            tok = f'sso_tok_{len(srv.issued_tokens) + 1}_{int(time.time() * 1000)}'
            with srv.lock:
                srv.issued_tokens.append(tok)
            if srv.fwd_db_path is not None:
                with closing(sqlite3.connect(str(srv.fwd_db_path), isolation_level=None)) as c:
                    c.execute(
                        'INSERT INTO sessions(token, user_id, expires_at, created_at, console_unlocked_at) '
                        'VALUES (?, 1, ?, ?, NULL)',
                        (tok, '2099-01-01 00:00:00+00:00', '2026-12-20 02:30:00.123456+00:00'),
                    )
            self._reply_json(200, {'token': tok, 'username': 'admin', 'expires_at': 4070908800, 'max_age': 43200})
            return

        if self.path == '/api/internal/sso/revoke':
            payload = json.loads(body.decode('utf-8')) if body else {}
            tok = str(payload.get('token') or '')
            with srv.lock:
                srv.revoked_tokens.append(tok)
            if srv.fwd_db_path is not None and tok:
                with closing(sqlite3.connect(str(srv.fwd_db_path), isolation_level=None)) as c:
                    c.execute('DELETE FROM sessions WHERE token = ?', (tok,))
            self._reply_json(200, {'ok': True})
            return

        self._reply_json(404, {'error': 'not found'})

    def do_GET(self) -> None:
        srv: _MockForwarderServer = self.server  # type: ignore[assignment]
        m = re.fullmatch(r'/api/nodes/(\d+)/console', self.path)
        if not m:
            self._reply_json(404, {'error': 'not found'})
            return

        node_id = int(m.group(1))
        if node_id == 999:
            self._reply_json(404, {'error': 'node 999: not found'})
            return

        # Enforce the forwarder's strict Origin == Host CSWSH defense.
        host_hdr = (self.headers.get('Host') or '').strip()
        origin_hdr = (self.headers.get('Origin') or '').strip()
        if origin_hdr != f'http://{host_hdr}':
            self._reply_json(403, {'error': 'origin mismatch'})
            return

        cookie_hdr = self.headers.get('Cookie') or ''
        tok_match = re.search(r'hop_forwarder_session=([A-Za-z0-9_-]+)', cookie_hdr)
        token = tok_match.group(1) if tok_match else ''
        if not token:
            self._reply_json(401, {'error': 'not authenticated'})
            return

        # Enforce the forwarder's requireConsoleUnlocked check against real SQLite!
        if srv.fwd_db_path is not None:
            with closing(sqlite3.connect(str(srv.fwd_db_path))) as c:
                row = c.execute(
                    'SELECT console_unlocked_at FROM sessions WHERE token = ?', (token,)
                ).fetchone()
            if not row or not row[0]:
                self._reply_json(403, {'error': '终端未解锁，请先验证身份'})
                return
        elif srv.mode == 'reject_403':
            self._reply_json(403, {'error': '终端未解锁，请先验证身份'})
            return

        ws_key = (self.headers.get('Sec-WebSocket-Key') or '').strip()
        accept = base64.b64encode(
            hashlib.sha1((ws_key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode('ascii')).digest()
        ).decode('ascii')

        sock = self.connection
        resp_hdr = (
            'HTTP/1.1 101 Switching Protocols\r\n'
            'Upgrade: websocket\r\n'
            'Connection: Upgrade\r\n'
            f'Sec-WebSocket-Accept: {accept}\r\n\r\n'
        ).encode('ascii')
        sock.sendall(resp_hdr)
        self.close_connection = True

        if srv.mode == 'dial_error':
            reason_b = srv.fail_reason.encode('utf-8')
            sock.sendall(_ws_encode_server_frame(0x1, reason_b))
            close_payload = struct.pack('!H', 1011) + reason_b[:80]
            sock.sendall(_ws_encode_server_frame(0x8, close_payload))
            try:
                sock.shutdown(socket.SHUT_WR)
                sock.settimeout(0.2)
                while sock.recv(1024):
                    pass
            except OSError:
                pass
            return

        # Simulate noisy Linux login MOTD + colored prompt arriving immediately on PTY open.
        motd = (
            b'Linux hk-edge-01 6.6.0-amd64 #1 SMP PREEMPT_DYNAMIC\r\n'
            b'\x1b[1;36mWelcome to Debian GNU/Linux 12 (bookworm)!\x1b[0m\r\n'
            b'Last login: Sat Dec 20 02:00:00 2026 from 198.51.100.5\r\n'
            b'\x1b[32mroot@hk-edge-01\x1b[0m:\x1b[34m~\x1b[0m# '
        )
        sock.sendall(_ws_encode_server_frame(0x2, motd))

        script_buf = bytearray()
        sock.settimeout(5.0)
        while True:
            frame = _ws_read_client_frame(sock)
            if frame is None:
                return
            opcode, masked, payload = frame
            if not masked:
                # RFC 6455 requires client frames to be masked; fail loudly if violated.
                sock.sendall(_ws_encode_server_frame(0x8, struct.pack('!H', 1002) + b'unmasked client frame'))
                return
            if opcode == 0x1:
                with srv.lock:
                    srv.received_resizes.append(json.loads(payload.decode('utf-8')))
                continue
            if opcode == 0xA:
                with srv.lock:
                    srv.pong_payloads.append(payload)
                continue
            if opcode == 0x8:
                return
            if opcode == 0x2:
                if b'\x03' in payload:
                    srv.received_ctrl_c.set()
                    return
                script_buf.extend(payload)
                if b'exit 0; }\n' in script_buf:
                    break

        script_text = script_buf.decode('utf-8', errors='replace')
        # Simulate PTY ECHO=1: echo the exact typed wrapper script right back to stdout!
        pty_echo = script_text.replace('\n', '\r\n').encode('utf-8')
        sock.sendall(_ws_encode_server_frame(0x2, pty_echo))

        if srv.mode == 'hang':
            # Wait until client times out and sends Ctrl-C or disconnects.
            sock.settimeout(10.0)
            while True:
                frame = _ws_read_client_frame(sock)
                if frame is None:
                    return
                op, _, pl = frame
                if op == 0x2 and b'\x03' in pl:
                    srv.received_ctrl_c.set()
                    return
                if op == 0x8:
                    return

        if srv.send_ping_first:
            sock.sendall(_ws_encode_server_frame(0x9, b'hop-ping-check'))
            pong_frame = _ws_read_client_frame(sock)
            if pong_frame is None or pong_frame[0] != 0xA or not pong_frame[1]:
                return
            with srv.lock:
                srv.pong_payloads.append(pong_frame[2])

        # Extract nonce & base64 command from wrapper to verify round-trip fidelity.
        m_eof = re.search(r"<<'(__P_EOF_([0-9a-f]{16})__)'\n(.*?)\n\1", script_text, re.S)
        if not m_eof:
            return
        nonce = m_eof.group(2)
        b64_lines = m_eof.group(3).splitlines()
        assert all(len(line) <= 76 for line in b64_lines), 'Base64 lines must wrap at <=76 cols'
        decoded_cmd = base64.b64decode(''.join(b64_lines)).decode('utf-8')

        begin_bytes = f'\r\n__HOP_B_{nonce}__\r\n'.encode('ascii')
        if srv.mode == 'echo_cmd':
            body_bytes = f'CMD={decoded_cmd}'.encode('utf-8')
        else:
            body_bytes = srv.custom_output
        end_bytes = f'\r\n__HOP_E_{nonce}:{srv.custom_exit_code}__\r\nlogout\r\n'.encode('ascii')

        full_stream = begin_bytes + body_bytes + end_bytes
        if srv.fragment_frames:
            # Slice deliberately into tiny chunks and WebSocket continuations to test boundary overlap!
            step = 19
            for idx in range(0, len(full_stream), step):
                part = full_stream[idx:idx + step]
                if len(part) > 7:
                    sock.sendall(_ws_encode_server_frame(0x2, part[:7], fin=False))
                    sock.sendall(_ws_encode_server_frame(0x0, part[7:], fin=True))
                else:
                    sock.sendall(_ws_encode_server_frame(0x2, part, fin=True))
        else:
            sock.sendall(_ws_encode_server_frame(0x2, full_stream))


class _FakeHopServer:
    """Lightweight server stub carrying db path and forwarder_bridge client."""

    def __init__(self, db_path: Path, forwarder_bridge: ForwarderBridgeClient) -> None:
        self.db = db_path
        self.forwarder_bridge = forwarder_bridge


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
        ]
        for cmd in safe_cases:
            with self.subTest(cmd=cmd):
                self.assertIsNone(
                    mcp_ssh.check_ssh_command_guardrail(cmd),
                    f'Safe command was falsely blocked: {cmd}',
                )


class TestExecuteNodeSshWebSocket(unittest.TestCase):
    """End-to-end tests of execute_node_ssh against real SQLite + RFC 6455 mock server."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base_dir = Path(self.tmp.name)
        self.hop_db = self.base_dir / 'hop.sqlite3'
        self.hop_db.touch()
        self.fwd_db = self.base_dir / 'forwarder' / 'forwarder.db'
        self.fwd_srv = _MockForwarderServer(self.fwd_db)
        self.fwd_thread = threading.Thread(target=self.fwd_srv.serve_forever, args=(0.01,), daemon=True)
        self.fwd_thread.start()

        self.bridge = ForwarderBridgeClient(
            base_url=f'http://127.0.0.1:{self.fwd_srv.server_port}',
            secret=BRIDGE_SECRET,
            public_url='http://127.0.0.1/fl',
        )
        self.app = _FakeHopServer(self.hop_db, self.bridge)

    def tearDown(self) -> None:
        self.fwd_srv.shutdown()
        self.fwd_srv.server_close()
        self.tmp.cleanup()

    def test_unlocks_sqlite_strips_motd_echo_ansi_and_revokes_sso(self) -> None:
        self.fwd_srv.custom_output = (
            '\x1b[32m● sing-box.service\x1b[0m - sing-box proxy\r\n'
            '   Active: \x1b[1;32mactive (running)\x1b[0m\r\n'
        ).encode('utf-8')
        self.fwd_srv.custom_exit_code = 0
        self.fwd_srv.send_ping_first = True

        res = mcp_ssh.execute_node_ssh(
            self.app,
            forwarder_node_id=1,
            node_label='HK-Edge-01',
            command="systemctl status sing-box | head -n 5 && echo '单引号$HOME!特殊字符'",
            timeout_sec=10,
        )
        self.assertTrue(res['ok'], res)
        self.assertFalse(res['blocked'])
        self.assertEqual(res['error'], '')
        self.assertEqual(res['exit_code'], 0)
        self.assertFalse(res['truncated'])
        self.assertEqual(
            res['output'],
            '● sing-box.service - sing-box proxy\n   Active: active (running)\n',
        )
        self.assertEqual(self.fwd_srv.received_resizes, [{'cols': 512, 'rows': 64}])
        self.assertEqual(self.fwd_srv.pong_payloads, [b'hop-ping-check'])
        self.assertEqual(len(self.fwd_srv.issued_tokens), 1)
        self.assertEqual(self.fwd_srv.revoked_tokens, self.fwd_srv.issued_tokens)

        with closing(sqlite3.connect(str(self.fwd_db))) as c:
            rem = c.execute('SELECT COUNT(*) FROM sessions').fetchone()[0]
        self.assertEqual(rem, 0)

    def test_preserves_output_without_trailing_newline_and_nonzero_exit(self) -> None:
        self.fwd_srv.mode = 'echo_cmd'
        self.fwd_srv.custom_exit_code = 23
        complex_cmd = 'printf "%s" "hello \'world\' $(uname) !@# 中文"'
        res = mcp_ssh.execute_node_ssh(
            self.app,
            forwarder_node_id=2,
            command=complex_cmd,
            timeout_sec=10,
        )
        self.assertTrue(res['ok'], res)
        self.assertEqual(res['exit_code'], 23)
        self.assertEqual(res['output'], f'CMD={complex_cmd}')
        self.assertFalse(res['truncated'])

        # Empty output check (`true`)
        self.fwd_srv.mode = 'normal'
        self.fwd_srv.custom_output = b''
        self.fwd_srv.custom_exit_code = 0
        res_empty = mcp_ssh.execute_node_ssh(
            self.app,
            forwarder_node_id=2,
            command='true',
            timeout_sec=10,
        )
        self.assertTrue(res_empty['ok'])
        self.assertEqual(res_empty['output'], '')
        self.assertEqual(res_empty['exit_code'], 0)

    def test_cross_boundary_end_marker_and_large_output_truncation(self) -> None:
        self.fwd_srv.fragment_frames = True

        # Case 1: Output is 1020 bytes and cap is 1024 bytes -> end marker straddles 1020..1055!
        # Must NOT leak residual '\n__P' into output and must report truncated=False.
        exact_payload = (b'A' * 1019) + b'Z'
        self.fwd_srv.custom_output = exact_payload
        self.fwd_srv.custom_exit_code = 0
        res1 = mcp_ssh.execute_node_ssh(
            self.app,
            forwarder_node_id=3,
            command='head -c 1020 /dev/zero',
            max_output_bytes=1024,
        )
        self.assertTrue(res1['ok'], res1)
        self.assertFalse(res1['truncated'])
        self.assertEqual(len(res1['output']), 1020)
        self.assertTrue(res1['output'].endswith('Z'))
        self.assertNotIn('__HOP_', res1['output'])

        # Case 2: Output is 4500 bytes and cap is 1024 bytes -> truncated=True, exact 1024 bytes kept, exit_code=7.
        self.fwd_srv.custom_output = b'X' * 4500
        self.fwd_srv.custom_exit_code = 7
        res2 = mcp_ssh.execute_node_ssh(
            self.app,
            forwarder_node_id=3,
            command='yes X | head -c 4500',
            max_output_bytes=1024,
        )
        self.assertTrue(res2['ok'], res2)
        self.assertTrue(res2['truncated'])
        self.assertEqual(res2['exit_code'], 7)
        self.assertEqual(res2['output'], 'X' * 1024)

    def test_surfaces_remote_dial_error_and_timeout_interrupt(self) -> None:
        self.fwd_srv.mode = 'dial_error'
        res_err = mcp_ssh.execute_node_ssh(
            self.app,
            forwarder_node_id=4,
            node_label='JP-Offline',
            command='uptime',
        )
        self.assertFalse(res_err['ok'])
        self.assertFalse(res_err['blocked'])
        self.assertIn('连接节点失败', res_err['error'])
        self.assertIsNone(res_err['exit_code'])

        self.fwd_srv.mode = 'hang'
        res_timeout = mcp_ssh.execute_node_ssh(
            self.app,
            forwarder_node_id=4,
            node_label='JP-Hang',
            command='sleep 60',
            timeout_sec=3,
        )
        self.assertFalse(res_timeout['ok'])
        self.assertIn('超时', res_timeout['error'])
        self.assertTrue(self.fwd_srv.received_ctrl_c.wait(timeout=1.5))
        self.assertEqual(len(self.fwd_srv.revoked_tokens), len(self.fwd_srv.issued_tokens))

    def test_guardrail_and_length_and_mock_without_db_diagnostics(self) -> None:
        blocked = mcp_ssh.execute_node_ssh(
            self.app,
            forwarder_node_id=1,
            command='sudo reboot',
        )
        self.assertFalse(blocked['ok'])
        self.assertTrue(blocked['blocked'])
        self.assertEqual(len(self.fwd_srv.issued_tokens), 0)

        oversize = mcp_ssh.execute_node_ssh(
            self.app,
            forwarder_node_id=1,
            command='echo ' + ('a' * 17000),
        )
        self.assertFalse(oversize['ok'])
        self.assertFalse(oversize['blocked'])
        self.assertIn('16384', oversize['error'])

        # Pure mock server without local forwarder.db file:
        no_db_srv = _MockForwarderServer(None)
        th = threading.Thread(target=no_db_srv.serve_forever, args=(0.01,), daemon=True)
        th.start()
        try:
            other_dir = self.base_dir / 'isolated'
            other_dir.mkdir()
            other_hop_db = other_dir / 'hop.sqlite3'
            other_hop_db.touch()
            no_db_bridge = ForwarderBridgeClient(
                base_url=f'http://127.0.0.1:{no_db_srv.server_port}',
                secret=BRIDGE_SECRET,
            )
            fake_hop = _FakeHopServer(other_hop_db, no_db_bridge)

            ok_mock = mcp_ssh.execute_node_ssh(fake_hop, forwarder_node_id=1, command='uname -a')
            self.assertTrue(ok_mock['ok'], ok_mock)

            no_db_srv.mode = 'reject_403'
            err_403 = mcp_ssh.execute_node_ssh(fake_hop, forwarder_node_id=1, command='uname -a')
            self.assertFalse(err_403['ok'])
            self.assertIn('HOP_FORWARDER_DB', err_403['error'])
        finally:
            no_db_srv.shutdown()
            no_db_srv.server_close()

    def test_wrapper_script_contains_127_fallback_and_semaphore_saturation(self) -> None:
        wrapper = mcp_ssh._build_pty_wrapper_script(b'systemctl status', '0123456789abcdef').decode('ascii')
        self.assertIn('COLUMNS=512 LINES=64 TERM=dumb NO_COLOR=1 PAGER=cat SYSTEMD_PAGER=cat GIT_PAGER=cat', wrapper)
        self.assertIn('__rc=127', wrapper)

        node_sem = mcp_ssh._get_node_semaphore(777)
        self.assertTrue(node_sem.acquire(timeout=1.0))
        self.assertTrue(node_sem.acquire(timeout=1.0))
        orig_wait = mcp_ssh.SEM_ACQUIRE_TIMEOUT
        mcp_ssh.SEM_ACQUIRE_TIMEOUT = 0.05
        try:
            busy = mcp_ssh.execute_node_ssh(self.app, forwarder_node_id=777, command='uptime')
            self.assertFalse(busy['ok'])
            self.assertIn('单节点上限 2', busy['error'])
        finally:
            mcp_ssh.SEM_ACQUIRE_TIMEOUT = orig_wait
            node_sem.release()
            node_sem.release()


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
