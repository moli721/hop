"""Runs one command on a machine, through the console the forwarding service offers to browsers."""
from __future__ import annotations

import base64
from contextlib import closing, contextmanager
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import struct
import threading
import time
from typing import Any, Iterator
from urllib.parse import urlsplit

from hop.backups import forwarder_db_for
from hop.forwarding.bridge import ForwarderBridgeError
from hop.mcp.guardrail import check_ssh_command_guardrail

MAX_COMMAND_BYTES = 16384
MAX_MESSAGE_BYTES = 4 * 1024 * 1024
MARKER_BYTES = 128  # more than the longest marker line
SEM_ACQUIRE_TIMEOUT = 5.0
TEXT, BINARY, CLOSE, PING, PONG = 0x1, 0x2, 0x8, 0x9, 0xA

_ALL_COMMANDS = threading.BoundedSemaphore(4)
_COMMANDS_PER_NODE: dict[int, threading.BoundedSemaphore] = {}

_ANSI_ESCAPE_RE = re.compile(
    r'\x1b(?:'
    r'\[[0-?]*[ -/]*[@-~]'
    r'|\][^\x07\x1b]*(?:\x07|\x1b\\)'
    r'|[PX^_][^\x1b]*\x1b\\'
    r'|[@-Z\\-_]'
    r')'
)


class SshError(Exception):
    """Why a command did not run to its end; `result` says what is known all the same."""

    def __init__(self, message: str, **result: Any) -> None:
        super().__init__(message)
        self.result = result


def execute_node_ssh(
    server: Any,
    *,
    forwarder_node_id: int,
    node_label: str = '',
    command: str,
    timeout_sec: int = 30,
    max_output_bytes: int = 65536,
) -> dict[str, Any]:
    """Check a command, run it without a terminal to type into, and return what it printed."""
    started = time.monotonic()
    result = {'ok': False, 'blocked': False, 'error': '', 'exit_code': None, 'output': '', 'truncated': False}
    label = f'节点「{node_label}」' if node_label else f'节点 #{forwarder_node_id}'
    try:
        script = _checked_command(command)
        if not server.forwarder_bridge.enabled:
            raise SshError('内置转发服务桥接未启用，无法连接受控节点 SSH')
        with (
            _slot(_ALL_COMMANDS, '当前全局并发 SSH 排查任务已满（上限 4），请稍后重试'),
            _slot(_get_node_semaphore(forwarder_node_id), f'{label}并发 SSH 排查任务已满（单节点上限 2），请稍后重试'),
        ):
            output = _run(server, forwarder_node_id, label, script, timeout_sec, max_output_bytes)
        result |= {'ok': True, 'exit_code': output.exit_code, **output.printed()}
    except SshError as exc:
        result |= {'error': str(exc), **exc.result}
    result['duration_ms'] = int((time.monotonic() - started) * 1000)
    return result


def _checked_command(command: str) -> bytes:
    try:
        script = command.encode()
    except UnicodeEncodeError as exc:
        raise SshError(f'SSH 命令 UTF-8 编码无效：{exc}') from None
    if len(script) > MAX_COMMAND_BYTES:
        raise SshError(f'SSH 命令长度超出限制（当前 {len(script)} 字节，上限 {MAX_COMMAND_BYTES} 字节）')
    if reason := check_ssh_command_guardrail(command):
        raise SshError(reason, blocked=True)
    return script


def _get_node_semaphore(forwarder_node_id: int) -> threading.BoundedSemaphore:
    return _COMMANDS_PER_NODE.setdefault(forwarder_node_id, threading.BoundedSemaphore(2))


@contextmanager
def _slot(semaphore: threading.BoundedSemaphore, refusal: str) -> Iterator[None]:
    if not semaphore.acquire(timeout=SEM_ACQUIRE_TIMEOUT):
        raise SshError(refusal)
    try:
        yield
    finally:
        semaphore.release()


def _run(server: Any, node_id: int, label: str, script: bytes, seconds: int, limit: int) -> _Output:
    deadline = time.monotonic() + seconds
    bridge = server.forwarder_bridge
    try:
        session = bridge.issue_sso().get('token')
    except ForwarderBridgeError as exc:
        raise SshError(f'签发转发服务临时会话失败：{exc}') from exc
    if not session:
        raise SshError('转发服务未返回有效的临时会话令牌')
    try:
        unlocked = _unlock_console(server, session)
        with closing(_Console(bridge, session, deadline)) as console:
            try:
                status = console.open(node_id)
            except TimeoutError:
                raise SshError(f'{label} WebSSH 握手超时（>{seconds}s）') from None
            except HTTPException:
                raise SshError(f'{label} WebSSH 握手被拒绝（HTTP 502）：转发服务在 WebSocket 握手完成前关闭了连接') from None
            except OSError as exc:
                raise SshError(f'{label}连接转发服务 WebSSH 失败：{exc}') from exc
            if status == 403 and not unlocked:
                raise SshError('转发服务拒绝终端连接（HTTP 403 终端未解锁）：'
                               '未能定位本地 forwarder.db 自动解锁会话，请检查 HOP_FORWARDER_DB 路径与写权限')
            if status == 404:
                raise SshError(f'{label}在转发服务中不存在')
            if status != 101:
                raise SshError(f'{label} WebSSH 握手被拒绝（HTTP {status}）：{console.refusal() or f"HTTP {status}"}')
            return _talk(console, label, script, seconds, limit)
    finally:
        try:
            bridge.revoke_sso(session)
        except ForwarderBridgeError:
            pass


