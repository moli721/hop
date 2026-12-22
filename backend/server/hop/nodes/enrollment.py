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
from hop.nodes.renewal import validate_auto_renew, validate_expires_at, validate_renew_cycle


def enrollment_preset(ebody: dict) -> dict:
    """Validate the same preset for the admin API and local operator CLI."""
    p_exp=validate_expires_at(ebody.get('expires_at', ''))
    p_ar=validate_auto_renew(ebody.get('auto_renew', False))
    p_rc=validate_renew_cycle(ebody.get('renew_cycle', ''))
    if not p_exp or p_exp=='permanent':
        p_ar=False; p_rc=''
    elif not p_ar:
        p_rc=''
    try:
        p_tr_cfg, p_target_used = validate_traffic_config(ebody.get('traffic_config'))
        p_ts_cfg = validate_tests_config(ebody.get('tests_config'))
    except ValueError as e:
        raise Problem(400, str(e)) from None
    if p_target_used is not None and int(p_tr_cfg['limit_bytes']) > 0:
        p_tr_cfg = apply_cycle_used_target(None, None, p_tr_cfg, p_exp, p_target_used)
    return {
        'name': text(ebody,'name',100),
        'provider': text(ebody,'provider',100),
        'location': text(ebody,'location',100),
        'price': text(ebody,'price',70),
        'group_name': text(ebody,'group_name',80),
        'expires_at': p_exp,
        'auto_renew': p_ar,
        'renew_cycle': p_rc,
        'traffic_config': p_tr_cfg if int(p_tr_cfg['limit_bytes']) > 0 else None,
        'tests_config': p_ts_cfg if not all(p_ts_cfg.values()) else None,
    }


def store_enrollment(c: sqlite3.Connection, token: str, now: int, deadline: int,
                     auto_publish: bool, preset: dict, *, detail: str = '') -> None:
    """Enforce the pending ticket limit inside the caller's write transaction."""
    c.execute('DELETE FROM quick_enrollments WHERE expires<=?', (now,))
    if c.execute('SELECT count(*) FROM quick_enrollments').fetchone()[0] >= 256:
        raise Problem(429, '未使用的接入命令已达上限，旧命令 15 分钟后自动失效，请稍后再生成')
    blob = json.dumps(preset, ensure_ascii=False) if any(preset.values()) else None
    c.execute('INSERT INTO quick_enrollments(hash,expires,auto_publish,preset_json) VALUES (?,?,?,?)',
              (digest(token), deadline, int(auto_publish), blob))
    audit(c, 'enrollment', detail=detail)


def build_monitor_install_shell(origin: str, token: str) -> str:
    """Mirror admin.js installCommand for a fresh POSIX probe installation."""
    return f"curl -fsSL {quote(origin + '/enroll.sh')} | sh -s -- {quote(origin)} {quote(token)}"
