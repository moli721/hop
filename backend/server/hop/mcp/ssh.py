"""Controlled non-interactive node SSH execution over loopback forwarder WebSSH."""
from __future__ import annotations

import base64
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import select
import socket
import sqlite3
import ssl
import struct
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from hop.backups import forwarder_db_for
from hop.forwarding.bridge import ForwarderBridgeError

MAX_COMMAND_BYTES = 16384
MIN_TIMEOUT_SEC = 3
MAX_TIMEOUT_SEC = 120
MIN_OUTPUT_BYTES = 1024
MAX_OUTPUT_BYTES = 262144
PRE_MARKER_WINDOW_BYTES = 16384
TAIL_WINDOW_BYTES = 512
TAIL_OVERLAP_BYTES = 128
MAX_WS_HEADER_BYTES = 65536
MAX_WS_FRAME_BYTES = 4 * 1024 * 1024
SEM_ACQUIRE_TIMEOUT = 5.0
MAX_GUARDRAIL_DEPTH = 4

_GLOBAL_SSH_SEM = threading.BoundedSemaphore(4)
_NODE_SEM_LOCK = threading.Lock()
_NODE_SSH_SEMS: dict[int, threading.BoundedSemaphore] = {}

_ANSI_ESCAPE_RE = re.compile(
    r'\x1b(?:'
    r'\[[0-?]*[ -/]*[@-~]'
    r'|\][^\x07\x1b]*(?:\x07|\x1b\\)'
    r'|[PX^_][^\x1b]*\x1b\\'
    r'|[@-Z\\-_]'
    r')'
)

_FORK_BOMB_RE = re.compile(
    r'(?:'
    r':\s*\(\s*\)\s*\{[^}]*:\s*\|\s*:[^}]*&[^}]*\}'
    r'|\b([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*\)\s*\{[^}]*\b\1\b\s*\|\s*\b\1\b[^}]*&[^}]*\}'
    r')'
)
_SYSRQ_WRITE_RE = re.compile(
    r'(?:>>?\s*[\'"]?/proc/sysrq-trigger\b|\b/proc/sysrq-trigger\b.*<<?)'
)
_BENIGN_REDIRECT_RE = re.compile(
    r'(?:\b[12]?>\s*/dev/null\b|&>\s*/dev/null\b|\b[12]>&[12]\b)'
)
_BLOCK_DEV_REDIRECT_RE = re.compile(
    r'(?:^|[^0-9&])>>?\s*[\'"]?/dev/'
    r'(?:sd[a-z]\d*|vd[a-z]\d*|xvd[a-z]\d*|nvme\d+n\d+(?:p\d+)?|'
    r'mmcblk\d+(?:p\d+)?|hd[a-z]\d*|md\d+|dm-\d+|loop\d+|disk\b)\b'
)
_SENSITIVE_REDIRECT_RE = re.compile(
    r'(?:^|[^0-9&])>>?\s*[\'"]?[^\s;|&)]*'
    r'(?:authorized_keys\b|/etc/shadow\b|/etc/gshadow\b|/etc/sudoers(?:\.d\b|\b)|/etc/ssh/sshd_config\b)'
)
_DD_BLOCK_TARGET_RE = re.compile(
    r'^of=[\'"]?/dev/(?!null$|zero$|stdout$|stderr$|fd/)'
    r'(?:sd[a-z]\d*|vd[a-z]\d*|xvd[a-z]\d*|nvme\d+n\d+(?:p\d+)?|'
    r'mmcblk\d+(?:p\d+)?|hd[a-z]\d*|md\d+|dm-\d+|loop\d+|disk\b)'
)

_CRITICAL_RM_PATHS = frozenset({
    '/', '/*', '/bin', '/bin/*', '/sbin', '/sbin/*',
    '/usr', '/usr/*', '/usr/bin', '/usr/sbin', '/usr/lib', '/usr/local',
    '/etc', '/etc/*', '/etc/ssh', '/etc/systemd',
    '/boot', '/boot/*', '/var', '/var/*', '/var/lib',
    '/lib', '/lib/*', '/lib64', '/lib64/*',
    '/root', '/root/*', '/proc', '/sys', '/dev',
    '~', '~/*', '$HOME', '$HOME/*', '${HOME}', '${HOME}/*',
})
_CRITICAL_FIND_ROOTS = frozenset({
    '/', '/bin', '/sbin', '/usr', '/etc', '/boot', '/var', '/lib', '/lib64', '/root',
})
_SENSITIVE_FILE_KEYWORDS = (
    'authorized_keys',
    '/etc/shadow',
    '/etc/gshadow',
    '/etc/sudoers',
    '/etc/ssh/sshd_config',
)
_SENSITIVE_MUTATORS = frozenset({
    'rm', 'unlink', 'mv', 'cp', 'install', 'tee', 'truncate',
    'chmod', 'chown', 'chgrp', 'chattr', 'dd', 'shred', 'sponge',
})
_PROTECTED_SERVICES = frozenset({
    'ssh', 'sshd', 'ssh.service', 'sshd.service', 'ssh.socket', 'sshd.socket',
    'networking', 'networking.service', 'systemd-networkd', 'systemd-networkd.service',
    'networkmanager', 'networkmanager.service',
    'hop-agent', 'hop-agent.service',
    'hop-forwarder-agent', 'hop-forwarder-agent.service',
})
_SHELL_NAMES = frozenset({'sh', 'bash', 'dash', 'ash', 'zsh', 'ksh'})
_ENV_ASSIGN_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=.*$')


def _get_node_semaphore(forwarder_node_id: int) -> threading.BoundedSemaphore:
    """Return or create the per-node concurrency limiter (capacity 2)."""
    with _NODE_SEM_LOCK:
        sem = _NODE_SSH_SEMS.get(forwarder_node_id)
        if sem is None:
            if len(_NODE_SSH_SEMS) > 2048:
                # Evict idle entries if node IDs churn heavily over months.
                idle_keys = [k for k, v in _NODE_SSH_SEMS.items() if getattr(v, '_value', 0) >= 2]
                for k in idle_keys[:512]:
                    _NODE_SSH_SEMS.pop(k, None)
            sem = threading.BoundedSemaphore(2)
            _NODE_SSH_SEMS[forwarder_node_id] = sem
        return sem


