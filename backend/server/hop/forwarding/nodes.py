"""How monitored machines and forwarding machines belong together."""
from __future__ import annotations

import re
import sqlite3
import time

from hop.audit import audit
from hop.errors import Problem
from hop.monitoring.traffic_ledger import serialize_tests_config, serialize_traffic_config
from hop.nodes.fields import text
from hop.nodes.sorting import next_node_sort_order
from hop.schema import next_node_id


def validate_forwarder_enroll_config(config: object, *, allow_auto: bool = False) -> dict:
    """Whitelist the Go enrollment fields. Only server configuration may set base_url."""
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise Problem(400, '转发配置格式错误')
    host = config.get('host', '')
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
    for key, default in (('skip_udp_probe', False), ('install_agent', True)):
        value = config.get(key, default)
        if type(value) is not bool:
            raise Problem(400, f'{key} 必须为布尔值')
        result[key] = value
    return result


def validate_forwarder_node_update(config: object) -> dict:
    """An empty secret preserves the existing credential on edit."""
    if not isinstance(config, dict):
        raise Problem(400, '转发配置格式错误')
    result = validate_forwarder_enroll_config(config)
    del result['install_agent']
    auth = config.get('auth_type', 'key')
    credential = config.get('secret', '')
    if auth not in ('key', 'password') or not isinstance(credential, str):
        raise Problem(400, 'SSH 认证方式或凭据格式错误')
    return {**result, 'auth_type': auth, 'secret': credential,
            'ipv6_entry': text(config, 'ipv6_entry', 128)}


def redact_forwarder_text(value: str) -> str:
    return re.sub(r'[0-9]{5,16}:[A-Za-z0-9_-]{20,80}', '[已隐藏]', value)


def forwarder_admin_data(data: dict) -> dict:
    """Avoid echoing credentials from nested bridge responses or audit details."""
    def clean(value):
        if isinstance(value, dict):
            return forwarder_admin_data(value)
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, str):
            return redact_forwarder_text(value)
        return value

    return {key: clean(value) for key, value in data.items()
            if key.lower() not in ('bot_token', 'token', 'secret', 'password', 'private_key', 'monitor_command')}


def link_forwarder_node(c: sqlite3.Connection, nid: int, fid: int) -> None:
    """A confirmed issuance supersedes address guesses and previous manual unlinks."""
    c.execute('INSERT OR REPLACE INTO forwarder_node_links(monitor_node_id,forwarder_node_id,linked_at) '
              'VALUES (?,?,?)', (nid, fid, int(time.time())))
    c.execute('DELETE FROM forwarder_manual_unlinks WHERE monitor_node_id=?', (nid,))
    c.execute('DELETE FROM forwarder_pending_tickets WHERE monitor_node_id=?', (nid,))
    c.execute('DELETE FROM forwarder_ssh_deployments WHERE monitor_node_id=?', (nid,))


def create_forwarder_asset(c: sqlite3.Connection, preset: dict) -> int:
    """Create an unpublished asset without issuing a Hop credential."""
    nid = next_node_id(c)
    group = preset.get('group_name', '')
    c.execute(
        """INSERT INTO nodes(id,name,provider,location,specs,price,expires_at,auto_renew,
               renew_cycle,group_name,group_manual,sort_order,traffic_config_json,tests_config_json,
               published,auto_publish,agent_hash)
           VALUES (?,?,?,?,'',?,?,?,?,?,?,?,?,?,0,0,NULL)""",
        (nid, preset['name'], preset.get('provider', ''), preset.get('location', ''),
         preset.get('price', ''), preset.get('expires_at', ''), int(preset.get('auto_renew', False)),
         preset.get('renew_cycle', ''), group, int(bool(group)), next_node_sort_order(c),
         serialize_traffic_config(preset.get('traffic_config')), serialize_tests_config(preset.get('tests_config'))),
    )
    audit(c, 'create', nid, detail='仅后台转发')
    return nid
