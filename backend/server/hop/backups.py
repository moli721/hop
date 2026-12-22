#!/usr/bin/env python3
"""Consistent SQLite online hot backups, retention rotation and config export."""

from __future__ import annotations

from contextlib import closing
import datetime as dt
import gzip
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import tempfile
import time

from hop.monitoring.alerts import load_alert_config, redact_alert_config
from hop.nodes.renewal import BEIJING_TZ
from hop.schema import read_setting, stored_dict, write_setting

MIN_FREE_DISK_BYTES = 256 * 1024 * 1024

DEFAULT_BACKUP_CONFIG: dict[str, object] = {
    'auto_enabled': True,
    'interval_hours': 24,
    'retention_count': 7,
    'compress': True,
}
ALLOWED_VALUES = {
    'interval_hours': ((6, 12, 24, 72, 168), '自动快照周期不支持'),
    'retention_count': ((3, 5, 7, 14, 30), '保留份数不支持'),
}

BACKUP_NAME_RE = re.compile(
    r'^hop(?:-forwarder)?-backup-\d{8}-\d{6}(?:-[a-f0-9]{4})?\.sqlite3(?:\.gz)?$'
)


def backups_dir_for(db_path: Path) -> Path:
    """Return the dedicated snapshot directory alongside the active SQLite database."""
    return db_path.parent / 'backups'


def forwarder_db_for(db_path: Path) -> Path | None:
    """Locate the built-in forwarding SQLite database beside the primary Hop DB."""
    override = os.environ.get('HOP_FORWARDER_DB', '').strip()
    cand = Path(override) if override else (db_path.parent / 'forwarder' / 'forwarder.db')
    try:
        if cand.is_file() and not cand.is_symlink():
            return cand
    except OSError:
        return None
    return None


def _config_error(key: str, value: object) -> str:
    """Why this value cannot be used for this setting; '' when it can."""
    if key in ALLOWED_VALUES:
        allowed, error = ALLOWED_VALUES[key]
        return '' if type(value) is int and value in allowed else error
    return '' if type(value) is bool else f'{key} 须为布尔值'


def load_backup_config(c: sqlite3.Connection) -> dict[str, object]:
    """Load persisted automated snapshot settings merged over safe defaults."""
    saved = read_setting(c, 'backup_config')
    return {
        key: default if _config_error(key, saved.get(key)) else saved[key]
        for key, default in DEFAULT_BACKUP_CONFIG.items()
    }


def validate_backup_config(body: dict[str, object], current: dict[str, object]) -> dict[str, object]:
    """Validate admin backup policy update payload."""
    cfg = {key: body.get(key, current[key]) for key in DEFAULT_BACKUP_CONFIG}
    for key, value in cfg.items():
        if error := _config_error(key, value):
            raise ValueError(error)
    return cfg


def save_backup_config(c: sqlite3.Connection, cfg: dict[str, object]) -> None:
    write_setting(c, 'backup_config', cfg)


def _online_sqlite_copy(db_path: Path, raw_dst: Path) -> None:
    """Copy a live WAL SQLite database into raw_dst consistently without writer starvation."""
    src_uri = f'{db_path.resolve().as_uri()}?mode=ro'
    try:
        with closing(sqlite3.connect(src_uri, uri=True, timeout=30.0, isolation_level=None)) as src:
            src.execute('VACUUM INTO ?', (str(raw_dst),))
    except sqlite3.OperationalError:
        raw_dst.unlink(missing_ok=True)
        with closing(sqlite3.connect(src_uri, uri=True, timeout=30.0)) as src, closing(sqlite3.connect(raw_dst)) as dst:
            src.backup(dst)
    with closing(sqlite3.connect(raw_dst)) as dst:
        chk = dst.execute('PRAGMA quick_check').fetchone()
        if chk != ('ok',):
            raise RuntimeError(f'SQLite backup quick_check failed: {chk}')


