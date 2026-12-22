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

ALLOWED_BACKUP_INTERVAL_HOURS = (6, 12, 24, 72, 168)
ALLOWED_BACKUP_RETENTION = (3, 5, 7, 14, 30)
MIN_FREE_DISK_BYTES = 256 * 1024 * 1024

DEFAULT_BACKUP_CONFIG: dict[str, object] = {
    'auto_enabled': True,
    'interval_hours': 24,
    'retention_count': 7,
    'compress': True,
}

BACKUP_NAME_RE = re.compile(
    r'^hop(?:-forwarder)?-backup-\d{8}-\d{6}(?:-[a-f0-9]{4})?\.sqlite3(?:\.gz)?$'
)
_BK_TZ = dt.timezone(dt.timedelta(hours=8))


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


def load_backup_config(c: sqlite3.Connection) -> dict[str, object]:
    """Load persisted automated snapshot settings merged over safe defaults."""
    cfg = dict(DEFAULT_BACKUP_CONFIG)
    row = c.execute("SELECT value FROM app_settings WHERE key='backup_config'").fetchone()
    if not row:
        return cfg
    try:
        raw = json.loads(row['value'])
    except (ValueError, TypeError):
        return cfg
    if not isinstance(raw, dict):
        return cfg
    if isinstance(raw.get('auto_enabled'), bool):
        cfg['auto_enabled'] = raw['auto_enabled']
    if type(raw.get('interval_hours')) is int and raw['interval_hours'] in ALLOWED_BACKUP_INTERVAL_HOURS:
        cfg['interval_hours'] = raw['interval_hours']
    if type(raw.get('retention_count')) is int and raw['retention_count'] in ALLOWED_BACKUP_RETENTION:
        cfg['retention_count'] = raw['retention_count']
    if isinstance(raw.get('compress'), bool):
        cfg['compress'] = raw['compress']
    return cfg


def validate_backup_config(body: dict[str, object], current: dict[str, object]) -> dict[str, object]:
    """Validate admin backup policy update payload."""
    auto_enabled = body.get('auto_enabled', current.get('auto_enabled', True))
    if type(auto_enabled) is not bool:
        raise ValueError('auto_enabled 须为布尔值')
    interval_hours = body.get('interval_hours', current.get('interval_hours', 24))
    if type(interval_hours) is not int or interval_hours not in ALLOWED_BACKUP_INTERVAL_HOURS:
        raise ValueError('自动快照周期不支持')
    retention_count = body.get('retention_count', current.get('retention_count', 7))
    if type(retention_count) is not int or retention_count not in ALLOWED_BACKUP_RETENTION:
        raise ValueError('保留份数不支持')
    compress = body.get('compress', current.get('compress', True))
    if type(compress) is not bool:
        raise ValueError('compress 须为布尔值')
    return {
        'auto_enabled': auto_enabled,
        'interval_hours': interval_hours,
        'retention_count': retention_count,
        'compress': compress,
    }


def save_backup_config(c: sqlite3.Connection, cfg: dict[str, object]) -> None:
    """Persist backup configuration in app_settings."""
    c.execute(
        "INSERT INTO app_settings(key,value) VALUES('backup_config',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (json.dumps(cfg, ensure_ascii=False, separators=(',', ':')),),
    )


def _online_sqlite_copy(db_path: Path, raw_dst: Path) -> None:
    """Copy a live WAL SQLite database into raw_dst consistently without writer starvation."""
    raw_dst.unlink(missing_ok=True)
    src_uri = f'{db_path.resolve().as_uri()}?mode=ro'
    used_vacuum = False
    try:
        with closing(sqlite3.connect(src_uri, uri=True, timeout=30.0, isolation_level=None)) as src:
            escaped = str(raw_dst.resolve()).replace("'", "''")
            src.execute(f"VACUUM INTO '{escaped}'")
            used_vacuum = True
    except sqlite3.OperationalError:
        raw_dst.unlink(missing_ok=True)
    if not used_vacuum:
        with closing(sqlite3.connect(src_uri, uri=True, timeout=30.0)) as src, closing(sqlite3.connect(str(raw_dst), timeout=30.0)) as dst:
            src.backup(dst)
    with closing(sqlite3.connect(str(raw_dst), timeout=30.0)) as dst:
        chk = dst.execute('PRAGMA quick_check').fetchone()
        if chk != ('ok',):
            raise RuntimeError(f'SQLite backup quick_check failed: {chk}')


