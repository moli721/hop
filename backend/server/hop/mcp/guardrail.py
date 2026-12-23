"""Refuses shell commands that would wreck a machine or lock everyone out of it."""
from __future__ import annotations

from itertools import takewhile
import re

MAX_NESTED_SCRIPTS = 4

_FORK_BOMB_RE = re.compile(
    r':\s*\(\s*\)\s*\{[^}]*:\s*\|\s*:[^}]*&[^}]*\}'
    r'|\b([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*\)\s*\{[^}]*\b\1\b\s*\|\s*\b\1\b[^}]*&[^}]*\}'
)
_SYSRQ_WRITE_RE = re.compile(r'>>?\s*[\'"]?/proc/sysrq-trigger\b|\b/proc/sysrq-trigger\b.*<<?')
_BENIGN_REDIRECT_RE = re.compile(r'\b[12]?>\s*/dev/null\b|&>\s*/dev/null\b|\b[12]>&[12]\b')
_BLOCK_DEVICE = (
    r'/dev/(?:sd[a-z]\d*|vd[a-z]\d*|xvd[a-z]\d*|nvme\d+n\d+(?:p\d+)?|'
    r'mmcblk\d+(?:p\d+)?|hd[a-z]\d*|md\d+|dm-\d+|loop\d+|disk\b)'
)
_BLOCK_DEVICE_REDIRECT_RE = re.compile(rf'(?:^|[^0-9&])>>?\s*[\'"]?{_BLOCK_DEVICE}\b')
_BLOCK_DEVICE_DD_RE = re.compile(rf'of=[\'"]?{_BLOCK_DEVICE}')
_SENSITIVE_REDIRECT_RE = re.compile(
    r'(?:^|[^0-9&])>>?\s*[\'"]?[^\s;|&)]*'
    r'(?:authorized_keys\b|/etc/shadow\b|/etc/gshadow\b|/etc/sudoers(?:\.d\b|\b)|/etc/ssh/sshd_config\b)'
)

_SYSTEM_DIRS = {'/', '/bin', '/sbin', '/usr', '/etc', '/boot', '/lib', '/lib64', '/root'}
_NEVER_FIND_DELETE = _SYSTEM_DIRS | {'/var'}
_NEVER_RM = _NEVER_FIND_DELETE | {
    '/*', '/bin/*', '/sbin/*', '/usr/*', '/usr/bin', '/usr/sbin', '/usr/lib', '/usr/local',
    '/etc/*', '/etc/ssh', '/etc/systemd', '/boot/*', '/var/*', '/var/lib', '/lib/*', '/lib64/*',
    '/root/*', '/proc', '/sys', '/dev', '~', '~/*', '$HOME', '$HOME/*', '${HOME}', '${HOME}/*',
}
_SENSITIVE_FILES = ('authorized_keys', '/etc/shadow', '/etc/gshadow', '/etc/sudoers', '/etc/ssh/sshd_config')
_FILE_CHANGERS = {
    'rm', 'unlink', 'mv', 'cp', 'install', 'tee', 'truncate', 'chmod', 'chown', 'chgrp', 'chattr', 'dd', 'sponge',
}
_DISK_ERASERS = {
    'mkfs', 'mke2fs', 'mkswap', 'wipefs', 'shred', 'blkdiscard', 'sfdisk', 'cfdisk', 'gdisk', 'sgdisk',
}
_PROTECTED_SERVICES = {
    'ssh', 'sshd', 'ssh.socket', 'sshd.socket', 'networking', 'systemd-networkd', 'networkmanager',
    'hop-agent', 'hop-forwarder-agent',
}
_SHELLS = {'sh', 'bash', 'dash', 'ash', 'zsh', 'ksh'}

# Commands that run the rest of their line, and those of their options that take a value.
_WRAPPERS = {
    'sudo': {'-u', '-g', '-C', '-D', '-R', '-T', '-h', '-p', '-r', '-t', '-U'},
    'env': {'-u', '-C', '-S'},
    'command': set(),
    'exec': {'-a'},
    'nice': {'-n'},
    'ionice': {'-c', '-n', '-p', '-P', '-u'},
    'timeout': {'-k', '-s', '--kill-after', '--signal'},
    'time': {'-f', '-o', '--format', '--output'},
    'nohup': set(),
    'setsid': set(),
    'builtin': set(),
    'busybox': set(),
}