def _split_shell_segments(script: str) -> tuple[list[list[str]], list[str]]:
    """Tokenize a shell script into simple command argv lists and subshell snippets.

    Preserves single/double quotes and backslash escapes while splitting on
    unquoted command separators ``; | & \\n ( ) { }`` and extracting ``$(...)``
    or backtick `` `...` `` command substitutions for recursive inspection.
    """
    segments: list[list[str]] = []
    subs: list[str] = []
    cur_tokens: list[str] = []
    cur_buf: list[str] = []
    in_token = False
    quote: str | None = None
    i = 0
    n = len(script)

    def flush_token() -> None:
        nonlocal in_token
        if in_token:
            cur_tokens.append(''.join(cur_buf))
            cur_buf.clear()
            in_token = False

    def flush_segment() -> None:
        flush_token()
        if cur_tokens:
            segments.append(list(cur_tokens))
            cur_tokens.clear()

    while i < n:
        ch = script[i]
        if quote == "'":
            if ch == "'":
                quote = None
            else:
                cur_buf.append(ch)
            i += 1
            continue

        if quote == '"':
            if ch == '\\' and i + 1 < n:
                nxt = script[i + 1]
                if nxt in ('"', '\\', '$', '`', '\n'):
                    cur_buf.append(nxt)
                    i += 2
                    continue
            if ch == '"':
                quote = None
                i += 1
                continue
            if ch == '$' and i + 1 < n and script[i + 1] == '(':
                sub_str, next_i = _extract_dollar_paren(script, i + 2)
                subs.append(sub_str)
                i = next_i
                continue
            if ch == '`':
                sub_str, next_i = _extract_backtick(script, i + 1)
                subs.append(sub_str)
                i = next_i
                continue
            cur_buf.append(ch)
            i += 1
            continue

        # Unquoted context
        if ch == '\\':
            if i + 1 < n:
                if script[i + 1] == '\n':
                    i += 2
                    continue
                in_token = True
                cur_buf.append(script[i + 1])
                i += 2
                continue
            i += 1
            continue

        if ch == '#':
            if not in_token:
                while i < n and script[i] != '\n':
                    i += 1
                continue

        if ch in ("'", '"'):
            in_token = True
            quote = ch
            i += 1
            continue

        if ch == '$' and i + 1 < n and script[i + 1] == '(':
            in_token = True
            sub_str, next_i = _extract_dollar_paren(script, i + 2)
            subs.append(sub_str)
            i = next_i
            continue

        if ch == '`':
            in_token = True
            sub_str, next_i = _extract_backtick(script, i + 1)
            subs.append(sub_str)
            i = next_i
            continue

        if ch in (' ', '\t', '\r'):
            flush_token()
            i += 1
            continue

        if ch in (';', '\n', '(', ')', '{', '}'):
            flush_segment()
            i += 1
            continue

        if ch in ('|', '&'):
            # Avoid splitting fd duplications such as 2>&1 or &>
            if ch == '&' and (
                (i > 0 and script[i - 1] in ('>', '<'))
                or (i + 1 < n and script[i + 1] == '>')
            ):
                in_token = True
                cur_buf.append(ch)
                i += 1
                continue
            flush_segment()
            if i + 1 < n and script[i + 1] == ch:
                i += 2
            else:
                i += 1
            continue

        in_token = True
        cur_buf.append(ch)
        i += 1

    flush_segment()
    return segments, subs


def _extract_dollar_paren(script: str, start: int) -> tuple[str, int]:
    """Extract the inner content of a ``$(...)`` command substitution."""
    depth = 1
    quote: str | None = None
    i = start
    n = len(script)
    out: list[str] = []
    while i < n and depth > 0:
        ch = script[i]
        if quote == "'":
            if ch == "'":
                quote = None
            out.append(ch)
            i += 1
            continue
        if quote == '"':
            if ch == '\\' and i + 1 < n:
                out.append(ch)
                out.append(script[i + 1])
                i += 2
                continue
            if ch == '"':
                quote = None
            out.append(ch)
            i += 1
            continue
        if ch == '\\' and i + 1 < n:
            out.append(ch)
            out.append(script[i + 1])
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == '(':
            depth += 1
            out.append(ch)
        elif ch == ')':
            depth -= 1
            if depth > 0:
                out.append(ch)
        else:
            out.append(ch)
        i += 1
    return ''.join(out), i


def _extract_backtick(script: str, start: int) -> tuple[str, int]:
    """Extract the inner content of a backtick command substitution."""
    i = start
    n = len(script)
    out: list[str] = []
    while i < n:
        ch = script[i]
        if ch == '\\' and i + 1 < n and script[i + 1] in ('`', '\\', '$'):
            out.append(script[i + 1])
            i += 2
            continue
        if ch == '`':
            return ''.join(out), i + 1
        out.append(ch)
        i += 1
    return ''.join(out), i


def _unwrap_command_prefixes(tokens: list[str]) -> tuple[str, list[str]]:
    """Strip leading VAR=val assignments and wrapper commands (sudo/env/nohup/busybox)."""
    idx = 0
    n = len(tokens)
    while idx < n:
        tok = tokens[idx]
        if _ENV_ASSIGN_RE.match(tok):
            idx += 1
            continue
        base = tok.rsplit('/', 1)[-1].lstrip('\\')
        if base == 'sudo':
            idx += 1
            while idx < n and tokens[idx].startswith('-'):
                flag = tokens[idx]
                idx += 1
                if flag in ('-u', '-g', '-C', '-D', '-R', '-T', '-h', '-p', '-r', '-t', '-U') and idx < n:
                    idx += 1
            continue
        if base == 'env':
            idx += 1
            while idx < n and (tokens[idx].startswith('-') or _ENV_ASSIGN_RE.match(tokens[idx])):
                flag = tokens[idx]
                idx += 1
                if flag in ('-u', '-C', '-S') and idx < n:
                    idx += 1
            continue
        if base in ('nohup', 'time', 'setsid', 'builtin'):
            idx += 1
            continue
        if base == 'command':
            idx += 1
            while idx < n and tokens[idx].startswith('-'):
                opt = tokens[idx]
                if 'v' in opt or 'V' in opt:
                    # `command -v foo` is a pure path lookup, never executes foo.
                    return 'command', tokens[idx:]
                idx += 1
            continue
        if base == 'exec':
            idx += 1
            while idx < n and tokens[idx].startswith('-'):
                flag = tokens[idx]
                idx += 1
                if flag == '-a' and idx < n:
                    idx += 1
            continue
        if base == 'nice':
            idx += 1
            if idx < n and tokens[idx] == '-n':
                idx += 2
            elif idx < n and tokens[idx].startswith('-'):
                idx += 1
            continue
        if base == 'ionice':
            idx += 1
            while idx < n and tokens[idx].startswith('-'):
                flag = tokens[idx]
                idx += 1
                if flag in ('-c', '-n', '-p', '-P', '-u') and idx < n:
                    idx += 1
            continue
        if base == 'timeout':
            idx += 1
            while idx < n and tokens[idx].startswith('-'):
                flag = tokens[idx]
                idx += 1
                if flag in ('-k', '-s', '--kill-after', '--signal') and idx < n:
                    idx += 1
            if idx < n:
                idx += 1  # duration argument
            continue
        if base == 'busybox':
            idx += 1
            if idx < n and not tokens[idx].startswith('-'):
                continue
            break
        break

    if idx >= n:
        return '', []
    prog = tokens[idx].rsplit('/', 1)[-1].lstrip('\\')
    return prog, tokens[idx + 1:]


