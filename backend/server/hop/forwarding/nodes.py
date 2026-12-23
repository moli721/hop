"""Forwarding on a machine: its connection settings, what the admin shows of it, and taking it off again."""
from __future__ import annotations

import re
import sqlite3
from typing import Any

from hop.errors import Problem
from hop.forwarding.engine import EngineError
from hop.nodes.fields import text

SSH_DEPLOY_SECONDS = 110.0  # the engine sets the machine up and installs the probe meanwhile
DELETE_SECONDS = 70.0  # work queued on the machine is finished first
_SHOWN = (
    'host', 'ssh_port', 'ssh_user', 'auth_type', 'port_start', 'port_end', 'via_node_id', 'skip_udp_probe',
    'ipv6_entry', 'ipv6_address', 'arch', 'os_id', 'status', 'last_seen', 'realm_version', 'udp_capable', 'ipv6_capable',
)


def validate_connection(config: object, *, allow_auto: bool = False) -> dict:
    """How to reach a machine and which ports it may use. With `allow_auto` the machine may tell host and port itself."""
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise Problem(400, '转发配置格式错误')
    host = config.get('host') or ''
    if (not isinstance(host, str) or (not host and not allow_auto)
            or any(ch.isspace() or not ch.isprintable() for ch in host)):
        raise Problem(400, '请填写不含空白字符的连接 IP 或域名')
    user = text(config, 'ssh_user', 128, True) if 'ssh_user' in config else 'root'
    result: dict = {'host': host, 'ssh_user': user}
    for key, default in (('ssh_port', 0 if allow_auto else 22), ('port_start', 10000), ('port_end', 65535)):
        port = config.get(key, default)
        minimum = 0 if allow_auto and key == 'ssh_port' else 1
        if type(port) is not int or not minimum <= port <= 65535:
            raise Problem(400, 'SSH 端口与端口池范围必须为 1–65535 的整数')
        result[key] = port
    if result['port_start'] > result['port_end']:
        raise Problem(400, '端口池起始端口不能大于结束端口')
    via = config.get('via_node_id')
    if via is not None and (type(via) is not int or not 0 < via < 2**63):
        raise Problem(400, '请选择有效的跳板机')
    result['via_node_id'] = via
    skip = config.get('skip_udp_probe', False)
    if type(skip) is not bool:
        raise Problem(400, 'skip_udp_probe 必须为布尔值')
    result['skip_udp_probe'] = skip
    return result


def validate_ssh_connection(config: object) -> dict:
    """The same with a login. On edit, an empty secret keeps the stored one."""
    result = validate_connection(config)
    auth, credential = config.get('auth_type', 'key'), config.get('secret') or ''
    if auth not in ('key', 'password') or not isinstance(credential, str):
        raise Problem(400, 'SSH 认证方式或凭据格式错误')
    return {**result, 'auth_type': auth, 'secret': credential, 'ipv6_entry': text(config, 'ipv6_entry', 128)}


def check_jump_host(c: sqlite3.Connection, config: dict) -> None:
    via = config['via_node_id']
    if via is not None and not c.execute('SELECT 1 FROM forwarding_nodes WHERE id=?', (via,)).fetchone():
        raise Problem(400, '选择的跳板机不存在，或还没有开启转发')


def forwarding_details(c: sqlite3.Connection, node_id: int | None = None) -> dict[int, dict[str, Any]]:
    """What the admin shows of one machine or of all with forwarding, by id. Never the credentials."""
    rows = c.execute(
        f'SELECT id,{",".join(_SHOWN)},'
        '(SELECT count(DISTINCT route_id) FROM route_hops WHERE node_id=f.id) AS route_count,'
        '(SELECT count(*) FROM singbox_users WHERE node_id=f.id) AS singbox_count '
        'FROM forwarding_nodes f WHERE ? IS NULL OR id=?', (node_id, node_id))
    details = {}
    for row in rows:
        shown = dict(row)
        for key in ('skip_udp_probe', 'udp_capable', 'ipv6_capable'):
            shown[key] = None if shown[key] is None else bool(shown[key])
        # Go writes "2026-01-02 03:04:05.6 +0000 UTC".
        seen = re.match(r'(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)', shown['last_seen'] or '')
        shown['last_seen'] = f'{seen[1]}T{seen[2]}Z' if seen else None
        details[shown.pop('id')] = shown
    return details


def remove_forwarding(server: Any, node_id: int, *, actor: str, ip: str = '', records_only: bool = False) -> None:
    """Have the engine clean a machine up before Hop forgets it. Hold no lock meanwhile: it may take a while.

    A machine that cannot be reached only loses its records. One that routes or other machines
    still need is refused.
    """
    with server.connection() as c:
        if not c.execute('SELECT 1 FROM forwarding_nodes WHERE id=?', (node_id,)).fetchone():
            return
        needed = c.execute('SELECT 1 FROM route_hops WHERE node_id=? UNION ALL '
                           'SELECT 1 FROM forwarding_nodes WHERE via_node_id=?', (node_id, node_id)).fetchone()
    if not server.engine.enabled:
        if needed:
            raise EngineError(409, '还有链路经过这台机器，或有机器用它做跳板，请先处理好再删除', 'node_in_use')
        return
    for query in ('?force=1',) if records_only else ('', '?force=1'):
        try:
            server.engine.call('DELETE', f'/nodes/{node_id}{query}', actor=actor, ip=ip, timeout=DELETE_SECONDS)
            return
        except EngineError as exc:
            if exc.status == 404:
                return
            if exc.code == 'node_unreachable' and not query:
                continue
            if exc.status == 409:
                raise EngineError(409, exc.message, 'node_in_use') from exc
            raise EngineError(502, f'转发没有清理成功，机器已保留：{exc.message}', exc.code) from exc