_ASSIGNMENT_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_]*=.*$')
_PAREN_PIECE_RE = re.compile(r"""'[^']*'?|"(?:\\.|[^"\\])*"?|\\.|.""", re.S)
_BACKTICK_RE = re.compile(r'((?:\\[`\\$]|[^`])*)`?')


def check_ssh_command_guardrail(command: str) -> str | None:
    """安全放行返回 None；命中高危拦截规则返回简明中文拦截原因字符串。"""
    if not isinstance(command, str):
        return None
    reason = _refuse_script(command, 0)
    return reason and f'高危命令拦截：{reason}'


def _refuse_script(script: str, depth: int) -> str | None:
    if depth > MAX_NESTED_SCRIPTS:
        return None
    if '\x00' in script:
        return '命令包含非法空字节（NUL）'
    if _FORK_BOMB_RE.search(script):
        return '禁止执行 Fork 炸弹'
    if _SYSRQ_WRITE_RE.search(script):
        return '禁止写入 /proc/sysrq-trigger 触发内核崩溃或强制重启'
    redirects = _BENIGN_REDIRECT_RE.sub(' ', script)
    if _BLOCK_DEVICE_REDIRECT_RE.search(redirects):
        return '禁止将输出直接重定向覆写块设备（/dev/*）'
    if _SENSITIVE_REDIRECT_RE.search(redirects):
        return '禁止重定向覆盖 authorized_keys、/etc/shadow、/etc/sudoers 或 sshd_config'

    commands, inner_scripts = _split_script(script)
    for inner in inner_scripts:
        if reason := _refuse_script(inner, depth + 1):
            return reason
    for words in commands:
        prog, args = _unwrap(words)
        for inner in _scripts_in_arguments(prog, args):
            if reason := _refuse_script(inner, depth + 1):
                return reason
        if reason := _refuse_command(prog, args):
            return reason
    return None


def _split_script(script: str) -> tuple[list[list[str]], list[str]]:
    """The simple commands of a script as lists of words, and the scripts inside its $(…) and `…`."""
    commands: list[list[str]] = [[]]
    inner_scripts: list[str] = []
    word: str | None = None  # None between two words
    in_quotes = False
    i = 0
    while i < len(script):
        char, after = script[i], script[i + 1:i + 2]
        if char == '$' and after == '(':
            end = _closing_paren(script, i + 2)
            inner_scripts.append(script[i + 2:end])
            word, i = word or '', end + 1
        elif char == '`':
            inner = _BACKTICK_RE.match(script, i + 1)
            inner_scripts.append(re.sub(r'\\([`\\$])', r'\1', inner[1]))
            word, i = word or '', inner.end()
        elif char == '"':
            word, i, in_quotes = word or '', i + 1, not in_quotes
        elif in_quotes:
            if char == '\\' and after and after in '"\\$`\n':
                char, i = after, i + 1
            word, i = word + char, i + 1
        elif char == "'":
            end = script.find("'", i + 1)
            end = len(script) if end < 0 else end
            word, i = (word or '') + script[i + 1:end], end + 1
        elif char == '\\':
            if after not in ('', '\n'):
                word = (word or '') + after
            i += 2
        elif char == '#' and word is None:
            i = script.find('\n', i)
            if i < 0:
                break
        elif char in ' \t\r;\n(){}|&' and not _is_part_of_redirect(script, i):
            if word is not None:
                commands[-1].append(word)
                word = None
            if char not in ' \t\r':
                commands.append([])
            i += 2 if char in '|&' and after == char else 1
        else:
            word, i = (word or '') + char, i + 1
    if word is not None:
        commands[-1].append(word)
    return commands, inner_scripts


def _is_part_of_redirect(script: str, i: int) -> bool:
    """The & of 2>&1 and of &> does not end a command."""
    return script[i] == '&' and (script[i - 1:i] in ('>', '<') or script[i + 1:i + 2] == '>')


def _closing_paren(script: str, start: int) -> int:
    depth = 1
    for piece in _PAREN_PIECE_RE.finditer(script, start):
        depth += {'(': 1, ')': -1}.get(piece[0], 0)
        if depth == 0:
            return piece.start()
    return len(script)


