"""Runs one command on a machine for an assistant, within limits."""
from __future__ import annotations

from contextlib import contextmanager
import re
import threading
import time
from typing import Any, Iterator

from hop.forwarding.engine import EngineError
from hop.mcp.guardrail import check_ssh_command_guardrail

MAX_COMMAND_BYTES = 16384
SEM_ACQUIRE_TIMEOUT = 5.0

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
    engine: Any,
    *,
    node_id: int,
    node_name: str,
    actor: str,
    command: str,
    timeout_sec: int = 30,
    max_output_bytes: int = 65536,
) -> dict[str, Any]:
    """Check a command, run it without a terminal to type into, and return what it printed."""
    started = time.monotonic()
    result = {'ok': False, 'blocked': False, 'error': '', 'exit_code': None, 'output': '', 'truncated': False}
    label = f'节点「{node_name}」'
    try:
        _check_command(command)
        with (
            _slot(_ALL_COMMANDS, '当前全局并发 SSH 排查任务已满（上限 4），请稍后重试'),
            _slot(_COMMANDS_PER_NODE.setdefault(node_id, threading.BoundedSemaphore(2)),
                  f'{label}并发 SSH 排查任务已满（单节点上限 2），请稍后重试'),
        ):
            result |= _run(engine, node_id, label, actor, command, timeout_sec, max_output_bytes)
    except SshError as exc:
        result |= {'error': str(exc), **exc.result}
    result['duration_ms'] = int((time.monotonic() - started) * 1000)
    return result


def _check_command(command: str) -> None:
    try:
        size = len(command.encode())
    except UnicodeEncodeError as exc:
        raise SshError(f'SSH 命令 UTF-8 编码无效：{exc}') from None
    if size > MAX_COMMAND_BYTES:
        raise SshError(f'SSH 命令长度超出限制（当前 {size} 字节，上限 {MAX_COMMAND_BYTES} 字节）')
    if reason := check_ssh_command_guardrail(command):
        raise SshError(reason, blocked=True)


@contextmanager
def _slot(semaphore: threading.BoundedSemaphore, refusal: str) -> Iterator[None]:
    if not semaphore.acquire(timeout=SEM_ACQUIRE_TIMEOUT):
        raise SshError(refusal)
    try:
        yield
    finally:
        semaphore.release()


def _run(engine: Any, node_id: int, label: str, actor: str, command: str, seconds: int, limit: int) -> dict[str, Any]:
    try:
        answer = engine.call('POST', f'/nodes/{node_id}/exec', {
            'command': command, 'timeout_sec': seconds, 'max_output_bytes': limit,
        }, actor=actor, timeout=seconds + 15.0)  # connecting to the machine comes on top
    except EngineError as exc:
        raise SshError(f'{label}执行失败：{exc.message}') from exc
    printed = {
        'output': _ANSI_ESCAPE_RE.sub('', answer.get('output') or '').replace('\r\n', '\n'),
        'truncated': bool(answer.get('truncated')),
    }
    if answer.get('timed_out'):
        raise SshError(f'{label} SSH 命令执行超时（超过 {seconds} 秒），已强制中断', **printed)
    if answer.get('error') or answer.get('exit_code') is None:
        raise SshError(f"{label}执行失败：{answer.get('error') or '命令没有正常结束'}", **printed)
    return {'ok': True, 'exit_code': answer['exit_code'], **printed}