def _unlock_console(server: Any, session: str) -> bool:
    """Say in the forwarding service's database that this session confirmed the password for the console.

    False when there is no such database here; the service then says whether it minds.
    """
    db = forwarder_db_for(Path(server.db))
    if db is None:
        if named := os.environ.get('HOP_FORWARDER_DB', '').strip():
            raise SshError(f'未找到 HOP_FORWARDER_DB 指定的转发服务数据库（{named}），请检查环境变量路径与 hop 进程读写权限')
        return False
    try:
        with closing(sqlite3.connect(db, timeout=5.0, isolation_level=None)) as c:
            found = c.execute('UPDATE sessions SET console_unlocked_at = created_at WHERE token = ?', (session,)).rowcount
    except sqlite3.Error as exc:
        raise SshError(f'解锁转发服务终端会话失败（请检查 HOP_FORWARDER_DB={db} 及其目录写权限）：{exc}') from exc
    if not found:
        raise SshError(f'转发服务数据库（{db}）中未找到刚签发的临时会话，'
                       '请确认 HOP_FORWARDER_DB 与当前运行的 hop-forwarder 实例一致')
    return True


def _talk(console: _Console, label: str, script: bytes, seconds: int, limit: int) -> _Output:
    """Send the command and read until its end marker."""
    nonce = secrets.token_hex(8)
    output = _Output(nonce, limit)
    try:
        console.send(TEXT, b'{"cols":512,"rows":64}')
        console.send(BINARY, _build_pty_wrapper_script(script, nonce))
    except TimeoutError:
        raise SshError(f'{label} SSH 命令发送超时（超过 {seconds} 秒）') from None
    except OSError:
        pass  # a machine that cannot be reached closes at once, after saying why
    try:
        for kind, data in console.messages():
            if kind == BINARY:
                if output.feed(data):
                    console.say_goodbye()
                    return output
                continue
            reason = data.decode('utf-8', 'replace').strip()
            if kind == TEXT:  # why there is no shell
                raise SshError(reason or f'{label}连接失败')
            raise SshError(f'{label}远端 SSH 终端已关闭' + (f'：{reason}' if reason else ''), **output.printed())
    except TimeoutError:
        console.say_goodbye(interrupt=True)
        raise SshError(f'{label} SSH 命令执行超时（超过 {seconds} 秒），已强制中断会话', **output.printed()) from None
    except (OSError, ValueError) as exc:
        raise SshError(f'{label} SSH 终端传输异常：{exc}') from exc
    raise SshError(f'{label}远端 SSH 会话在命令完成前意外断开', **output.printed())


class _Output:
    """What a command has printed so far: all it takes to find the markers and return the first `limit` bytes."""

    def __init__(self, nonce: str, limit: int) -> None:
        self._begin = re.compile(rf'__HOP_B_{nonce}__\r?\n'.encode())
        self._end = re.compile(rf'\r?\n__HOP_E_{nonce}:(\d+)__'.encode())
        self._limit = limit
        self._begun = False
        self._bytes = bytearray()
        self.exit_code: int | None = None

    def feed(self, data: bytes) -> bool:
        """Take in the next piece; true once the command has ended."""
        # A marker may arrive in two pieces.
        unsearched = max(0, len(self._bytes) - MARKER_BYTES)
        self._bytes += data
        if not self._begun:
            begin = self._begin.search(self._bytes)
            if not begin:
                del self._bytes[:-MARKER_BYTES]
                return False
            self._begun, unsearched = True, 0
            del self._bytes[:begin.end()]
        end = self._end.search(self._bytes, unsearched)
        if end:
            self.exit_code = int(end[1])
            del self._bytes[end.start():]
            return True
        del self._bytes[self._limit:-MARKER_BYTES]
        return False

    def printed(self) -> dict[str, Any]:
        if not self._begun:
            return {}
        text = self._bytes[:self._limit].decode('utf-8', 'replace')
        return {'output': _ANSI_ESCAPE_RE.sub('', text).replace('\r\n', '\n'),
                'truncated': len(self._bytes) > self._limit}