def _unwrap(words: list[str]) -> tuple[str, list[str]]:
    """The program a command really runs, behind variables, sudo and the like, and its arguments."""
    rest = list(words)
    while rest:
        word = rest.pop(0)
        if _ASSIGNMENT_RE.match(word):
            continue
        prog = word.rsplit('/', 1)[-1].lstrip('\\')
        if prog not in _WRAPPERS:
            return prog, rest
        while rest and (rest[0].startswith('-') or prog == 'env' and _ASSIGNMENT_RE.match(rest[0])):
            option = rest.pop(0)
            if prog == 'command' and 'v' in option.lower():
                return prog, []  # only looks the program up
            if option in _WRAPPERS[prog]:
                del rest[:1]
            if prog == 'nice':
                break
        if prog == 'timeout':
            del rest[:1]
    return '', []


def _scripts_in_arguments(prog: str, args: list[str]) -> list[str]:
    options = list(zip(args, args[1:]))
    if prog in _SHELLS:
        return [script for option, script in options if re.match(r'-[^-]*c', option)][:1]
    if prog == 'eval':
        return [' '.join(args)]
    if prog == 'su':
        return [script for option, script in options if option in ('-c', '--command')]
    return []


def _normalize_path(raw: str) -> str:
    """Collapse slashes, keeping a lone / and a trailing /*."""
    path = re.sub(r'/+', '/', raw.strip())
    if path.endswith('/*') or path == '/':
        return path
    return path.rstrip('/')