def ensure_backup_disk_space(
    target_dir: Path,
    db_path: Path,
    *,
    compress: bool = True,
    min_free_bytes: int = MIN_FREE_DISK_BYTES,
) -> None:
    """Verify target_dir has enough free disk space for hot copy + safety reserve."""
    db_bytes = db_path.stat().st_size if db_path.exists() else 0
    fwd_db = forwarder_db_for(db_path)
    if fwd_db is not None:
        try:
            db_bytes += fwd_db.stat().st_size
        except OSError:
            pass
    multiplier = 1.45 if compress else 1.15
    required = int(db_bytes * multiplier) + min_free_bytes
    try:
        free = shutil.disk_usage(target_dir).free
    except OSError:
        return
    if free < required:
        free_mb = free // (1024 * 1024)
        req_mb = max(1, (required + 1024 * 1024 - 1) // (1024 * 1024))
        raise OSError(f'磁盘可用空间不足（剩余 {free_mb} MB，安全快照至少需要 {req_mb} MB 可用空间）')


def _write_snapshot_file(src_db: Path, dest_dir: Path, prefix: str, now: int, compress: bool) -> Path:
    """Write one verified SQLite snapshot into dest_dir atomically."""
    stamp = dt.datetime.fromtimestamp(now, tz=BEIJING_TZ).strftime('%Y%m%d-%H%M%S')
    ext = '.sqlite3.gz' if compress else '.sqlite3'
    final_path = dest_dir / f'{prefix}-{stamp}{ext}'
    if final_path.exists():
        final_path = dest_dir / f'{prefix}-{stamp}-{secrets.token_hex(2)}{ext}'
    with tempfile.TemporaryDirectory(prefix='.tmp-', dir=dest_dir) as tmp_dir:
        snapshot = Path(tmp_dir) / 'raw.sqlite3'
        _online_sqlite_copy(src_db, snapshot)
        if compress:
            raw, snapshot = snapshot, Path(tmp_dir) / final_path.name
            with raw.open('rb') as f_in, gzip.open(snapshot, 'wb', compresslevel=5) as f_out:
                shutil.copyfileobj(f_in, f_out, length=1024 * 64)
        os.chmod(snapshot, 0o600)
        os.replace(snapshot, final_path)
    return final_path


def create_temp_snapshot(db_path: Path, *, compress: bool = True) -> Path:
    """Create a temporary snapshot file inside a dedicated temp dir; caller cleans up parent dir."""
    tmp_dir = Path(tempfile.mkdtemp(prefix='hop-export-'))
    try:
        ensure_backup_disk_space(tmp_dir, db_path, compress=compress)
        return _write_snapshot_file(db_path, tmp_dir, 'hop-backup', int(time.time()), compress)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def _describe(path: Path) -> dict[str, object]:
    st = path.stat()
    return {
        'name': path.name,
        'size_bytes': st.st_size,
        'created_at': int(st.st_mtime),
        'compressed': path.name.endswith('.gz'),
    }


def _is_forwarder(name: str) -> bool:
    return name.startswith('hop-forwarder-backup-')


def list_local_backups(dest_dir: Path) -> list[dict[str, object]]:
    """List verified local backup snapshot files newest-first."""
    if not dest_dir.is_dir() or dest_dir.is_symlink():
        return []
    found = [_describe(p) for p in dest_dir.iterdir() if resolve_backup_file(dest_dir, p.name)]
    return sorted(found, key=lambda b: (b['created_at'], not _is_forwarder(b['name']), b['name']), reverse=True)


def resolve_backup_file(dest_dir: Path, filename: object) -> Path | None:
    """Resolve an allowed backup filename safely inside dest_dir."""
    # The allowed names have no path separator, so only links could lead out of the directory.
    if not isinstance(filename, str) or not BACKUP_NAME_RE.fullmatch(filename) or dest_dir.is_symlink():
        return None
    path = dest_dir / filename
    return path if path.is_file() and not path.is_symlink() else None


def prune_local_backups(dest_dir: Path, retention_count: int) -> None:
    """Delete oldest verified snapshots beyond retention_count per database family."""
    names = [backup['name'] for backup in list_local_backups(dest_dir)]
    for forwarder in (False, True):
        for name in [name for name in names if _is_forwarder(name) == forwarder][max(1, retention_count):]:
            (dest_dir / name).unlink(missing_ok=True)


def create_local_backup(
    db_path: Path,
    dest_dir: Path,
    *,
    compress: bool = True,
    retention_count: int = 7,
    now: int | None = None,
) -> dict[str, object]:
    """Create persistent hot snapshots inside dest_dir (including built-in forwarder DB) and prune expired backups."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(dest_dir, 0o700)
    except OSError:
        pass
    try:
        ensure_backup_disk_space(dest_dir, db_path, compress=compress)
    except OSError:
        prune_local_backups(dest_dir, retention_count - 1)
        ensure_backup_disk_space(dest_dir, db_path, compress=compress)
    now = int(time.time()) if now is None else now
    result = _describe(_write_snapshot_file(db_path, dest_dir, 'hop-backup', now, compress))
    fwd_db = forwarder_db_for(db_path)
    if fwd_db is not None:
        result['forwarder_backup'] = _write_snapshot_file(fwd_db, dest_dir, 'hop-forwarder-backup', now, compress).name
    prune_local_backups(dest_dir, retention_count)
    return result


def maybe_run_scheduled_backup(
    db_path: Path,
    conn_factory,
    *,
    now: int | None = None,
) -> dict[str, object] | None:
    """Check automated backup policy and create a rotating snapshot if due."""
    now = int(time.time()) if now is None else now
    with conn_factory() as c:
        cfg = load_backup_config(c)
        row = c.execute("SELECT value FROM app_settings WHERE key='last_auto_backup_at'").fetchone()
    if not cfg['auto_enabled']:
        return None
    dest_dir = backups_dir_for(db_path)
    last_at = int(row[0]) if row else 0
    if not last_at:
        last_at = next((backup['created_at'] for backup in list_local_backups(dest_dir)), 0)
    if last_at and now - last_at < cfg['interval_hours'] * 3600:
        return None
    created = create_local_backup(
        db_path, dest_dir, compress=cfg['compress'], retention_count=cfg['retention_count'], now=now,
    )
    with conn_factory() as c:
        c.execute('BEGIN IMMEDIATE')
        write_setting(c, 'last_auto_backup_at', str(now))
    logging.info('Automated SQLite snapshot created: %s (%d bytes)', created['name'], created['size_bytes'])
    return created


def export_config_bundle(c: sqlite3.Connection, *, app_version: str = '') -> dict[str, object]:
    """Export redacted cluster configuration & metadata as a portable JSON document."""
    now = int(time.time())
    nodes = []
    for r in c.execute(
        'SELECT id,name,provider,location,specs,price,expires_at,auto_renew,renew_cycle,'
        'group_name,group_manual,published,sort_order,overview_latency_json,traffic_config_json,tests_config_json '
        'FROM nodes ORDER BY sort_order, id'
    ):
        node = dict(r)
        for key in ('auto_renew', 'group_manual', 'published'):
            node[key] = bool(node[key])
        for key in ('overview_latency', 'traffic_config', 'tests_config'):
            node[key] = stored_dict(node.pop(f'{key}_json')) or None
        nodes.append(node)

    targets = []
    for t in c.execute(
        'SELECT id,name,category,region,carrier,host,port,peer_node_id,trace_enabled,'
        'enabled,protocol,interval_sec,sort_order FROM observation_targets ORDER BY sort_order, id'
    ):
        node_ids = [r[0] for r in c.execute('SELECT node_id FROM target_nodes WHERE target_id=? ORDER BY node_id', (t['id'],))]
        targets.append({
            **dict(t), 'trace_enabled': bool(t['trace_enabled']), 'enabled': bool(t['enabled']), 'node_ids': node_ids,
        })

    settings: dict[str, object] = {}
    for key, value in c.execute('SELECT key,value FROM app_settings ORDER BY key'):
        try:
            settings[key] = json.loads(value)
        except ValueError:
            settings[key] = value
    if 'alert_config' in settings:
        settings['alert_config'] = redact_alert_config(load_alert_config(c))
    ipquality = settings.get('ipquality_config')
    if isinstance(ipquality, dict) and isinstance(ipquality.get('keys'), dict):
        ipquality['keys'] = {k: '***REDACTED***' if v else '' for k, v in ipquality['keys'].items()}

    return {
        'format_version': 1,
        'app': 'hop',
        'agent_version': app_version,
        'exported_at': now,
        'exported_at_iso': dt.datetime.fromtimestamp(now, tz=BEIJING_TZ).isoformat(),
        'nodes': nodes,
        'observation_targets': targets,
        'singbox_user_profiles': [dict(r) for r in c.execute(
            'SELECT forwarder_user_id,address_family,public_host,public_port '
            'FROM singbox_user_profiles ORDER BY forwarder_user_id'
        )],
        'settings': settings,
    }