class _Console:
    """The WebSocket on which the forwarding service serves a machine's terminal (RFC 6455, client side)."""

    def __init__(self, bridge: Any, session: str, deadline: float) -> None:
        self._bridge = bridge
        self._session = session
        self._deadline = deadline
        self._http = HTTPConnection(*bridge.address)

    def open(self, node_id: int) -> int:
        """Ask for the console; the answer is 101 once it is open."""
        host = urlsplit(self._bridge.base_url).netloc
        self._http.timeout = min(15.0, self._time_left())
        self._http.request('GET', f'/api/nodes/{node_id}/console', headers={
            'Host': host,
            'Origin': f'http://{host}',  # the service only opens consoles for its own pages
            'Upgrade': 'websocket',
            'Connection': 'Upgrade',
            'Sec-WebSocket-Version': '13',
            'Sec-WebSocket-Key': base64.b64encode(os.urandom(16)).decode(),
            'Cookie': f'hop_forwarder_session={self._session}',
        })
        self._socket = self._http.sock
        self._answer = self._http.getresponse()
        return self._answer.status

    def refusal(self) -> str:
        """What the service says instead of opening the console."""
        try:
            text = self._answer.read(8192).decode('utf-8', 'replace')
        except (OSError, HTTPException):
            return ''
        try:
            return str(json.loads(text).get('error') or '')
        except (ValueError, AttributeError):
            return text.strip()[:200]

    def close(self) -> None:
        self._http.close()

    def _time_left(self) -> float:
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        return left

    def send(self, kind: int, payload: bytes) -> None:
        self._socket.settimeout(self._time_left())
        self._send_frame(kind, payload)

    def _send_frame(self, kind: int, payload: bytes) -> None:
        size = len(payload)
        # Nothing sent here comes near 64 KiB, where a third way to write the size begins.
        head = bytes([0x80 | kind, 0x80 | size]) if size < 126 else struct.pack('!BBH', 0x80 | kind, 0x80 | 126, size)
        mask = os.urandom(4)
        self._socket.sendall(head + mask + bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload)))

    def messages(self) -> Iterator[tuple[int, bytes]]:
        """Yield (kind, data) until the connection ends. Pings are answered on the way."""
        kind, message = 0, b''
        while True:
            head = self._read(2)
            if len(head) < 2:
                return
            size = head[1]
            if size >= 126:
                size = int.from_bytes(self._read(2 if size == 126 else 8), 'big')
            if size + len(message) > MAX_MESSAGE_BYTES:
                raise ValueError('转发服务返回的 WebSocket 帧超出安全上限')
            data = self._read(size)
            if len(data) < size:
                return
            final, opcode = head[0] & 0x80, head[0] & 0x0F
            if opcode == PING:
                self.send(PONG, data)
            elif opcode == CLOSE:
                yield CLOSE, data[2:]
                return
            elif opcode != PONG:
                kind, message = opcode or kind, message + data
                if final:
                    yield kind, message
                    message = b''

    def _read(self, size: int) -> bytes:
        self._socket.settimeout(self._time_left())
        try:
            return self._answer.fp.read(size)
        except ConnectionError:
            return b''

    def say_goodbye(self, *, interrupt: bool = False) -> None:
        try:
            if interrupt:
                self._send_frame(BINARY, b'\x03')  # Ctrl-C
            self._send_frame(CLOSE, struct.pack('!H', 1000))
        except OSError:
            pass


def _build_pty_wrapper_script(command: bytes, nonce: str) -> bytes:
    """What to type into a fresh shell so that the command runs as it is, between two markers."""
    eof = f'__P_EOF_{nonce}__'
    return (
        'stty -echo 2>/dev/null\n'
        f"__c=$(base64 -d <<'{eof}'\n"
        f'{base64.encodebytes(command).decode()}{eof}\n'
        '); __b64_rc=$?\n'
        f"{{ printf '\\n__HOP_%s_%s__\\n' B {nonce}; "
        'if [ "$__b64_rc" -ne 0 ]; then '
        "printf 'hop_ssh_exec: base64 decode failed (rc=%s)\\n' \"$__b64_rc\"; __rc=127; "
        'else __sh=sh; command -v bash >/dev/null 2>&1 && __sh=bash; '
        'COLUMNS=512 LINES=64 TERM=dumb NO_COLOR=1 PAGER=cat SYSTEMD_PAGER=cat GIT_PAGER=cat '
        '"$__sh" -c "$__c" </dev/null 2>&1; __rc=$?; fi; '
        f"printf '\\n__HOP_%s_%s:%d__\\n' E {nonce} \"$__rc\"; exit 0; }}\n"
    ).encode()