def _refuse_command(prog: str, args: list[str]) -> str | None:
    operands = [a for a in args if not a.startswith('-')]
    lowered = [a.lower() for a in operands]

    if prog == 'rm':
        if any(a.split('=')[0] == '--no-preserve-root' for a in args):
            return '禁止执行 rm --no-preserve-root'
        options_end = args.index('--') if '--' in args else len(args)
        for path in [a for a in args[:options_end] if not a.startswith('-')] + args[options_end + 1:]:
            path = _normalize_path(path)
            if path in _NEVER_RM:
                return f'禁止删除根目录或系统核心路径（{path}）'
            if path.startswith(('/var/lib/hop', '/etc/hop')):
                return f'禁止删除监控或转发核心数据目录（{path}）'

    if prog == 'find' and ('-delete' in args or 'rm' in args and ('-exec' in args or '-execdir' in args)):
        roots = [_normalize_path(a) for a in takewhile(lambda a: not a.startswith('-') and a not in ('!', '('), args)]
        if not roots or not _NEVER_FIND_DELETE.isdisjoint(roots):
            return '禁止在根目录或系统核心目录执行 find -delete 批量删除'

    if prog in _DISK_ERASERS or prog.startswith('mkfs.'):
        return f'禁止执行磁盘格式化、分区改写或擦除命令（{prog}）'
    if prog == 'fdisk' and [a for a in args if not a.startswith('/dev/')] not in (['-l'], ['--list']):
        return '禁止执行 fdisk 修改磁盘分区表（只读查看请使用 fdisk -l 或 lsblk）'
    if prog == 'parted' and (
        {'-l', '--list', 'print'}.isdisjoint(args)
        or not {'mklabel', 'mkpart', 'rm', 'resizepart', 'mktable'}.isdisjoint(args)
    ):
        return '禁止执行 parted 修改磁盘分区表'
    if prog == 'dd':
        for a in args:
            if _BLOCK_DEVICE_DD_RE.match(a):
                return f'禁止使用 dd 覆写块设备（{a}）'

    if prog in ('reboot', 'poweroff', 'halt', 'shutdown', 'kexec'):
        return f'禁止通过 MCP 执行整机关机或重启命令（{prog}）'
    if prog in ('init', 'telinit') and not {'0', '6'}.isdisjoint(args):
        return f'禁止通过 {prog} 切换关机或重启运行级别'
    if prog == 'systemctl' and operands:
        action = lowered[0]
        if action in ('reboot', 'poweroff', 'halt', 'kexec', 'rescue', 'emergency', 'suspend', 'hibernate', 'hybrid-sleep'):
            return f'禁止通过 systemctl 触发整机 {action}'
        if action in ('stop', 'disable', 'mask', 'kill'):
            for unit in operands[1:]:
                if unit.lower().removesuffix('.service') in _PROTECTED_SERVICES:
                    return f'禁止 {action} 关键系统或受控探针服务（{unit}）'
    if prog in ('service', 'rc-service') and len(operands) >= 2:
        if lowered[1] in ('stop', 'kill', 'disable') and lowered[0].removesuffix('.service') in _PROTECTED_SERVICES:
            return f'禁止停止关键服务（{operands[0]}）'

    if prog == 'kill' and ('-1' in args or any(
        a == '1' and before not in ('-s', '-n') for before, a in zip(['', *args], args)
    )):
        return '禁止通杀系统全部进程（-1）或终止 PID 1'
    if prog in ('pkill', 'killall'):
        for daemon in ('sshd', 'systemd', 'init', 'hop-agent', 'hop-forwarder-agent'):
            if daemon in lowered:
                return f'禁止批量终止关键守护进程（{daemon}）'

    if prog in ('chpasswd', 'userdel', 'deluser'):
        return f'禁止修改系统账户口令或删除系统用户（{prog}）'
    if prog == 'passwd' and {'-S', '--status'}.isdisjoint(args):
        return '禁止通过 passwd 修改系统用户登录密码'
    if any(name in a for a in args for name in _SENSITIVE_FILES):
        if prog in _FILE_CHANGERS:
            return f'禁止使用 {prog} 删除或修改 authorized_keys、/etc/shadow、/etc/sudoers 或 sshd_config'
        if prog == 'sed' and any(a.startswith(('-i', '--in-place')) for a in args):
            return '禁止使用 sed -i 原地修改系统关键鉴权文件'
        if prog in ('perl', 'ruby') and any(a.startswith('-') and 'i' in a for a in args):
            return f'禁止使用 {prog} -i 原地修改系统关键鉴权文件'
        if prog in ('python', 'python3') and re.search(r'open\(|write|unlink|remove|replace|chmod', ' '.join(args)):
            return '禁止通过脚本改写或删除系统关键鉴权文件'
    if prog in ('chmod', 'chown', 'chgrp') and any(_normalize_path(a) in _SYSTEM_DIRS | {'/*'} for a in operands):
        return f'禁止对根目录或核心系统目录批量执行 {prog}'

    if prog in ('iptables', 'ip6tables'):
        line = ' '.join(args).upper()
        if re.search(r'(?:^|\s)-P\s+INPUT\s+(?:DROP|REJECT)\b', line):
            return f'禁止将 {prog} INPUT 默认策略设为 DROP/REJECT 以防节点 SSH 失联'
        if re.search(r'(?:^|\s)(?:-F|--FLUSH)(?:\s|$)', line) and '-T NAT' not in line:
            return f'禁止直接清空 {prog} 过滤链以避免锁死节点 SSH'
        if '--DPORT 22' in line and ('DROP' in line or 'REJECT' in line):
            return f'禁止在 {prog} 中封禁 SSH 22 端口'
    if prog == 'nft' and lowered[:2] == ['flush', 'ruleset']:
        return '禁止执行 nft flush ruleset 清空全部防火墙规则集'
    if prog == 'ufw' and lowered and (
        lowered[0] in ('enable', 'reset')
        or lowered[0] in ('deny', 'reject') and not {'22', '22/tcp', 'ssh', 'openssh'}.isdisjoint(lowered[1:])
    ):
        return '禁止通过 ufw 封禁 SSH 或盲目重置防火墙以免失联'
    if prog == 'ip' and len(lowered) >= 4 and lowered[0].startswith('l') and lowered[1] == 'set' and 'down' in lowered[2:]:
        interface = lowered[3] if lowered[2] == 'dev' else lowered[2]
        if interface != 'lo' and not interface.startswith(('veth', 'tun', 'tap', 'wg', 'docker', 'br-')):
            return f'禁止关闭宿主机物理/主网卡接口（{interface}）'
    if prog == 'ifconfig' and 'down' in lowered[1:] and lowered[0] != 'lo':
        return f'禁止关闭宿主机网络接口（{lowered[0]}）'
    return None