def _normalize_target_path(raw: str) -> str:
    """Normalize a path argument while preserving root '/' and trailing '/*' wildcards."""
    s = raw.strip()
    if not s:
        return ''
    has_wildcard = s.endswith('/*')
    if has_wildcard:
        prefix = s[:-2]
        prefix = re.sub(r'/+', '/', prefix).rstrip('/')
        return (prefix or '') + '/*'
    s = re.sub(r'/+', '/', s)
    if s != '/':
        s = s.rstrip('/')
    return s


def _has_sensitive_path(args: list[str]) -> bool:
    for arg in args:
        cleaned = arg.strip('\'"')
        for kw in _SENSITIVE_FILE_KEYWORDS:
            if kw in cleaned:
                return True
    return False


def _check_guardrail_inner(command: str, depth: int) -> str | None:
    if '\x00' in command:
        return '高危命令拦截：命令包含非法空字节（NUL）'
    if _FORK_BOMB_RE.search(command):
        return '高危命令拦截：禁止执行 Fork 炸弹'
    if _SYSRQ_WRITE_RE.search(command):
        return '高危命令拦截：禁止写入 /proc/sysrq-trigger 触发内核崩溃或强制重启'

    stripped_redirs = _BENIGN_REDIRECT_RE.sub(' ', command)
    if _BLOCK_DEV_REDIRECT_RE.search(stripped_redirs):
        return '高危命令拦截：禁止将输出直接重定向覆写块设备（/dev/*）'
    if _SENSITIVE_REDIRECT_RE.search(stripped_redirs):
        return '高危命令拦截：禁止重定向覆盖 authorized_keys、/etc/shadow、/etc/sudoers 或 sshd_config'

    segments, subs = _split_shell_segments(command)
    if depth < MAX_GUARDRAIL_DEPTH:
        for sub in subs:
            reason = _check_guardrail_inner(sub, depth + 1)
            if reason is not None:
                return reason

    for raw_tokens in segments:
        prog, args = _unwrap_command_prefixes(raw_tokens)
        if not prog:
            continue

        # Nested shell / eval / su -c unwrapping
        if prog in _SHELL_NAMES and depth < MAX_GUARDRAIL_DEPTH:
            for i, arg in enumerate(args):
                if arg == '-c' or (arg.startswith('-') and not arg.startswith('--') and 'c' in arg[1:]):
                    if i + 1 < len(args):
                        reason = _check_guardrail_inner(args[i + 1], depth + 1)
                        if reason is not None:
                            return reason
                    break
        elif prog == 'eval' and args and depth < MAX_GUARDRAIL_DEPTH:
            reason = _check_guardrail_inner(' '.join(args), depth + 1)
            if reason is not None:
                return reason
        elif prog == 'su' and depth < MAX_GUARDRAIL_DEPTH:
            for i, arg in enumerate(args):
                if arg in ('-c', '--command') and i + 1 < len(args):
                    reason = _check_guardrail_inner(args[i + 1], depth + 1)
                    if reason is not None:
                        return reason

        # 1. Destructive recursive / root filesystem deletion
        if prog == 'rm':
            if any(a == '--no-preserve-root' or a.startswith('--no-preserve-root=') for a in args):
                return '高危命令拦截：禁止执行 rm --no-preserve-root'
            targets: list[str] = []
            after_dd = False
            for a in args:
                if not after_dd and a == '--':
                    after_dd = True
                    continue
                if not after_dd and a.startswith('-') and a != '-':
                    continue
                targets.append(_normalize_target_path(a))
            for t in targets:
                if t in _CRITICAL_RM_PATHS or t in ('.', '..', './*', '../*'):
                    if t in ('/', '/*') or t in _CRITICAL_RM_PATHS:
                        return f'高危命令拦截：禁止删除根目录或系统核心路径（{t}）'
                if t.startswith(('/var/lib/hop', '/etc/hop', '/etc/hop-forwarder')):
                    return f'高危命令拦截：禁止删除监控或转发核心数据目录（{t}）'

        if prog == 'find':
            has_delete = '-delete' in args or (
                'rm' in args and ('-exec' in args or '-execdir' in args)
            )
            if has_delete:
                roots: list[str] = []
                for a in args:
                    if a.startswith('-') or a in ('!', '('):
                        break
                    roots.append(_normalize_target_path(a))
                if not roots or any(r in _CRITICAL_FIND_ROOTS for r in roots):
                    return '高危命令拦截：禁止在根目录或系统核心目录执行 find -delete 批量删除'

        # 2. Disk formatting, partition table destruction & raw block writes
        if prog == 'mkfs' or prog.startswith('mkfs.') or prog in (
            'mke2fs', 'mkswap', 'wipefs', 'shred', 'blkdiscard',
            'sfdisk', 'cfdisk', 'gdisk', 'sgdisk',
        ):
            return f'高危命令拦截：禁止执行磁盘格式化、分区改写或擦除命令（{prog}）'

        if prog == 'fdisk':
            # Allow read-only `fdisk -l [/dev/...]` inspection, block interactive/write partitioning.
            non_dev = [a for a in args if not a.startswith('/dev/')]
            if non_dev != ['-l'] and non_dev != ['--list']:
                return '高危命令拦截：禁止执行 fdisk 修改磁盘分区表（只读查看请使用 fdisk -l 或 lsblk）'

        if prog == 'parted':
            if not any(a in ('-l', '--list', 'print') for a in args) or any(
                a in ('mklabel', 'mkpart', 'rm', 'resizepart', 'mktable') for a in args
            ):
                return '高危命令拦截：禁止执行 parted 修改磁盘分区表'

        if prog == 'dd':
            for a in args:
                if _DD_BLOCK_TARGET_RE.match(a):
                    return f'高危命令拦截：禁止使用 dd 覆写块设备（{a}）'

        # 3. Host reboot / poweroff / halt / rescue mode
        if prog in ('reboot', 'poweroff', 'halt', 'shutdown', 'kexec'):
            return f'高危命令拦截：禁止通过 MCP 执行整机关机或重启命令（{prog}）'

        if prog in ('init', 'telinit') and any(a in ('0', '6') for a in args):
            return f'高危命令拦截：禁止通过 {prog} 切换关机或重启运行级别'

        if prog == 'systemctl':
            pos_args = [a for a in args if not a.startswith('-')]
            if pos_args:
                sub = pos_args[0].lower()
                if sub in (
                    'reboot', 'poweroff', 'halt', 'kexec',
                    'rescue', 'emergency', 'suspend', 'hibernate', 'hybrid-sleep',
                ):
                    return f'高危命令拦截：禁止通过 systemctl 触发整机 {sub}'
                if sub in ('stop', 'disable', 'mask', 'kill'):
                    for unit in pos_args[1:]:
                        u_low = unit.lower()
                        u_base = u_low[:-8] if u_low.endswith('.service') else u_low
                        if u_low in _PROTECTED_SERVICES or u_base in _PROTECTED_SERVICES:
                            return f'高危命令拦截：禁止 {sub} 关键系统或受控探针服务（{unit}）'

        if prog in ('service', 'rc-service'):
            pos_args = [a for a in args if not a.startswith('-')]
            if len(pos_args) >= 2:
                svc_name, action = pos_args[0].lower(), pos_args[1].lower()
                if action in ('stop', 'kill', 'disable') and svc_name in _PROTECTED_SERVICES:
                    return f'高危命令拦截：禁止停止关键服务（{pos_args[0]}）'

        # 4. Mass process termination
        if prog == 'kill':
            # Block `kill -9 -1`, `kill -KILL -1`, or killing PID 1.
            targets_only = [
                a for i, a in enumerate(args)
                if not (a.startswith('-') and a != '-1' and not (i > 0 and args[i - 1] in ('-s', '-n')))
                and not (i > 0 and args[i - 1] in ('-s', '-n'))
            ]
            if '-1' in args or '1' in targets_only:
                return '高危命令拦截：禁止通杀系统全部进程（-1）或终止 PID 1'

        if prog in ('pkill', 'killall'):
            lowered = [a.lower() for a in args if not a.startswith('-')]
            for critical_proc in ('sshd', 'systemd', 'init', 'hop-agent', 'hop-forwarder-agent'):
                if critical_proc in lowered:
                    return f'高危命令拦截：禁止批量终止关键守护进程（{critical_proc}）'

        # 5. Account password / SSH key / sudoers / firewall lockout
        if prog in ('chpasswd', 'userdel', 'deluser'):
            return f'高危命令拦截：禁止修改系统账户口令或删除系统用户（{prog}）'

        if prog == 'passwd':
            if not any(a in ('-S', '--status') for a in args):
                return '高危命令拦截：禁止通过 passwd 修改系统用户登录密码'

        if _has_sensitive_path(args):
            if prog in _SENSITIVE_MUTATORS:
                return f'高危命令拦截：禁止使用 {prog} 删除或修改 authorized_keys、/etc/shadow、/etc/sudoers 或 sshd_config'
            if prog == 'sed' and any(a == '-i' or a.startswith('-i') or a.startswith('--in-place') for a in args):
                return '高危命令拦截：禁止使用 sed -i 原地修改系统关键鉴权文件'
            if prog in ('perl', 'ruby') and any(
                a.startswith('-') and 'i' in a[1:] for a in args
            ):
                return f'高危命令拦截：禁止使用 {prog} -i 原地修改系统关键鉴权文件'
            if prog in ('python', 'python3') and any(
                kw in ' '.join(args) for kw in ('open(', 'write', 'unlink', 'remove', 'replace', 'chmod')
            ):
                return '高危命令拦截：禁止通过脚本改写或删除系统关键鉴权文件'

        if prog in ('chmod', 'chown', 'chgrp'):
            crit_perm_targets = {'/', '/*', '/etc', '/bin', '/sbin', '/usr', '/lib', '/lib64', '/root', '/boot'}
            for a in args:
                if not a.startswith('-') and _normalize_target_path(a) in crit_perm_targets:
                    return f'高危命令拦截：禁止对根目录或核心系统目录批量执行 {prog}'

        if prog in ('iptables', 'ip6tables'):
            joined = ' '.join(args).upper()
            if re.search(r'(?:^|\s)-P\s+INPUT\s+(?:DROP|REJECT)\b', joined):
                return f'高危命令拦截：禁止将 {prog} INPUT 默认策略设为 DROP/REJECT 以防节点 SSH 失联'
            if re.search(r'(?:^|\s)(?:-F|--FLUSH)(?:\s+INPUT)?(?:\s|$)', joined) and '-T NAT' not in joined:
                return f'高危命令拦截：禁止直接清空 {prog} 过滤链以避免锁死节点 SSH'
            if '--DPORT 22' in joined and ('DROP' in joined or 'REJECT' in joined):
                return f'高危命令拦截：禁止在 {prog} 中封禁 SSH 22 端口'

        if prog == 'nft':
            pos = [a.lower() for a in args if not a.startswith('-')]
            if len(pos) >= 2 and pos[0] == 'flush' and pos[1] == 'ruleset':
                return '高危命令拦截：禁止执行 nft flush ruleset 清空全部防火墙规则集'

        if prog == 'ufw':
            pos = [a.lower() for a in args if not a.startswith('-')]
            if pos and (
                pos[0] in ('enable', 'reset')
                or (pos[0] in ('deny', 'reject') and any(p in ('22', '22/tcp', 'ssh', 'openssh') for p in pos[1:]))
            ):
                return '高危命令拦截：禁止通过 ufw 封禁 SSH 或盲目重置防火墙以免失联'

        if prog == 'ip':
            pos = [a.lower() for a in args if not a.startswith('-')]
            if len(pos) >= 4 and pos[0].startswith('l') and pos[1] == 'set' and 'down' in pos[2:]:
                iface = pos[3] if pos[2] == 'dev' and len(pos) >= 4 else pos[2]
                if iface != 'lo' and not iface.startswith(('veth', 'tun', 'tap', 'wg', 'docker', 'br-')):
                    return f'高危命令拦截：禁止关闭宿主机物理/主网卡接口（{iface}）'

        if prog == 'ifconfig':
            pos = [a.lower() for a in args if not a.startswith('-')]
            if len(pos) >= 2 and 'down' in pos[1:] and pos[0] != 'lo':
                return f'高危命令拦截：禁止关闭宿主机网络接口（{pos[0]}）'

    return None