def ensure_backup_disk_space(
    target_dir: Path,
    db_path: Path,
    *,
    compress: bool = True,
    min_free_bytes: int | None = None,
) -> None:
    """Verify target_dir has enough free disk space for hot copy + safety reserve."""
    reserve = MIN_FREE_DISK_BYTES if min_free_bytes is None else max(0, int(min_free_bytes))
    db_bytes = db_path.stat().st_size if db_path.exists() else 0
    fwd_db = forwarder_db_for(db_path)
    if fwd_db is not None:
        try:
            db_bytes += fwd_db.stat().st_size
        except OSError:
            pass
    multiplier = 1.45 if compress else 1.15
    required = int(db_bytes * multiplier) + reserve
    try:
        free = shutil.disk_usage(target_dir).free
    except OSError:
        return
    if free < required:
        free_mb = free // (1024 * 1024)
        req_mb = max(1, (required + 1024 * 1024 - 1) // (1024 * 1024))
        raise OSError(f'磁盘可用空间不足（剩余 {free_mb} MB，安全快照至少需要 {req_mb} MB 可用空间）')


def create_temp_snapshot(
    db_path: Path,
    *,
    compress: bool = True,
    now: int | None = None,
    min_free_bytes: int | None = None,
) -> tuple[Path, str, int]:
    """Create a temporary snapshot file inside a dedicated temp dir; caller cleans up parent dir."""
    ts = int(time.time()) if now is None else int(now)
    stamp = dt.datetime.fromtimestamp(ts, tz=_BK_TZ).strftime('%Y%m%d-%H%M%S')
    tmp_dir = Path(tempfile.mkdtemp(prefix='hop-export-'))
    raw_file = tmp_dir / f'hop-backup-{stamp}.sqlite3'
    try:
        ensure_backup_disk_space(tmp_dir, db_path, compress=compress, min_free_bytes=min_free_bytes)
        _online_sqlite_copy(db_path, raw_file)
        if not compress:
            return raw_file, raw_file.name, raw_file.stat().st_size
        gz_file = tmp_dir / f'hop-backup-{stamp}.sqlite3.gz'
        with raw_file.open('rb') as f_in, gzip.open(gz_file, 'wb', compresslevel=5) as f_out:
            shutil.copyfileobj(f_in, f_out, length=1024 * 64)
        raw_file.unlink(missing_ok=True)
        return gz_file, gz_file.name, gz_file.stat().st_size
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def list_local_backups(dest_dir: Path) -> list[dict[str, object]]:
    """List verified local backup snapshot files newest-first."""
    if not dest_dir.is_dir() or dest_dir.is_symlink():
        return []
    entries: list[tuple[int, int, str, dict[str, object]]] = []
    for p in dest_dir.iterdir():
        if p.is_symlink() or not p.is_file():
            continue
        if not BACKUP_NAME_RE.fullmatch(p.name):
            continue
        st = p.stat()
        created = int(st.st_mtime)
        is_primary = 0 if p.name.startswith('hop-forwarder-backup-') else 1
        entries.append((
            created,
            is_primary,
            p.name,
            {
                'name': p.name,
                'size_bytes': int(st.st_size),
                'created_at': created,
                'compressed': p.name.endswith('.gz'),
            },
        ))
    entries.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return [item[3] for item in entries]


def resolve_backup_file(dest_dir: Path, filename: str) -> Path | None:
    """Resolve an allowed backup filename safely inside dest_dir."""
    if not isinstance(filename, str) or not BACKUP_NAME_RE.fullmatch(filename):
        return None
    if not dest_dir.is_dir() or dest_dir.is_symlink():
        return None
    cand = dest_dir / filename
    if not cand.exists() or cand.is_symlink() or not cand.is_file():
        return None
    if cand.resolve().parent != dest_dir.resolve():
        return None
    return cand


def prune_local_backups(dest_dir: Path, retention_count: int) -> int:
    """Delete oldest verified snapshots beyond retention_count per database family."""
    keep = max(1, int(retention_count))
    items = list_local_backups(dest_dir)
    primary = [it for it in items if not str(it['name']).startswith('hop-forwarder-backup-')]
    forwarder = [it for it in items if str(it['name']).startswith('hop-forwarder-backup-')]
    removed = 0
    for group in (primary, forwarder):
        for old in group[keep:]:
            p = resolve_backup_file(dest_dir, str(old['name']))
            if p is not None:
                p.unlink(missing_ok=True)
                removed += 1
    return removed


def _write_snapshot_file(
    src_db: Path,
    dest_dir: Path,
    prefix: str,
    stamp: str,
    *,
    compress: bool,
) -> Path:
    """Write one verified SQLite snapshot into dest_dir atomically."""
    ext = '.sqlite3.gz' if compress else '.sqlite3'
    target_name = f'{prefix}-{stamp}{ext}'
    if (dest_dir / target_name).exists():
        target_name = f'{prefix}-{stamp}-{secrets.token_hex(2)}{ext}'
    final_path = dest_dir / target_name
    tmp_raw = dest_dir / f'.tmp-{prefix}-{stamp}-{secrets.token_hex(3)}.sqlite3'
    tmp_gz = dest_dir / f'.tmp-{prefix}-{stamp}-{secrets.token_hex(3)}.sqlite3.gz'
    try:
        _online_sqlite_copy(src_db, tmp_raw)
        if compress:
            with tmp_raw.open('rb') as f_in, gzip.open(tmp_gz, 'wb', compresslevel=5) as f_out:
                shutil.copyfileobj(f_in, f_out, length=1024 * 64)
            tmp_raw.unlink(missing_ok=True)
            os.chmod(tmp_gz, 0o600)
            os.replace(tmp_gz, final_path)
        else:
            os.chmod(tmp_raw, 0o600)
            os.replace(tmp_raw, final_path)
    finally:
        tmp_raw.unlink(missing_ok=True)
        tmp_gz.unlink(missing_ok=True)
    return final_path


def create_local_backup(
    db_path: Path,
    dest_dir: Path,
    *,
    compress: bool = True,
    retention_count: int = 7,
    now: int | None = None,
    min_free_bytes: int | None = None,
) -> dict[str, object]:
    """Create persistent hot snapshots inside dest_dir (including built-in forwarder DB) and prune expired backups."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(dest_dir, 0o700)
    except OSError:
        pass
    try:
        ensure_backup_disk_space(dest_dir, db_path, compress=compress, min_free_bytes=min_free_bytes)
    except OSError:
        prune_local_backups(dest_dir, max(1, int(retention_count) - 1))
        ensure_backup_disk_space(dest_dir, db_path, compress=compress, min_free_bytes=min_free_bytes)
    ts = int(time.time()) if now is None else int(now)
    stamp = dt.datetime.fromtimestamp(ts, tz=_BK_TZ).strftime('%Y%m%d-%H%M%S')
    final_path = _write_snapshot_file(db_path, dest_dir, 'hop-backup', stamp, compress=compress)
    fwd_name: str | None = None
    fwd_db = forwarder_db_for(db_path)
    if fwd_db is not None:
        fwd_final = _write_snapshot_file(fwd_db, dest_dir, 'hop-forwarder-backup', stamp, compress=compress)
        fwd_name = fwd_final.name
    prune_local_backups(dest_dir, retention_count)
    st = final_path.stat()
    result: dict[str, object] = {
        'name': final_path.name,
        'size_bytes': int(st.st_size),
        'created_at': int(st.st_mtime),
        'compressed': compress,
    }
    if fwd_name is not None:
        result['forwarder_backup'] = fwd_name
    return result


def maybe_run_scheduled_backup(
    db_path: Path,
    conn_factory,
    *,
    now: int | None = None,
) -> dict[str, object] | None:
    """Check automated backup policy and create a rotating snapshot if due."""
    now_ts = int(time.time()) if now is None else int(now)
    with conn_factory() as c:
        cfg = load_backup_config(c)
        row = c.execute("SELECT value FROM app_settings WHERE key='last_auto_backup_at'").fetchone()
    if not cfg.get('auto_enabled', True):
        return None
    last_at = int(row['value']) if (row and str(row['value']).isdigit()) else 0
    dest_dir = backups_dir_for(db_path)
    existing = list_local_backups(dest_dir)
    if existing and last_at == 0:
        last_at = max(int(item['created_at']) for item in existing)
    interval_sec = int(cfg.get('interval_hours', 24)) * 3600  # type: ignore[arg-type]
    if last_at > 0 and (now_ts - last_at) < interval_sec:
        return None
    created = create_local_backup(
        db_path,
        dest_dir,
        compress=bool(cfg.get('compress', True)),
        retention_count=int(cfg.get('retention_count', 7)),  # type: ignore[arg-type]
        now=now_ts,
    )
    with conn_factory() as c:
        c.execute('BEGIN IMMEDIATE')
        c.execute(
            "INSERT INTO app_settings(key,value) VALUES('last_auto_backup_at',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(now_ts),),
        )
    logging.info('Automated SQLite snapshot created: %s (%d bytes)', created['name'], created['size_bytes'])
    return created


def export_config_bundle(c: sqlite3.Connection, *, app_version: str = '') -> dict[str, object]:
    """Export redacted cluster configuration & metadata as a portable JSON document."""
    now_ts = int(time.time())
    nodes_out: list[dict[str, object]] = []
    node_cols = {r[1] for r in c.execute('PRAGMA table_info(nodes)').fetchall()}
    extra_sel = ''
    if 'traffic_config_json' in node_cols:
        extra_sel += ',traffic_config_json'
    if 'tests_config_json' in node_cols:
        extra_sel += ',tests_config_json'
    for r in c.execute(
        'SELECT id,name,provider,location,specs,price,expires_at,auto_renew,renew_cycle,'
        f'group_name,group_manual,published,sort_order,overview_latency_json{extra_sel} '
        'FROM nodes ORDER BY sort_order, id'
    ).fetchall():
        ov_lat = None
        if r['overview_latency_json']:
            try:
                ov_lat = json.loads(r['overview_latency_json'])
            except (ValueError, TypeError):
                ov_lat = None
        tr_cfg = None
        if 'traffic_config_json' in node_cols and r['traffic_config_json']:
            try:
                tr_cfg = json.loads(r['traffic_config_json'])
            except (ValueError, TypeError):
                tr_cfg = None
        ts_cfg = None
        if 'tests_config_json' in node_cols and r['tests_config_json']:
            try:
                ts_cfg = json.loads(r['tests_config_json'])
            except (ValueError, TypeError):
                ts_cfg = None
        nodes_out.append({
            'id': int(r['id']),
            'name': r['name'],
            'provider': r['provider'],
            'location': r['location'],
            'specs': r['specs'],
            'price': r['price'],
            'expires_at': r['expires_at'],
            'auto_renew': bool(r['auto_renew']),
            'renew_cycle': r['renew_cycle'] or '',
            'group_name': r['group_name'] or '',
            'group_manual': bool(r['group_manual']),
            'published': bool(r['published']),
            'sort_order': int(r['sort_order'] or 0),
            'overview_latency': ov_lat,
            'traffic_config': tr_cfg,
            'tests_config': ts_cfg,
        })

    node_target_links: dict[int, list[int]] = {}
    for link in c.execute('SELECT target_id,node_id FROM target_nodes ORDER BY target_id,node_id').fetchall():
        node_target_links.setdefault(int(link['target_id']), []).append(int(link['node_id']))

    targets_out: list[dict[str, object]] = []
    for t in c.execute(
        'SELECT id,name,category,region,carrier,host,port,peer_node_id,trace_enabled,'
        'enabled,protocol,interval_sec,sort_order FROM observation_targets ORDER BY sort_order, id'
    ).fetchall():
        tid = int(t['id'])
        targets_out.append({
            'id': tid,
            'name': t['name'],
            'category': t['category'],
            'region': t['region'],
            'carrier': t['carrier'],
            'host': t['host'],
            'port': int(t['port']),
            'peer_node_id': t['peer_node_id'],
            'trace_enabled': bool(t['trace_enabled']),
            'enabled': bool(t['enabled']),
            'protocol': t['protocol'],
            'interval_sec': int(t['interval_sec']),
            'sort_order': int(t['sort_order']),
            'node_ids': node_target_links.get(tid, []),
        })

    settings_out: dict[str, object] = {}
    for s in c.execute('SELECT key,value FROM app_settings ORDER BY key').fetchall():
        key = str(s['key'])
        if key == 'alert_config':
            settings_out[key] = redact_alert_config(load_alert_config(c))
            continue
        try:
            val = json.loads(s['value'])
        except (ValueError, TypeError):
            val = s['value']
        if key == 'ipquality_config' and isinstance(val, dict) and isinstance(val.get('keys'), dict):
            val = dict(val)
            val['keys'] = {k: ('***REDACTED***' if v else '') for k, v in val['keys'].items()}
        settings_out[key] = val

    singbox_profiles_out: list[dict[str, object]] = []
    try:
        for sp in c.execute(
            'SELECT forwarder_user_id,address_family,public_host,public_port '
            'FROM singbox_user_profiles ORDER BY forwarder_user_id'
        ).fetchall():
            singbox_profiles_out.append({
                'forwarder_user_id': int(sp['forwarder_user_id']),
                'address_family': str(sp['address_family'] or 'ipv4'),
                'public_host': str(sp['public_host'] or ''),
                'public_port': int(sp['public_port'] or 0),
            })
    except sqlite3.Error:
        pass

    return {
        'format_version': 1,
        'app': 'hop',
        'agent_version': app_version,
        'exported_at': now_ts,
        'exported_at_iso': dt.datetime.fromtimestamp(now_ts, tz=_BK_TZ).isoformat(),
        'nodes': nodes_out,
        'observation_targets': targets_out,
        'singbox_user_profiles': singbox_profiles_out,
        'settings': settings_out,
    }
