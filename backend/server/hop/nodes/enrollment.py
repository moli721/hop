"""One-line install commands for new machines."""
from __future__ import annotations

import json
import sqlite3
from shlex import quote

from hop.accounts import digest
from hop.audit import audit
from hop.errors import Problem
from hop.monitoring.traffic_ledger import (
    apply_cycle_used_target, parse_tests_config, serialize_tests_config, serialize_traffic_config, validate_tests_config,
    validate_traffic_config,
)
from hop.nodes.fields import text
from hop.nodes.renewal import expiry_fields
from hop.nodes.sorting import next_node_sort_order
from hop.schema import next_node_id


def new_node_settings(body: dict) -> dict:
    """Validate the expiry, traffic and probe settings of a machine about to be added."""
    expires_at, auto_renew, renew_cycle = expiry_fields(body)
    try:
        traffic, used_bytes = validate_traffic_config(body.get('traffic_config'))
        tests = validate_tests_config(body.get('tests_config'))
    except ValueError as e:
        raise Problem(400, str(e)) from None
    if used_bytes is not None and traffic['limit_bytes'] > 0:
        traffic = apply_cycle_used_target(None, None, traffic, expires_at, used_bytes)
    return {
        'expires_at': expires_at, 'auto_renew': auto_renew, 'renew_cycle': renew_cycle,
        'traffic_config': traffic, 'tests_config': tests,
    }


def enrollment_preset(ebody: dict) -> dict:
    """Validate the same preset for the admin API and local operator CLI."""
    settings = new_node_settings(ebody)
    if settings['traffic_config']['limit_bytes'] <= 0:
        settings['traffic_config'] = None
    if settings['tests_config'] == parse_tests_config(None):
        settings['tests_config'] = None
    return {
        **{key: text(ebody, key, limit) for key, limit in (
            ('name', 100), ('provider', 100), ('location', 100), ('price', 70), ('group_name', 80),
        )},
        **settings,
    }


def insert_node(c: sqlite3.Connection, preset: dict, auto_publish: bool = False, **columns: object) -> int:
    """Add a machine with these settings; `columns` are written as they are."""
    group = preset.get('group_name', '')
    columns = {
        'id': next_node_id(c), 'name': preset['name'],
        **{key: preset.get(key, '') for key in ('provider', 'location', 'specs', 'price', 'expires_at', 'renew_cycle')},
        'auto_renew': int(preset.get('auto_renew', False)),
        'group_name': group, 'group_manual': int(bool(group)),
        'auto_publish': int(auto_publish), 'sort_order': next_node_sort_order(c),
        'traffic_config_json': serialize_traffic_config(preset.get('traffic_config')),
        'tests_config_json': serialize_tests_config(preset.get('tests_config')),
        **columns,
    }
    c.execute(f'INSERT INTO nodes({",".join(columns)}) VALUES({",".join("?" * len(columns))})', tuple(columns.values()))
    return columns['id']


def pack_preset(preset: dict) -> str | None:
    return json.dumps(preset, ensure_ascii=False) if any(preset.values()) else None


def store_enrollment(c: sqlite3.Connection, token: str, now: int, deadline: int,
                     auto_publish: bool, preset: dict, *, detail: str = '') -> None:
    """Enforce the pending ticket limit inside the caller's write transaction."""
    c.execute('DELETE FROM quick_enrollments WHERE expires<=?', (now,))
    if c.execute('SELECT count(*) FROM quick_enrollments').fetchone()[0] >= 256:
        raise Problem(429, '未使用的接入命令已达上限，旧命令 15 分钟后自动失效，请稍后再生成')
    c.execute('INSERT INTO quick_enrollments(hash,expires,auto_publish,preset_json) VALUES (?,?,?,?)',
              (digest(token), deadline, int(auto_publish), pack_preset(preset)))
    audit(c, 'enrollment', detail=detail)


def build_monitor_install_shell(origin: str, token: str) -> str:
    """What the administrator runs on the machine; it installs everything the ticket is for."""
    return f"curl -fsSL {quote(origin + '/enroll.sh')} | sh -s -- {quote(origin)} {quote(token)}"