def check_ssh_command_guardrail(command: str) -> str | None:
    """安全放行返回 None；命中高危拦截规则返回简明中文拦截原因字符串。"""
    if not isinstance(command, str) or not command.strip():
        return None
    return _check_guardrail_inner(command, 0)


class _WebSocketHandshakeError(Exception):
    """Raised when the loopback HTTP -> WebSocket upgrade does not succeed."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class _LoopbackWebSocket:
    """Minimal pure-stdlib RFC 6455 client for the forwarder's loopback WebSSH endpoint."""

    def __init__(self, sock: socket.socket, initial_rx: bytes = b'') -> None:
        self._sock = sock
        self._rx_buf = bytearray(initial_rx)

    @classmethod
    def connect(
        cls,
        base_url: str,
        path: str,
        *,
        session_token: str,
        deadline: float,
    ) -> _LoopbackWebSocket:
        """Open a loopback TCP/TLS connection and perform the RFC 6455 handshake."""
        parsed = urlsplit(base_url)
        is_tls = parsed.scheme.lower() in ('https', 'wss')
        host = parsed.hostname or '127.0.0.1'
        default_port = 443 if is_tls else 7800
        port = parsed.port or default_port

        host_fmt = f'[{host}]' if ':' in host and not host.startswith('[') else host
        if (is_tls and port == 443) or (not is_tls and port == 80):
            host_hdr = host_fmt
        else:
            host_hdr = f'{host_fmt}:{port}'
        origin_hdr = f"{'https' if is_tls else 'http'}://{host_hdr}"

        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError('连接超时')
        raw_sock = socket.create_connection((host, port), timeout=min(15.0, rem))
        try:
            raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

        sock: socket.socket = raw_sock
        if is_tls:
            try:
                ctx = ssl.create_default_context()
                sock = ctx.wrap_socket(raw_sock, server_hostname=host)
            except OSError:
                raw_sock.close()
                raise

        ws_key = base64.b64encode(os.urandom(16)).decode('ascii')
        expected_accept = base64.b64encode(
            hashlib.sha1((ws_key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode('ascii')).digest()
        ).decode('ascii')

        req_lines = [
            f'GET {path} HTTP/1.1',
            f'Host: {host_hdr}',
            f'Origin: {origin_hdr}',
            'Upgrade: websocket',
            'Connection: Upgrade',
            'Sec-WebSocket-Version: 13',
            f'Sec-WebSocket-Key: {ws_key}',
        ]
        if session_token:
            req_lines.append(f'Cookie: hop_forwarder_session={session_token}')
        raw_req = ('\r\n'.join(req_lines) + '\r\n\r\n').encode('latin-1')

        try:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError('握手超时')
            sock.settimeout(min(15.0, rem))
            sock.sendall(raw_req)

            buf = bytearray()
            while b'\r\n\r\n' not in buf:
                piece = sock.recv(4096)
                if not piece:
                    raise _WebSocketHandshakeError(502, '转发服务在 WebSocket 握手完成前关闭了连接')
                buf.extend(piece)
                if len(buf) > MAX_WS_HEADER_BYTES:
                    raise _WebSocketHandshakeError(502, '转发服务握手响应头过大')

            hdr_end = buf.index(b'\r\n\r\n') + 4
            hdr_text = bytes(buf[:hdr_end]).decode('latin-1', errors='replace')
            leftover = bytes(buf[hdr_end:])
            lines = hdr_text.split('\r\n')
            status_parts = lines[0].split(' ', 2)
            status_code = int(status_parts[1]) if len(status_parts) >= 2 and status_parts[1].isdigit() else 502

            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ':' in line:
                    hk, hv = line.split(':', 1)
                    headers[hk.strip().lower()] = hv.strip()

            if status_code != 101:
                body_bytes = bytearray(leftover)
                content_len = int(headers.get('content-length') or '0') if (headers.get('content-length') or '').isdigit() else 0
                sock.settimeout(1.5)
                while content_len and len(body_bytes) < min(content_len, 8192):
                    try:
                        more = sock.recv(4096)
                    except OSError:
                        break
                    if not more:
                        break
                    body_bytes.extend(more)
                err_msg = ''
                if body_bytes:
                    try:
                        parsed_err = json.loads(body_bytes.decode('utf-8', errors='replace'))
                        if isinstance(parsed_err, dict):
                            err_msg = str(parsed_err.get('error') or '')
                    except ValueError:
                        err_msg = body_bytes.decode('utf-8', errors='replace').strip()[:200]
                raise _WebSocketHandshakeError(status_code, err_msg or f'HTTP {status_code}')

            if headers.get('sec-websocket-accept') != expected_accept:
                raise _WebSocketHandshakeError(502, 'WebSocket Sec-WebSocket-Accept 校验不匹配')

            return cls(sock, leftover)
        except Exception:
            try:
                sock.close()
            except OSError:
                pass
            raise

    def send_frame(self, opcode: int, payload: bytes, *, deadline: float | None = None) -> None:
        """Send a single FIN=1, MASK=1 client WebSocket frame."""
        if deadline is not None:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError('发送超时')
            self._sock.settimeout(rem)
        length = len(payload)
        first = 0x80 | (opcode & 0x0F)
        if length < 126:
            header = struct.pack('!BB', first, 0x80 | length)
        elif length < 65536:
            header = struct.pack('!BBH', first, 0x80 | 126, length)
        else:
            header = struct.pack('!BBQ', first, 0x80 | 127, length)
        mask_key = os.urandom(4)
        masked = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(header + mask_key + masked)

    def has_buffered_or_readable(self) -> bool:
        """Return True if unread bytes are already waiting in buffer or kernel socket."""
        if self._rx_buf:
            return True
        try:
            rlist, _, _ = select.select([self._sock], [], [], 0.0)
            return bool(rlist)
        except (OSError, ValueError):
            return False

    def _read_exact(self, size: int, deadline: float) -> bytes:
        while len(self._rx_buf) < size:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError('读取超时')
            self._sock.settimeout(rem)
            try:
                chunk = self._sock.recv(max(4096, min(65536, size - len(self._rx_buf))))
            except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError) as exc:
                raise EOFError('WebSocket peer reset after close') from exc
            if not chunk:
                raise EOFError('WebSocket EOF')
            self._rx_buf.extend(chunk)
        out = bytes(self._rx_buf[:size])
        del self._rx_buf[:size]
        return out

    def recv_message(self, deadline: float) -> tuple[int, bytes] | None:
        """Read the next data or close message, transparently answering Ping frames."""
        frag_opcode: int | None = None
        frag_buf = bytearray()

        while True:
            try:
                head = self._read_exact(2, deadline)
            except EOFError:
                return None

            b0, b1 = head[0], head[1]
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F

            if length == 126:
                (length,) = struct.unpack('!H', self._read_exact(2, deadline))
            elif length == 127:
                (length,) = struct.unpack('!Q', self._read_exact(8, deadline))

            if length > MAX_WS_FRAME_BYTES:
                raise ValueError('转发服务返回的 WebSocket 帧超出安全上限')

            mask_key = self._read_exact(4, deadline) if masked else b''
            payload = self._read_exact(length, deadline) if length > 0 else b''
            if masked and payload:
                payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))

            if opcode == 0x9:  # Ping -> immediate masked Pong
                try:
                    self.send_frame(0xA, payload[:125], deadline=deadline)
                except OSError:
                    pass
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode == 0x8:  # Close
                reason = payload[2:] if len(payload) >= 2 else b''
                return 0x8, reason

            if opcode in (0x1, 0x2):
                if fin and frag_opcode is None:
                    return opcode, payload
                frag_opcode = opcode
                frag_buf.clear()
                frag_buf.extend(payload)
            elif opcode == 0x0 and frag_opcode is not None:
                if len(frag_buf) + len(payload) > MAX_WS_FRAME_BYTES:
                    raise ValueError('WebSocket 分片重组超出安全上限')
                frag_buf.extend(payload)
                if fin:
                    done_op = frag_opcode
                    done_data = bytes(frag_buf)
                    frag_opcode = None
                    frag_buf.clear()
                    return done_op, done_data

    def close(self) -> None:
        """Close the underlying socket quietly."""
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass


def _build_pty_wrapper_script(cmd_bytes: bytes, nonce: str) -> bytes:
    """Wrap raw command bytes in a 76-col base64 heredoc + dynamic-marker composite block."""
    b64_raw = base64.b64encode(cmd_bytes).decode('ascii')
    b64_lines = '\n'.join(b64_raw[i:i + 76] for i in range(0, len(b64_raw), 76))
    eof_tag = f'__P_EOF_{nonce}__'
    script = (
        'stty -echo 2>/dev/null\n'
        f"__c=$(base64 -d <<'{eof_tag}'\n"
        f'{b64_lines}\n'
        f'{eof_tag}\n'
        '); __b64_rc=$?\n'
        '{ '
        f"printf '\\n__HOP_%s_%s__\\n' B {nonce}; "
        'if [ "$__b64_rc" -ne 0 ]; then '
        "printf 'hop_ssh_exec: base64 decode failed (rc=%s)\\n' \"$__b64_rc\"; "
        '__rc=127; '
        'else '
        '__sh=sh; command -v bash >/dev/null 2>&1 && __sh=bash; '
        'COLUMNS=512 LINES=64 TERM=dumb NO_COLOR=1 PAGER=cat SYSTEMD_PAGER=cat GIT_PAGER=cat '
        '"$__sh" -c "$__c" </dev/null 2>&1; '
        '__rc=$?; '
        'fi; '
        f"printf '\\n__HOP_%s_%s:%d__\\n' E {nonce} \"$__rc\"; "
        'exit 0; }\n'
    )
    return script.encode('ascii')


