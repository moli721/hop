"""One-line install commands for new machines."""
from __future__ import annotations

import json
import sqlite3
from shlex import quote

from hop.accounts import digest
from hop.audit import audit
from hop.errors import Problem
from hop.monitoring.traffic_ledger import (
    apply_cycle_used_target, validate_tests_config, validate_traffic_config,
)
from hop.nodes.fields import text
from hop.nodes.renewal import expiry_fields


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
    if all(settings['tests_config'].values()):
        settings['tests_config'] = None
    return {
        **{key: text(ebody, key, limit) for key, limit in (
            ('name', 100), ('provider', 100), ('location', 100), ('price', 70), ('group_name', 80),
        )},
        **settings,
    }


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
    """Mirror admin.js installCommand for a fresh POSIX probe installation."""
    return f"curl -fsSL {quote(origin + '/enroll.sh')} | sh -s -- {quote(origin)} {quote(token)}"