def _clean_terminal_output(raw_bytes: bytes) -> str:
    """Decode UTF-8 safely, strip residual ANSI escape sequences, and normalize CRLF to LF."""
    text = raw_bytes.decode('utf-8', errors='replace')
    text = _ANSI_ESCAPE_RE.sub('', text)
    text = text.replace('\r\n', '\n')
    return text


def _unlock_forwarder_console_session(server: Any, token: str) -> tuple[bool, str | None]:
    """Mark the temporary SSO token as console-unlocked in local forwarder.db with explicit commit.

    Returns ``(unlocked_in_db, error_message)``. When no local ``forwarder.db``
    file exists and ``HOP_FORWARDER_DB`` was not explicitly set (e.g. unit
    tests driving an in-memory mock WebSocket server), returns ``(False, None)``
    so the caller can attempt the WebSocket handshake and diagnose any 403.
    """
    explicit_override = os.environ.get('HOP_FORWARDER_DB', '').strip()
    fwd_db: Path | None = None
    override_attr = getattr(server, 'forwarder_db', None)
    if override_attr:
        cand = Path(override_attr)
        if cand.is_file() and not cand.is_symlink():
            fwd_db = cand
        else:
            return False, f'无法访问指定的转发服务数据库（{cand}），请检查路径与读权限'
    else:
        server_db = getattr(server, 'db', None)
        if server_db:
            fwd_db = forwarder_db_for(Path(server_db))

    if fwd_db is None:
        if explicit_override:
            return (
                False,
                f'未找到 HOP_FORWARDER_DB 指定的转发服务数据库（{explicit_override}），'
                '请检查环境变量路径与 hop 进程读写权限',
            )
        return False, None

    try:
        # isolation_level=None runs in SQLite autocommit mode so closing() never rolls back.
        with closing(sqlite3.connect(str(fwd_db), timeout=5.0, isolation_level=None)) as fc:
            fc.execute('PRAGMA busy_timeout = 5000')
            cur = fc.execute(
                'UPDATE sessions SET console_unlocked_at = created_at WHERE token = ?',
                (token,),
            )
            if cur.rowcount == 0:
                return (
                    False,
                    f'转发服务数据库（{fwd_db}）中未找到刚签发的临时会话，'
                    '请确认 HOP_FORWARDER_DB 与当前运行的 hop-forwarder 实例一致',
                )
        return True, None
    except sqlite3.Error as exc:
        return (
            False,
            f'解锁转发服务终端会话失败（请检查 HOP_FORWARDER_DB={fwd_db} 及其目录写权限）：{exc}',
        )


def _make_result(
    *,
    ok: bool,
    blocked: bool = False,
    error: str = '',
    exit_code: int | None = None,
    output: str = '',
    truncated: bool = False,
    t0: float,
) -> dict[str, Any]:
    return {
        'ok': ok,
        'blocked': blocked,
        'error': error,
        'exit_code': exit_code,
        'output': output,
        'truncated': truncated,
        'duration_ms': max(0, int((time.monotonic() - t0) * 1000)),
    }


def execute_node_ssh(
    server: Any,
    *,
    forwarder_node_id: int,
    node_label: str = '',
    command: str,
    timeout_sec: int = 30,
    max_output_bytes: int = 65536,
) -> dict[str, Any]:
    """执行高危护栏检查 + 临时 SSO 会话 + forwarder.db console_unlocked_at 显式提交解锁 + 回环 RFC 6455 WebSSH WS 非交互命令执行 + finally revoke_sso。"""
    t0 = time.monotonic()

    if type(forwarder_node_id) is not int or forwarder_node_id <= 0:
        return _make_result(ok=False, error='无效的转发服务节点 ID（forwarder_node_id）', t0=t0)

    if not isinstance(command, str) or not command.strip():
        return _make_result(ok=False, error='SSH 命令不能为空', t0=t0)

    try:
        cmd_bytes = command.encode('utf-8')
    except UnicodeEncodeError as exc:
        return _make_result(ok=False, error=f'SSH 命令 UTF-8 编码无效：{exc}', t0=t0)

    if len(cmd_bytes) > MAX_COMMAND_BYTES:
        return _make_result(
            ok=False,
            error=f'SSH 命令长度超出限制（当前 {len(cmd_bytes)} 字节，上限 {MAX_COMMAND_BYTES} 字节）',
            t0=t0,
        )

    guard_reason = check_ssh_command_guardrail(command)
    if guard_reason is not None:
        return _make_result(ok=False, blocked=True, error=guard_reason, t0=t0)

    bridge = getattr(server, 'forwarder_bridge', None)
    if bridge is None or not getattr(bridge, 'enabled', False):
        return _make_result(
            ok=False,
            error='内置转发服务桥接未启用，无法连接受控节点 SSH',
            t0=t0,
        )

    try:
        timeout_val = float(timeout_sec)
    except (TypeError, ValueError):
        timeout_val = 30.0
    timeout_val = max(float(MIN_TIMEOUT_SEC), min(float(MAX_TIMEOUT_SEC), timeout_val))

    try:
        cap_bytes = int(max_output_bytes)
    except (TypeError, ValueError):
        cap_bytes = 65536
    cap_bytes = max(MIN_OUTPUT_BYTES, min(MAX_OUTPUT_BYTES, cap_bytes))

    label_prefix = f'节点「{node_label}」' if node_label else f'节点 #{forwarder_node_id}'

    if not _GLOBAL_SSH_SEM.acquire(timeout=SEM_ACQUIRE_TIMEOUT):
        return _make_result(
            ok=False,
            error='当前全局并发 SSH 排查任务已满（上限 4），请稍后重试',
            t0=t0,
        )
    try:
        node_sem = _get_node_semaphore(forwarder_node_id)
        if not node_sem.acquire(timeout=SEM_ACQUIRE_TIMEOUT):
            return _make_result(
                ok=False,
                error=f'{label_prefix}并发 SSH 排查任务已满（单节点上限 2），请稍后重试',
                t0=t0,
            )
        try:
            return _execute_node_ssh_locked(
                server=server,
                bridge=bridge,
                forwarder_node_id=forwarder_node_id,
                label_prefix=label_prefix,
                cmd_bytes=cmd_bytes,
                timeout_val=timeout_val,
                cap_bytes=cap_bytes,
                t0=t0,
            )
        finally:
            node_sem.release()
    finally:
        _GLOBAL_SSH_SEM.release()


def _execute_node_ssh_locked(
    *,
    server: Any,
    bridge: Any,
    forwarder_node_id: int,
    label_prefix: str,
    cmd_bytes: bytes,
    timeout_val: float,
    cap_bytes: int,
    t0: float,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_val
    sso_token = ''
    ws: _LoopbackWebSocket | None = None

    try:
        try:
            sso = bridge.issue_sso()
        except ForwarderBridgeError as exc:
            return _make_result(
                ok=False,
                error=f'签发转发服务临时会话失败：{exc}',
                t0=t0,
            )

        sso_token = str(sso.get('token') or '').strip() if isinstance(sso, dict) else ''
        if not sso_token:
            return _make_result(ok=False, error='转发服务未返回有效的临时会话令牌', t0=t0)

        unlocked_in_db, unlock_err = _unlock_forwarder_console_session(server, sso_token)
        if unlock_err is not None:
            return _make_result(ok=False, error=unlock_err, t0=t0)

        try:
            ws = _LoopbackWebSocket.connect(
                bridge.base_url,
                f'/api/nodes/{forwarder_node_id}/console',
                session_token=sso_token,
                deadline=deadline,
            )
        except _WebSocketHandshakeError as exc:
            if exc.status == 403 and not unlocked_in_db:
                return _make_result(
                    ok=False,
                    error=(
                        '转发服务拒绝终端连接（HTTP 403 终端未解锁）：'
                        '未能定位本地 forwarder.db 自动解锁会话，请检查 HOP_FORWARDER_DB 路径与写权限'
                    ),
                    t0=t0,
                )
            if exc.status == 404:
                return _make_result(ok=False, error=f'{label_prefix}在转发服务中不存在', t0=t0)
            return _make_result(
                ok=False,
                error=f'{label_prefix} WebSSH 握手被拒绝（HTTP {exc.status}）：{exc.message}',
                t0=t0,
            )
        except (TimeoutError, socket.timeout):
            return _make_result(
                ok=False,
                error=f'{label_prefix} WebSSH 握手超时（>{int(timeout_val)}s）',
                t0=t0,
            )
        except OSError as exc:
            return _make_result(
                ok=False,
                error=f'{label_prefix}连接转发服务 WebSSH 失败：{exc}',
                t0=t0,
            )

        nonce = secrets.token_hex(8)
        nonce_b = nonce.encode('ascii')
        begin_re = re.compile(rb'__HOP_B_' + nonce_b + rb'__\r?\n')
        end_re = re.compile(rb'\r?\n__HOP_E_' + nonce_b + rb':(-?\d+)__')

        # 1. Expand virtual terminal dimensions & send base64-wrapped composite block.
        # Ignore transient write reset if peer already queued a closeWithReason Text frame.
        wrapper_payload = _build_pty_wrapper_script(cmd_bytes, nonce)
        try:
            ws.send_frame(0x1, b'{"cols":512,"rows":64}', deadline=deadline)
            ws.send_frame(0x2, wrapper_payload, deadline=deadline)
        except (TimeoutError, socket.timeout):
            return _make_result(
                ok=False,
                error=f'{label_prefix} SSH 命令发送超时（超过 {int(timeout_val)} 秒）',
                t0=t0,
            )
        except OSError:
            # Peer may have failed DialConsole immediately and closed after sending a Text error frame;
            # fall through to recv_message() so we extract the exact failure reason.
            pass

        in_body = False
        pre_buf = bytearray()
        kept_buf = bytearray()
        tail_buf = bytearray()
        tail_start_offset = 0
        total_body_rx = 0

        def feed_body(chunk: bytes) -> tuple[bool, int | None, bytes, bool]:
            """Feed body bytes and detect end marker across arbitrary frame/truncation boundaries."""
            nonlocal tail_start_offset, total_body_rx
            if not chunk:
                return False, None, b'', False

            if len(kept_buf) < cap_bytes:
                need = cap_bytes - len(kept_buf)
                kept_buf.extend(chunk[:need])

            total_body_rx += len(chunk)
            tail_buf.extend(chunk)

            m_end = end_re.search(tail_buf)
            if m_end is not None:
                body_true_len = tail_start_offset + m_end.start()
                rc = int(m_end.group(1).decode('ascii'))
                is_trunc = body_true_len > cap_bytes
                raw_out = bytes(kept_buf[:min(len(kept_buf), body_true_len)])
                return True, rc, raw_out, is_trunc

            # Trim sliding tail to 512B while always preserving >=128B overlap
            # from previously received bytes so split markers cannot slip past.
            if len(tail_buf) > TAIL_WINDOW_BYTES:
                keep_len = max(TAIL_OVERLAP_BYTES, TAIL_WINDOW_BYTES)
                drop = len(tail_buf) - keep_len
                del tail_buf[:drop]
                tail_start_offset += drop

            return False, None, b'', False

        while True:
            try:
                msg = ws.recv_message(deadline)
            except (TimeoutError, socket.timeout):
                # Best-effort Ctrl-C to interrupt foreground process before session revocation.
                try:
                    ws.send_frame(0x2, b'\x03')
                    ws.send_frame(0x8, b'\x03\xe8')
                except OSError:
                    pass
                return _make_result(
                    ok=False,
                    error=f'{label_prefix} SSH 命令执行超时（超过 {int(timeout_val)} 秒），已强制中断会话',
                    output=_clean_terminal_output(bytes(kept_buf)) if in_body and kept_buf else '',
                    truncated=total_body_rx > cap_bytes,
                    t0=t0,
                )
            except (OSError, ValueError) as exc:
                return _make_result(
                    ok=False,
                    error=f'{label_prefix} SSH 终端传输异常：{exc}',
                    t0=t0,
                )

            if msg is None:
                return _make_result(
                    ok=False,
                    error=f'{label_prefix}远端 SSH 会话在命令完成前意外断开',
                    output=_clean_terminal_output(bytes(kept_buf)) if in_body and kept_buf else '',
                    truncated=total_body_rx > cap_bytes,
                    t0=t0,
                )

            opcode, data = msg
            if opcode == 0x1:
                # the forwarder's closeWithReason sends a Text frame explaining why SSH failed.
                reason = data.decode('utf-8', errors='replace').strip()
                return _make_result(
                    ok=False,
                    error=reason or f'{label_prefix}连接失败',
                    t0=t0,
                )

            if opcode == 0x8:
                reason = data.decode('utf-8', errors='replace').strip()
                detail = f'：{reason}' if reason else ''
                return _make_result(
                    ok=False,
                    error=f'{label_prefix}远端 SSH 终端已关闭{detail}',
                    output=_clean_terminal_output(bytes(kept_buf)) if in_body and kept_buf else '',
                    truncated=total_body_rx > cap_bytes,
                    t0=t0,
                )

            if opcode != 0x2 or not data:
                continue

            if not in_body:
                pre_buf.extend(data)
                m_begin = begin_re.search(pre_buf)
                if m_begin is not None:
                    in_body = True
                    after_begin = bytes(pre_buf[m_begin.end():])
                    pre_buf.clear()
                    # Initialize sliding tail cleanly from body offset 0.
                    tail_buf.clear()
                    tail_start_offset = 0
                    done, rc, raw_out, is_trunc = feed_body(after_begin)
                    if done:
                        try:
                            ws.send_frame(0x8, b'\x03\xe8')
                        except OSError:
                            pass
                        return _make_result(
                            ok=True,
                            exit_code=rc,
                            output=_clean_terminal_output(raw_out),
                            truncated=is_trunc,
                            t0=t0,
                        )
                elif len(pre_buf) > PRE_MARKER_WINDOW_BYTES:
                    # Keep the last 256B so a split begin marker across frames still matches.
                    del pre_buf[:-256]
            else:
                done, rc, raw_out, is_trunc = feed_body(data)
                if done:
                    try:
                        ws.send_frame(0x8, b'\x03\xe8')
                    except OSError:
                        pass
                    return _make_result(
                        ok=True,
                        exit_code=rc,
                        output=_clean_terminal_output(raw_out),
                        truncated=is_trunc,
                        t0=t0,
                    )
    finally:
        if ws is not None:
            ws.close()
        if sso_token:
            try:
                bridge.revoke_sso(sso_token)
            except Exception:
                pass
