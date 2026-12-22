from __future__ import annotations
import argparse, ast, calendar, datetime, hashlib, hmac, ipaddress, json, logging, math, os, re, secrets, shutil, socket, sqlite3, sys, time, urllib.request, gzip
from http.cookies import SimpleCookie, CookieError
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from shlex import quote
from typing import cast
from hop.upgrade import rename_v1_tables
from hop.paths import AGENT_SCRIPT, DATA_DIR, RESET_PASSWORD_COMMAND, STATIC_FILES
from hop.forwarding.bridge import (
    ForwarderBridgeClient, ForwarderBridgeError, build_unified_install_command,
    ensure_forwarder_bridge_schema, reconcile_forwarder_links,
)
from hop.forwarding.singbox import ensure_singbox_profile_schema
from hop.forwarding.orchestrator import ForwarderRouteOrchestrator, ReservationTimeoutError
from hop.forwarding.proxy import (
    ForwarderCompanionServer, ForwarderTunnelTracker, handle_forwarder_proxy,
    is_internal_bridge_path, is_public_only_host, resolve_forwarder_proxy_route,
)
from hop.mcp.server import MCP_NON_NODE_AUDIT_ACTIONS, McpRuntime, ensure_mcp_schema
from hop.monitoring.alerts import (
    AlertDispatcher, TELEGRAM_API_BASE, TG_TOKEN_RE, evaluate_block_alerts,
    evaluate_periodic_alerts, evaluate_route_alerts, load_alert_config,
    query_alert_logs, redact_alert_config, save_alert_config,
    validate_alert_config,
)
from hop.backups import (
    backups_dir_for, create_local_backup, create_temp_snapshot,
    export_config_bundle, list_local_backups, load_backup_config,
    maybe_run_scheduled_backup, resolve_backup_file, save_backup_config,
    validate_backup_config,
)


DEFAULT_SITE_BRANDING: dict[str, object] = {
    'site_name': 'Hop',
    'deck_enabled': True,
    'deck_title': '实时脉冲',
    'deck_tag1': '自建节点',
    'deck_tag2': '网络探针',
    'deck_bubble': '仅供参考',
}


def _canonical_target_host(raw: object) -> str:
    """Normalize an IPv4/IPv6 literal or DNS hostname without port/brackets."""
    if not isinstance(raw, str):
        return ''
    s = raw.strip()
    if s.startswith('[') and s.endswith(']'):
        s = s[1:-1].strip()
    s = s.rstrip('.').lower()
    if not s or len(s) > 253 or any(ord(ch) <= 32 or ch in '/?#@' for ch in s):
        return ''
    try:
        return ipaddress.ip_address(s).compressed
    except ValueError:
        return s


def _resolve_global_target_ip(host_key: str) -> str:
    """Resolve a normalized host/IP to a global public IP address, skipping private/reserved ranges."""
    if not host_key:
        return ''
    try:
        addr = ipaddress.ip_address(host_key)
        return addr.compressed if addr.is_global else ''
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host_key, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return ''
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        try:
            addr = ipaddress.ip_address(str(sockaddr[0]).split('%', 1)[0])
        except ValueError:
            continue
        if addr.is_global:
            return addr.compressed
    return ''


def _default_geo_country_lookup(ip_str: str) -> str:
    """Lookup ISO-3166-1 alpha-2 country code for a global public IP with bounded timeouts."""
    for url, kind in (
        (f'https://api.country.is/{ip_str}', 'country_is'),
        (f'https://stat.ripe.net/data/geoloc/data.json?resource={ip_str}', 'ripe'),
    ):
        req = urllib.request.Request(
            url,
            headers={'User-Agent': 'HopObservatory/1.2', 'Accept': 'application/json'},
        )
        try:
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                payload = json.loads(resp.read(65536).decode('utf-8', errors='replace'))
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        if kind == 'country_is':
            cc = str(payload.get('country') or '').strip().upper()
            if re.fullmatch(r'[A-Z]{2}', cc):
                return cc
        else:
            locs = (payload.get('data') or {}).get('located_resources') or []
            for res in locs:
                for loc in ((res.get('locations') or []) if isinstance(res, dict) else ()):
                    cc = str((loc or {}).get('country') or '').strip().upper()
                    if re.fullmatch(r'[A-Z]{2}', cc):
                        return cc
    return ''


def load_site_branding(c: sqlite3.Connection) -> dict[str, object]:
    """Load public site branding and hero plaque labels merged over open-source defaults."""
    cfg = dict(DEFAULT_SITE_BRANDING)
    row = c.execute("SELECT value FROM app_settings WHERE key='site_branding'").fetchone()
    if not row:
        return cfg
    try:
        raw = json.loads(row['value'])
    except (ValueError, TypeError):
        return cfg
    if not isinstance(raw, dict):
        return cfg
    if isinstance(raw.get('deck_enabled'), bool):
        cfg['deck_enabled'] = raw['deck_enabled']
    for key, max_len in (('site_name', 24), ('deck_title', 16), ('deck_tag1', 16), ('deck_tag2', 16), ('deck_bubble', 16)):
        val = raw.get(key)
        if isinstance(val, str):
            cleaned = ''.join(ch for ch in val.strip() if ch >= ' ')[:max_len]
            if cleaned:
                cfg[key] = cleaned
    return cfg


def validate_site_branding(body: object, current: dict[str, object]) -> dict[str, object]:
    """Validate admin site branding update payload."""
    if not isinstance(body, dict):
        raise ValueError('品牌配置格式错误')
    deck_enabled = body.get('deck_enabled', current.get('deck_enabled', True))
    if type(deck_enabled) is not bool:
        raise ValueError('deck_enabled 须为布尔值')
    out: dict[str, object] = {'deck_enabled': deck_enabled}
    labels = {
        'site_name': ('站点名称', 24),
        'deck_title': ('展牌主标题', 16),
        'deck_tag1': ('展牌左铭牌', 16),
        'deck_tag2': ('展牌右铭牌', 16),
        'deck_bubble': ('展牌气泡语', 16),
    }
    for key, (label, max_len) in labels.items():
        raw_val = body.get(key, current.get(key, DEFAULT_SITE_BRANDING[key]))
        if not isinstance(raw_val, str):
            raise ValueError(f'{label}格式错误')
        cleaned = ''.join(ch for ch in raw_val.strip() if ch >= ' ')
        if not cleaned or len(cleaned) > max_len:
            raise ValueError(f'{label}长度须在 1–{max_len} 个字符之间')
        out[key] = cleaned
    return out


def load_report_interval(c: sqlite3.Connection) -> int:
    """Seconds between two reports from each machine (Komari's default is 3)."""
    row = c.execute("SELECT value FROM app_settings WHERE key='report_interval'").fetchone()
    value = int(row[0]) if row and str(row[0]).isdigit() else REPORT_INTERVAL_DEFAULT
    return value if value in REPORT_INTERVAL_CHOICES else REPORT_INTERVAL_DEFAULT


def save_report_interval(c: sqlite3.Connection, seconds: int) -> None:
    c.execute(
        "INSERT INTO app_settings(key,value) VALUES('report_interval',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(seconds),),
    )


def save_site_branding(c: sqlite3.Connection, cfg: dict[str, object]) -> None:
    """Persist public site branding in app_settings."""
    c.execute(
        "INSERT INTO app_settings(key,value) VALUES('site_branding',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (json.dumps(cfg, ensure_ascii=False, separators=(',', ':')),),
    )
from hop.checks.bgp import collect_bgp, normalize_bgp_report, public_address
from hop.checks.ipquality import (
    load_ipq_config, mask_ipq_config, normalize_ipquality,
    save_ipq_config, validate_and_merge_ipq_config,
)
from hop.checks.benchmark import (
    normalize_benchmark_payload, query_node_benchmarks, record_benchmark_sample,
)
from hop.checks.block import (
    BLOCK_DEFAULT_INTERVAL, block_presets, block_targets_for_agent,
    load_block_config, query_block_summaries, replace_node_block_checks,
    save_block_config, validate_block_config, validate_block_report,
)
from hop.monitoring.observations import (
    MAX_TARGETS, RANGE_WINDOWS, build_compare_latency, build_network_matrix, build_network_summaries,
    build_node_latency_detail, build_node_route_changes, build_node_routes,
    build_region_pulses, custom_carrier_rank, custom_target_sort_key, infer_custom_target_family,
    normalize_trace_payload, record_route_trace,
    validate_observation_batch, validate_target,
)
from hop.catalogs.zstatic import (
    ZSTATIC_BUILTIN_UPDATED_AT, builtin_zstatic_targets,
    fetch_zstatic_catalog, sync_zstatic_targets,
)
from hop.catalogs.intl import builtin_intl_targets, sync_intl_targets
from hop.monitoring.latency_rollup import (
    delete_node_samples, delete_target_samples, drain_latency_purge_queue,
    enqueue_latency_purge, ensure_rollup_schema, recent_sample_counts,
    run_latency_maintenance,
)
from hop.catalogs.speed import (
    MAX_SELECTED_SPEED_TARGETS, SPEED_CARRIERS, SPEED_CONFIG_SETTING_KEY,
    SPEED_DURATION, SPEED_PROVINCES, build_node_speedtests, load_speed_config,
    prune_speed_rounds, save_speed_config, speed_targets_payload,
    validate_speed_batch, validate_speed_config,
)
from hop.monitoring.traffic_ledger import (
    CN_INTERVAL_CHOICES, CN_PROVINCES, MAX_FAST_CN_PROVINCES, TRAFFIC_LEDGER_SCHEMA,
    apply_cycle_reset_offset, apply_cycle_used_target, build_agent_observation_targets,
    build_ledger_traffic_summaries, ensure_traffic_columns_and_backfill,
    evaluate_quotas_batch,
    parse_tests_config, parse_traffic_config, query_daily_traffic_ledger,
    compute_traffic_delta, accrue_traffic_delta, flush_accrued_traffic, calc_billed_bytes,
    record_heartbeat_traffic, serialize_tests_config, serialize_traffic_config,
    validate_tests_config, validate_traffic_config,
)
import select
import signal
from collections import deque
from collections.abc import Iterator
from statistics import median
from threading import BoundedSemaphore, Event, Lock, RLock, Thread, stack_size as thread_stack_size

TOKEN_RE = re.compile(r'[A-Za-z0-9_-]{43}\Z')
ADMIN_USER_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{2,31}\Z')

CN_DISPLAY_SETTING_KEY = 'cn_latency_display'
INTL_LATENCY_SETTING_KEY = 'intl_latency_config'
CN_DISPLAY_CARRIERS: tuple[str, ...] = ('电信', '联通', '移动')
ALL_CN_DISPLAY_ITEMS: tuple[str, ...] = tuple(
    f'{prov}{car}' for prov in CN_PROVINCES for car in CN_DISPLAY_CARRIERS
)
CN_DISPLAY_ORDER: dict[str, int] = {name: idx for idx, name in enumerate(ALL_CN_DISPLAY_ITEMS)}
CN_ITEM_PROVINCE: dict[str, str] = {
    f'{prov}{car}': prov for prov in CN_PROVINCES for car in CN_DISPLAY_CARRIERS
}


def load_cn_latency_display(c: sqlite3.Connection) -> dict[str, object]:
    """Load unified CN 3-carrier task & display configuration (default all-empty = zero probing & zero display)."""
    default_cfg: dict[str, object] = {'items': [], 'node_ids': [], 'interval_sec': 60}
    row = c.execute(
        'SELECT value FROM app_settings WHERE key=?',
        (CN_DISPLAY_SETTING_KEY,),
    ).fetchone()
    if not row:
        return default_cfg
    try:
        raw = json.loads(row['value'])
    except (ValueError, TypeError):
        return default_cfg
    if not isinstance(raw, dict):
        return default_cfg

    items: list[str] = []
    if isinstance(raw.get('items'), list):
        seen: set[str] = set()
        for x in raw['items']:
            if isinstance(x, str) and x in CN_DISPLAY_ORDER and x not in seen:
                seen.add(x)
                items.append(x)
        items.sort(key=lambda n: CN_DISPLAY_ORDER[n])

    node_ids: list[int] = []
    if isinstance(raw.get('node_ids'), list) and raw['node_ids']:
        existing_nids = {int(r[0]) for r in c.execute('SELECT id FROM nodes').fetchall()}
        seen_n: set[int] = set()
        for nid in raw['node_ids']:
            if type(nid) is int and nid in existing_nids and nid not in seen_n:
                seen_n.add(nid)
                node_ids.append(nid)
        node_ids.sort()

    raw_iv = raw.get('interval_sec', 60)
    iv = raw_iv if (type(raw_iv) is int and raw_iv in CN_INTERVAL_CHOICES) else 60
    provs = {CN_ITEM_PROVINCE[it] for it in items if it in CN_ITEM_PROVINCE}
    if iv < 60 and len(provs) > MAX_FAST_CN_PROVINCES:
        iv = 60

    return {'items': items, 'node_ids': node_ids, 'interval_sec': iv}


def validate_cn_latency_display(
    c: sqlite3.Connection,
    body: object,
    existing: dict[str, object] | None = None,
) -> dict[str, object]:
    """Validate admin-submitted unified CN 3-carrier task & display configuration."""
    if not isinstance(body, dict):
        raise ValueError('全国三网延迟配置格式错误')
    if not any(k in body for k in ('items', 'node_ids', 'interval_sec')):
        raise ValueError('全国三网延迟配置缺少有效字段')
    base = existing if isinstance(existing, dict) else load_cn_latency_display(c)

    if 'items' in body:
        raw_items = body.get('items')
        if not isinstance(raw_items, list) or len(raw_items) > len(ALL_CN_DISPLAY_ITEMS):
            raise ValueError(f'全国三网选项须为数组（最多 {len(ALL_CN_DISPLAY_ITEMS)} 项）')
        seen: set[str] = set()
        items: list[str] = []
        for x in raw_items:
            if not isinstance(x, str) or x not in CN_DISPLAY_ORDER:
                raise ValueError(f'不支持的国内三网项：{x}')
            if x not in seen:
                seen.add(x)
                items.append(x)
        items.sort(key=lambda n: CN_DISPLAY_ORDER[n])
    else:
        items = list(base.get('items') or [])  # type: ignore[arg-type]

    if 'node_ids' in body:
        raw_nids = body.get('node_ids')
        if not isinstance(raw_nids, list) or len(raw_nids) > 1000:
            raise ValueError('检测机器列表格式错误')
        existing_nids = {int(r[0]) for r in c.execute('SELECT id FROM nodes').fetchall()}
        seen_n: set[int] = set()
        node_ids: list[int] = []
        for x in raw_nids:
            if type(x) is not int or x <= 0:
                raise ValueError('检测机器 ID 须为正整数')
            if x not in existing_nids:
                raise ValueError(f'所选检测机器不存在（#{x}）')
            if x not in seen_n:
                seen_n.add(x)
                node_ids.append(x)
        node_ids.sort()
    else:
        node_ids = list(base.get('node_ids') or [])  # type: ignore[arg-type]

    if 'interval_sec' in body:
        iv = body.get('interval_sec')
        if type(iv) is not int or iv not in CN_INTERVAL_CHOICES:
            raise ValueError('三网探测频率仅支持 5 / 10 / 15 / 30 / 60 秒')
    else:
        iv = int(base.get('interval_sec') or 60)  # type: ignore[arg-type]

    provs = {CN_ITEM_PROVINCE[it] for it in items if it in CN_ITEM_PROVINCE}
    if iv < 60 and len(provs) > MAX_FAST_CN_PROVINCES:
        raise ValueError(
            f'秒级高频模式（5–30 秒）最多同时勾选 {MAX_FAST_CN_PROVINCES} 个省份（其余全国省份仍由后台每 60 秒自动静默检测）；如需默认展示更多省份请将频率设为每 60 秒'
        )
    return {'items': items, 'node_ids': node_ids, 'interval_sec': iv}


def save_cn_latency_display(c: sqlite3.Connection, cfg: dict[str, object]) -> None:
    """Persist unified CN 3-carrier task & display configuration into app_settings."""
    c.execute(
        'INSERT INTO app_settings(key,value) VALUES(?,?) '
        'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
        (CN_DISPLAY_SETTING_KEY, json.dumps(cfg, ensure_ascii=False, separators=(',', ':'))),
    )


def load_intl_latency_config(c: sqlite3.Connection) -> dict[str, list[int]]:
    """Machines that measure the international nodes; an empty list means the feature is off."""
    row = c.execute(
        'SELECT value FROM app_settings WHERE key=?',
        (INTL_LATENCY_SETTING_KEY,),
    ).fetchone()
    try:
        raw = json.loads(row['value']) if row else None
    except (ValueError, TypeError):
        raw = None
    nids = raw.get('node_ids') if isinstance(raw, dict) else None
    if not isinstance(nids, list):
        return {'node_ids': []}
    return {'node_ids': sorted({x for x in nids if type(x) is int and x > 0})}


def validate_intl_latency_config(c: sqlite3.Connection, body: object) -> dict[str, list[int]]:
    """Validate the admin's choice of machines for international latency."""
    raw = body.get('node_ids') if isinstance(body, dict) else None
    if not isinstance(raw, list) or len(raw) > 1000:
        raise ValueError('检测机器列表格式错误')
    existing = {int(r[0]) for r in c.execute('SELECT id FROM nodes').fetchall()}
    picked: set[int] = set()
    for x in raw:
        if type(x) is not int or x <= 0:
            raise ValueError('检测机器 ID 须为正整数')
        if x not in existing:
            raise ValueError(f'所选检测机器不存在（#{x}）')
        picked.add(x)
    return {'node_ids': sorted(picked)}


def save_intl_latency_config(c: sqlite3.Connection, cfg: dict[str, list[int]]) -> None:
    """Persist the machines chosen for international latency into app_settings."""
    c.execute(
        'INSERT INTO app_settings(key,value) VALUES(?,?) '
        'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
        (INTL_LATENCY_SETTING_KEY, json.dumps(cfg, ensure_ascii=False, separators=(',', ':'))),
    )
PW_UPPER = 'ABCDEFGHJKLMNPQRSTUVWXYZ'
PW_LOWER = 'abcdefghijkmnopqrstuvwxyz'
PW_DIGITS = '23456789'
PW_ALL = PW_UPPER + PW_LOWER + PW_DIGITS
LOGIN_RATE_WINDOW = 300
LOGIN_RATE_MAX_ATTEMPTS = 10
LOGIN_GLOBAL_WINDOW = 300
LOGIN_GLOBAL_MAX_ATTEMPTS = 30
LOGIN_ALERT_IP_ATTEMPTS = 5
LOGIN_ALERT_GLOBAL_ATTEMPTS = 12
LOGIN_ALERT_COOLDOWN = 900
SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
ONLINE_SECONDS = 95
REPORT_INTERVAL_DEFAULT = 3
REPORT_INTERVAL_CHOICES = (1, 2, 3, 5, 10, 30, 60)
REGISTER_SECONDS = 900
PEER_PROBE_CACHE_SECONDS = 90
PEER_PROBE_FAIL_CACHE_SECONDS = 20
PEER_PROBE_FORCE_COOLDOWN = 10
PEER_PROBE_TIMEOUT_SECONDS = 22
PEER_PROBE_MAX_PAIRS = 8
PEER_PROBE_MAX_QUEUE_PER_NODE = 12
PEER_PROBE_MAX_QUEUE_GLOBAL = 40
PEER_PROBE_TCP_PORTS = (443, 80, 22)
PEER_PROBE_MIN_AGENT = (2, 6, 0)
SUMMARY_CACHE_FRESH_SECONDS = 25
SUMMARY_CACHE_STALE_SECONDS = 300
MAX_HTTP_WORKERS = 64
MAX_HTTP_INFLIGHT = 256
MAX_SSE_CLIENTS = 64
LIVE_TELEMETRY_LIMIT = 3600
HEARTBEAT_FLUSH_INTERVAL = 15
SCHEMA = '''CREATE TABLE IF NOT EXISTS nodes (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, provider TEXT NOT NULL, location TEXT NOT NULL,
 specs TEXT NOT NULL, price TEXT NOT NULL, published INTEGER NOT NULL DEFAULT 0,
 enroll_hash TEXT UNIQUE, enroll_expires INTEGER, agent_hash TEXT UNIQUE, last_seen INTEGER,
 hostname TEXT, os TEXT, agent_version TEXT, uptime_seconds INTEGER, ipv6_configured INTEGER
);'''
ADMIN_SCHEMA = '''
CREATE TABLE IF NOT EXISTS node_id_counter(id INTEGER PRIMARY KEY CHECK(id=1), last_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS quick_enrollments(hash TEXT PRIMARY KEY, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS admin_accounts(
 id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL UNIQUE,
 display_name TEXT NOT NULL DEFAULT '管理员', password_hash TEXT NOT NULL,
 must_change_password INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL,
 updated_at INTEGER NOT NULL, last_login_at INTEGER, last_login_ip TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS admin_sessions(hash TEXT PRIMARY KEY, expires INTEGER NOT NULL,
 created_at INTEGER NOT NULL DEFAULT 0, ip TEXT NOT NULL DEFAULT '', user_agent TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS audit_events(id INTEGER PRIMARY KEY, at INTEGER NOT NULL, action TEXT NOT NULL, node_id INTEGER, target_name TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS heartbeats(node_id INTEGER NOT NULL, bucket INTEGER NOT NULL, seen_at INTEGER NOT NULL,
 uptime_seconds INTEGER, ipv6_configured INTEGER, PRIMARY KEY(node_id,bucket));
CREATE INDEX IF NOT EXISTS heartbeat_expiry ON heartbeats(bucket);
CREATE TABLE IF NOT EXISTS telemetry_history(node_id INTEGER NOT NULL, bucket INTEGER NOT NULL,
 metrics_json TEXT, management_probe_json TEXT, metrics_at INTEGER, management_probe_at INTEGER, PRIMARY KEY(node_id,bucket));
CREATE INDEX IF NOT EXISTS telemetry_expiry ON telemetry_history(bucket);
CREATE TABLE IF NOT EXISTS node_reports(node_id INTEGER NOT NULL, kind TEXT NOT NULL, family TEXT NOT NULL,
 collected_at INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(node_id,kind,family));
CREATE TABLE IF NOT EXISTS observation_targets(id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,
 region TEXT NOT NULL DEFAULT '', carrier TEXT NOT NULL DEFAULT '', host TEXT NOT NULL, port INTEGER NOT NULL DEFAULT 443,
 peer_node_id INTEGER, trace_enabled INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1,
 protocol TEXT NOT NULL DEFAULT 'tcp', interval_sec INTEGER NOT NULL DEFAULT 60, sort_order INTEGER NOT NULL DEFAULT 0,
 created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS target_nodes(target_id INTEGER NOT NULL, node_id INTEGER NOT NULL, PRIMARY KEY(target_id,node_id));
CREATE INDEX IF NOT EXISTS target_nodes_node_idx ON target_nodes(node_id);
CREATE TABLE IF NOT EXISTS latency_samples(node_id INTEGER NOT NULL, target_id INTEGER NOT NULL, family TEXT NOT NULL,
 bucket INTEGER NOT NULL, measured_at INTEGER NOT NULL, status TEXT NOT NULL, rtt_ms REAL,
 sent INTEGER NOT NULL DEFAULT 1, lost INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(node_id,target_id,family,bucket));
CREATE INDEX IF NOT EXISTS latency_expiry ON latency_samples(bucket);
CREATE INDEX IF NOT EXISTS latency_node_bucket_idx ON latency_samples(node_id,bucket);
CREATE TABLE IF NOT EXISTS route_traces(node_id INTEGER NOT NULL, target_id INTEGER NOT NULL,
 direction TEXT NOT NULL DEFAULT 'return', protocol TEXT NOT NULL, family TEXT NOT NULL,
 measured_at INTEGER NOT NULL, route_label TEXT NOT NULL DEFAULT '', hops_json TEXT NOT NULL,
 PRIMARY KEY(node_id,target_id,direction,protocol,family));
CREATE TABLE IF NOT EXISTS route_changes(id INTEGER PRIMARY KEY AUTOINCREMENT, node_id INTEGER NOT NULL,
 target_id INTEGER NOT NULL, direction TEXT NOT NULL, region TEXT NOT NULL, carrier TEXT NOT NULL,
 protocol TEXT NOT NULL, family TEXT NOT NULL, scope TEXT NOT NULL DEFAULT 'cn',
 old_label TEXT NOT NULL, new_label TEXT NOT NULL, changed_at INTEGER NOT NULL, recovered_at INTEGER);
CREATE INDEX IF NOT EXISTS route_changes_node_idx ON route_changes(node_id,changed_at DESC);
CREATE TABLE IF NOT EXISTS speed_samples(id INTEGER PRIMARY KEY AUTOINCREMENT, node_id INTEGER NOT NULL,
 round_at INTEGER NOT NULL, family TEXT NOT NULL, target_name TEXT NOT NULL, region TEXT NOT NULL,
 carrier TEXT NOT NULL, direction TEXT NOT NULL, status TEXT NOT NULL, avg_mbps REAL, max_mbps REAL,
 tcp_rtt_ms REAL, retrans_pkt INTEGER, per_sec_json TEXT NOT NULL, measured_at INTEGER NOT NULL,
 UNIQUE(node_id,round_at,family,target_name,direction));
CREATE INDEX IF NOT EXISTS speed_node_round_idx ON speed_samples(node_id,family,round_at DESC);
CREATE TABLE IF NOT EXISTS app_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS benchmark_samples(node_id INTEGER NOT NULL, day_bucket TEXT NOT NULL,
 measured_at INTEGER NOT NULL, payload_json TEXT NOT NULL, PRIMARY KEY(node_id,day_bucket));
CREATE TABLE IF NOT EXISTS scheduled_tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
 node_id INTEGER NOT NULL, run_at INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
 created_at INTEGER NOT NULL, dispatched_at INTEGER, options_json TEXT);
CREATE INDEX IF NOT EXISTS scheduled_tasks_due_idx ON scheduled_tasks(status,run_at);
CREATE INDEX IF NOT EXISTS scheduled_tasks_node_idx ON scheduled_tasks(node_id,status);
CREATE TABLE IF NOT EXISTS block_checks(node_id INTEGER NOT NULL, family INTEGER NOT NULL,
 kind TEXT NOT NULL, label TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
 targets_json TEXT NOT NULL, checked_at INTEGER NOT NULL, PRIMARY KEY(node_id,family));
CREATE TABLE IF NOT EXISTS alert_states(state_key TEXT PRIMARY KEY, status TEXT NOT NULL,
 last_value TEXT NOT NULL DEFAULT '', pending_since INTEGER,
 notified_at INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS alert_logs(id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
 event_type TEXT NOT NULL, node_id INTEGER, node_name TEXT NOT NULL DEFAULT '',
 title TEXT NOT NULL, body TEXT NOT NULL, channel TEXT NOT NULL,
 ok INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS alert_logs_at_idx ON alert_logs(at DESC);
'''
SESSION_SECONDS = 8*3600
BUCKET_SECONDS = 300
OBS_BUCKET_SECONDS = 60
HISTORY_SECONDS = 90 * 86400

_NON_NODE_AUDIT_ACTIONS = frozenset({
    'target_create', 'target_edit', 'target_delete',
    'cn_latency_display_save', 'intl_latency_config_save',
}) | MCP_NON_NODE_AUDIT_ACTIONS


def _ensure_audit_columns(c: sqlite3.Connection) -> None:
    """Idempotently add target_name and detail columns to audit_events on existing DBs."""
    cols = {r[1] for r in c.execute('PRAGMA table_info(audit_events)').fetchall()}
    if 'target_name' not in cols:
        c.execute("ALTER TABLE audit_events ADD COLUMN target_name TEXT NOT NULL DEFAULT ''")
    if 'detail' not in cols:
        c.execute("ALTER TABLE audit_events ADD COLUMN detail TEXT NOT NULL DEFAULT ''")


def _node_set_key(node_ids) -> tuple[int, ...]:
    """Return an order-independent cache key for a collection of node IDs."""
    return tuple(sorted(int(x) for x in node_ids))


def _weak_etag(raw_bytes: bytes) -> str:
    """Compute a compact RFC 7232 weak ETag valid across raw and gzip encodings."""
    return f'W/"{hashlib.sha256(raw_bytes).hexdigest()[:20]}"'


def _etag_matches(etag: str | None, header_val: str | None) -> bool:
    """Return True when If-None-Match weak-matches the given ETag."""
    if not etag or not header_val:
        return False
    target = etag[2:] if etag.startswith('W/') else etag
    for raw_tok in header_val.split(','):
        tok = raw_tok.strip()
        if tok == '*':
            return True
        norm = tok[2:] if tok.startswith('W/') else tok
        if norm == target:
            return True
    return False


def audit(
    c: sqlite3.Connection,
    action: str,
    node: int | None = None,
    *,
    target_name: str = '',
    detail: str = '',
) -> None:
    """Record an administrative or lifecycle event with snapshot target name and sanitized summary."""
    tname = (target_name or '').strip()[:120]
    det = (detail or '').strip()[:240]
    if node is not None and not tname and action not in _NON_NODE_AUDIT_ACTIONS:
        nrow = c.execute('SELECT name FROM nodes WHERE id=?', (node,)).fetchone()
        if nrow and nrow[0]:
            tname = str(nrow[0]).strip()[:120]
    i = c.execute(
        'INSERT INTO audit_events(at,action,node_id,target_name,detail) VALUES(?,?,?,?,?)',
        (int(time.time()), action, node, tname, det),
    ).lastrowid
    c.execute('DELETE FROM audit_events WHERE id<=?', (i - 2000,))

def next_node_id(c):
    c.execute('UPDATE node_id_counter SET last_id=max(last_id,COALESCE((SELECT max(id) FROM nodes),0))+1 WHERE id=1')
    return c.execute('SELECT last_id FROM node_id_counter WHERE id=1').fetchone()[0]


def next_target_id(c: sqlite3.Connection) -> int:
    """Allocate a monotonically increasing target ID so deleted target purges never collide."""
    c.execute(
        'UPDATE target_id_counter SET last_id=max('
        'last_id,'
        'COALESCE((SELECT max(id) FROM observation_targets),0),'
        "COALESCE((SELECT max(entity_id) FROM latency_purge_queue WHERE kind='target'),0)"
        ')+1 WHERE id=1'
    )
    return int(c.execute('SELECT last_id FROM target_id_counter WHERE id=1').fetchone()[0])

def secret():
    return secrets.token_urlsafe(32)

def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def generate_admin_password(length: int = 16) -> str:
    """Generate a high-entropy, visually unambiguous random password for admin login."""
    length = max(12, int(length))
    chars = (
        [secrets.choice(PW_UPPER) for _ in range(3)]
        + [secrets.choice(PW_LOWER) for _ in range(3)]
        + [secrets.choice(PW_DIGITS) for _ in range(3)]
        + [secrets.choice(PW_ALL) for _ in range(length - 9)]
    )
    secrets.SystemRandom().shuffle(chars)
    return ''.join(chars)


def hash_password(password: str) -> str:
    """Derive a salted scrypt password hash string."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode('utf-8'),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return f'scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${dk.hex()}'


def verify_password(password: str, stored: str) -> bool:
    """Constant-time verification of a password against a stored scrypt hash."""
    if not isinstance(password, str) or not isinstance(stored, str):
        return False
    parts = stored.split('$')
    if len(parts) != 6 or parts[0] != 'scrypt':
        return False
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
        if n <= 0 or r <= 0 or p <= 0 or not salt or not expected:
            return False
        actual = hashlib.scrypt(
            password.encode('utf-8'), salt=salt, n=n, r=r, p=p, dklen=len(expected)
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


DUMMY_PASSWORD_HASH = hash_password('hop-dummy-password-timing-guard')


def validate_admin_username(raw: object) -> str:
    """Validate and normalize an administrator username."""
    if not isinstance(raw, str):
        raise Problem(400, '账号格式错误')
    cleaned = raw.strip()
    if not ADMIN_USER_RE.fullmatch(cleaned):
        raise Problem(400, '账号须为 3-32 位字母、数字、点、下划线或横线，且以字母或数字开头')
    return cleaned


def validate_admin_password(raw: object, *, label: str = '新密码') -> str:
    """Validate an administrator password length and content."""
    if not isinstance(raw, str):
        raise Problem(400, f'{label}格式错误')
    if len(raw) < 8 or len(raw) > 128:
        raise Problem(400, f'{label}长度须为 8-128 位')
    if not raw.strip():
        raise Problem(400, f'{label}不能全为空格')
    return raw


def summarize_user_agent(ua: str) -> str:
    """Condense a raw HTTP User-Agent string into a concise browser/OS label."""
    s = (ua or '').strip()
    if not s:
        return '未知设备'
    low = s.lower()
    if 'curl/' in low or 'python-urllib' in low or 'python-requests' in low or 'httpx' in low:
        return '命令行 / API 客户端'
    browser = '浏览器'
    if 'edg/' in low or 'edga/' in low or 'edgios/' in low:
        browser = 'Edge'
    elif 'opr/' in low or 'opera' in low:
        browser = 'Opera'
    elif 'firefox/' in low or 'fxios/' in low:
        browser = 'Firefox'
    elif 'chrome/' in low or 'crios/' in low:
        browser = 'Chrome'
    elif 'safari/' in low:
        browser = 'Safari'
    os_name = ''
    if 'windows' in low:
        os_name = 'Windows'
    elif 'iphone' in low or 'ipad' in low or 'ios' in low:
        os_name = 'iOS'
    elif 'mac os x' in low or 'macintosh' in low:
        os_name = 'macOS'
    elif 'android' in low:
        os_name = 'Android'
    elif 'linux' in low:
        os_name = 'Linux'
    return f'{browser} · {os_name}' if os_name else browser


def ensure_admin_account(
    c: sqlite3.Connection,
    username: str = 'admin',
    password: str | None = None,
    *,
    must_change: bool | None = None,
) -> tuple[str, str | None]:
    """Ensure the singleton admin account exists; generate a random password on first setup."""
    existing = c.execute('SELECT username FROM admin_accounts WHERE id=1').fetchone()
    if existing:
        return existing['username'], None
    uname = validate_admin_username(username or 'admin')
    generated = password is None or password == ''
    plain = generate_admin_password(16) if generated else validate_admin_password(password, label='初始密码')
    flag = 1 if (must_change if must_change is not None else generated) else 0
    now = int(time.time())
    c.execute(
        'INSERT INTO admin_accounts(id,username,display_name,password_hash,must_change_password,created_at,updated_at) '
        'VALUES(1,?,?,?,?,?,?)',
        (uname, '管理员', hash_password(plain), flag, now, now),
    )
    return uname, plain


def reset_admin_password_in_db(
    db_path: Path,
    *,
    username: str | None = None,
    password: str | None = None,
    must_change: bool = False,
) -> tuple[str, str, bool]:
    """Reset (or initialize) the admin password directly in SQLite and revoke all sessions."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(db_path), timeout=15)
    c.row_factory = sqlite3.Row
    try:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript(SCHEMA + ADMIN_SCHEMA)
        c.execute('BEGIN IMMEDIATE')
        _ensure_audit_columns(c)
        existing = c.execute('SELECT username FROM admin_accounts WHERE id=1').fetchone()
        plain = generate_admin_password(16) if (password is None or password == '') else validate_admin_password(password, label='密码')
        now = int(time.time())
        created = existing is None
        if existing is None:
            uname = validate_admin_username(username or 'admin')
            c.execute(
                'INSERT INTO admin_accounts(id,username,display_name,password_hash,must_change_password,created_at,updated_at) '
                'VALUES(1,?,?,?,?,?,?)',
                (uname, '管理员', hash_password(plain), 1 if must_change else 0, now, now),
            )
            audit(c, 'admin_init')
        else:
            uname = validate_admin_username(username) if username else existing['username']
            c.execute(
                'UPDATE admin_accounts SET username=?, password_hash=?, must_change_password=?, updated_at=? WHERE id=1',
                (uname, hash_password(plain), 1 if must_change else 0, now),
            )
            c.execute('DELETE FROM admin_sessions')
            audit(c, 'admin_password_reset_cli')
        c.commit()
        return uname, plain, created
    finally:
        c.close()


def _resolve_cli_db(explicit_db: str | None) -> Path:
    """Resolve the SQLite path for CLI commands (flag -> HOP_DB -> systemd default -> local)."""
    if explicit_db:
        return Path(explicit_db)
    env_db = os.environ.get('HOP_DB', '').strip()
    if env_db:
        return Path(env_db)
    systemd_db = Path('/var/lib/hop/hop.sqlite3')
    if systemd_db.exists():
        return systemd_db
    return DATA_DIR / 'hop.sqlite3'


def _print_credentials_box(title: str, username: str, password: str, admin_url: str | None = None) -> None:
    """Print clearly formatted admin login credentials to stdout."""
    lines = [
        f'  {title}',
        '  ' + '-' * 54,
        f'  登录账号 : {username}',
        f'  登录密码 : {password}',
    ]
    if admin_url:
        lines.append(f'  后台地址 : {admin_url}')
    lines.extend([
        f'  重置命令 : {RESET_PASSWORD_COMMAND}',
        '  ' + '-' * 54,
        '  提示：请妥善保存密码，登录后可在「个人中心」随时修改。',
    ])
    print('\n' + '\n'.join(lines) + '\n', flush=True)


def _parse_semver(raw: str | None) -> tuple[int, int, int]:
    """Parse a major.minor.patch agent version string into a sortable tuple."""
    if not isinstance(raw, str):
        return (0, 0, 0)
    m = re.match(r'\s*v?(\d+)\.(\d+)(?:\.(\d+))?', raw)
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def read_latest_agent_version(agent_path: Path) -> str:
    """Read the authoritative VERSION constant directly from agent.py."""
    try:
        tree = ast.parse(agent_path.read_text(encoding='utf-8'))
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == 'VERSION' for t in stmt.targets
            ):
                val = ast.literal_eval(stmt.value)
                if isinstance(val, str) and re.fullmatch(r'\d+(?:\.\d+){1,2}', val.strip()):
                    return val.strip()
    except Exception:
        pass
    return ''


def _validate_agent_public_ip(raw, family: str, *, allow_loopback: bool = False) -> str | None:
    """Validate an agent-reported unicast IP for the requested family."""
    if raw is None or raw == '':
        return None
    if not isinstance(raw, str) or len(raw) > 64:
        raise Problem(400, f'public_ips.{family} 格式错误')
    raw = raw.strip()
    if not raw:
        return None
    want_ver = 4 if family == 'ipv4' else 6
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        raise Problem(400, f'public_ips.{family} 不是有效 IP 地址') from None
    if ip.version != want_ver:
        raise Problem(400, f'public_ips.{family} 地址族不匹配')
    if allow_loopback and ip.is_loopback:
        return str(ip)
    try:
        return str(public_address(str(ip)))
    except ValueError:
        raise Problem(400, f'public_ips.{family} 必须为公网单播地址') from None


def public_ips_value(body: dict, *, allow_loopback: bool = False) -> tuple[str | None, str | None, bool]:
    """Extract optional agent-reported public IPv4/IPv6 addresses from heartbeat."""
    raw = body.get('public_ips')
    if raw is None:
        return None, None, False
    if not isinstance(raw, dict):
        raise Problem(400, 'public_ips 格式错误')
    v4 = _validate_agent_public_ip(raw.get('ipv4'), 'ipv4', allow_loopback=allow_loopback)
    v6 = _validate_agent_public_ip(raw.get('ipv6'), 'ipv6', allow_loopback=allow_loopback)
    return v4, v6, True


def _parse_probe_pairs_post(body: dict) -> tuple[list[tuple[int, int, str]], bool]:
    """Validate POST /api/network/probe request payload."""
    pairs_raw = body.get('pairs')
    if not isinstance(pairs_raw, list) or not pairs_raw or len(pairs_raw) > PEER_PROBE_MAX_PAIRS:
        raise Problem(400, f'pairs 需为 1–{PEER_PROBE_MAX_PAIRS} 条机器对')
    force = bool(body.get('force', False))
    seen = set()
    out: list[tuple[int, int, str]] = []
    for item in pairs_raw:
        if not isinstance(item, dict):
            raise Problem(400, 'pairs 项格式错误')
        src_id, dst_id = item.get('src_id'), item.get('dst_id')
        fam = item.get('family', 'ipv4')
        if type(src_id) is not int or type(dst_id) is not int or src_id < 1 or dst_id < 1:
            raise Problem(400, '节点 ID 无效')
        if fam not in ('ipv4', 'ipv6'):
            raise Problem(400, '地址族仅支持 ipv4 / ipv6')
        key = (src_id, dst_id, fam)
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out, force


def _parse_probe_pairs_query(query: str) -> list[tuple[int, int, str]]:
    """Validate GET /api/network/probe?pairs=2-3-ipv4,3-4-ipv4 query string."""
    try:
        args = parse_qs(query, keep_blank_values=False, max_num_fields=8)
    except ValueError:
        raise Problem(400, '查询参数过多') from None
    raw = (args.get('pairs') or [''])[0]
    if not raw:
        raise Problem(400, '缺少 pairs 参数')
    tokens = [t.strip() for t in raw.split(',') if t.strip()]
    if not tokens or len(tokens) > PEER_PROBE_MAX_PAIRS:
        raise Problem(400, f'pairs 需为 1–{PEER_PROBE_MAX_PAIRS} 项')
    seen = set()
    out: list[tuple[int, int, str]] = []
    for tok in tokens:
        m = re.fullmatch(r'([1-9]\d{0,10})-([1-9]\d{0,10})-(ipv4|ipv6)', tok)
        if not m:
            raise Problem(400, 'pairs 项格式错误')
        key = (int(m.group(1)), int(m.group(2)), m.group(3))
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out

class Problem(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message

def _high_memory_host() -> bool:
    if sys.platform.startswith('linux'):
        try:
            with open('/proc/meminfo', encoding='ascii') as info:
                for line in info:
                    if line.startswith('MemTotal:'):
                        return int(line.split()[1]) >= 3584 * 1024
        except (OSError, IndexError, ValueError):
            logging.warning('Unable to determine host RAM, using small SQLite caches')
    return False


def _sqlite_setting(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        logging.warning('Invalid %s, using %d', name, default)
        return default


def _sse_frame(event: str, payload: dict) -> bytes:
    data = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    return f'event: {event}\ndata: {data}\n\n'.encode()


class SseBroadcaster:
    """One socket owner for both channels. HTTP workers only send the initial snapshot."""

    def __init__(self, server):
        self.server = server
        self._clients = {}
        self._lock = Lock()
        self._wake = Event()
        self._stopping = False
        self._dirty = set()
        self._events = deque()
        self._thread = Thread(target=self._run, name='hop-sse', daemon=True)
        self._thread.start()

    def attach(self, handler, channel):
        sock = handler.connection
        session = handler.session_hash() if channel == 'admin' and not handler.headers.get('Authorization') else None
        with self._lock:
            if self._stopping or len(self._clients) >= MAX_SSE_CLIENTS:
                raise Problem(503, '实时连接数已达上限')
            # Reserve capacity before writing headers. Queue updates during the snapshot.
            client = {'channel': channel, 'session': session, 'ready': False, 'queue': deque()}
            self._clients[sock] = client
        try:
            sock.settimeout(3.0)
            event = 'live' if channel == 'public' else 'admin_live'
            initial = _sse_frame(event, self.server.live_payload(channel))
            handler.close_connection = True
            handler.send_response(200)
            handler.send_header('Content-Type', 'text/event-stream; charset=utf-8')
            handler.send_header('Cache-Control', 'no-cache, no-transform')
            handler.send_header('X-Accel-Buffering', 'no')
            handler.send_header('Connection', 'close')
            handler.end_headers()
            handler.wfile.write(b'retry: 2000\n' + initial)
            handler.wfile.flush()
            handler._sse_detached = True
            with self._lock:
                client['ready'] = True
            self._wake.set()
        finally:
            if not getattr(handler, '_sse_detached', False):
                with self._lock:
                    self._clients.pop(sock, None)

    def notify(self, published):
        with self._lock:
            if not self._clients or ('admin' in self._dirty and (not published or 'public' in self._dirty)):
                return
            self._dirty.add('admin')
            if published:
                self._dirty.add('public')
        self._wake.set()

    def emit(self, channel, event, payload):
        with self._lock:
            if not self._clients:
                return
            self._events.append((channel, _sse_frame(event, payload)))
        self._wake.set()

    def _drop(self, sock):
        with self._lock:
            client = self._clients.pop(sock, None)
        if client is not None:
            self.server.shutdown_request(sock)

    def stop(self):
        with self._lock:
            self._stopping = True
            sockets = list(self._clients)
        self._wake.set()
        for sock in sockets:
            self._drop(sock)
        self._thread.join(timeout=4)

    def _dispatch(self, clients, frames):
        valid = set()
        if frames and any(cl['session'] for cl in clients.values()):
            with self.server.connection() as c:
                valid = {r[0] for r in c.execute('SELECT hash FROM admin_sessions WHERE expires>?', (int(time.time()),))}
        for sock, client in clients.items():
            if frames and client['session'] and client['session'] not in valid:
                self._drop(sock)
                continue
            queue = client['queue']
            queue.extend(data for channel, data in frames if channel in (None, client['channel']))
            if not client['ready']:
                continue
            try:
                while queue:
                    # A full send buffer should delay only this client, never the next one.
                    if not select.select([], [sock], [], 0)[1]:
                        if time.monotonic() - client.setdefault('blocked_at', time.monotonic()) >= 3:
                            raise TimeoutError('SSE client backlog')
                        break
                    client.pop('blocked_at', None)
                    data = memoryview(queue[0])
                    if len(data) <= 4096:
                        sock.sendall(data)
                        queue.popleft()
                    else:
                        sent = sock.send(data[:16384])
                        if not sent:
                            raise ConnectionError('SSE client disconnected')
                        if sent == len(data):
                            queue.popleft()
                        else:
                            queue[0] = data[sent:]
            except (OSError, ValueError):
                self._drop(sock)

    def _run(self):
        next_live = 0.0
        next_ping = time.monotonic() + 15
        while True:
            self._wake.clear()
            now = time.monotonic()
            with self._lock:
                if self._stopping:
                    return
                clients = dict(self._clients)
                frames, self._events = self._events, deque()
                due = set()
                if self._dirty and now >= next_live:
                    due, self._dirty = self._dirty, set()
                    next_live = now + 1
            try:
                if now >= next_ping:
                    frames.append((None, b': ping\n\n'))
                    next_ping = now + 15
                if frames or any(cl['queue'] for cl in clients.values()):
                    self._dispatch(clients, frames)
                for channel in due:
                    if any(cl['channel'] == channel for cl in clients.values()):
                        event = 'live' if channel == 'public' else 'admin_live'
                        frame = _sse_frame(event, self.server.live_payload(channel))
                        self._dispatch(clients, [(channel, frame)])
            except Exception:
                logging.exception('SSE broadcast failed')
            with self._lock:
                deadline = min(next_ping, next_live) if self._dirty else next_ping
            if any(cl['ready'] and cl['queue'] for cl in clients.values()):
                deadline = min(deadline, time.monotonic() + 0.02)
            self._wake.wait(max(0.0, deadline - time.monotonic()))


class HopServer(ThreadingHTTPServer):
    daemon_threads = True
    bgp_slot = BoundedSemaphore(1)
    @property
    def admin_url(self):
        return self._admin_url or self.public_url
    def __init__(self, address, db, admin=None, public_url='http://127.0.0.1:8080', *, fast_lane: bool | None = None, auto_seed_cn=None, admin_url=None, admin_username='admin', admin_password=None, telegram_api_base=TELEGRAM_API_BASE, forwarder_bridge: ForwarderBridgeClient | None = None, geo_lookup_fn=None, forwarder_proxy_bind: str | None = None, forwarder_proxy_port: int | None = None):
        self.db = str(db)
        self.forwarder_bridge = ForwarderBridgeClient() if forwarder_bridge is None else forwarder_bridge
        self.forwarder_tunnels = ForwarderTunnelTracker(self)
        self.forwarder_orchestrator = ForwarderRouteOrchestrator(
            self.forwarder_bridge,
            audit_callback=self._record_forwarder_async_audit,
        )
        self.forwarder_bridge.on_session_revoked = self.forwarder_orchestrator.invalidate_session
        self.forwarder_companion: ForwarderCompanionServer | None = None
        self._forwarder_companion_thread: Thread | None = None
        self.forwarder_link_lock = Lock()
        self.geo_lookup_fn = _default_geo_country_lookup if geo_lookup_fn is None else geo_lookup_fn
        self.target_geo_cache: dict[str, tuple[str, float]] = {}
        high_memory = _high_memory_host()
        self._mmap_size = _sqlite_setting('HOP_SQLITE_MMAP_MB', 2048 if high_memory else 0) * 1024**2
        self._cache_kb = _sqlite_setting('HOP_SQLITE_CACHE_KB', 131072 if high_memory else 8000)
        self._journal_limit = (64 if high_memory else 16) * 1024**2
        self.fast_lane = public_url.startswith('https://') if fast_lane is None else fast_lane
        self.settings_version = 1
        self._history_bucket = None
        self.node_runtime: dict[int, dict] = {}
        self._agent_nodes: dict[str, int] = {}
        # Serialize credential changes, ledger commits and the start of reader snapshots.
        # Never wait for a SQLite writer while holding live_lock.
        self._heartbeat_lock = RLock()
        self._flush_thread = None
        self.started_at = time.time()
        self.latest_agent_version = read_latest_agent_version(AGENT_SCRIPT)
        self.admin_digest = digest(admin) if (isinstance(admin, str) and admin) else None
        self.public_url = public_url.rstrip('/')
        self._admin_url = admin_url.rstrip('/') if admin_url else None
        if self.forwarder_bridge.enabled:
            fb_pub = (self.forwarder_bridge.public_url or '').strip().rstrip('/')
            if not fb_pub:
                self.forwarder_bridge.public_url = f'{self.admin_url}/fl'
            else:
                fb_sp = urlsplit(fb_pub)
                fb_origin = f'{fb_sp.scheme.lower()}://{fb_sp.netloc.lower()}'
                known_origins = {
                    f'{urlsplit(u).scheme.lower()}://{urlsplit(u).netloc.lower()}'
                    for u in (self.admin_url, self.public_url) if u
                }
                if fb_origin in known_origins and not fb_sp.path.rstrip('/'):
                    self.forwarder_bridge.public_url = f'{self.admin_url}/fl'
        self.initial_credentials: tuple[str, str] | None = None
        self.login_failures: dict[str, list[float]] = {}
        self.global_login_failures: list[float] = []
        self.last_login_alert_at: float = 0.0
        self.live_telemetry = {}
        self.speed_triggers = {}
        self.ipquality_triggers = {}
        self.benchmark_triggers = {}
        self.bgp_triggers = {}
        self.route_triggers = {}
        self.route_trigger_opts = {}
        self.block_triggers = {}
        self.agent_upgrade_triggers = {}
        self.forward_enroll_tasks: dict[int, dict[str, object]] = {}
        self.last_task_runs: dict[str, dict[int, int]] = {
            'speedtest': {},
            'ipquality': {},
            'benchmark': {},
            'bgp': {},
            'route': {},
            'block': {},
        }
        self.latency_cache = {}
        self.compare_latency_cache = {}
        self.pulses_cache = {}
        self.live_latencies = {}
        self.public_nodes_cache = None
        self.public_live_cache = None
        self.report_summary_cache = None
        self.route_detail_cache = {}
        self.traffic_cache = None
        self.admin_traffic_cache = None
        self.network_summary_cache = None
        self.network_matrix_cache = None
        self._net_summary_refreshing = False
        self._net_matrix_refreshing = False
        self._summary_build_lock = Lock()
        self._matrix_build_lock = Lock()
        self._http_inflight = 0
        self._http_inflight_lock = Lock()
        self._http_pool = ThreadPoolExecutor(max_workers=MAX_HTTP_WORKERS, thread_name_prefix='hop-http')
        self.obs_version = 0
        self.peer_probe_queue = {}
        self.peer_probe_results = {}
        self._closing = False
        self._warmup_thread = None
        self._maint_thread = None
        self._backup_thread = None
        self._purge_thread: Thread | None = None
        self._latency_maint_lock = Lock()
        self._purge_wake = Event()
        self._maint_stop = Event()
        self.target_counts_cache = None
        self.live_lock = RLock()
        self.alert_dispatcher = AlertDispatcher(
            self.connection,
            public_url=self.public_url,
            telegram_api_base=telegram_api_base,
        )
        self.mcp_runtime = McpRuntime(self)
        if auto_seed_cn is None:
            env_seed = os.environ.get('HOP_AUTO_SEED_CN', '').strip().lower()
            if env_seed in ('1', 'true', 'yes', 'on'):
                auto_seed_cn = True
            elif env_seed in ('0', 'false', 'no', 'off'):
                auto_seed_cn = False
            else:
                auto_seed_cn = public_url.startswith('https://')
        self.assets = {url: file.read_bytes() for url, file in STATIC_FILES.items()}
        self.public_bundle_assets: dict[str, tuple[bytes, str]] = {}
        pub_dir_env = os.environ.get('HOP_SERVE_PUBLIC_DIR', '').strip()
        if pub_dir_env:
            pub_dir = Path(pub_dir_env)
            if (pub_dir / 'index.html').is_file():
                self.assets['/'] = (pub_dir / 'index.html').read_bytes()
                assets_sub = pub_dir / 'assets'
                if assets_sub.is_dir():
                    for asset_file in assets_sub.iterdir():
                        if asset_file.is_file() and not asset_file.is_symlink():
                            mime = 'text/css' if asset_file.suffix == '.css' else (
                                'text/javascript' if asset_file.suffix == '.js' else 'application/octet-stream'
                            )
                            self.public_bundle_assets[f'/assets/{asset_file.name}'] = (asset_file.read_bytes(), mime)
        self.latest_agent_sha256 = hashlib.sha256(self.assets['/agent.py']).hexdigest()
        # Fingerprint admin assets so browsers can cache them long-term; the
        # no-store admin HTML always points at the current build's hash.
        self.asset_versions = {url: hashlib.sha256(self.assets[url]).hexdigest()[:12] for url in ('/admin.js', '/admin.css')}
        self.assets['/admin'] = (self.assets['/admin']
            .replace(b'href="/admin.css"', f'href="/admin.css?v={self.asset_versions["/admin.css"]}"'.encode())
            .replace(b'src="/admin.js"', f'src="/admin.js?v={self.asset_versions["/admin.js"]}"'.encode()))
        if self.admin_url != self.public_url:
            front_attr = f'data-public-front href="{self.public_url}/"'.encode('utf-8')
            self.assets['/admin'] = self.assets['/admin'].replace(b'data-public-front href="/"', front_attr)
            # A separate admin address stays private: the public page drops its way into the admin.
            self.assets['/'] = self.assets['/'].replace(b'data-live-admin href="/admin"', b'data-live-admin hidden')
        self.assets['/admin'] = self.assets['/admin'].replace(
            b'__HOP_RESET_CMD__', RESET_PASSWORD_COMMAND.encode('utf-8')
        )
        with self.connection() as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.executescript(SCHEMA+ADMIN_SCHEMA+TRAFFIC_LEDGER_SCHEMA)
            c.execute('BEGIN IMMEDIATE')
            rename_v1_tables(c)
            ensure_forwarder_bridge_schema(c)
            ensure_mcp_schema(c)
            _ensure_audit_columns(c)
            sess_cols={r['name'] for r in c.execute('PRAGMA table_info(admin_sessions)')}
            if 'created_at' not in sess_cols: c.execute('ALTER TABLE admin_sessions ADD COLUMN created_at INTEGER NOT NULL DEFAULT 0')
            if 'ip' not in sess_cols: c.execute("ALTER TABLE admin_sessions ADD COLUMN ip TEXT NOT NULL DEFAULT ''")
            if 'user_agent' not in sess_cols: c.execute("ALTER TABLE admin_sessions ADD COLUMN user_agent TEXT NOT NULL DEFAULT ''")
            init_pw = admin_password if admin_password is not None else (admin if (isinstance(admin, str) and admin) else None)
            init_must = False if init_pw else True
            uname, plain_pw = ensure_admin_account(c, admin_username or 'admin', init_pw, must_change=init_must)
            if plain_pw is not None:
                self.initial_credentials = (uname, plain_pw)
                audit(c, 'admin_init')
            columns={r['name'] for r in c.execute('PRAGMA table_info(nodes)')}
            if 'group_name' not in columns: c.execute("ALTER TABLE nodes ADD COLUMN group_name TEXT NOT NULL DEFAULT ''")
            if 'group_manual' not in columns:
                c.execute('ALTER TABLE nodes ADD COLUMN group_manual INTEGER NOT NULL DEFAULT 0')
                c.execute("UPDATE nodes SET group_manual=1 WHERE group_name!=''")
            if 'auto_publish' not in columns:
                c.execute('ALTER TABLE nodes ADD COLUMN auto_publish INTEGER NOT NULL DEFAULT 0')
            if 'expires_at' not in columns:
                c.execute("ALTER TABLE nodes ADD COLUMN expires_at TEXT NOT NULL DEFAULT ''")
            if 'auto_renew' not in columns:
                c.execute('ALTER TABLE nodes ADD COLUMN auto_renew INTEGER NOT NULL DEFAULT 0')
            if 'renew_cycle' not in columns:
                c.execute("ALTER TABLE nodes ADD COLUMN renew_cycle TEXT NOT NULL DEFAULT ''")
            if 'last_auto_renew_at' not in columns:
                c.execute('ALTER TABLE nodes ADD COLUMN last_auto_renew_at INTEGER')
            if 'sort_order' not in columns:
                c.execute('ALTER TABLE nodes ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0')
            if 'hardware_json' not in columns: c.execute('ALTER TABLE nodes ADD COLUMN hardware_json TEXT')
            if 'geo_json' not in columns: c.execute('ALTER TABLE nodes ADD COLUMN geo_json TEXT')
            if 'overview_latency_json' not in columns: c.execute('ALTER TABLE nodes ADD COLUMN overview_latency_json TEXT')
            for name, kind in (('metrics_json','TEXT'),('metrics_at','INTEGER'),('management_probe_json','TEXT'),('management_probe_at','INTEGER'),('public_ipv4','TEXT'),('public_ipv6','TEXT'),('public_ip_at','INTEGER')):
                if name not in columns: c.execute(f'ALTER TABLE nodes ADD COLUMN {name} {kind}')
            qe_cols={r['name'] for r in c.execute('PRAGMA table_info(quick_enrollments)')}
            st_cols={r['name'] for r in c.execute('PRAGMA table_info(scheduled_tasks)')}
            if 'options_json' not in st_cols:
                c.execute('ALTER TABLE scheduled_tasks ADD COLUMN options_json TEXT')
            if 'auto_publish' not in qe_cols:
                c.execute('ALTER TABLE quick_enrollments ADD COLUMN auto_publish INTEGER NOT NULL DEFAULT 1')
            if 'preset_json' not in qe_cols:
                c.execute('ALTER TABLE quick_enrollments ADD COLUMN preset_json TEXT')
            for r in c.execute("SELECT id,geo_json,location FROM nodes WHERE group_name='' AND group_manual=0 AND geo_json IS NOT NULL").fetchall():
                try:
                    auto_grp=auto_group_from_geo(json.loads(r['geo_json']), r['location'])
                except Exception:
                    auto_grp=''
                if auto_grp:
                    c.execute('UPDATE nodes SET group_name=? WHERE id=?',(auto_grp,r['id']))
            rt_cols={r['name'] for r in c.execute('PRAGMA table_info(route_traces)')}
            lat_cols={r['name'] for r in c.execute('PRAGMA table_info(latency_samples)')}
            ot_cols={r['name'] for r in c.execute('PRAGMA table_info(observation_targets)')}
            if 'protocol' not in ot_cols: c.execute("ALTER TABLE observation_targets ADD COLUMN protocol TEXT NOT NULL DEFAULT 'tcp'")
            if 'interval_sec' not in ot_cols: c.execute('ALTER TABLE observation_targets ADD COLUMN interval_sec INTEGER NOT NULL DEFAULT 60')
            if 'sort_order' not in ot_cols: c.execute('ALTER TABLE observation_targets ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0')
            if 'sent' not in lat_cols: c.execute('ALTER TABLE latency_samples ADD COLUMN sent INTEGER NOT NULL DEFAULT 1')
            if 'lost' not in lat_cols:
                c.execute('ALTER TABLE latency_samples ADD COLUMN lost INTEGER NOT NULL DEFAULT 0')
                c.execute("UPDATE latency_samples SET lost=sent WHERE status='failed'")
            if 'direction' not in rt_cols:
                c.execute('''CREATE TABLE route_traces_v2(node_id INTEGER NOT NULL, target_id INTEGER NOT NULL,
                 direction TEXT NOT NULL DEFAULT 'return', protocol TEXT NOT NULL, family TEXT NOT NULL,
                 measured_at INTEGER NOT NULL, route_label TEXT NOT NULL DEFAULT '', hops_json TEXT NOT NULL,
                 PRIMARY KEY(node_id,target_id,direction,protocol,family))''')
                c.execute("INSERT INTO route_traces_v2(node_id,target_id,direction,protocol,family,measured_at,route_label,hops_json) SELECT node_id,target_id,'return',protocol,family,measured_at,route_label,hops_json FROM route_traces")
                c.execute('DROP TABLE route_traces')
                c.execute('ALTER TABLE route_traces_v2 RENAME TO route_traces')
            c.execute("UPDATE observation_targets SET trace_enabled=1 WHERE category='cn' AND trace_enabled=0 AND host LIKE '%.ip.zstaticcdn.com'")
            ensure_rollup_schema(c)
            ensure_traffic_columns_and_backfill(c)
            ensure_singbox_profile_schema(c)
            if not c.execute("SELECT 1 FROM app_settings WHERE key='migrated_24h_speed_route_v1'").fetchone():
                for skey in (SPEED_CONFIG_SETTING_KEY, 'route_config'):
                    srow = c.execute('SELECT value FROM app_settings WHERE key=?', (skey,)).fetchone()
                    if srow:
                        try:
                            sc_obj = json.loads(srow['value'])
                        except ValueError:
                            sc_obj = None
                        if isinstance(sc_obj, dict) and sc_obj.get('interval') == 21600:
                            sc_obj['interval'] = 86400
                            c.execute(
                                'UPDATE app_settings SET value=? WHERE key=?',
                                (json.dumps(sc_obj, ensure_ascii=False, separators=(',', ':')), skey),
                            )
                c.execute(
                    "INSERT INTO app_settings(key,value) VALUES('migrated_24h_speed_route_v1','1') "
                    'ON CONFLICT(key) DO UPDATE SET value=excluded.value'
                )
            if not c.execute("SELECT 1 FROM app_settings WHERE key='migrated_route_nodes_v1'").fetchone():
                existing_node_rows = c.execute('SELECT id, tests_config_json FROM nodes ORDER BY id').fetchall()
                if existing_node_rows:
                    rc_raw_row = c.execute("SELECT value FROM app_settings WHERE key='route_config'").fetchone()
                    has_saved_nids = False
                    if rc_raw_row:
                        try:
                            rc_raw_obj = json.loads(rc_raw_row['value'])
                            has_saved_nids = isinstance(rc_raw_obj, dict) and isinstance(rc_raw_obj.get('node_ids'), list)
                        except ValueError:
                            has_saved_nids = False
                    if not has_saved_nids:
                        rc_cur = load_route_config(c)
                        migrated_nids: list[int] = []
                        for nrow in existing_node_rows:
                            raw_tc = nrow['tests_config_json']
                            route_was_on = True
                            if raw_tc:
                                try:
                                    tc_obj = json.loads(raw_tc)
                                    if isinstance(tc_obj, dict) and tc_obj.get('route') is False:
                                        route_was_on = False
                                except ValueError:
                                    pass
                            if route_was_on:
                                migrated_nids.append(int(nrow['id']))
                        rc_cur['node_ids'] = migrated_nids
                        save_route_config(c, rc_cur)
                c.execute(
                    "INSERT INTO app_settings(key,value) VALUES('migrated_route_nodes_v1','1') "
                    'ON CONFLICT(key) DO UPDATE SET value=excluded.value'
                )
            c.execute('INSERT OR IGNORE INTO node_id_counter SELECT 1, max(COALESCE((SELECT max(id) FROM nodes),0),COALESCE((SELECT max(node_id) FROM audit_events),0))')
            c.execute("INSERT OR IGNORE INTO target_id_counter SELECT 1, max(COALESCE((SELECT max(id) FROM observation_targets),0),COALESCE((SELECT max(entity_id) FROM latency_purge_queue WHERE kind='target'),0))")
            has_pending_purge = bool(c.execute('SELECT 1 FROM latency_purge_queue LIMIT 1').fetchone())
            if auto_seed_cn and c.execute("SELECT count(*) FROM observation_targets WHERE category='cn'").fetchone()[0] == 0:
                sync_zstatic_targets(c, builtin_zstatic_targets('dualstack'))
                audit(c, 'target_sync_zstatic')
            if auto_seed_cn and c.execute("SELECT count(*) FROM observation_targets WHERE category='intl'").fetchone()[0] == 0:
                sync_intl_targets(c, builtin_intl_targets())
                audit(c, 'target_sync_intl')
            if auto_seed_cn and not c.execute("SELECT 1 FROM app_settings WHERE key='migrated_auto_builtin_targets_v1'").fetchone():
                c.execute("UPDATE observation_targets SET enabled=1 WHERE category IN ('cn','intl') AND enabled=0")
                c.execute(
                    "INSERT INTO app_settings(key,value) VALUES('migrated_auto_builtin_targets_v1','1') "
                    'ON CONFLICT(key) DO UPDATE SET value=excluded.value'
                )
            for kind_key, sql_q in (
                ('speedtest', 'SELECT node_id, MAX(round_at) FROM speed_samples GROUP BY node_id'),
                ('ipquality', "SELECT node_id, MAX(collected_at) FROM node_reports WHERE kind='ipquality' GROUP BY node_id"),
                ('bgp', "SELECT node_id, MAX(collected_at) FROM node_reports WHERE kind='bgp' GROUP BY node_id"),
                ('benchmark', 'SELECT node_id, MAX(measured_at) FROM benchmark_samples GROUP BY node_id'),
                ('route', 'SELECT node_id, MAX(measured_at) FROM route_traces GROUP BY node_id'),
                ('block', 'SELECT node_id, MAX(checked_at) FROM block_checks GROUP BY node_id'),
            ):
                for nr in c.execute(sql_q).fetchall():
                    if nr[0] is not None and nr[1] is not None:
                        self.last_task_runs[kind_key][int(nr[0])] = int(nr[1])
        super().__init__(address, Handler)
        comp_bind = (
            (os.environ.get('HOP_FORWARDER_PROXY_BIND', '127.0.0.1').strip() or '127.0.0.1')
            if forwarder_proxy_bind is None
            else forwarder_proxy_bind
        )
        if forwarder_proxy_port is None:
            raw_comp_port = os.environ.get('HOP_FORWARDER_PROXY_PORT', '0').strip()
            comp_port = int(raw_comp_port) if raw_comp_port.isdigit() else 0
        else:
            comp_port = int(forwarder_proxy_port)
        if comp_port > 0 and self.forwarder_bridge.enabled:
            try:
                self.start_forwarder_companion(comp_bind, comp_port)
            except Exception:
                super().server_close()
                raise
        self.alert_dispatcher.start()
        self.sse = SseBroadcaster(self)
        if self.fast_lane:
            self._flush_thread = Thread(target=self._flush_loop, name='hop-hb-flush', daemon=True)
            self._flush_thread.start()
        if has_pending_purge:
            self.wake_latency_purge()

    def _record_forwarder_async_audit(self, action: str, target_name: str, detail: str) -> None:
        """Persist non-blocking async route deletion or leftover warnings to audit_events."""
        if self._closing:
            return
        try:
            with self.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                audit(c, action, target_name=target_name[:100], detail=detail[:240])
        except sqlite3.Error:
            pass

    def start_forwarder_companion(self, bind: str = '127.0.0.1', port: int = 0) -> int:
        """Start the optional companion forwarder proxy listener and return its bound port."""
        if self.forwarder_companion is not None:
            return int(self.forwarder_companion.server_port)
        companion = ForwarderCompanionServer((bind, port), self)
        th = Thread(
            target=companion.serve_forever,
            args=(0.05,),
            name='hop-forwarder-companion',
            daemon=True,
        )
        self.forwarder_companion = companion
        self._forwarder_companion_thread = th
        th.start()
        return int(companion.server_port)

    def _flush_loop(self):
        while not self._maint_stop.wait(3.0):
            try:
                self.flush_dirty_heartbeats()
            except sqlite3.Error:
                logging.exception('Heartbeat flush failed, keeping pending counters for retry')

    @staticmethod
    def _write_history(c, nid, now, uptime, ipv6, metrics, probe, metrics_at, probe_at):
        bucket = now // BUCKET_SECONDS * BUCKET_SECONDS
        c.execute(
            'INSERT INTO heartbeats(node_id,bucket,seen_at,uptime_seconds,ipv6_configured) VALUES(?,?,?,?,?) '
            'ON CONFLICT(node_id,bucket) DO UPDATE SET seen_at=excluded.seen_at,'
            'uptime_seconds=excluded.uptime_seconds,ipv6_configured=excluded.ipv6_configured',
            (nid, bucket, now, uptime, ipv6),
        )
        if metrics is not None or probe is not None:
            c.execute(
                'INSERT INTO telemetry_history VALUES(?,?,?,?,?,?) ON CONFLICT(node_id,bucket) DO UPDATE SET '
                'metrics_json=COALESCE(excluded.metrics_json,telemetry_history.metrics_json),'
                'management_probe_json=COALESCE(excluded.management_probe_json,telemetry_history.management_probe_json),'
                'metrics_at=COALESCE(excluded.metrics_at,telemetry_history.metrics_at),'
                'management_probe_at=COALESCE(excluded.management_probe_at,telemetry_history.management_probe_at)',
                (nid, bucket, metrics, probe, metrics_at, probe_at),
            )

    def _write_dirty(self, c, rt):
        nid = rt['id']
        updated = c.execute(
            'UPDATE nodes SET last_seen=?,uptime_seconds=?,metrics_json=?,metrics_at=? '
            'WHERE id=? AND agent_hash=?',
            (rt['last_seen'], rt['uptime_seconds'], rt['metrics_json'], rt['metrics_at'], nid, rt['agent_hash']),
        )
        if not updated.rowcount:
            return
        self._write_history(c, nid, rt['last_seen'], rt['uptime_seconds'], rt['ipv6_configured'],
                            rt['metrics_json'] if rt['metrics_dirty'] else None, None,
                            rt['metrics_at'] if rt['metrics_dirty'] else None, None)
        flush_accrued_traffic(c, nid, rt['cursor'] if rt['metrics_dirty'] else None, rt['pending_daily'])

    def flush_dirty_heartbeats(self, force: bool = False):
        with self._heartbeat_lock:
            now = int(time.time())
            with self.live_lock:
                dirty = [rt for rt in self.node_runtime.values() if rt['dirty'] and
                         (force or now - rt['last_flush_at'] >= HEARTBEAT_FLUSH_INTERVAL)]
            if not dirty:
                return
            with self.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                for rt in dirty:
                    self._write_dirty(c, rt)
                quotas = evaluate_quotas_batch(c, dirty, now_ts=now)
            # Only discard deltas after the context manager has committed successfully.
            with self.live_lock:
                for rt in dirty:
                    rt['quota'] = quotas.get(rt['id'])
                    rt['pending_daily'].clear()
                    rt.update(dirty=False, metrics_dirty=False, last_flush_at=now)
                self.traffic_cache = self.admin_traffic_cache = None

    def _evict_runtime(self, nid):
        with self.live_lock:
            rt = self.node_runtime.pop(nid, None)
            if rt:
                self._agent_nodes.pop(rt['agent_hash'], None)

    @contextmanager
    def node_mutation(self):
        """Commit pending bytes with the edit, then invalidate only affected credentials."""
        with self._heartbeat_lock:
            affected = set()
            with self.connection() as c:
                c.execute('BEGIN IMMEDIATE')

                def prepare(*node_ids):
                    for nid in node_ids:
                        if nid in affected:
                            continue
                        affected.add(nid)
                        with self.live_lock:
                            rt = self.node_runtime.get(nid)
                        if rt and rt['dirty']:
                            self._write_dirty(c, rt)

                yield c, prepare
            with self.live_lock:
                for nid in affected:
                    self._evict_runtime(nid)
                self.settings_version += 1
                self.traffic_cache = self.admin_traffic_cache = None
                self.public_nodes_cache = self.public_live_cache = None

    @staticmethod
    def _quota_crossed(rt, delta):
        quota = rt['quota']
        if not quota or quota['exhausted']:
            return False
        rx = quota['cycle_rx_bytes'] + delta['delta_rx']
        tx = quota['cycle_tx_bytes'] + delta['delta_tx']
        for day in rt['pending_daily'].values():
            rx += day['rx_bytes']
            tx += day['tx_bytes']
        used = calc_billed_bytes(rx, tx, quota['mode']) + rt['offset']
        threshold = 100 if quota['warn_reached'] else quota['warn_pct']
        return used * 100 >= quota['limit_bytes'] * threshold

    def _try_accrue(self, rt, body, fields, metrics, bucket):
        now, host, os_val, version, uptime, ipv6 = fields
        if (not rt or now - rt['last_seen'] >= ONLINE_SECONDS or rt['auto_publish']
                or now - rt['last_flush_at'] >= HEARTBEAT_FLUSH_INTERVAL
                or rt['last_db_bucket'] != bucket
                or (metrics is not None and not rt['has_telemetry'])
                or (rt['next_scheduled_at'] is not None and rt['next_scheduled_at'] <= now)
                or any(k in body for k in ('hardware', 'geo', 'public_ips', 'management_probe'))
                or any(value is not None and value != rt[key] for key, value in (
                    ('hostname', host), ('os', os_val), ('agent_version', version), ('ipv6_configured', ipv6)))
                or compute_auto_renew_date(rt['expires_at'], rt['auto_renew'], rt['renew_cycle'], rt['price'], now)):
            return False
        if metrics is not None:
            delta = compute_traffic_delta(*rt['cursor'][:3], body['metrics'], now, uptime)
            if self._quota_crossed(rt, delta):
                return False
            rt['cursor'] = accrue_traffic_delta(rt['pending_daily'], delta, now)
            rt.update(metrics_json=metrics, metrics_dict=json.loads(metrics), metrics_at=now, metrics_dirty=True)
        rt.update(last_seen=now, uptime_seconds=uptime, dirty=True)
        return True

    def heartbeat(self, agent, body, fields, hw, geo, metrics, probe, public_ips):
        with self._heartbeat_lock:
            now = int(time.time())
            fields = (now, *fields)
            bucket = now // BUCKET_SECONDS * BUCKET_SECONDS
            with self.live_lock:
                rt = self.node_runtime.get(self._agent_nodes.get(agent))
                cfg_ver = (self.obs_version, self.settings_version)
                hit = self._try_accrue(rt, body, fields, metrics, bucket)
            if not hit:
                rt = self._sync_heartbeat(agent, body, fields, hw, geo, metrics, probe, public_ips, rt, cfg_ver)
            elif rt['cfg_ver'] != cfg_ver:
                with self.connection() as c:
                    c.execute('BEGIN')
                    settings = self._read_settings(c, rt)
                config = self._heartbeat_config(rt, rt['quota'], settings)
                with self.live_lock:
                    rt.update(config, cfg_ver=cfg_ver)

            nid = rt['id']
            with self.live_lock:
                self.public_nodes_cache = self.public_live_cache = None
                if metrics is not None or probe is not None:
                    buf = self.live_telemetry.setdefault(nid, deque(maxlen=LIVE_TELEMETRY_LIMIT))
                    buf.append(dict(seen_at=now, metrics_at=now if metrics is not None else None,
                                    management_probe_at=now if probe is not None else None,
                                    metrics=rt['metrics_dict'] if metrics is not None else None,
                                    management_probe=json.loads(probe) if probe is not None else None))
                    while buf and buf[0]['seen_at'] < now - 3600:
                        buf.popleft()
                probes = self.pop_peer_probes_for_agent(nid) if rt['allow_peer'] and nid in self.peer_probe_queue else []
            self.sse.notify(rt['published'])
            reply = {'ok': True, 'rev': rt['rev'], 'hb_interval': rt['hb_interval']}
            need_meta = not rt['hardware_json']
            if (isinstance(body.get('config_rev'), str) and body['config_rev'] == rt['rev']
                    and not probes and not need_meta):
                return reply
            reply.update(rt['config'], peer_probes=probes)
            if need_meta:
                reply['need_meta'] = True
            return reply

    def _sync_heartbeat(self, agent, body, fields, hw, geo, metrics, probe, public_ips, previous, cfg_ver):
        now, _, _, version, uptime, ipv6 = fields
        pub_v4, pub_v6, has_pub_ips = public_ips
        bucket = now // BUCKET_SECONDS * BUCKET_SECONDS
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if previous and previous['dirty']:
                self._write_dirty(c, previous)
            row = c.execute('SELECT * FROM nodes WHERE agent_hash=?', (agent,)).fetchone()
            if not row:
                raise Problem(401, '此机器的凭据无效或已撤销')
            nid = row['id']
            changed_version = version is not None and version != row['agent_version']
            prev_v6_egress = _resolve_ipv6_egress(row)
            public_state_changed = (row['last_seen'] is None or now - row['last_seen'] >= ONLINE_SECONDS
                                    or (hw is not None and hw != row['hardware_json'])
                                    or (geo is not None and geo != row['geo_json'])
                                    or (ipv6 is not None and ipv6 != row['ipv6_configured']))
            c.execute(
                'UPDATE nodes SET last_seen=?,hostname=COALESCE(?,hostname),os=COALESCE(?,os),'
                'agent_version=COALESCE(?,agent_version),uptime_seconds=?,ipv6_configured=COALESCE(?,ipv6_configured),'
                'hardware_json=COALESCE(?,hardware_json),geo_json=COALESCE(?,geo_json) WHERE id=?',
                (*fields, hw, geo, nid),
            )
            next_exp = compute_auto_renew_date(row['expires_at'], row['auto_renew'], row['renew_cycle'], row['price'], fields[0])
            if next_exp and next_exp != row['expires_at']:
                c.execute('UPDATE nodes SET expires_at=?, last_auto_renew_at=? WHERE id=?', (next_exp, fields[0], row['id']))
                audit(c, 'auto_renew', row['id'], target_name=row['name'], detail=f"{row['expires_at']} → {next_exp}")
                public_state_changed = True
            if has_pub_ips:
                c.execute(
                    'UPDATE nodes SET public_ipv4=COALESCE(?,public_ipv4), '
                    'public_ipv6=CASE WHEN ? IS NOT NULL THEN ? WHEN ?=0 THEN NULL ELSE public_ipv6 END, '
                    'public_ip_at=? WHERE id=?',
                    (pub_v4, pub_v6, pub_v6, 0 if ipv6 is False else 1, fields[0], row['id']),
                )
                next_v6_egress = True if (pub_v6 or (ipv6 is not False and row['public_ipv6'])) else False
                if next_v6_egress != prev_v6_egress:
                    public_state_changed = True
            elif ipv6 is False:
                c.execute('UPDATE nodes SET public_ipv6=NULL WHERE id=?', (row['id'],))
                if prev_v6_egress is not False:
                    public_state_changed = True
            if not row['group_name'] and not row['group_manual'] and geo is not None:
                try:
                    auto_grp=auto_group_from_geo(json.loads(geo), row['location'])
                except Exception:
                    auto_grp=''
                if auto_grp:
                    c.execute('UPDATE nodes SET group_name=? WHERE id=?',(auto_grp,row['id']))
                    public_state_changed = True
            will_auto_publish = bool(row['auto_publish'] and not row['published'])
            if will_auto_publish:
                c.execute('UPDATE nodes SET published=1,auto_publish=0 WHERE id=?',(row['id'],))
                audit(c,'publish',row['id'],target_name=row['name'],detail='首次心跳自动发布')
                public_state_changed = True
            for k,blob in (('metrics',metrics),('management_probe',probe)):
                if blob is not None: c.execute(f'UPDATE nodes SET {k}_json=?,{k}_at=? WHERE id=?',(blob,fields[0],row['id']))
            if body.get('metrics') is not None:
                record_heartbeat_traffic(c, row, body.get('metrics'), fields[0], uptime_seconds=uptime)
            self._write_history(c, nid, now, uptime, ipv6 if ipv6 is not None else row['ipv6_configured'],
                                metrics, probe, now if metrics is not None else None,
                                now if probe is not None else None)
            if self._history_bucket != bucket:
                c.execute('DELETE FROM heartbeats WHERE bucket<?', (bucket - HISTORY_SECONDS,))
                c.execute('DELETE FROM telemetry_history WHERE bucket<?', (bucket - HISTORY_SECONDS,))
            hb_now=fields[0]
            c.execute(
                "UPDATE scheduled_tasks SET status='expired' WHERE node_id=? AND status='pending' AND run_at<?",
                (row['id'], hb_now - SCHEDULE_GRACE_SECONDS),
            )
            due_rows=c.execute(
                "SELECT id,kind,options_json FROM scheduled_tasks WHERE node_id=? AND status='pending' AND run_at<=? ORDER BY run_at,id",
                (row['id'], hb_now),
            ).fetchall()
            due_kinds=set()
            due_route_opts=None
            if due_rows:
                due_ids=[r['id'] for r in due_rows]
                due_kinds={r['kind'] for r in due_rows}
                for dr in due_rows:
                    if dr['kind']=='route':
                        try:
                            loaded=json.loads(dr['options_json']) if dr['options_json'] else {}
                        except ValueError:
                            loaded={}
                        if not isinstance(loaded,dict) or not loaded:
                            due_route_opts={}
                        elif due_route_opts is None:
                            due_route_opts=loaded
                        elif due_route_opts:
                            merged={}
                            for key in ('regions','carriers','protocols'):
                                a=due_route_opts.get(key) or []
                                b=loaded.get(key) or []
                                if a and b:
                                    merged[key]=list(dict.fromkeys([*a,*b]))
                            due_route_opts=merged
                ph=','.join('?' for _ in due_ids)
                c.execute(
                    f"UPDATE scheduled_tasks SET status='dispatched',dispatched_at=? WHERE id IN ({ph})",
                    (hb_now, *due_ids),
                )
                for dk in sorted(due_kinds):
                    audit(c, f'scheduled_{dk}_dispatch', row['id'])
            next_task = c.execute(
                "SELECT min(run_at) FROM scheduled_tasks WHERE node_id=? AND status='pending'", (nid,)
            ).fetchone()[0]
            row = dict(c.execute('SELECT * FROM nodes WHERE id=?', (nid,)).fetchone())
            hb_quota = evaluate_quotas_batch(c, [row], now_ts=now).get(nid)
            settings = self._read_settings(c, row)
        # The old cursor and pending deltas are now durable, even if response construction fails.
        if previous:
            self._evict_runtime(nid)
        self._history_bucket = bucket
        is_quota_exhausted = bool(hb_quota and hb_quota['exhausted'])
        if is_quota_exhausted:
            self.clear_node_peer_state(row['id'])
        with self.live_lock:
            if not is_quota_exhausted:
                for dk in due_kinds:
                    if dk in SCHEDULED_TASK_KINDS:
                        bump_node_trigger(trigger_map_for_kind(self, dk), row['id'], hb_now)
                if 'route' in due_kinds:
                    self.route_trigger_opts[row['id']]=due_route_opts or {}
            if due_kinds or will_auto_publish or changed_version:
                self.settings_version += 1
                cfg_ver = (cfg_ver[0], cfg_ver[1] + 1)
        config = self._heartbeat_config(row, hb_quota, settings)
        traffic_cfg = parse_traffic_config(row['traffic_config_json'])
        offset = traffic_cfg['offset_bytes']
        if hb_quota and traffic_cfg['offset_cycle'] not in ('', hb_quota['cycle_key']):
            offset = 0
        row.update(
            config, cfg_ver=cfg_ver, quota=hb_quota, offset=offset, next_scheduled_at=next_task,
            cursor=(row['net_rx_cursor'], row['net_tx_cursor'], row['net_cursor_at'], False),
            pending_daily={}, last_db_bucket=bucket, last_flush_at=now, dirty=False, metrics_dirty=False,
            metrics_dict=json.loads(row['metrics_json']) if row['metrics_json'] else None,
            has_telemetry=max(row['metrics_at'] or 0, row['management_probe_at'] or 0) >= bucket,
        )
        with self.live_lock:
            if self.fast_lane:
                self.node_runtime[nid] = row
                self._agent_nodes[agent] = nid
            self.traffic_cache = self.admin_traffic_cache = None
        if public_state_changed:
            self.invalidate_public_nodes(clear_reports=will_auto_publish)
            self.node_changed(nid)
        if changed_version:
            self.admin_event('ota_updated', nid)
        return row

    @staticmethod
    def _read_settings(c, row):
        targets=[dict(r) for r in c.execute(
            'SELECT t.id,t.category,t.region,t.carrier,t.host,t.port,t.trace_enabled,t.protocol,t.interval_sec '
            'FROM observation_targets t WHERE t.enabled=1 '
            'AND (t.peer_node_id IS NULL OR t.peer_node_id!=?) '
            "AND (t.category!='custom' OR EXISTS(SELECT 1 FROM target_nodes tn WHERE tn.target_id=t.id AND tn.node_id=?)) "
            'ORDER BY t.sort_order, t.id LIMIT ?',
            (row['id'], row['id'], MAX_TARGETS),
        )]
        scfg=load_speed_config(c)
        icfg=load_ipq_config(c)
        rcfg=load_route_config(c)
        bcfg=load_block_config(c)
        cn_cfg=load_cn_latency_display(c)
        intl_cfg=load_intl_latency_config(c)
        ota_row=c.execute("SELECT value FROM app_settings WHERE key='agent.ota_global_trigger'").fetchone()
        global_ota_ts=int(ota_row['value']) if (ota_row and str(ota_row['value']).isdigit()) else 0
        return targets, scfg, icfg, rcfg, bcfg, cn_cfg, intl_cfg, global_ota_ts, load_report_interval(c)

    def _heartbeat_config(self, row, quota, settings):
        targets, scfg, icfg, rcfg, bcfg, cn_cfg, intl_cfg, global_ota_ts, report_iv = settings
        node_tests_cfg = parse_tests_config(row['tests_config_json'])
        is_quota_exhausted = bool(quota and quota['exhausted'])
        now_ts = int(time.time())
        with self.live_lock:
            route_trigger_filter=dict(self.route_trigger_opts.get(row['id']) or {})
            trigger_at=self.speed_triggers.get(row['id'],0)
            ipq_trigger_at=self.ipquality_triggers.get(row['id'],0)
            b_trig=self.benchmark_triggers.get(row['id']) or {}
            bgp_trigger_at=self.bgp_triggers.get(row['id'],0)
            route_trigger_at=self.route_triggers.get(row['id'],0)
            block_trigger_at=self.block_triggers.get(row['id'],0)
            node_last_runs={k:d.get(row['id'],0) for k,d in self.last_task_runs.items()}
            rep_ver=row['agent_version'] or ''
            if rep_ver and self.latest_agent_version and _parse_semver(rep_ver)>=_parse_semver(self.latest_agent_version):
                self.agent_upgrade_triggers.pop(row['id'], None)
                upg_trigger_at=0
            else:
                upg_trigger_at=max(self.agent_upgrade_triggers.get(row['id'],0), global_ota_ts)
            raw_ft = self.forward_enroll_tasks.get(row['id'])
            if raw_ft and int(raw_ft.get('expires_at', 0)) <= now_ts and raw_ft.get('status') in ('queued', 'dispatched'):
                self.forward_enroll_tasks.pop(row['id'], None)
                raw_ft = None
            fwd_task = dict(raw_ft) if raw_ft else None
        is_https=self.public_url.startswith('https://')
        stagger_sec=((int(row['id'])*47)%540) if is_https else 0
        if is_quota_exhausted:
            targets=[]
            any_lat_on = False
            speed_cfg={'enabled':False,'interval':scfg['interval'],'duration':SPEED_DURATION,'trigger_at':0,'last_run_at':node_last_runs['speedtest'],'stagger_sec':stagger_sec,'targets':[]}
            ipq_cfg={'enabled':False,'interval':icfg['interval'],'trigger_at':0,'last_run_at':node_last_runs['ipquality'],'stagger_sec':stagger_sec,'keys':{}}
            bench_cfg={'enabled':False,'interval':0 if node_last_runs['benchmark'] else 604800,'trigger_at':0,'last_run_at':node_last_runs['benchmark'],'stagger_sec':stagger_sec,'include_geekbench':False}
            bgp_cfg={'enabled':False,'interval':86400,'trigger_at':0,'last_run_at':node_last_runs['bgp'],'stagger_sec':stagger_sec}
            route_cfg={
                'enabled':False,'interval':int(rcfg['interval']),'initial_delay':int(rcfg['initial_delay']),
                'include_outbound':bool(rcfg['include_outbound']),'protocols':list(rcfg['protocols']),
                'trigger_at':0,'last_run_at':node_last_runs['route'],'stagger_sec':stagger_sec,'trigger_filter':{},
            }
            block_cfg={'enabled':False,'interval':int(bcfg.get('interval', BLOCK_DEFAULT_INTERVAL)),'trigger_at':0,'last_run_at':node_last_runs['block'],'stagger_sec':stagger_sec,'targets_v4':[],'targets_v6':[]}
        else:
            raw_cn_trace_targets = [
                {
                    'id': t['id'],
                    'category': t['category'],
                    'region': t['region'],
                    'carrier': t['carrier'],
                    'host': t['host'],
                    'port': t['port'],
                    'trace_enabled': bool(t['trace_enabled']),
                }
                for t in targets
                if t.get('category') == 'cn' and t.get('trace_enabled')
            ]
            targets = build_agent_observation_targets(
                targets,
                node_id=int(row['id']),
                cn_cfg=cn_cfg,
                intl_enabled=int(row['id']) in intl_cfg['node_ids'],
            )
            any_lat_on = True
            ipq_on = bool(node_tests_cfg['ipquality'])
            bench_on = bool(node_tests_cfg['benchmark'])
            bgp_on = bool(node_tests_cfg['bgp'])
            block_on = bool(node_tests_cfg['block'])
            route_node_set = {int(x) for x in (rcfg.get('node_ids') or []) if type(x) is int}
            route_target_set = set(rcfg.get('targets') or [])
            selected_cn_trace_targets = [
                t for t in raw_cn_trace_targets
                if f"{t.get('region')}:{t.get('carrier')}" in route_target_set
            ]
            trace_pool = (
                raw_cn_trace_targets
                if (route_trigger_at > 0 and route_trigger_filter)
                else selected_cn_trace_targets
            )
            node_in_route = int(row['id']) in route_node_set
            route_auto_on = bool(rcfg['enabled']) and node_in_route and bool(selected_cn_trace_targets)
            speed_targets = speed_targets_payload(scfg['targets'])
            speed_cfg={
                'enabled': is_https and scfg['enabled'] and bool(speed_targets),
                'interval': scfg['interval'],
                'duration': SPEED_DURATION,
                'trigger_at': trigger_at,
                'last_run_at': node_last_runs['speedtest'],
                'stagger_sec': stagger_sec,
                'targets': speed_targets,
            }
            ipq_keys={k:v for k,v in (icfg.get('keys') or {}).items() if v} if (is_https and ipq_on) else {}
            ipq_cfg={
                'enabled': is_https and icfg['enabled'] and ipq_on,
                'interval': icfg['interval'],
                'trigger_at': ipq_trigger_at if ipq_on else 0,
                'last_run_at': node_last_runs['ipquality'],
                'stagger_sec': stagger_sec,
                'keys': ipq_keys,
            }
            bench_cfg={
                'enabled': is_https and bench_on,
                # Hardware rarely changes: benchmark once after the machine joins, then only on request.
                'interval': 0 if node_last_runs['benchmark'] else 604800,
                'trigger_at': int(b_trig.get('trigger_at',0)) if bench_on else 0,
                'last_run_at': node_last_runs['benchmark'],
                'stagger_sec': stagger_sec,
                'include_geekbench': bool(b_trig.get('include_geekbench',False)) if bench_on else False,
            }
            bgp_cfg={
                'enabled': is_https and bgp_on,
                'interval': 86400,
                'trigger_at': bgp_trigger_at if bgp_on else 0,
                'last_run_at': node_last_runs['bgp'],
                'stagger_sec': stagger_sec,
            }
            eff_route_trigger = route_trigger_at if (trace_pool or not raw_cn_trace_targets) else 0
            route_cfg={
                'enabled': route_auto_on,
                'interval': int(rcfg['interval']),
                'initial_delay': int(rcfg['initial_delay']),
                'include_outbound': bool(rcfg['include_outbound']),
                'protocols': list(rcfg['protocols']),
                'trigger_at': eff_route_trigger,
                'last_run_at': node_last_runs['route'],
                'stagger_sec': stagger_sec,
                'trigger_filter': route_trigger_filter,
            }
            if trace_pool and (route_auto_on or eff_route_trigger > 0):
                route_cfg['trace_targets'] = trace_pool
            bt_v4, bt_v6 = block_targets_for_agent(bcfg) if block_on else ([], [])
            block_cfg={
                'enabled': bool(bcfg.get('enabled', True)) and block_on,
                'interval': int(bcfg.get('interval', BLOCK_DEFAULT_INTERVAL)),
                'trigger_at': block_trigger_at if block_on else 0,
                'last_run_at': node_last_runs['block'],
                'stagger_sec': stagger_sec,
                'targets_v4': bt_v4,
                'targets_v6': bt_v6,
            }
        hb_reply = {
            'targets': targets, 'probe_interval': OBS_BUCKET_SECONDS,
            'speed_config': speed_cfg, 'ipquality_config': ipq_cfg, 'benchmark_config': bench_cfg,
            'bgp_config': bgp_cfg, 'route_config': route_cfg, 'block_config': block_cfg,
        }
        if upg_trigger_at and self.latest_agent_version and self.latest_agent_sha256:
            hb_reply['agent_upgrade']={
                'target_version': self.latest_agent_version,
                'sha256': self.latest_agent_sha256,
                'trigger_at': upg_trigger_at,
            }
        if fwd_task and fwd_task.get('status') in ('queued', 'dispatched'):
            wait_ota = bool(
                is_https
                and upg_trigger_at
                and self.latest_agent_version
                and (not rep_ver or _parse_semver(rep_ver) < (2, 13, 0))
            )
            if not wait_ota:
                hb_reply['forward_enroll'] = {
                    'panel_url': str(fwd_task['panel_url']),
                    'token': str(fwd_task['token']),
                    'trigger_at': int(fwd_task['trigger_at']),
                }
                with self.live_lock:
                    cur_ft = self.forward_enroll_tasks.get(row['id'])
                    if cur_ft and cur_ft.get('token') == fwd_task.get('token') and cur_ft.get('status') == 'queued':
                        cur_ft['status'] = 'dispatched'
        canonical = json.dumps(hb_reply, sort_keys=True, separators=(',', ':')).encode('utf-8')
        return dict(config=hb_reply, rev=hashlib.sha256(canonical).hexdigest()[:16],
                    hb_interval=max(5, report_iv) if is_quota_exhausted else report_iv, allow_peer=any_lat_on)

    def settings_changed(self):
        with self.live_lock:
            self.settings_version += 1

    def targets_changed(self, nid=None):
        self.settings_changed()
        self.bump_obs_version(invalidate=True)
        self.admin_event('targets_changed', nid)
        self.invalidate_event('targets', nid)

    def admin_event(self, kind, nid=None):
        self.sse.emit('admin', 'admin_event', {'kind': kind, 'node_id': nid, 'at': int(time.time())})

    def invalidate_event(self, scope, nid=None):
        self.sse.emit('public', 'invalidate', {'scope': scope, 'node_id': nid, 'at': int(time.time())})

    def node_changed(self, nid=None):
        self.admin_event('node_changed', nid)
        self.invalidate_event('nodes', nid)

    def _node_snapshot(self, c, *, admin=False, ordered=False):
        """Pin a WAL snapshot before copying the matching uncommitted daily counters."""
        where = '' if admin else 'WHERE published=1'
        order = 'DESC' if admin else 'ASC'
        pending = {}
        live = {}
        latencies = {}
        with self._heartbeat_lock:
            c.execute('BEGIN')
            rows = [dict(r) for r in c.execute(f'SELECT * FROM nodes {where} ORDER BY id {order}')]
            with self.live_lock:
                for row in rows:
                    nid = row['id']
                    rt = self.node_runtime.get(nid)
                    if (rt and rt['agent_hash'] == row['agent_hash']
                            and rt['last_seen'] >= (row['last_seen'] or 0)):
                        for key in ('last_seen', 'uptime_seconds', 'metrics_json', 'metrics_at',
                                    'management_probe_json', 'management_probe_at'):
                            row[key] = rt[key]
                        if rt['pending_daily']:
                            pending[nid] = {day: dict(d) for day, d in rt['pending_daily'].items()}
                    if pts := self.live_telemetry.get(nid):
                        live[nid] = [pts[-1]]
                    if nid in self.live_latencies:
                        latencies[nid] = self.live_latencies[nid]
        sort_cfg = load_node_sort_config(c) if ordered else None
        if ordered:
            rows = sort_node_rows(rows, sort_cfg)
        ids = [r['id'] for r in rows]
        now = int(time.time())
        traffic = build_traffic_summaries(c, ids, live, pending_traffic=pending, now_ts=now)
        quotas = evaluate_quotas_batch(c, rows, now_ts=now, pending_traffic=pending)
        return rows, sort_cfg, traffic, quotas, latencies

    def live_payload(self, channel):
        admin = channel == 'admin'
        with self.connection() as c:
            rows, _, traffic, quotas, latencies = self._node_snapshot(c, admin=admin)
            cn_cfg = None if admin else load_cn_latency_display(c)
            intl_cfg = None if admin else load_intl_latency_config(c)
        cn_disp = cn_cfg['items'] if cn_cfg else []
        cn_node_set = set(cn_cfg['node_ids']) if cn_cfg else set()
        cn_iv_val = int(cn_cfg['interval_sec']) if cn_cfg else 60
        intl_set = set(intl_cfg['node_ids']) if intl_cfg else set()
        now = int(time.time())
        today = datetime.datetime.fromtimestamp(now, BEIJING_TZ).date()
        items = []
        for row in rows:
            nid = row['id']
            seen = row['last_seen']
            online = row['agent_hash'] and seen is not None and now - seen < ONLINE_SECONDS
            item = {
                'id': nid,
                'status': 'pending' if seen is None else ('online' if online else 'offline'),
                'last_seen': seen,
                'uptime_seconds': row['uptime_seconds'],
                'ipv6_configured': None if row['ipv6_configured'] is None else bool(row['ipv6_configured']),
                'ipv6_egress': _resolve_ipv6_egress(row),
                **telemetry_data(row),
                'metrics_at': row['metrics_at'],
                'management_probe_at': row['management_probe_at'],
                'traffic_summary': traffic.get(nid),
            }
            if admin:
                version = row['agent_version']
                item.update(
                    agent_version=version, published=bool(row['published']), connected=bool(row['agent_hash']),
                    ota_capable=bool(version and _parse_semver(version) >= (2, 10, 0)),
                    agent_outdated=bool(row['agent_hash'] and version and self.latest_agent_version
                                        and _parse_semver(version) < _parse_semver(self.latest_agent_version)),
                    traffic_quota=quotas.get(nid),
                )
                metrics = item['metrics'] or {}
                rates = [metrics.get(k) for k in ('rx_bytes_per_second', 'tx_bytes_per_second')]
                if row['metrics_at'] is not None and any(rate is not None for rate in rates):
                    item['bw_point'] = [row['metrics_at'], *rates]
            else:
                cn_on = bool(cn_disp) and (nid in cn_node_set)
                item['cn_enabled'] = cn_on
                item['intl_enabled'] = nid in intl_set
                if cn_on and cn_iv_val < 60:
                    item['cn_probe_interval'] = cn_iv_val
                if quota := public_traffic_quota(quotas.get(nid), today):
                    item['traffic_quota'] = quota
                if nid in latencies:
                    item['live_latency'] = latencies[nid]
            items.append(item)
        payload = {'now': now, 'nodes': items}
        if admin:
            payload['latest_agent_version'] = self.latest_agent_version
        else:
            payload['cn_display'] = cn_disp
            payload['intl_enabled'] = any(item['id'] in intl_set for item in items)
        return payload

    def start_warmup(self) -> None:
        """Start one-shot background cache warmup and forwarder account bootstrap."""
        if self.public_url.startswith('https://') and self._warmup_thread is None:
            th = Thread(target=self._warmup_caches, name='hop-cache-warmup', daemon=True)
            self._warmup_thread = th
            th.start()
        if self.forwarder_bridge.enabled and self.initial_credentials:
            init_u, init_p = self.initial_credentials
            def _bootstrap_forwarder() -> None:
                for _ in range(25):
                    if self._closing:
                        return
                    try:
                        if self.forwarder_bridge.ensure_initialized(init_u, init_p):
                            return
                    except ForwarderBridgeError:
                        pass
                    if self._maint_stop.wait(0.4):
                        return
            Thread(target=_bootstrap_forwarder, name='hop-forwarder-bootstrap', daemon=True).start()
    def wake_latency_purge(self) -> None:
        """Signal the background micro-batch reaper to drain deleted node/target latency samples."""
        if self._closing:
            return
        self._purge_wake.set()
        with self.live_lock:
            if self._purge_thread is None or not self._purge_thread.is_alive():
                th = Thread(target=self._purge_worker_loop, name='hop-latency-purge', daemon=True)
                self._purge_thread = th
                th.start()

    def _purge_worker_loop(self) -> None:
        while not self._closing and not self._maint_stop.is_set():
            if not self._purge_wake.wait(2.0):
                try:
                    with self.connection() as c:
                        still_queued = bool(c.execute('SELECT 1 FROM latency_purge_queue LIMIT 1').fetchone())
                except sqlite3.Error:
                    still_queued = False
                if not still_queued:
                    with self.live_lock:
                        if not self._purge_wake.is_set():
                            return
            self._purge_wake.clear()
            if self._closing or self._maint_stop.is_set():
                return
            try:
                with self._latency_maint_lock:
                    removed = drain_latency_purge_queue(self.connection, stop_event=self._maint_stop)
                if removed > 0:
                    with self.live_lock:
                        self.target_counts_cache = None
                    logging.info('Background latency purge removed %d sample/rollup rows', removed)
            except Exception:
                logging.warning('Background latency purge failed', exc_info=True)

    def wait_for_latency_purge(self, timeout: float = 10.0) -> bool:
        """Block until latency_purge_queue is completely drained (primarily for deterministic tests)."""
        self.wake_latency_purge()
        deadline = time.monotonic() + max(0.1, float(timeout))
        while time.monotonic() < deadline:
            with self.connection() as c:
                if not c.execute('SELECT 1 FROM latency_purge_queue LIMIT 1').fetchone():
                    return True
            time.sleep(0.015)
        with self.connection() as c:
            return not bool(c.execute('SELECT 1 FROM latency_purge_queue LIMIT 1').fetchone())

    def start_maintenance(self, interval: float = 60.0, initial_delay: float = 5.0) -> None:
        """Start the background latency rollup / retention / cache keep-warm loop."""
        if self._maint_thread is not None:
            return
        th = Thread(target=self._maintenance_loop, args=(interval, initial_delay), name='hop-latency-maint', daemon=True)
        self._maint_thread = th
        th.start()
    def _maintenance_loop(self, interval: float, initial_delay: float) -> None:
        if self._maint_stop.wait(initial_delay):
            return
        while not self._closing:
            started = time.monotonic()
            try:
                with self._latency_maint_lock:
                    stats = run_latency_maintenance(self.connection, stop_event=self._maint_stop)
                if stats.get('rolled_5m', 0) > 50000 or stats.get('purged_raw') or stats.get('purged_queued'):
                    logging.info('Latency maintenance: %s (%.1fs)', stats, time.monotonic() - started)
            except Exception:
                logging.warning('Latency maintenance failed', exc_info=True)
            try:
                self._keep_caches_warm()
            except Exception:
                logging.debug('Cache keep-warm failed', exc_info=True)
            try:
                with self.connection() as c:
                    self.target_sample_counts(c, force=True)
            except Exception:
                logging.debug('Target count warm failed', exc_info=True)
            try:
                with self.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    evaluate_periodic_alerts(
                        c,
                        self.alert_dispatcher,
                        online_seconds=ONLINE_SECONDS,
                        server_started_at=self.started_at,
                    )
            except Exception:
                logging.warning('Periodic alert evaluation failed', exc_info=True)
            self._maybe_trigger_backup_async()
            if self._maint_stop.wait(interval):
                return
    def _maybe_trigger_backup_async(self) -> None:
        if self._closing:
            return
        if self._backup_thread is not None and self._backup_thread.is_alive():
            return
        def runner():
            try:
                maybe_run_scheduled_backup(Path(self.db), self.connection)
            except Exception:
                logging.warning('Scheduled SQLite backup failed', exc_info=True)
        th = Thread(target=runner, name='hop-auto-backup', daemon=True)
        self._backup_thread = th
        th.start()
    def _keep_caches_warm(self) -> None:
        """Rebuild public summary / matrix caches before they go stale so readers never block."""
        with self.connection() as c:
            pub_ids = [r['id'] for r in c.execute('SELECT id FROM nodes WHERE published=1 ORDER BY id').fetchall()]
        if not pub_ids or self._closing:
            return
        with self.live_lock:
            refresh_sum = not self._net_summary_refreshing
            refresh_mat = not self._net_matrix_refreshing
            if refresh_sum:
                self._net_summary_refreshing = True
            if refresh_mat:
                self._net_matrix_refreshing = True
        if refresh_sum:
            self._refresh_summary_async(pub_ids)
        if refresh_mat:
            self._refresh_matrix_async(pub_ids)
    def target_sample_counts(self, c, force: bool = False) -> dict[int, dict[str, int]]:
        """Return 24h per-target per-family sample counts, cached and pre-warmed by maintenance."""
        now_mono = time.monotonic()
        with self.live_lock:
            cached = self.target_counts_cache
            if not force and cached and now_mono - cached[0] < 180:
                return cached[1]
        counts = recent_sample_counts(c, int(time.time()) - 86400)
        with self.live_lock:
            self.target_counts_cache = (time.monotonic(), counts)
        return counts
    def shutdown(self):
        if getattr(self, 'forwarder_companion', None) is not None:
            try:
                self.forwarder_companion.shutdown()
            except Exception:
                pass
        self.sse.stop()
        self.forwarder_tunnels.stop()
        if hasattr(self, 'forwarder_orchestrator'):
            self.forwarder_orchestrator.stop()
        super().shutdown()

    def server_close(self):
        self._closing = True
        self._maint_stop.set()
        self._purge_wake.set()
        if getattr(self, 'forwarder_companion', None) is not None:
            try:
                self.forwarder_companion.shutdown()
            except Exception:
                pass
            if self._forwarder_companion_thread is not None and self._forwarder_companion_thread.is_alive():
                self._forwarder_companion_thread.join(timeout=1.5)
            try:
                self.forwarder_companion.server_close()
            except Exception:
                pass
            self.forwarder_companion = None
        if hasattr(self, 'sse'):
            self.sse.stop()
        if hasattr(self, 'forwarder_tunnels'):
            self.forwarder_tunnels.stop()
        if hasattr(self, 'forwarder_orchestrator'):
            self.forwarder_orchestrator.stop()
        self._http_pool.shutdown(wait=True)
        if self._flush_thread is not None:
            self._flush_thread.join()
        self.flush_dirty_heartbeats(force=True)
        self.alert_dispatcher.stop()
        if self._warmup_thread is not None and self._warmup_thread.is_alive():
            self._warmup_thread.join(timeout=2.0)
        if self._purge_thread is not None and self._purge_thread.is_alive():
            self._purge_thread.join(timeout=3.0)
        if self._maint_thread is not None and self._maint_thread.is_alive():
            self._maint_thread.join(timeout=2.0)
        if self._backup_thread is not None and self._backup_thread.is_alive():
            self._backup_thread.join(timeout=3.0)
        super().server_close()
    def invalidate_public_nodes(self, *, clear_reports: bool = False, clear_routes: int | None = None) -> None:
        """Drop serialized public /api/nodes and optional report/route caches on state mutation."""
        with self.live_lock:
            self.public_nodes_cache = None
            self.public_live_cache = None
            self.pulses_cache.clear()
            if clear_reports:
                self.report_summary_cache = None
            if clear_routes is not None:
                self.route_detail_cache.pop(clear_routes, None)
    def bump_obs_version(self, *, invalidate: bool = False) -> None:
        """Advance observation cache version; optionally clear cached snapshots immediately."""
        is_prod = self.public_url.startswith('https://')
        with self.live_lock:
            self.obs_version += 1
            self.compare_latency_cache.clear()
            self.public_nodes_cache = None
            self.public_live_cache = None
            if invalidate or not is_prod:
                self.pulses_cache.clear()
            if invalidate:
                self.network_summary_cache = None
                self.network_matrix_cache = None
                self.latency_cache.clear()
                self.report_summary_cache = None
                self.route_detail_cache.clear()
    def clear_node_peer_state(self, node_id: int) -> None:
        """Remove queued or cached peer probes involving node_id (caller may hold or not hold live_lock)."""
        with self.live_lock:
            self.peer_probe_queue.pop(node_id, None)
            for q in self.peer_probe_queue.values():
                for k in [k for k in q if k[0] == node_id]:
                    q.pop(k, None)
            for k in [k for k in self.peer_probe_results if k[0] == node_id or k[1] == node_id]:
                self.peer_probe_results.pop(k, None)

    def record_task_run(self, kind: str, node_id: int, at_ts: int) -> None:
        """Record the latest successful completion timestamp of a periodic heavy task for a node."""
        with self.live_lock:
            bucket = self.last_task_runs.get(kind)
            if bucket is not None and at_ts > bucket.get(node_id, 0):
                bucket[node_id] = int(at_ts)
                self.settings_version += 1
        self.admin_event(f'{kind}_done', node_id)
        self.invalidate_event(kind, node_id)

    def clear_node_task_runs(self, node_id: int) -> None:
        """Drop cached periodic task timestamps when a node is re-enrolled or deleted."""
        with self.live_lock:
            for bucket in self.last_task_runs.values():
                bucket.pop(node_id, None)
    def _warmup_caches(self) -> None:
        """Pre-populate public summary & matrix caches right after server boot."""
        if self._closing:
            return
        try:
            with self.connection() as c:
                pub_ids = [r['id'] for r in c.execute('SELECT id FROM nodes WHERE published=1 ORDER BY id').fetchall()]
            if not pub_ids or self._closing:
                return
            t_key = _node_set_key(pub_ids)
            with self._summary_build_lock:
                with self.live_lock:
                    need_sum = self.network_summary_cache is None
                    ver = self.obs_version
                if need_sum and not self._closing:
                    with self.connection() as c:
                        summaries = build_network_summaries(c, pub_ids)
                    with self.live_lock:
                        if self.network_summary_cache is None:
                            self.network_summary_cache = (t_key, ver, time.monotonic(), summaries)
            with self._matrix_build_lock:
                with self.live_lock:
                    need_mat = self.network_matrix_cache is None
                    ver = self.obs_version
                if need_mat and not self._closing:
                    with self.connection() as c:
                        matrix = build_network_matrix(c, pub_ids)
                    with self.live_lock:
                        if self.network_matrix_cache is None:
                            self.network_matrix_cache = (t_key, ver, time.monotonic(), matrix)
        except Exception:
            logging.debug('Background cache warmup skipped', exc_info=True)
    def _refresh_summary_async(self, pub_ids: list[int]) -> None:
        """Recompute build_network_summaries in background without blocking HTTP readers."""
        t_key = _node_set_key(pub_ids)
        try:
            if self._closing:
                return
            with self._summary_build_lock:
                if self._closing:
                    return
                with self.live_lock:
                    ver = self.obs_version
                with self.connection() as c:
                    summaries = build_network_summaries(c, pub_ids)
                with self.live_lock:
                    self.network_summary_cache = (t_key, ver, time.monotonic(), summaries)
        except Exception:
            logging.debug('Async network summary refresh failed', exc_info=True)
        finally:
            with self.live_lock:
                self._net_summary_refreshing = False
    def _refresh_matrix_async(self, pub_ids: list[int]) -> None:
        """Recompute build_network_matrix in background without blocking HTTP readers."""
        t_key = _node_set_key(pub_ids)
        try:
            if self._closing:
                return
            with self._matrix_build_lock:
                if self._closing:
                    return
                with self.live_lock:
                    ver = self.obs_version
                with self.connection() as c:
                    matrix = build_network_matrix(c, pub_ids)
                with self.live_lock:
                    self.network_matrix_cache = (t_key, ver, time.monotonic(), matrix)
        except Exception:
            logging.debug('Async network matrix refresh failed', exc_info=True)
        finally:
            with self.live_lock:
                self._net_matrix_refreshing = False
    def get_network_summaries(self, c, pub_ids: list[int]) -> dict[int, dict]:
        """Return cached public network summaries with singleflight & stale-while-revalidate."""
        if not pub_ids:
            return {}
        t_key = _node_set_key(pub_ids)
        now_mono = time.monotonic()
        is_prod = self.public_url.startswith('https://')
        with self.live_lock:
            cur_ver = self.obs_version
            cached = self.network_summary_cache
            if cached and cached[0] == t_key:
                age = now_mono - cached[2]
                if not is_prod:
                    if cached[1] == cur_ver and age < SUMMARY_CACHE_FRESH_SECONDS:
                        return cached[3]
                else:
                    if age < SUMMARY_CACHE_FRESH_SECONDS or (cached[1] == cur_ver and age < SUMMARY_CACHE_STALE_SECONDS):
                        return cached[3]
                    if not self._net_summary_refreshing:
                        self._net_summary_refreshing = True
                        Thread(target=self._refresh_summary_async, args=(list(pub_ids),), name='hop-net-summary', daemon=True).start()
                    return cached[3]
        with self._summary_build_lock:
            now_mono = time.monotonic()
            with self.live_lock:
                cur_ver = self.obs_version
                cached = self.network_summary_cache
                if cached and cached[0] == t_key:
                    age = now_mono - cached[2]
                    if is_prod or (cached[1] == cur_ver and age < SUMMARY_CACHE_FRESH_SECONDS):
                        return cached[3]
            summaries = build_network_summaries(c, pub_ids)
            with self.live_lock:
                self.network_summary_cache = (t_key, cur_ver, time.monotonic(), summaries)
            return summaries
    def get_network_matrix(self, c, pub_ids: list[int]) -> dict:
        """Return cached origin/mesh matrix merged with fresh on-demand peer probes and safe node_caps."""
        now_epoch = int(time.time())
        if not pub_ids:
            return {'origin_to_node': {}, 'node_to_node': {}, 'node_caps': {}, 'generated_at': now_epoch}
        t_key = _node_set_key(pub_ids)
        now_mono = time.monotonic()
        is_prod = self.public_url.startswith('https://')
        base = None
        with self.live_lock:
            cur_ver = self.obs_version
            cached = self.network_matrix_cache
            if cached and cached[0] == t_key:
                age = now_mono - cached[2]
                if not is_prod:
                    if cached[1] == cur_ver and age < SUMMARY_CACHE_FRESH_SECONDS:
                        base = cached[3]
                else:
                    if age < SUMMARY_CACHE_FRESH_SECONDS or (cached[1] == cur_ver and age < SUMMARY_CACHE_STALE_SECONDS):
                        base = cached[3]
                    else:
                        if not self._net_matrix_refreshing:
                            self._net_matrix_refreshing = True
                            Thread(target=self._refresh_matrix_async, args=(list(pub_ids),), name='hop-net-matrix', daemon=True).start()
                        base = cached[3]
        if base is None:
            with self._matrix_build_lock:
                now_mono = time.monotonic()
                with self.live_lock:
                    cur_ver = self.obs_version
                    cached = self.network_matrix_cache
                    if cached and cached[0] == t_key and (is_prod or (cached[1] == cur_ver and now_mono - cached[2] < SUMMARY_CACHE_FRESH_SECONDS)):
                        base = cached[3]
                if base is None:
                    base = build_network_matrix(c, pub_ids)
                    with self.live_lock:
                        self.network_matrix_cache = (t_key, cur_ver, time.monotonic(), base)
        pub_set = set(pub_ids)
        merged_n2n = {k: dict(v) for k, v in (base.get('node_to_node') or {}).items()}
        with self.live_lock:
            for (src, dst, fam), rec in list(self.peer_probe_results.items()):
                if src not in pub_set or dst not in pub_set:
                    continue
                if rec.get('status') != 'ok' or rec.get('rtt_ms') is None:
                    continue
                if now_epoch - int(rec.get('measured_at') or 0) > PEER_PROBE_CACHE_SECONDS:
                    continue
                merged_n2n.setdefault(f'{src}->{dst}', {})[fam] = {
                    'rtt_ms': rec['rtt_ms'],
                    'peak_ms': None,
                    'fail_rate': rec.get('loss_pct'),
                    'last_at': rec['measured_at'],
                    'method': rec.get('method') or 'icmp',
                    'live': True,
                    'expires_in': max(0, PEER_PROBE_CACHE_SECONDS - (now_epoch - int(rec['measured_at']))),
                }
        placeholders = ','.join('?' for _ in pub_ids)
        cap_rows = c.execute(
            f'SELECT id,last_seen,agent_hash,agent_version,public_ipv4,public_ipv6 FROM nodes WHERE id IN ({placeholders})',
            (*pub_ids,),
        ).fetchall()
        node_caps = {}
        for r in cap_rows:
            online = bool(r['agent_hash'] and r['last_seen'] and now_epoch - r['last_seen'] < ONLINE_SECONDS)
            node_caps[str(r['id'])] = {
                'online': online,
                'ipv4': bool(r['public_ipv4']),
                'ipv6': bool(r['public_ipv6']),
                'peer_probe': _parse_semver(r['agent_version']) >= PEER_PROBE_MIN_AGENT,
            }
        return {
            'origin_to_node': base.get('origin_to_node') or {},
            'node_to_node': merged_n2n,
            'node_caps': node_caps,
            'generated_at': base.get('generated_at', now_epoch),
        }
    def _prune_peer_queues_locked(self, now_mono: float, now_epoch: int) -> None:
        """Expire timed-out in-flight peer probe tasks (caller holds live_lock)."""
        for src_id in list(self.peer_probe_queue.keys()):
            q = self.peer_probe_queue[src_id]
            for (dst_id, fam), job in list(q.items()):
                if now_mono - job['requested_at'] > PEER_PROBE_TIMEOUT_SECONDS:
                    q.pop((dst_id, fam), None)
                    self.peer_probe_results[(src_id, dst_id, fam)] = {
                        'status': 'timeout',
                        'rtt_ms': None,
                        'loss_pct': 100.0,
                        'method': '',
                        'measured_at': now_epoch,
                        'error': '测量超时，请稍后重试',
                    }
            if not q:
                self.peer_probe_queue.pop(src_id, None)
    def request_peer_probes(
        self,
        c,
        pairs: list[tuple[int, int, str]],
        *,
        force: bool = False,
        enqueue: bool = True,
    ) -> dict[str, dict]:
        """Query or enqueue on-demand ICMP/TCP peer latency probes for published node pairs."""
        now_epoch = int(time.time())
        now_mono = time.monotonic()
        rows = {
            r['id']: r
            for r in c.execute(
                'SELECT id,last_seen,agent_hash,agent_version,ipv6_configured,public_ipv4,public_ipv6 '
                'FROM nodes WHERE published=1'
            ).fetchall()
        }
        out: dict[str, dict] = {}
        with self.live_lock:
            self._prune_peer_queues_locked(now_mono, now_epoch)
            total_queued = sum(len(q) for q in self.peer_probe_queue.values())
            for src_id, dst_id, fam in pairs:
                key = f'{src_id}->{dst_id}:{fam}'
                if src_id == dst_id or src_id not in rows or dst_id not in rows:
                    out[key] = {'state': 'error', 'reason': '节点未发布或参数无效'}
                    continue
                src_row, dst_row = rows[src_id], rows[dst_id]
                cached = self.peer_probe_results.get((src_id, dst_id, fam))
                if cached is not None:
                    age = now_epoch - int(cached.get('measured_at') or 0)
                    ttl = PEER_PROBE_CACHE_SECONDS if cached.get('status') == 'ok' else PEER_PROBE_FAIL_CACHE_SECONDS
                    can_force_now = force and age >= PEER_PROBE_FORCE_COOLDOWN
                    if age < ttl and not can_force_now:
                        if cached.get('status') == 'ok' and cached.get('rtt_ms') is not None:
                            out[key] = {
                                'state': 'ready',
                                'rtt_ms': cached['rtt_ms'],
                                'loss_pct': cached.get('loss_pct'),
                                'method': cached.get('method') or 'icmp',
                                'measured_at': cached['measured_at'],
                                'expires_in': max(0, PEER_PROBE_CACHE_SECONDS - age),
                            }
                            continue
                        if not force:
                            out[key] = {
                                'state': 'error',
                                'reason': cached.get('error') or '目标不可达或禁 Ping',
                                'measured_at': cached['measured_at'],
                            }
                            continue
                src_q = self.peer_probe_queue.get(src_id)
                existing = src_q.get((dst_id, fam)) if src_q else None
                if existing is not None:
                    out[key] = {'state': 'probing', 'probe_id': existing['probe_id']}
                    continue
                if not enqueue:
                    out[key] = {'state': 'idle'}
                    continue
                src_online = bool(src_row['agent_hash'] and src_row['last_seen'] and now_epoch - src_row['last_seen'] < ONLINE_SECONDS)
                if not src_online:
                    out[key] = {'state': 'error', 'reason': '源机器离线'}
                    continue
                if _parse_semver(src_row['agent_version']) < PEER_PROBE_MIN_AGENT:
                    out[key] = {'state': 'error', 'reason': '源机器 Agent 需升级至 2.6.0+'}
                    continue
                target_ip = dst_row['public_ipv4'] if fam == 'ipv4' else dst_row['public_ipv6']
                if not target_ip:
                    if _parse_semver(dst_row['agent_version']) < PEER_PROBE_MIN_AGENT:
                        reason = '目标机器 Agent 需升级至 2.6.0+'
                    elif fam == 'ipv6' and dst_row['ipv6_configured'] == 0:
                        reason = '目标无公网 IPv6'
                    else:
                        reason = '目标无公网 IPv6' if fam == 'ipv6' else '等待目标上报公网 IP'
                    out[key] = {'state': 'error', 'reason': reason}
                    continue
                q_for_src = self.peer_probe_queue.setdefault(src_id, {})
                if len(q_for_src) >= PEER_PROBE_MAX_QUEUE_PER_NODE or total_queued >= PEER_PROBE_MAX_QUEUE_GLOBAL:
                    out[key] = {'state': 'error', 'reason': '测量队列繁忙，请稍后再试'}
                    continue
                pid = secrets.token_urlsafe(9)
                q_for_src[(dst_id, fam)] = {
                    'probe_id': pid,
                    'dst_id': dst_id,
                    'target_ip': target_ip,
                    'family': fam,
                    'requested_at': now_mono,
                    'dispatched_at': 0.0,
                }
                total_queued += 1
                out[key] = {'state': 'probing', 'probe_id': pid}
        return out
    def pop_peer_probes_for_agent(self, node_id: int) -> list[dict]:
        """Return queued on-demand peer probe tasks for this agent's heartbeat response."""
        now_mono = time.monotonic()
        now_epoch = int(time.time())
        tasks = []
        with self.live_lock:
            self._prune_peer_queues_locked(now_mono, now_epoch)
            q = self.peer_probe_queue.get(node_id)
            if not q:
                return []
            for job in q.values():
                if job['dispatched_at'] == 0.0 or (now_mono - job['dispatched_at'] >= 10.0):
                    job['dispatched_at'] = now_mono
                    tasks.append({
                        'probe_id': job['probe_id'],
                        'dst_id': job['dst_id'],
                        'ip': job['target_ip'],
                        'family': job['family'],
                        'tcp_ports': list(PEER_PROBE_TCP_PORTS),
                    })
        return tasks
    def record_peer_probe_results(self, src_id: int, items: list[dict], now_epoch: int) -> int:
        """Store agent-reported peer probe measurements and clear completed queue entries."""
        accepted = 0
        with self.live_lock:
            q = self.peer_probe_queue.get(src_id)
            for item in items:
                dst_id = item['dst_id']
                fam = item['family']
                if q is not None:
                    job = q.get((dst_id, fam))
                    if job is not None and (not item.get('probe_id') or job['probe_id'] == item['probe_id']):
                        q.pop((dst_id, fam), None)
                self.peer_probe_results[(src_id, dst_id, fam)] = {
                    'status': item['status'],
                    'rtt_ms': item['rtt_ms'],
                    'loss_pct': item['loss_pct'],
                    'method': item['method'],
                    'measured_at': now_epoch,
                    'error': item['error'],
                }
                accepted += 1
            if q is not None and not q:
                self.peer_probe_queue.pop(src_id, None)
            if len(self.peer_probe_results) > 512:
                oldest = sorted(self.peer_probe_results.items(), key=lambda kv: kv[1].get('measured_at', 0))
                for k, _ in oldest[:-256]:
                    self.peer_probe_results.pop(k, None)
        return accepted
    def process_request(self, request, client_address):
        with self._http_inflight_lock:
            if self._closing or self._http_inflight >= MAX_HTTP_INFLIGHT:
                self.shutdown_request(request)
                return
            self._http_inflight += 1
        try:
            self._http_pool.submit(self._run_pooled_request, request, client_address)
        except RuntimeError:
            with self._http_inflight_lock:
                self._http_inflight = max(0, self._http_inflight - 1)
            self.shutdown_request(request)
    def _run_pooled_request(self, request, client_address):
        handler = None
        try:
            handler = self.RequestHandlerClass(request, client_address, self)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            if not getattr(handler, '_sse_detached', False):
                self.shutdown_request(request)
            with self._http_inflight_lock:
                self._http_inflight = max(0, self._http_inflight - 1)
    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(10)
        return sock, address
    @contextmanager
    def connection(self):
        c = sqlite3.connect(self.db, timeout=25.0)
        c.row_factory = sqlite3.Row
        try:
            c.execute('PRAGMA busy_timeout=25000')
            c.execute('PRAGMA synchronous=NORMAL')
            c.execute(f'PRAGMA journal_size_limit={self._journal_limit}')
            c.execute('PRAGMA temp_store=MEMORY')
            c.execute(f'PRAGMA cache_size=-{self._cache_kb}')
            c.execute(f'PRAGMA mmap_size={self._mmap_size}')
            with c:
                yield c
        finally:
            c.close()

def summarize_reports(rows):
    out={}
    for r in rows:
        nid,kind,fam=r['node_id'],r['kind'],r['family']
        try: data=json.loads(r['payload'])
        except ValueError: continue
        if not isinstance(data,dict): continue
        entry=out.setdefault(nid,{})
        if kind=='bgp':
            entry.setdefault('bgp',{})[fam]={'origins':data.get('origins') or [],'prefix':data.get('prefix'),'rpki':data.get('rpki') or {},'path_count':len(data.get('paths') or []),'collector_count':len(data.get('collectors') or []),'collected_at':r['collected_at']}
        elif kind=='ipquality':
            info=data.get('info') or {}
            scores=data.get('scores') or {}
            entry.setdefault('ipquality',{})[fam]={'asn':info.get('asn'),'country':info.get('country'),'registered_country':info.get('registered_country'),'ip_type':info.get('ip_type'),'source':data.get('source'),'score_count':sum(1 for v in scores.values() if v is not None),'measured_at':data.get('measured_at'),'collected_at':r['collected_at']}
    return out

ROUTE_CARRIERS: tuple[str, ...] = ('电信', '联通', '移动')
ALL_ROUTE_TARGETS: tuple[str, ...] = tuple(
    f'{prov}:{car}' for prov in CN_PROVINCES for car in ROUTE_CARRIERS
)
ALL_ROUTE_TARGET_SET: frozenset[str] = frozenset(ALL_ROUTE_TARGETS)
_LEGACY_PRIORITY_PROVS: frozenset[str] = frozenset({'四川', '重庆', '北京', '上海', '广东'})

DEFAULT_ROUTE_CONFIG: dict[str, object] = {
    'enabled': True,
    'interval': 86400,
    'initial_delay': 600,
    'include_outbound': True,
    'protocols': ['tcp', 'icmp'],
    'targets': list(ALL_ROUTE_TARGETS),
    'node_ids': [],
}
ALLOWED_ROUTE_INTERVALS: frozenset[int] = frozenset({0, 3600, 10800, 21600, 43200, 86400})
ALLOWED_ROUTE_DELAYS: frozenset[int] = frozenset({0, 300, 600, 1800})
ALLOWED_ROUTE_PROTOCOLS: tuple[list[str], ...] = (['tcp', 'icmp'], ['tcp'], ['icmp'])
SCHEDULED_TASK_KINDS: frozenset[str] = frozenset({'ipquality', 'speedtest', 'route', 'block'})
SCHEDULE_GRACE_SECONDS: int = 1800
MAX_PENDING_SCHEDULED_TASKS: int = 200
MAX_SCHEDULE_AHEAD_SECONDS: int = 30 * 86400


def parse_task_kind(value: object) -> str:
    """Validate manual/scheduled task kind."""
    if not isinstance(value, str) or value not in SCHEDULED_TASK_KINDS:
        raise Problem(400, '任务类型仅支持 ipquality、speedtest 或 route')
    return value


ROUTE_FILTER_CARRIERS: tuple[str, ...] = ('电信', '联通', '移动', '教育网')
ROUTE_REGION_RE = re.compile(r'[\u4e00-\u9fff]{2,8}')


def parse_route_options(value: object) -> dict[str, list[str]]:
    """Validate an optional route-trace scope: provinces, carriers and protocols (empty = all)."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise Problem(400, '追踪范围参数格式无效')
    regions_raw = value.get('regions') or []
    carriers_raw = value.get('carriers') or []
    protocols_raw = value.get('protocols') or []
    if not all(isinstance(x, list) for x in (regions_raw, carriers_raw, protocols_raw)):
        raise Problem(400, '追踪范围参数格式无效')
    if not all(isinstance(x, str) for x in (*carriers_raw, *protocols_raw)):
        raise Problem(400, '追踪范围参数格式无效')
    if len(regions_raw) > 40:
        raise Problem(400, '省份最多选择 40 个')
    regions: list[str] = []
    for r in regions_raw:
        if not isinstance(r, str) or not ROUTE_REGION_RE.fullmatch(r.strip()):
            raise Problem(400, '省份名称无效')
        if r.strip() not in regions:
            regions.append(r.strip())
    carriers = [c for c in ROUTE_FILTER_CARRIERS if c in carriers_raw]
    if len(carriers) != len({c for c in carriers_raw}):
        raise Problem(400, '运营商仅支持 电信 / 联通 / 移动 / 教育网')
    protocols = [p for p in ('tcp', 'icmp') if p in protocols_raw]
    if len(protocols) != len({p for p in protocols_raw}):
        raise Problem(400, '协议仅支持 tcp / icmp')
    out: dict[str, list[str]] = {}
    if regions:
        out['regions'] = regions
    if carriers:
        out['carriers'] = carriers
    if protocols and len(protocols) < 2:
        out['protocols'] = protocols
    return out


def custom_target_rows(c: sqlite3.Connection) -> list[sqlite3.Row]:
    return c.execute(
        "SELECT id,name,host,sort_order FROM observation_targets WHERE category='custom'"
    ).fetchall()


def ordered_custom_targets(
    rows: list[sqlite3.Row], counts: dict[int, dict[str, int]], *, auto_group: bool = False,
) -> list[dict]:
    targets = []
    for row in rows:
        samples = counts.get(row['id'], {})
        family = infer_custom_target_family(
            row['host'], row['name'], has_v4=samples.get('ipv4', 0) > 0, has_v6=samples.get('ipv6', 0) > 0,
        )
        targets.append(dict(row, family=family))

    def key(t):
        if auto_group:
            # Keep the three standard carrier columns together ahead of residential and peer probes.
            rank = custom_carrier_rank(t['name'])
            return (t['family'] == 'ipv6', '家' in t['name'] or rank == 3, rank, t['id'])
        return custom_target_sort_key(t['sort_order'], t['family'], t['name'], t['id'])

    return sorted(targets, key=key)


def save_custom_order(c: sqlite3.Connection, target_ids: list[int]) -> None:
    c.executemany(
        "UPDATE observation_targets SET sort_order=? WHERE id=? AND category='custom'",
        enumerate(target_ids, 1),
    )


def reorder_custom_targets(
    c: sqlite3.Connection, counts: dict[int, dict[str, int]], target_ids: list[int] | None = None,
) -> list[int]:
    """Apply a partial manual order, or regroup all custom targets when no IDs are supplied."""
    targets = ordered_custom_targets(custom_target_rows(c), counts, auto_group=target_ids is None)
    remaining = dict.fromkeys(t['id'] for t in targets)
    final_ids = []
    for tid in target_ids or ():
        if tid in remaining:
            final_ids.append(tid)
            del remaining[tid]
    final_ids.extend(remaining)
    save_custom_order(c, final_ids)
    audit(c, 'target_reorder', None, detail='auto_group' if target_ids is None else f'{len(final_ids)} 项')
    return final_ids


def parse_target_node_ids(value: object, *, limit: int = 256) -> list[int]:
    """Validate and deduplicate target node ID list while preserving order."""
    if not isinstance(value, list) or not value:
        raise Problem(400, '请至少选择 1 台目标机器')
    if len(value) > limit:
        raise Problem(400, f'单次最多选择 {limit} 台机器')
    out: list[int] = []
    seen: set[int] = set()
    for item in value:
        if type(item) is not int or item < 1 or item > 10**14:
            raise Problem(400, '节点编号格式无效')
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def trigger_map_for_kind(server: HopServer, kind: str) -> dict[int, int]:
    """Return the in-memory trigger timestamp dictionary for a task kind."""
    if kind == 'ipquality':
        return server.ipquality_triggers
    if kind == 'speedtest':
        return server.speed_triggers
    if kind == 'block':
        return server.block_triggers
    return server.route_triggers


def bump_node_trigger(trigger_map: dict[int, int], node_id: int, now: int) -> int:
    """Set a strictly increasing trigger timestamp so Agents never miss rapid re-triggers."""
    next_ts = max(now, trigger_map.get(node_id, 0) + 1)
    trigger_map[node_id] = next_ts
    return next_ts


def resolve_connected_node_ids(
    c: sqlite3.Connection,
    node_ids: list[int],
    *,
    now_ts: int | None = None,
    enforce_quota: bool = False,
) -> list[int]:
    """Verify every requested node exists, has an enrolled Agent, and optionally is not quota-paused."""
    placeholders = ','.join('?' for _ in node_ids)
    rows = {
        r['id']: r
        for r in c.execute(
            f'SELECT id, name, agent_hash, expires_at, traffic_config_json FROM nodes WHERE id IN ({placeholders})',
            node_ids,
        ).fetchall()
    }
    missing = [nid for nid in node_ids if nid not in rows]
    if missing:
        raise Problem(404, f'所选机器不存在（#{missing[0]}）')
    unconnected = [rows[nid]['name'] or f'#{nid}' for nid in node_ids if not rows[nid]['agent_hash']]
    if unconnected:
        raise Problem(409, f'节点「{unconnected[0]}」尚未接入 Agent，无法执行')
    if enforce_quota:
        qmap = evaluate_quotas_batch(c, list(rows.values()), now_ts=now_ts)
        exhausted = [
            rows[nid]['name'] or f'#{nid}'
            for nid in node_ids
            if qmap.get(nid, {}).get('exhausted')
        ]
        if exhausted:
            raise Problem(409, f'节点「{exhausted[0]}」本周期流量已耗尽并处于停测保护中，请先调整流量限额或重置周期流量')
    return node_ids


def expire_and_prune_scheduled_tasks(c: sqlite3.Connection, now: int) -> None:
    """Mark overdue offline tasks as expired and prune old finished task records."""
    c.execute(
        "UPDATE scheduled_tasks SET status='expired' WHERE status='pending' AND run_at<?",
        (now - SCHEDULE_GRACE_SECONDS,),
    )
    c.execute(
        "DELETE FROM scheduled_tasks WHERE status='pending' AND node_id NOT IN (SELECT id FROM nodes WHERE agent_hash IS NOT NULL)"
    )
    c.execute(
        "DELETE FROM scheduled_tasks WHERE status!='pending' AND created_at<?",
        (now - 14 * 86400,),
    )


def serialize_scheduled_task(row: sqlite3.Row, now: int) -> dict[str, object]:
    """Convert a joined scheduled_tasks + nodes row into an admin API object."""
    seen = row['last_seen']
    node_status = (
        'pending'
        if seen is None
        else ('online' if row['agent_hash'] and now - seen < ONLINE_SECONDS else 'offline')
    )
    geo = None
    if row['geo_json']:
        try:
            geo = json.loads(row['geo_json'])
        except ValueError:
            geo = None
    opts: dict[str, object] = {}
    try:
        raw_opts = row['options_json']
    except (IndexError, KeyError):
        raw_opts = None
    if raw_opts:
        try:
            loaded = json.loads(raw_opts)
            if isinstance(loaded, dict):
                opts = loaded
        except ValueError:
            opts = {}
    return {
        'id': row['id'],
        'kind': row['kind'],
        'node_id': row['node_id'],
        'node_name': row['node_name'] or f"#{row['node_id']}",
        'node_location': row['node_location'] or '',
        'node_group': row['node_group'] or '',
        'node_geo': geo,
        'node_status': node_status,
        'run_at': row['run_at'],
        'status': row['status'],
        'created_at': row['created_at'],
        'dispatched_at': row['dispatched_at'],
        'options': opts,
    }


def _normalize_route_target_item(raw_item: object) -> str | None:
    """Normalize '省:运营商' or '省运营商' into canonical '省:运营商'."""
    if not isinstance(raw_item, str):
        return None
    s = raw_item.strip()
    if s in ALL_ROUTE_TARGET_SET:
        return s
    for car in ROUTE_CARRIERS:
        if s.endswith(car):
            prov = s[:-len(car)].rstrip(':').strip()
            cand = f'{prov}:{car}'
            if cand in ALL_ROUTE_TARGET_SET:
                return cand
    return None


def load_route_config(c: sqlite3.Connection) -> dict[str, object]:
    """Load persisted route tracing settings with safe defaults and legacy migration."""
    cfg: dict[str, object] = {
        'enabled': True,
        'interval': 86400,
        'initial_delay': 600,
        'include_outbound': True,
        'protocols': ['tcp', 'icmp'],
        'targets': list(ALL_ROUTE_TARGETS),
        'node_ids': [],
    }
    row = c.execute("SELECT value FROM app_settings WHERE key='route_config'").fetchone()
    if not row:
        return cfg
    try:
        raw = json.loads(row['value'])
    except ValueError:
        return cfg
    if not isinstance(raw, dict):
        return cfg
    if isinstance(raw.get('enabled'), bool):
        cfg['enabled'] = raw['enabled']
    if type(raw.get('interval')) is int and raw['interval'] in ALLOWED_ROUTE_INTERVALS:
        cfg['interval'] = raw['interval']
    if type(raw.get('initial_delay')) is int and raw['initial_delay'] in ALLOWED_ROUTE_DELAYS:
        cfg['initial_delay'] = raw['initial_delay']
    if isinstance(raw.get('include_outbound'), bool):
        cfg['include_outbound'] = raw['include_outbound']
    protos = raw.get('protocols')
    if isinstance(protos, list) and protos in ALLOWED_ROUTE_PROTOCOLS:
        cfg['protocols'] = list(protos)
    if isinstance(raw.get('targets'), list):
        wanted_set = set()
        for item in raw['targets']:
            norm_it = _normalize_route_target_item(item)
            if norm_it:
                wanted_set.add(norm_it)
        cfg['targets'] = [k for k in ALL_ROUTE_TARGETS if k in wanted_set]
    elif raw.get('scope') == 'priority':
        cfg['targets'] = [
            f'{p}:{car}' for p in CN_PROVINCES if p in _LEGACY_PRIORITY_PROVS for car in ROUTE_CARRIERS
        ]
    raw_nids = raw.get('node_ids')
    if isinstance(raw_nids, list):
        existing_nids = {int(r[0]) for r in c.execute('SELECT id FROM nodes').fetchall()}
        clean_nids: list[int] = []
        seen_nids: set[int] = set()
        for nid in raw_nids:
            if type(nid) is int and nid in existing_nids and nid not in seen_nids:
                seen_nids.add(nid)
                clean_nids.append(nid)
        cfg['node_ids'] = clean_nids
    return cfg


def save_route_config(c: sqlite3.Connection, cfg: dict[str, object]) -> None:
    """Persist validated route tracing settings to app_settings."""
    c.execute(
        "INSERT INTO app_settings(key,value) VALUES('route_config',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (json.dumps(cfg, ensure_ascii=False, separators=(',', ':')),),
    )


def validate_route_config(
    body: dict[str, object],
    *,
    c: sqlite3.Connection | None = None,
    existing: dict[str, object] | None = None,
) -> dict[str, object]:
    """Validate incoming admin route configuration payload."""
    base = existing or DEFAULT_ROUTE_CONFIG
    enabled = body.get('enabled', base.get('enabled', True))
    if type(enabled) is not bool:
        raise ValueError('enabled 须为布尔值')
    interval = body.get('interval', base.get('interval', 86400))
    if type(interval) is not int or interval not in ALLOWED_ROUTE_INTERVALS:
        raise ValueError('路由追踪周期不支持')
    initial_delay = body.get('initial_delay', base.get('initial_delay', 600))
    if type(initial_delay) is not int or initial_delay not in ALLOWED_ROUTE_DELAYS:
        raise ValueError('新机首次追踪延迟不支持')
    include_outbound = body.get('include_outbound', base.get('include_outbound', True))
    if type(include_outbound) is not bool:
        raise ValueError('include_outbound 须为布尔值')
    raw_protos = body.get('protocols', base.get('protocols', ['tcp', 'icmp']))
    if isinstance(raw_protos, str):
        raw_protos = ['tcp', 'icmp'] if raw_protos == 'both' else [raw_protos]
    if not isinstance(raw_protos, list):
        raise ValueError('追踪协议格式无效')
    norm_protos = [p for p in ('tcp', 'icmp') if p in raw_protos]
    if norm_protos not in ALLOWED_ROUTE_PROTOCOLS:
        raise ValueError('至少需选择 TCP 或 ICMP 一种追踪协议')
    if 'targets' in body:
        raw_targets = body.get('targets')
        if not isinstance(raw_targets, list):
            raise ValueError('targets 须为列表')
        wanted_set: set[str] = set()
        for item in raw_targets:
            norm_it = _normalize_route_target_item(item)
            if not norm_it:
                raise ValueError(f'不支持的路由追踪省份运营商：{item}')
            wanted_set.add(norm_it)
        norm_targets = [k for k in ALL_ROUTE_TARGETS if k in wanted_set]
    elif 'scope' in body:
        scope = body.get('scope')
        if scope not in ('all', 'priority'):
            raise ValueError('追踪范围仅支持 all 或 priority')
        norm_targets = (
            [f'{p}:{car}' for p in CN_PROVINCES if p in _LEGACY_PRIORITY_PROVS for car in ROUTE_CARRIERS]
            if scope == 'priority'
            else list(ALL_ROUTE_TARGETS)
        )
    else:
        norm_targets = list(base.get('targets') or ALL_ROUTE_TARGETS)  # type: ignore[arg-type]
    if 'node_ids' in body:
        raw_nids = body.get('node_ids')
        if not isinstance(raw_nids, list):
            raise ValueError('node_ids 须为节点编号列表')
        existing_nids = (
            {int(r[0]) for r in c.execute('SELECT id FROM nodes').fetchall()}
            if c is not None
            else None
        )
        norm_nids: list[int] = []
        seen_nids: set[int] = set()
        for item in raw_nids:
            if type(item) is not int or item < 1 or item > 10**14:
                raise ValueError('节点编号格式无效')
            if existing_nids is not None and item not in existing_nids:
                raise ValueError(f'所选机器不存在（#{item}）')
            if item not in seen_nids:
                seen_nids.add(item)
                norm_nids.append(item)
    else:
        norm_nids = list(base.get('node_ids') or [])  # type: ignore[arg-type]
    return {
        'enabled': enabled,
        'interval': interval,
        'initial_delay': initial_delay,
        'include_outbound': include_outbound,
        'protocols': norm_protos,
        'targets': norm_targets,
        'node_ids': norm_nids,
    }


DEFAULT_NODE_SORT_CONFIG: dict[str, str] = {
    'mode': 'auto',
    'by': 'group_region',
    'dir': 'asc',
}
ALLOWED_NODE_SORT_MODES = ('auto', 'manual')
ALLOWED_NODE_SORT_FIELDS = ('group_region', 'name', 'status', 'price', 'expires_at', 'created')
ALLOWED_NODE_SORT_DIRS = ('asc', 'desc')
PRICE_CNY_RATES: dict[str, float] = {
    '¥': 1.0, '￥': 1.0, 'CN¥': 1.0, 'RMB': 1.0, 'CNY': 1.0,
    '$': 7.2, '＄': 7.2, 'USD': 7.2,
    '€': 7.8, 'EUR': 7.8,
    '£': 9.1, 'GBP': 9.1,
    'HK$': 0.92, 'HKD': 0.92,
    'NT$': 0.22, 'TWD': 0.22,
    'JP¥': 0.048, 'JPY': 0.048,
}
_NAT_TOKEN_RE = re.compile(r'(\d+)')
_PRICE_PARSE_RE = re.compile(
    r'^(HK\$|NT\$|JP¥|CN¥|RMB|CNY|USD|EUR|GBP|HKD|TWD|JPY|[¥￥$＄€£])?\s*([0-9]+(?:\.[0-9]+)?)\s*(.*)$',
    re.IGNORECASE,
)


def load_node_sort_config(c: sqlite3.Connection) -> dict[str, str]:
    """Load persisted node list sort settings with safe defaults."""
    cfg = dict(DEFAULT_NODE_SORT_CONFIG)
    row = c.execute("SELECT value FROM app_settings WHERE key='node_sort_config'").fetchone()
    if not row:
        return cfg
    try:
        raw = json.loads(row['value'])
    except ValueError:
        return cfg
    if not isinstance(raw, dict):
        return cfg
    if raw.get('mode') in ALLOWED_NODE_SORT_MODES:
        cfg['mode'] = str(raw['mode'])
    if raw.get('by') in ALLOWED_NODE_SORT_FIELDS:
        cfg['by'] = str(raw['by'])
    if raw.get('dir') in ALLOWED_NODE_SORT_DIRS:
        cfg['dir'] = str(raw['dir'])
    return cfg


def save_node_sort_config(c: sqlite3.Connection, cfg: dict[str, str]) -> None:
    """Persist validated node sort configuration to app_settings."""
    c.execute(
        "INSERT INTO app_settings(key,value) VALUES('node_sort_config',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (json.dumps(cfg, ensure_ascii=False, separators=(',', ':')),),
    )


def validate_node_sort_payload(
    body: dict[str, object],
    current: dict[str, str],
) -> tuple[dict[str, str], list[int] | None]:
    """Validate POST /api/admin/nodes/sort payload and return (config, optional_order)."""
    mode = body.get('mode', current['mode'])
    if not isinstance(mode, str) or mode not in ALLOWED_NODE_SORT_MODES:
        raise Problem(400, '排序模式仅支持 auto 或 manual')
    by = body.get('by', current['by'])
    if not isinstance(by, str) or by not in ALLOWED_NODE_SORT_FIELDS:
        raise Problem(400, '不支持的自动排序字段')
    direction = body.get('dir', current['dir'])
    if not isinstance(direction, str) or direction not in ALLOWED_NODE_SORT_DIRS:
        raise Problem(400, '排序方向仅支持 asc 或 desc')
    order: list[int] | None = None
    if 'order' in body and body['order'] is not None:
        raw_order = body['order']
        if not isinstance(raw_order, list) or len(raw_order) > 5000:
            raise Problem(400, 'order 必须为节点 ID 数组')
        seen: set[int] = set()
        cleaned: list[int] = []
        for item in raw_order:
            if type(item) is not int or item <= 0:
                raise Problem(400, 'order 中包含无效节点 ID')
            if item not in seen:
                seen.add(item)
                cleaned.append(item)
        order = cleaned
    return {'mode': mode, 'by': by, 'dir': direction}, order


def next_node_sort_order(c: sqlite3.Connection) -> int:
    """Return trailing sort_order for newly created nodes when manual order is active."""
    max_ord = int(c.execute('SELECT COALESCE(MAX(sort_order), 0) FROM nodes').fetchone()[0] or 0)
    return max_ord + 1 if max_ord > 0 else 0


def natural_sort_key(value: str) -> tuple[tuple[int, int | str], ...]:
    """Build a case-insensitive natural sort key supporting embedded integers."""
    parts = _NAT_TOKEN_RE.split((value or '').strip().lower())
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts if p)


def parse_price_monthly_cny(raw: str) -> float | None:
    """Estimate normalized monthly CNY price for sorting; returns None if unparseable."""
    s = (raw or '').strip()
    if not s:
        return None
    if re.fullmatch(r'(?:免费|free)', s, re.IGNORECASE):
        return 0.0
    m = _PRICE_PARSE_RE.match(s)
    if not m:
        return None
    cur_raw, num_raw, rest = m.group(1) or '¥', m.group(2), (m.group(3) or '').strip()
    try:
        amount = float(num_raw)
    except ValueError:
        return None
    rate = PRICE_CNY_RATES.get(cur_raw.upper(), PRICE_CNY_RATES.get(cur_raw, 1.0))
    months = infer_price_months(rest) if rest else None
    if months is None and re.search(r'(?:一次性|永久|买断|once|lifetime)', rest, re.IGNORECASE):
        months = 12
    return round((amount * rate) / (months or 1), 4)


def _node_row_status_rank(row: sqlite3.Row, now_ts: float) -> int:
    """Return status priority: online(0) < pending(1) < offline(2)."""
    seen = row['last_seen']
    if seen is None:
        return 1
    return 0 if (row['agent_hash'] and now_ts - seen < ONLINE_SECONDS) else 2


def _node_row_region_label(row: sqlite3.Row) -> str:
    """Return group/region label for group_region auto sorting."""
    grp = (row['group_name'] or '').strip()
    if grp:
        return grp
    loc = (row['location'] or '').strip()
    if loc:
        return loc
    if row['geo_json']:
        try:
            geo = json.loads(row['geo_json'])
            if isinstance(geo, dict):
                return str(geo.get('country') or geo.get('country_code') or '').strip()
        except ValueError:
            pass
    return ''


def sort_node_rows(
    rows: list[sqlite3.Row],
    cfg: dict[str, str],
    now_ts: float | None = None,
) -> list[sqlite3.Row]:
    """Sort node rows deterministically according to persisted auto/manual sort settings."""
    if len(rows) <= 1:
        return list(rows)
    mode = cfg.get('mode', 'auto')
    if mode == 'manual':
        return sorted(
            rows,
            key=lambda r: (
                int(r['sort_order']) if ('sort_order' in r.keys() and int(r['sort_order'] or 0) > 0) else 10**9,
                int(r['id']),
            ),
        )
    by = cfg.get('by', 'group_region')
    desc = cfg.get('dir', 'asc') == 'desc'
    now_val = time.time() if now_ts is None else now_ts
    # Base deterministic tie-breaker: natural name ascending, then node id ascending
    base = sorted(rows, key=lambda r: (natural_sort_key(r['name'] or ''), int(r['id'])))
    if by == 'name':
        return sorted(base, key=lambda r: natural_sort_key(r['name'] or ''), reverse=desc)
    if by == 'created':
        return sorted(base, key=lambda r: int(r['id']), reverse=desc)
    if by == 'status':
        return sorted(base, key=lambda r: _node_row_status_rank(r, now_val), reverse=desc)
    if by == 'group_region':
        valid: list[tuple[tuple[tuple[int, int | str], ...], sqlite3.Row]] = []
        missing: list[sqlite3.Row] = []
        for r in base:
            lbl = _node_row_region_label(r)
            if lbl:
                valid.append((natural_sort_key(lbl), r))
            else:
                missing.append(r)
        valid.sort(key=lambda pair: pair[0], reverse=desc)
        return [r for _, r in valid] + missing
    if by == 'price':
        valid_p: list[tuple[float, sqlite3.Row]] = []
        missing_p: list[sqlite3.Row] = []
        for r in base:
            val = parse_price_monthly_cny(r['price'] or '')
            if val is not None:
                valid_p.append((val, r))
            else:
                missing_p.append(r)
        valid_p.sort(key=lambda pair: pair[0], reverse=desc)
        return [r for _, r in valid_p] + missing_p
    if by == 'expires_at':
        valid_e: list[tuple[tuple[int, str], sqlite3.Row]] = []
        missing_e: list[sqlite3.Row] = []
        for r in base:
            exp = (r['expires_at'] or '').strip()
            if not exp:
                missing_e.append(r)
            elif exp == 'permanent':
                valid_e.append(((1, '9999-12-31'), r))
            else:
                valid_e.append(((0, exp), r))
        valid_e.sort(key=lambda pair: pair[0], reverse=desc)
        return [r for _, r in valid_e] + missing_e
    return base


BEIJING_TZ = datetime.timezone(datetime.timedelta(hours=8))
AUTO_RENEW_GRACE_SECONDS = 86400
RENEW_CYCLE_MONTHS: dict[str, int] = {
    'monthly': 1,
    'quarterly': 3,
    'semiannual': 6,
    'annual': 12,
    'biennial': 24,
    'triennial': 36,
}


def validate_expires_at(value: object) -> str:
    """Validate optional node expiry date ('', 'permanent', or 'YYYY-MM-DD')."""
    if value is None:
        return ''
    if not isinstance(value, str):
        raise Problem(400, 'expires_at 格式错误')
    cleaned = value.strip()
    if not cleaned:
        return ''
    if cleaned.lower() == 'permanent':
        return 'permanent'
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', cleaned):
        raise Problem(400, '到期时间格式错误，需为 YYYY-MM-DD 或 permanent')
    try:
        parsed = datetime.date.fromisoformat(cleaned)
    except ValueError:
        raise Problem(400, '到期时间日期无效') from None
    return parsed.isoformat()


def validate_auto_renew(value: object) -> bool:
    """Validate optional auto_renew boolean flag."""
    if value is None:
        return False
    if type(value) is not bool:
        raise Problem(400, 'auto_renew 格式错误')
    return value


def validate_renew_cycle(value: object) -> str:
    """Validate optional renew_cycle value ('' for follow price, or explicit cycle key)."""
    if value is None:
        return ''
    if not isinstance(value, str):
        raise Problem(400, 'renew_cycle 格式错误')
    cleaned = value.strip().lower()
    if not cleaned or cleaned == 'auto':
        return ''
    if cleaned not in RENEW_CYCLE_MONTHS:
        raise Problem(400, 'renew_cycle 周期不支持')
    return cleaned


def infer_price_months(price: str) -> int | None:
    """Infer billing period in months from a formatted price string, or None if absent."""
    text_val = (price or '').strip().lower()
    if not text_val or re.search(r'(?:^|[\s/])(?:免费|free|一次性|永久|买断|once|lifetime)(?:$|[\s/])', text_val):
        return None
    if re.search(r'(?:^|[\s/])(?:3\s*年|三年|3\s*yr|triennial)(?:$|\s)', text_val):
        return 36
    if re.search(r'(?:^|[\s/])(?:2\s*年|两年|二年|2\s*yr|biennial)(?:$|\s)', text_val):
        return 24
    if re.search(r'(?:^|[\s/])(?:半年|半年度|semiannual|half[\s-]?year)(?:$|\s)', text_val):
        return 6
    if re.search(r'(?:^|[\s/])(?:季|季度|每季|quarter|quarterly)(?:$|\s)', text_val):
        return 3
    if re.search(r'(?:^|[\s/])(?:年|每年|yr|year|annual|yearly)(?:$|\s)', text_val):
        return 12
    if re.search(r'(?:^|[\s/])(?:月|每月|mo|month|monthly)(?:$|\s)', text_val):
        return 1
    return None


def resolve_renew_months(renew_cycle: str, price: str) -> int:
    """Resolve effective renewal interval in months from explicit cycle or price text."""
    if renew_cycle in RENEW_CYCLE_MONTHS:
        return RENEW_CYCLE_MONTHS[renew_cycle]
    return infer_price_months(price) or 1


def add_months_date(base: datetime.date, months: int) -> datetime.date:
    """Add calendar months safely, clamping day-of-month to the target month's end."""
    total_months = (base.year * 12 + (base.month - 1)) + months
    year, month0 = divmod(total_months, 12)
    month = month0 + 1
    last_day = calendar.monthrange(year, month)[1]
    return datetime.date(year, month, min(base.day, last_day))


def compute_auto_renew_date(
    expires_at: str,
    auto_renew: bool | int,
    renew_cycle: str,
    price: str,
    now_ts: int,
) -> str | None:
    """Compute rolled-forward expiry date after expiry day + 24h grace if node stays online."""
    if not auto_renew or not expires_at or expires_at == 'permanent':
        return None
    try:
        base_date = datetime.date.fromisoformat(expires_at)
    except ValueError:
        return None
    bj_now = datetime.datetime.fromtimestamp(now_ts, BEIJING_TZ)
    expiry_end = datetime.datetime(
        base_date.year, base_date.month, base_date.day, tzinfo=BEIJING_TZ
    ) + datetime.timedelta(days=1)
    if bj_now < expiry_end + datetime.timedelta(seconds=AUTO_RENEW_GRACE_SECONDS):
        return None
    today_bj = bj_now.date()
    months = resolve_renew_months(renew_cycle or '', price or '')
    step = 1
    next_date = add_months_date(base_date, months)
    while next_date <= today_bj and step < 240:
        step += 1
        next_date = add_months_date(base_date, months * step)
    return next_date.isoformat()


def build_traffic_summaries(
    c: sqlite3.Connection,
    pub_ids: list[int],
    live_telemetry: dict[int, list[dict]],
    *, pending_traffic: dict[int, dict[str, dict]] | None = None, now_ts: int | None = None,
) -> dict[int, dict[str, int | float | None]]:
    """Aggregate today and permanent all-time traffic totals + Beijing-day peaks from node_traffic_daily."""
    return build_ledger_traffic_summaries(c, pub_ids, live_telemetry, now_ts, pending_traffic=pending_traffic)


MAX_OVERVIEW_CUSTOM_TARGETS: int = 6


def parse_overview_latency(raw: str | None) -> dict[str, object]:
    """Parse stored node overview latency preference safely (mode + custom target IDs)."""
    default: dict[str, object] = {'mode': 'cn', 'target_ids': []}
    if not raw or not isinstance(raw, str):
        return default
    try:
        data = json.loads(raw)
    except ValueError:
        return default
    if not isinstance(data, dict):
        return default
    mode = data.get('mode')
    if mode not in ('cn', 'custom'):
        return default
    if mode == 'cn':
        return default
    raw_ids = data.get('target_ids')
    clean_ids: list[int] = []
    if isinstance(raw_ids, list):
        for x in raw_ids:
            if type(x) is int and 1 <= x <= 10**14 and x not in clean_ids:
                clean_ids.append(x)
                if len(clean_ids) >= MAX_OVERVIEW_CUSTOM_TARGETS:
                    break
    return {'mode': 'custom', 'target_ids': clean_ids}


def validate_overview_latency_payload(
    c: sqlite3.Connection,
    node_id: int,
    body: dict,
) -> dict[str, object]:
    """Validate POST /api/admin/nodes/<id>/overview-latency payload against node custom bindings."""
    if not isinstance(body, dict):
        raise Problem(400, '概览延迟配置格式错误')
    mode = body.get('mode', 'cn')
    if mode not in ('cn', 'custom'):
        raise Problem(400, 'mode 仅支持 cn 或 custom')
    if mode == 'cn':
        return {'mode': 'cn', 'target_ids': []}
    raw_ids = body.get('target_ids', [])
    if not isinstance(raw_ids, list):
        raise Problem(400, 'target_ids 必须为整数数组')
    if len(raw_ids) > MAX_OVERVIEW_CUSTOM_TARGETS:
        raise Problem(400, f'概览页最多固定展示 {MAX_OVERVIEW_CUSTOM_TARGETS} 个自定义延迟目标')
    uniq_ids: list[int] = []
    for x in raw_ids:
        if type(x) is not int or x < 1 or x > 10**14:
            raise Problem(400, '自定义延迟目标 ID 格式无效')
        if x not in uniq_ids:
            uniq_ids.append(x)
    bound_rows = c.execute(
        "SELECT tn.target_id FROM target_nodes tn "
        "JOIN observation_targets t ON t.id=tn.target_id "
        "WHERE tn.node_id=? AND t.category='custom'",
        (node_id,),
    ).fetchall()
    bound_set = {r['target_id'] for r in bound_rows}
    if not bound_set:
        raise Problem(409, '请先为该机器绑定至少 1 个自定义延迟任务')
    for tid in uniq_ids:
        if tid not in bound_set:
            raise Problem(400, f'自定义任务 #{tid} 未绑定到当前机器或不存在')
    return {'mode': 'custom', 'target_ids': uniq_ids}


def _save_overview_latency(c: sqlite3.Connection, node_id: int, cfg: dict[str, object]) -> None:
    blob = None if cfg.get('mode') == 'cn' else json.dumps(cfg, separators=(',', ':'))
    c.execute('UPDATE nodes SET overview_latency_json=? WHERE id=?', (blob, node_id))


def prune_overview_latency_for_node(c: sqlite3.Connection, node_id: int, allowed_ids: set[int]) -> None:
    """Keep a node's overview_latency_json consistent after its custom target bindings change."""
    row = c.execute('SELECT overview_latency_json FROM nodes WHERE id=?', (node_id,)).fetchone()
    if not row or not row['overview_latency_json']:
        return
    cur = parse_overview_latency(row['overview_latency_json'])
    if cur['mode'] != 'custom':
        return
    if not allowed_ids:
        _save_overview_latency(c, node_id, {'mode': 'cn', 'target_ids': []})
        return
    prev_ids = list(cur['target_ids'])
    if prev_ids:
        kept = [tid for tid in prev_ids if tid in allowed_ids]
        if kept != prev_ids:
            if kept:
                _save_overview_latency(c, node_id, {'mode': 'custom', 'target_ids': kept})
            else:
                _save_overview_latency(c, node_id, {'mode': 'cn', 'target_ids': []})


def prune_overview_latency_for_target(
    c: sqlite3.Connection,
    target_id: int,
    keep_node_ids: set[int] | None = None,
) -> None:
    """Remove a deleted or unbound custom target from any affected node's overview config."""
    rows = c.execute('SELECT id, overview_latency_json FROM nodes WHERE overview_latency_json IS NOT NULL').fetchall()
    for r in rows:
        nid = r['id']
        if keep_node_ids is not None and nid in keep_node_ids:
            continue
        cur = parse_overview_latency(r['overview_latency_json'])
        if cur['mode'] != 'custom':
            continue
        prev_ids = list(cur['target_ids'])
        if target_id in prev_ids:
            kept = [tid for tid in prev_ids if tid != target_id]
            if kept:
                _save_overview_latency(c, nid, {'mode': 'custom', 'target_ids': kept})
            else:
                _save_overview_latency(c, nid, {'mode': 'cn', 'target_ids': []})
        elif not prev_ids:
            has_any = c.execute(
                "SELECT 1 FROM target_nodes tn JOIN observation_targets t ON t.id=tn.target_id "
                "WHERE tn.node_id=? AND t.category='custom' LIMIT 1",
                (nid,),
            ).fetchone()
            if not has_any:
                _save_overview_latency(c, nid, {'mode': 'cn', 'target_ids': []})


def apply_target_to_nodes_overview(c: sqlite3.Connection, target_id: int, node_ids: list[int]) -> None:
    """Pin a custom target into each selected node's overview latency card default."""
    for nid in node_ids:
        row = c.execute('SELECT overview_latency_json FROM nodes WHERE id=?', (nid,)).fetchone()
        if not row:
            continue
        cur = parse_overview_latency(row['overview_latency_json'])
        if cur['mode'] == 'custom':
            tids = list(cur['target_ids'])
            if not tids:
                continue  # Already showing all bound custom targets.
            if target_id not in tids:
                if len(tids) >= MAX_OVERVIEW_CUSTOM_TARGETS:
                    tids = tids[-(MAX_OVERVIEW_CUSTOM_TARGETS - 1):]
                tids.append(target_id)
                _save_overview_latency(c, nid, {'mode': 'custom', 'target_ids': tids})
        else:
            _save_overview_latency(c, nid, {'mode': 'custom', 'target_ids': [target_id]})


def remove_target_from_nodes_overview(c: sqlite3.Connection, target_id: int, node_ids: list[int]) -> None:
    """Unpin a custom target without changing the node's task bindings."""
    for nid in node_ids:
        row = c.execute('SELECT overview_latency_json FROM nodes WHERE id=?', (nid,)).fetchone()
        if not row or not row['overview_latency_json']:
            continue
        cur = parse_overview_latency(row['overview_latency_json'])
        if cur['mode'] != 'custom' or not isinstance(cur['target_ids'], list):
            continue
        tids = list(cur['target_ids'])
        if tids:
            if target_id not in tids:
                continue
            kept = [x for x in tids if x != target_id]
        else:
            # An empty list selects all bound tasks. Make the remaining selection explicit.
            kept = [r['target_id'] for r in c.execute(
                "SELECT tn.target_id FROM target_nodes tn JOIN observation_targets t ON t.id=tn.target_id "
                "WHERE tn.node_id=? AND t.category='custom' AND tn.target_id!=? "
                "ORDER BY t.sort_order ASC, t.id ASC LIMIT ?",
                (nid, target_id, MAX_OVERVIEW_CUSTOM_TARGETS),
            )]
        if kept:
            _save_overview_latency(c, nid, {'mode': 'custom', 'target_ids': kept})
        else:
            _save_overview_latency(c, nid, {'mode': 'cn', 'target_ids': []})


_PUBLIC_DISTRO_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r'\bdebian\b[^0-9]*([0-9]+(?:\.[0-9]+)?)?', re.I), 'Debian'),
    (re.compile(r'\bubuntu\b[^0-9]*([0-9]{2}\.[0-9]{2})?', re.I), 'Ubuntu'),
    (re.compile(r'\balpine\b[^0-9]*([0-9]+(?:\.[0-9]+)?)?', re.I), 'Alpine'),
    (re.compile(r'\brocky\b[^0-9]*([0-9]+(?:\.[0-9]+)?)?', re.I), 'Rocky'),
    (re.compile(r'\balmalinux\b[^0-9]*([0-9]+(?:\.[0-9]+)?)?', re.I), 'AlmaLinux'),
    (re.compile(r'\bcentos\b[^0-9]*([0-9]+)?', re.I), 'CentOS'),
    (re.compile(r'\bfedora\b[^0-9]*([0-9]+)?', re.I), 'Fedora'),
    (re.compile(r'\barch\b', re.I), 'Arch Linux'),
    (re.compile(r'\bopensuse\b[^0-9]*([0-9]+(?:\.[0-9]+)?)?', re.I), 'openSUSE'),
    (re.compile(r'\boracle\b[^0-9]*([0-9]+(?:\.[0-9]+)?)?', re.I), 'Oracle Linux'),
    (re.compile(r'\bamazon\b[^0-9]*([0-9]+)?', re.I), 'Amazon Linux'),
    (re.compile(r'\bfreebsd\b[^0-9]*([0-9]+(?:\.[0-9]+)?)?', re.I), 'FreeBSD'),
)


def public_os_label(raw_os: str | None) -> str:
    """Return a clean, kernel-redacted OS distribution label safe for public views (e.g. 'Debian 13')."""
    if not isinstance(raw_os, str) or not raw_os.strip():
        return ''
    head = raw_os.split('(', 1)[0].strip()
    if not head:
        return ''
    for pat, canonical in _PUBLIC_DISTRO_PATTERNS:
        m = pat.search(head)
        if m:
            ver = (m.group(1) or '').strip() if m.lastindex else ''
            return f'{canonical} {ver}'.strip()[:28]
    if head.lower().startswith('linux'):
        return 'Linux'
    cleaned = re.sub(r'[^A-Za-z0-9 ._/-]', '', head).strip()
    return cleaned[:24] if cleaned else ''


def public_traffic_quota(quota: dict[str, object] | None, today_bj: datetime.date) -> dict[str, object] | None:
    """Project an evaluated traffic quota into a redacted public summary (never exposes expires_at)."""
    if not isinstance(quota, dict) or not quota.get('enabled'):
        return None
    lim = int(quota.get('limit_bytes') or 0)
    if lim <= 0:
        return None
    days_left: int | None = None
    next_reset = quota.get('next_reset')
    if isinstance(next_reset, str) and len(next_reset) == 10:
        try:
            days_left = max(0, (datetime.date.fromisoformat(next_reset) - today_bj).days)
        except ValueError:
            days_left = None
    return {
        'limit_bytes': lim,
        'used_bytes': int(quota.get('used_bytes') or 0),
        'remaining_bytes': int(quota.get('remaining_bytes') or 0),
        'usage_pct': float(quota.get('usage_pct') or 0.0),
        'mode': str(quota.get('mode') or 'sum'),
        'reset_mode': str(quota.get('reset_mode') or 'auto'),
        'days_left': days_left,
    }


def _resolve_ipv6_egress(row) -> bool | None:
    """Return sanitized public IPv6 egress availability (never exposes any raw IP address)."""
    keys = row.keys()
    pub_v6 = row['public_ipv6'] if 'public_ipv6' in keys else None
    if isinstance(pub_v6, str) and pub_v6.strip():
        return True
    v6_cfg = row['ipv6_configured'] if 'ipv6_configured' in keys else None
    if v6_cfg is not None and int(v6_cfg) == 0:
        return False
    pub_at = row['public_ip_at'] if 'public_ip_at' in keys else None
    if pub_at is not None and int(pub_at) > 0:
        return False
    return None


def node_json(row, admin=False, report_summary=None, network_summary=None, traffic_summary=None, block_summary=None, latest_agent_version='', traffic_quota=None, forwarder_info=None, *, cn_enabled=False, cn_probe_interval=60, intl_enabled=False):
    keys = ['id','name','provider','location','specs','price','last_seen','ipv6_configured']
    obj = {k:row[k] for k in keys}
    row_keys = row.keys()
    obj['group_name'] = (row['group_name'] or '') if 'group_name' in row_keys else ''
    obj['sort_order'] = int(row['sort_order'] or 0) if 'sort_order' in row_keys else 0
    seen = row['last_seen']
    obj['status'] = 'pending' if seen is None else ('online' if row['agent_hash'] and time.time()-seen < ONLINE_SECONDS else 'offline')
    if obj['ipv6_configured'] is not None:
        obj['ipv6_configured'] = bool(obj['ipv6_configured'])
    obj['ipv6_egress'] = _resolve_ipv6_egress(row)
    obj.update(telemetry_data(row), metrics_at=row['metrics_at'], management_probe_at=row['management_probe_at'])
    hardware=json.loads(row['hardware_json']) if row['hardware_json'] else None
    geo=json.loads(row['geo_json']) if row['geo_json'] else None
    try:
        ov_lat_raw = row['overview_latency_json']
    except (IndexError, KeyError):
        ov_lat_raw = None
    obj['overview_latency'] = parse_overview_latency(ov_lat_raw)
    ts_cfg = parse_tests_config(row['tests_config_json'] if 'tests_config_json' in row_keys else None)
    if not admin:
        obj['hardware']=hardware
        obj['geo']=geo
        obj['os']=public_os_label(row['os']) if 'os' in row_keys else ''
        obj['uptime_seconds']=int(row['uptime_seconds']) if ('uptime_seconds' in row_keys and row['uptime_seconds'] is not None) else None
        if not obj['specs'] and hardware: obj['specs']=hardware_summary(hardware)
        if not obj['location'] and geo: obj['location']=geo_summary(geo)
        if report_summary: obj['reports_summary']=report_summary
        if network_summary: obj['network_summary']=network_summary
        if traffic_quota: obj['traffic_quota']=traffic_quota
        obj['cn_enabled']=bool(cn_enabled)
        if cn_enabled and cn_probe_interval < 60: obj['cn_probe_interval']=int(cn_probe_interval)
        obj['intl_enabled']=bool(intl_enabled)
    if traffic_summary: obj['traffic_summary']=traffic_summary
    if block_summary: obj['block_summary']=block_summary
    if admin:
        if forwarder_info is not None:
            obj['forwarder'] = forwarder_info
            obj.update(public_ipv4=row['public_ipv4'], public_ipv6=row['public_ipv6'])
        rc = (row['renew_cycle'] or '') if 'renew_cycle' in row_keys else ''
        ar = bool(row['auto_renew']) if 'auto_renew' in row_keys else False
        lar = row['last_auto_renew_at'] if 'last_auto_renew_at' in row_keys else None
        tr_cfg = parse_traffic_config(row['traffic_config_json'] if 'traffic_config_json' in row_keys else None)
        av = row['agent_version'] or ''
        outdated = bool(
            row['agent_hash']
            and av
            and latest_agent_version
            and _parse_semver(av) < _parse_semver(latest_agent_version)
        )
        obj.update(
            expires_at=row['expires_at'] if 'expires_at' in row_keys else '',
            hardware=hardware, geo=geo, group_name=row['group_name'], published=bool(row['published']),
            connected=bool(row['agent_hash']), enrollment_expires=row['enroll_expires'], hostname=row['hostname'],
            os=row['os'], agent_version=row['agent_version'], uptime_seconds=row['uptime_seconds'],
            auto_renew=ar, renew_cycle=rc, renew_months=resolve_renew_months(rc, row['price'] or ''),
            last_auto_renew_at=lar, agent_outdated=outdated,
            ota_capable=bool(av and _parse_semver(av) >= (2, 10, 0)),
            traffic_config=tr_cfg, traffic_quota=traffic_quota, tests_config=ts_cfg,
        )
    return obj

def text(body, key, limit, required=False):
    value = body.get(key, '')
    if not isinstance(value,str) or len(value)>limit or any(ord(ch)<32 for ch in value):
        raise Problem(400, f'{key} 格式错误，最多 {limit} 字符')
    value = value.strip()
    if required and not value:
        raise Problem(400,f'{key} 必填')
    return value

def node_fields(body):
    return [text(body,k,length,required) for k,length,required in [('name',100,True),('provider',100,False),('location',100,False),('specs',180,False),('price',70,False),('group_name',80,False)]]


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

def hardware_summary(hw):
    parts=[]
    if hw.get('vcpu'): parts.append(f"{hw['vcpu']} vCPU")
    if hw.get('memory_bytes'): parts.append(f"{hw['memory_bytes']/2**30:.1f} GiB RAM")
    if hw.get('root_disk_bytes'): parts.append(f"{hw['root_disk_bytes']/2**30:.1f} GiB root")
    if hw.get('cpu_model'): parts.append(hw['cpu_model'])
    return ' · '.join(parts)

COUNTRY_GROUP_NAMES: dict[str, str] = {
    'US': '美国', 'JP': '日本', 'HK': '香港', 'TW': '台湾', 'SG': '新加坡', 'KR': '韩国',
    'GB': '英国', 'DE': '德国', 'FR': '法国', 'NL': '荷兰', 'CA': '加拿大', 'AU': '澳大利亚',
    'CN': '中国大陆', 'MO': '澳门', 'MY': '马来西亚', 'TH': '泰国', 'VN': '越南', 'ID': '印度尼西亚',
    'PH': '菲律宾', 'IN': '印度', 'RU': '俄罗斯', 'CH': '瑞士', 'IT': '意大利', 'ES': '西班牙',
    'SE': '瑞典', 'FI': '芬兰', 'NO': '挪威', 'DK': '丹麦', 'PL': '波兰', 'AT': '奥地利',
    'IE': '爱尔兰', 'LU': '卢森堡', 'BE': '比利时', 'CZ': '捷克', 'RO': '罗马尼亚', 'BG': '保加利亚',
    'TR': '土耳其', 'AE': '阿联酋', 'IL': '以色列', 'ZA': '南非', 'BR': '巴西', 'MX': '墨西哥',
    'AR': '阿根廷', 'CL': '智利', 'NZ': '新西兰', 'UA': '乌克兰', 'KZ': '哈萨克斯坦', 'PT': '葡萄牙',
    'GR': '希腊', 'HU': '匈牙利', 'SK': '斯洛伐克', 'LV': '拉脱维亚', 'LT': '立陶宛', 'EE': '爱沙尼亚',
    'IS': '冰岛', 'KH': '柬埔寨', 'PK': '巴基斯坦', 'BD': '孟加拉国', 'SA': '沙特阿拉伯', 'EG': '埃及',
}

def auto_group_from_geo(geo: dict | None, location: str = '') -> str:
    """Derive a country/region group name from redacted Agent geo metadata."""
    if isinstance(geo, dict):
        cc = (geo.get('country_code') or '').strip().upper()
        if cc in COUNTRY_GROUP_NAMES:
            return COUNTRY_GROUP_NAMES[cc]
        country = (geo.get('country') or '').strip()
        if country:
            return country[:80]
        if len(cc) == 2 and cc.isalpha():
            return cc
    loc = (location or '').strip().upper()
    if len(loc) == 2 and loc in COUNTRY_GROUP_NAMES:
        return COUNTRY_GROUP_NAMES[loc]
    return ''

def geo_summary(geo):
    if not isinstance(geo, dict): return ''
    cc = (geo.get('country_code') or '').strip().upper()
    city = (geo.get('city') or '').strip()
    if cc and city: return f'{cc} · {city}'
    return city or cc

def geo_value(body):
    g=body.get('geo')
    if g is None: return None
    if not isinstance(g,dict): raise Problem(400,'geo 格式错误')
    cc=text(g,'country_code',2).upper()
    if len(cc)!=2 or not cc.isalpha(): raise Problem(400,'geo.country_code 格式错误')
    lat=g.get('lat'); lon=g.get('lon')
    if type(lat) not in (int,float) or not math.isfinite(lat) or not -90<=lat<=90: raise Problem(400,'geo.lat 格式错误')
    if type(lon) not in (int,float) or not math.isfinite(lon) or not -180<=lon<=180: raise Problem(400,'geo.lon 格式错误')
    out={'country_code':cc,'country':text(g,'country',60),'region':text(g,'region',60),'city':text(g,'city',60),'lat':round(float(lat),4),'lon':round(float(lon),4)}
    return json.dumps(out,ensure_ascii=False)

def hardware_value(body):
    hw=body.get('hardware')
    if hw is None: return None
    if not isinstance(hw,dict): raise Problem(400,'hardware 格式错误')
    out={}
    for k,max_value in [('vcpu',65536),('memory_bytes',2**60),('root_disk_bytes',2**60)]:
        v=hw.get(k)
        if v is None: continue
        if type(v) is not int or not 1<=v<=max_value: raise Problem(400,f'{k} 格式错误')
        out[k]=v
    for k,limit in [('cpu_model',150),('arch',32)]:
        if hw.get(k) is not None:
            v=text(hw,k,limit)
            if v: out[k]=v
    return json.dumps(out,ensure_ascii=False) if out else None

def telemetry_data(row):
    return {k:json.loads(row[col]) if row[col] is not None else None for k,col in [('metrics','metrics_json'),('management_probe','management_probe_json')]}

def bounded_num(value, limit, integer=False):
    if value is None: return None
    if type(value) not in ((int,) if integer else (int,float)) or not 0<=value<=limit or (type(value) is float and not math.isfinite(value)):
        raise Problem(400,'观测数值无效')
    return value

def telemetry_value(body):
    m=body.get('metrics'); p=body.get('management_probe')
    if m is not None:
        if not isinstance(m,dict): raise Problem(400,'metrics 格式错误')
        size_keys=('memory_used_bytes','memory_total_bytes','root_disk_used_bytes','root_disk_total_bytes')
        m_out={k:bounded_num(m.get(k),2**60,True) for k in size_keys}
        m_out['cpu_percent']=bounded_num(m.get('cpu_percent'),100)
        for k in ('cpu_iowait_percent','cpu_steal_percent'):
            if k in m: m_out[k]=bounded_num(m.get(k),100)
        if 'load_1' in m:
            m_out['load_1']=bounded_num(m.get('load_1'),65536)
        for k in ('rx_bytes_per_second','tx_bytes_per_second'): m_out[k]=bounded_num(m.get(k),2**60)
        for used,total in zip(size_keys[::2],size_keys[1::2]):
            if m_out[used] is not None and (m_out[total] is None or m_out[used]>m_out[total]): raise Problem(400,'已用容量与总量不符')
        m=json.dumps(m_out,allow_nan=False)
    if p is not None:
        if not isinstance(p,dict): raise Problem(400,'management_probe 格式错误')
        p_out={}
        for k in ('ipv4','ipv6'):
            v=p.get(k)
            if not isinstance(v,dict) or v.get('status') not in ('ok','failed','unavailable'): raise Problem(400,'管理站连接状态无效')
            rtt=bounded_num(v.get('rtt_ms'),60000)
            if (v['status']=='ok') != (rtt is not None): raise Problem(400,'管理站连接延迟与状态不符')
            p_out[k]={'status':v['status'],'rtt_ms':rtt}
        p=json.dumps(p_out,allow_nan=False)
    return m,p

class Handler(BaseHTTPRequestHandler):
    server_version = 'Hop/2'

    @property
    def app(self) -> HopServer:
        """Return the application server behind the standard library request handler."""
        return cast(HopServer, self.server)

    def log_message(self, format, *args):
        # No URLs, request headers, bodies or credentials in application logs.
        pass
    def send_blob(self, code, body, kind, cookie=None, cache='no-store', *, precompressed_gzip=None, etag=None, allow_same_origin_frame=False):
        sec_csp = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        if allow_same_origin_frame:
            sec_csp += "; frame-src 'self';"
        cookies = [cookie] if isinstance(cookie, str) else cookie or ()
        if code == 200 and etag and self.command in ('GET', 'HEAD') and _etag_matches(etag, self.headers.get('If-None-Match')):
            self.send_response(304)
            for k, v in {
                'ETag': etag,
                'Cache-Control': cache,
                'Vary': 'Accept-Encoding',
                'X-Content-Type-Options': 'nosniff',
                'Referrer-Policy': 'no-referrer',
                'Content-Security-Policy': sec_csp,
            }.items():
                self.send_header(k, v)
            for item in cookies:
                self.send_header('Set-Cookie', item)
            self.end_headers()
            return
        encoding=None
        if len(body)>1400 and kind.startswith('application/json') and 'gzip' in (self.headers.get('Accept-Encoding') or '').lower():
            # Large observation payloads (1-minute latency, routes) compress ~8-10x;
            # without this slow cross-border links truncated multi-MB JSON mid-stream.
            body=precompressed_gzip if precompressed_gzip is not None else gzip.compress(body,compresslevel=5)
            encoding='gzip'
        self.send_response(code)
        for k,v in {'Content-Type':kind,'Content-Length':str(len(body)),'Cache-Control':cache,'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer','Content-Security-Policy':sec_csp}.items():
            self.send_header(k,v)
        if etag:
            self.send_header('ETag', etag)
        if encoding:
            self.send_header('Content-Encoding',encoding)
            self.send_header('Vary','Accept-Encoding')
        elif etag:
            self.send_header('Vary','Accept-Encoding')
        for item in cookies:
            self.send_header('Set-Cookie', item)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)
    def reply(self, code, payload, cookie=None):
        self.send_blob(code,json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode(), 'application/json; charset=utf-8',cookie)
    def send_file_download(self, file_path: Path, download_name: str, media_type: str) -> None:
        safe_name = re.sub(r'[^A-Za-z0-9._-]', '_', download_name)[:120] or 'download.bin'
        size = file_path.stat().st_size
        self.send_response(200)
        for k, v in {
            'Content-Type': media_type,
            'Content-Length': str(size),
            'Content-Disposition': f'attachment; filename="{safe_name}"',
            'Cache-Control': 'no-store',
            'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'no-referrer',
            'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        }.items():
            self.send_header(k, v)
        self.end_headers()
        with file_path.open('rb') as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
    def body(self, max_size=8192):
        lengths=self.headers.get_all('Content-Length',[])
        if self.headers.get('Transfer-Encoding') or len(lengths)!=1 or not re.fullmatch(r'[0-9]{1,6}',lengths[0]):
            raise Problem(400,'请求长度无效')
        size=int(lengths[0])
        if size<1 or size>max_size: raise Problem(413,'请求体超出限额')
        if self.headers.get_content_type()!='application/json': raise Problem(415,'需要 JSON 请求')
        try:
            data=json.loads(self.rfile.read(size).decode('utf-8'))
        except (ValueError,RecursionError):
            raise Problem(400,'无效 JSON')
        if not isinstance(data,dict): raise Problem(400,'需要 JSON 对象')
        return data
    def bearer(self):
        headers=self.headers.get_all('Authorization',[])
        if len(headers)!=1 or not headers[0].startswith('Bearer '): raise Problem(401,'凭据缺失或无效')
        value=headers[0][7:]
        if not TOKEN_RE.fullmatch(value): raise Problem(401,'凭据缺失或无效')
        return digest(value)
    def client_ip(self) -> str:
        """Determine client IP, trusting reverse-proxy headers only from loopback."""
        peer = self.client_address[0] if self.client_address else ''
        try:
            is_loop = ipaddress.ip_address(peer).is_loopback
        except ValueError:
            is_loop = peer in ('127.0.0.1', '::1')
        if is_loop:
            for hdr in ('X-Real-IP', 'X-Forwarded-For'):
                raw = (self.headers.get(hdr) or '').split(',')[0].strip()
                if raw:
                    try:
                        ipaddress.ip_address(raw)
                        return raw
                    except ValueError:
                        pass
        return peer or 'unknown'
    def _check_login_rate(self, ip: str) -> None:
        now_m = time.monotonic()
        with self.server.live_lock:
            hist = [ts for ts in self.server.login_failures.get(ip, []) if now_m - ts < LOGIN_RATE_WINDOW]
            self.server.login_failures[ip] = hist
            if len(hist) >= LOGIN_RATE_MAX_ATTEMPTS:
                wait_sec = max(1, int(LOGIN_RATE_WINDOW - (now_m - hist[0])))
                raise Problem(429, f'尝试次数过多，请 {wait_sec} 秒后再试')
            g_hist = [ts for ts in self.server.global_login_failures if now_m - ts < LOGIN_GLOBAL_WINDOW]
            self.server.global_login_failures = g_hist
            if len(g_hist) >= LOGIN_GLOBAL_MAX_ATTEMPTS:
                wait_sec = max(1, int(min(60, LOGIN_GLOBAL_WINDOW - (now_m - g_hist[0]))))
                raise Problem(429, f'系统登录保护已触发，请 {wait_sec} 秒后再试')
    def _record_login_failure(self, ip: str, username: str = '') -> None:
        now_m = time.monotonic()
        should_alert = False
        with self.server.live_lock:
            hist = [ts for ts in self.server.login_failures.get(ip, []) if now_m - ts < LOGIN_RATE_WINDOW]
            hist.append(now_m)
            self.server.login_failures[ip] = hist
            ip_cnt = len(hist)
            if len(self.server.login_failures) > 512:
                stale = [k for k, v in self.server.login_failures.items() if not v or now_m - v[-1] >= LOGIN_RATE_WINDOW]
                for k in stale:
                    self.server.login_failures.pop(k, None)
            g_hist = [ts for ts in self.server.global_login_failures if now_m - ts < LOGIN_GLOBAL_WINDOW]
            g_hist.append(now_m)
            self.server.global_login_failures = g_hist
            g_cnt = len(g_hist)
            if (ip_cnt >= LOGIN_ALERT_IP_ATTEMPTS or g_cnt >= LOGIN_ALERT_GLOBAL_ATTEMPTS) and (
                self.server.last_login_alert_at == 0.0 or now_m - self.server.last_login_alert_at >= LOGIN_ALERT_COOLDOWN
            ):
                self.server.last_login_alert_at = now_m
                should_alert = True
        safe_user = (username or '').strip()[:32]
        if ip_cnt in (1, LOGIN_ALERT_IP_ATTEMPTS, LOGIN_RATE_MAX_ATTEMPTS):
            try:
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    audit(
                        c,
                        'login_failed',
                        target_name=safe_user or 'admin',
                        detail=f'来源 IP {ip} · 近 5 分钟失败 {ip_cnt} 次',
                    )
            except sqlite3.Error:
                pass
        if should_alert:
            self.server.alert_dispatcher.enqueue(
                event_type='admin_login_bruteforce',
                rule_key='',
                node_id=None,
                node_name='',
                title='⚠️ 管理后台连续登录失败告警',
                lines=[
                    f'来源地址：{ip}',
                    f'尝试账号：{safe_user or "未填写"}',
                    f'失败统计：该 IP 近 5 分钟连续失败 {ip_cnt} 次（全局累计 {g_cnt} 次）',
                    '系统已自动启用限流防爆破保护。若非本人操作，请检查管理端口访问情况。',
                ],
                extra={'ip': ip, 'ip_failures': ip_cnt, 'global_failures': g_cnt},
            )
    def _clear_login_failures(self, ip: str) -> None:
        with self.server.live_lock:
            self.server.login_failures.pop(ip, None)
    def _account_summary(self, c: sqlite3.Connection) -> dict:
        row = c.execute(
            'SELECT username,display_name,must_change_password,created_at,updated_at,last_login_at,last_login_ip '
            'FROM admin_accounts WHERE id=1'
        ).fetchone()
        now = int(time.time())
        active_sessions = c.execute('SELECT count(*) FROM admin_sessions WHERE expires>?', (now,)).fetchone()[0]
        if not row:
            return {'username': 'admin', 'display_name': '管理员', 'must_change_password': False, 'active_sessions': active_sessions}
        return {
            'username': row['username'],
            'display_name': row['display_name'] or '管理员',
            'must_change_password': bool(row['must_change_password']),
            'created_at': row['created_at'],
            'updated_at': row['updated_at'],
            'last_login_at': row['last_login_at'],
            'last_login_ip': row['last_login_ip'] or '',
            'active_sessions': active_sessions,
        }
    def _list_sessions(self, c: sqlite3.Connection, current_hash: str | None) -> list[dict]:
        now = int(time.time())
        rows = c.execute(
            'SELECT hash,expires,created_at,ip,user_agent FROM admin_sessions WHERE expires>? ORDER BY created_at DESC, expires DESC',
            (now,),
        ).fetchall()
        out = []
        for idx, r in enumerate(rows, 1):
            out.append({
                'id': idx,
                'is_current': bool(current_hash and hmac.compare_digest(r['hash'], current_hash)),
                'created_at': r['created_at'] or max(0, r['expires'] - SESSION_SECONDS),
                'expires_at': r['expires'],
                'ip': r['ip'] or '—',
                'device': summarize_user_agent(r['user_agent'] or ''),
            })
        return out
    def admin_auth(self):
        if self.headers.get('Authorization'):
            if not self.server.admin_digest or not hmac.compare_digest(self.bearer(), self.server.admin_digest):
                raise Problem(401,'凭据无效，请使用账号密码登录')
            return
        if self.command!='GET': self.check_origin()
        token=self.session_hash()
        with self.server.connection() as c:
            if not token or not c.execute('SELECT 1 FROM admin_sessions WHERE hash=? AND expires>?',(token,int(time.time()))).fetchone():
                raise Problem(401,'会话无效，请重新登录')
    def check_origin(self):
        if self.headers.get_all('Origin') != [self.server.admin_url]: raise Problem(403,'请通过管理台地址操作后台')
    def session_hash(self):
        c=SimpleCookie()
        try: c.load(self.headers.get('Cookie',''))
        except CookieError: return None
        v=c.get('hop_admin')
        return digest(v.value) if v and TOKEN_RE.fullmatch(v.value) else None
    def session_cookie(self, token='', age=0):
        secure='; Secure' if self.server.admin_url.startswith('https://') else ''
        return f'hop_admin={token}; Path=/api/admin/; Max-Age={age}; HttpOnly; SameSite=Strict{secure}'

    def forwarder_session_cookie(self, token: str = '', age: int = 0) -> str:
        """Scope the HttpOnly panel session to both /fl/ and admin logout."""
        secure = '; Secure' if self.app.admin_url.startswith('https://') else ''
        return f'hop_forwarder_session={token}; Path=/; Max-Age={int(age) if token else 0}; HttpOnly; SameSite=Strict{secure}'

    def forwarder_cookie_token(self) -> str:
        """Read a single URL-safe session token from the current request."""
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get('Cookie', ''))
        except CookieError:
            return ''
        item = cookies.get('hop_forwarder_session')
        return item.value if item and re.fullmatch(r'[A-Za-z0-9_-]{1,256}', item.value) else ''

    def _issue_forwarder_session(
        self,
        fallback_username: str = 'admin',
        fallback_password: str | None = None,
    ) -> tuple[dict, str]:
        """Validate bridge output before using any of it in an HTTP header."""
        sso = self.app.forwarder_bridge.issue_sso(
            fallback_username=fallback_username,
            fallback_password=fallback_password,
        )
        token = sso.get('token')
        age = sso.get('max_age') or SESSION_SECONDS
        if (not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,256}', token)
                or type(age) is not int or age <= 0):
            raise ForwarderBridgeError(502, '转发服务会话格式错误')
        return sso, self.forwarder_session_cookie(token, age)

    def forwarder_sso(self) -> None:
        """Refresh only the embedded session, keeping the token out of JSON."""
        if not self.app.forwarder_bridge.enabled:
            return self.reply(200, {'ok': False, 'enabled': False})
        uname = 'admin'
        with self.server.connection() as c:
            row = c.execute('SELECT username FROM admin_accounts WHERE id=1').fetchone()
            if row and row['username']:
                uname = row['username']
        try:
            sso, cookie = self._issue_forwarder_session(fallback_username=uname)
        except ForwarderBridgeError as exc:
            return self.reply(200, {'ok': False, 'enabled': True, 'error': str(exc)})
        return self.reply(200, {'ok': True, 'enabled': True, 'username': sso.get('username', ''),
                                'expires_at': sso.get('expires_at')}, cookie)

    def _resolve_admin_targets(self, body: object) -> None:
        """Resolve landing target hosts against all Hop nodes (including unlinked) and cached GeoIP."""
        if not isinstance(body, dict) or not isinstance(body.get('hosts'), list):
            raise Problem(400, 'hosts 须为数组')
        raw_hosts = [h for h in body['hosts'][:64] if isinstance(h, str) and h.strip()]
        if not raw_hosts:
            return self.reply(200, {'ok': True, 'targets': {}})

        local_map: dict[str, dict[str, object]] = {}
        with self.server.connection() as c:
            nrows = c.execute(
                'SELECT id, name, location, group_name, geo_json, public_ipv4, public_ipv6 FROM nodes'
            ).fetchall()
            links = (
                {int(r['forwarder_node_id']): int(r['monitor_node_id'])
                 for r in c.execute('SELECT monitor_node_id, forwarder_node_id FROM forwarder_node_links').fetchall()}
                if self.app.forwarder_bridge.enabled else {}
            )

        by_nid: dict[int, dict[str, object]] = {}
        for r in nrows:
            cc = ''
            if r['geo_json']:
                try:
                    cc = str((json.loads(r['geo_json']) or {}).get('country_code') or '').strip().upper()
                except (ValueError, TypeError):
                    cc = ''
            if not re.fullmatch(r'[A-Z]{2}', cc):
                for txt_cand in (r['location'] or '', r['name'] or ''):
                    m = re.search(r'(?<![A-Za-z])(HK|TW|JP|SG|US|KR|DE|GB|FR|NL|CN|MO|AU|CA|ES|AT)(?![A-Za-z])', str(txt_cand).upper())
                    if m:
                        cc = m.group(1)
                        break
                    else:
                        cc = ''
            meta: dict[str, object] = {'country_code': cc, 'node_id': int(r['id']), 'node_name': str(r['name'] or '')}
            by_nid[int(r['id'])] = meta
            for addr_val in (r['public_ipv4'], r['public_ipv6']):
                k = _canonical_target_host(addr_val)
                if k and k not in local_map:
                    local_map[k] = meta

        if links and self.app.forwarder_bridge.enabled:
            try:
                snap = self.app.forwarder_bridge.list_nodes()
                fnodes = snap.get('nodes') if isinstance(snap, dict) else []
            except ForwarderBridgeError:
                fnodes = []
            for fn in (fnodes or ()):
                if not isinstance(fn, dict):
                    continue
                fid = fn.get('id')
                p_nid = links.get(int(fid)) if isinstance(fid, int) else None
                meta_hit = by_nid.get(p_nid) if p_nid is not None else None
                if not meta_hit:
                    continue
                for fk in ('host', 'ipv6_entry', 'ipv6_address'):
                    k = _canonical_target_host(fn.get(fk))
                    if k and k not in local_map:
                        local_map[k] = meta_hit

        now = time.time()
        out: dict[str, dict[str, object]] = {}
        to_lookup: list[str] = []
        req_pairs: list[tuple[str, str]] = []
        for rh in raw_hosts:
            orig_k = rh.strip().lower()
            canon_k = _canonical_target_host(rh)
            if not canon_k:
                continue
            req_pairs.append((orig_k, canon_k))
            if canon_k in local_map:
                out[orig_k] = local_map[canon_k]
                out[canon_k] = local_map[canon_k]
                continue
            with self.app.live_lock:
                cached = self.app.target_geo_cache.get(canon_k)
            if cached is not None:
                c_cc, c_at = cached
                ttl = 7 * 86400.0 if c_cc else 600.0
                if now - c_at < ttl:
                    if c_cc:
                        out[orig_k] = {'country_code': c_cc}
                        out[canon_k] = {'country_code': c_cc}
                    continue
            if canon_k not in to_lookup:
                to_lookup.append(canon_k)

        if to_lookup:
            def _lookup_host(ck: str) -> tuple[str, str]:
                ip_s = _resolve_global_target_ip(ck)
                if not ip_s:
                    return ck, ''
                try:
                    res_cc = str(self.app.geo_lookup_fn(ip_s) or '').strip().upper()
                except Exception:
                    res_cc = ''
                return ck, (res_cc if re.fullmatch(r'[A-Z]{2}', res_cc) else '')

            with ThreadPoolExecutor(max_workers=min(4, len(to_lookup))) as pool:
                fetched = list(pool.map(_lookup_host, to_lookup))

            fetched_map: dict[str, str] = {}
            with self.app.live_lock:
                if len(self.app.target_geo_cache) > 1024:
                    oldest = sorted(self.app.target_geo_cache.items(), key=lambda kv: kv[1][1])[:128]
                    for ok, _ in oldest:
                        self.app.target_geo_cache.pop(ok, None)
                for ck, c_cc in fetched:
                    self.app.target_geo_cache[ck] = (c_cc, now)
                    fetched_map[ck] = c_cc

            for orig_k, canon_k in req_pairs:
                c_cc = fetched_map.get(canon_k, '')
                if c_cc and orig_k not in out:
                    out[orig_k] = {'country_code': c_cc}
                    out[canon_k] = {'country_code': c_cc}

        return self.reply(200, {'ok': True, 'targets': out})

    def _rotate_session(self, c: sqlite3.Connection, now: int, *, clear_all: bool = False) -> str:
        token = secret()
        ip = self.client_ip()
        ua = (self.headers.get('User-Agent') or '')[:240]
        if clear_all:
            c.execute('DELETE FROM admin_sessions')
        else:
            c.execute('DELETE FROM admin_sessions WHERE expires<=? OR hash=?', (now, self.session_hash()))
        c.execute(
            'INSERT INTO admin_sessions(hash,expires,created_at,ip,user_agent) VALUES (?,?,?,?,?)',
            (digest(token), now + SESSION_SECONDS, now, ip, ua),
        )
        c.execute('DELETE FROM admin_sessions WHERE rowid NOT IN (SELECT rowid FROM admin_sessions ORDER BY rowid DESC LIMIT 64)')
        return token
    def sessions(self,path):
        if self.command=='POST' and path=='/api/admin/session':
            self.check_origin()
            ip = self.client_ip()
            self._check_login_rate(ip)
            payload = self.body()
            raw_user = payload.get('username')
            raw_pass = payload.get('password')
            if not isinstance(raw_user, str) or not isinstance(raw_pass, str):
                self._record_login_failure(ip)
                raise Problem(401, '请输入账号和密码')
            uname = raw_user.strip()
            now = int(time.time())
            with self.server.connection() as c:
                row = c.execute('SELECT username,password_hash FROM admin_accounts WHERE id=1').fetchone()
                matched = False
                if row and hmac.compare_digest(uname, row['username']):
                    matched = verify_password(raw_pass, row['password_hash'])
                else:
                    verify_password(raw_pass, DUMMY_PASSWORD_HASH)
                if not matched:
                    self._record_login_failure(ip, uname)
                    raise Problem(401, '账号或密码错误')
                self._clear_login_failures(ip)
                c.execute('BEGIN IMMEDIATE')
                token = self._rotate_session(c, now, clear_all=False)
                c.execute('UPDATE admin_accounts SET last_login_at=?, last_login_ip=? WHERE id=1', (now, ip))
                audit(c, 'login', target_name=row['username'], detail=f'来源 IP {ip}')
                summary = self._account_summary(c)
            cookies = [self.session_cookie(token, SESSION_SECONDS)]
            result = {'ok': True, 'account': summary}
            if self.app.forwarder_bridge.enabled:
                result['forwarder_enabled'] = True
                try:
                    cookies.append(self._issue_forwarder_session(uname, raw_pass)[1])
                except ForwarderBridgeError as exc:
                    logging.warning('forwarder login unavailable (HTTP %s)', exc.status)
            return self.reply(200, result, cookies)
        if self.command=='GET' and path=='/api/admin/session':
            self.admin_auth()
            with self.server.connection() as c:
                summary = self._account_summary(c)
            return self.reply(200, {'ok': True, 'account': summary, 'forwarder_enabled': self.app.forwarder_bridge.enabled})
        if self.command=='POST' and path=='/api/admin/session/logout':
            self.check_origin(); self.body(); token=self.session_hash()
            with self.server.connection() as c:
                if token and c.execute('DELETE FROM admin_sessions WHERE hash=?',(token,)).rowcount: audit(c,'logout')
            cookies = [self.session_cookie()]
            if self.app.forwarder_bridge.enabled:
                cookies.append(self.forwarder_session_cookie())
                forwarder_tok = self.forwarder_cookie_token()
                if forwarder_tok:
                    try:
                        self.app.forwarder_bridge.revoke_sso(forwarder_tok)
                    except ForwarderBridgeError as exc:
                        logging.warning('forwarder logout unavailable (HTTP %s)', exc.status)
            return self.reply(200, {'ok': True}, cookies)
        raise Problem(404,'页面或接口不存在')
    def compare_latency(self):
        try:
            args = parse_qs(urlsplit(self.path).query, keep_blank_values=True, max_num_fields=8)
        except ValueError:
            raise Problem(400, '观测参数过多')
        if any(len(values) != 1 for values in args.values()):
            raise Problem(400, '观测参数重复')
        region = args.get('region', [''])[0]
        family = args.get('family', ['ipv4'])[0]
        req_range = args.get('range', ['24h'])[0]
        if region not in CN_PROVINCES:
            raise Problem(400, '不支持的观测省份')
        if family not in ('ipv4', 'ipv6'):
            raise Problem(400, '地址族仅支持 ipv4 或 ipv6')
        if req_range not in RANGE_WINDOWS:
            raise Problem(400, '观测范围无效')
        parts = args.get('nodes', [''])[0].split(',')
        if not all(re.fullmatch(r'[1-9][0-9]{0,14}', part) for part in parts):
            raise Problem(400, '节点 ID 必须为正整数')
        requested = list(dict.fromkeys(map(int, parts)))
        if len(requested) > 5:
            raise Problem(400, '最多选择 5 个节点')

        cache = self.server.compare_latency_cache
        with self.server.connection() as c:
            # Check publication before every cache lookup, including hits.
            placeholders = ','.join('?' for _ in requested)
            published = {r['id'] for r in c.execute(
                f'SELECT id FROM nodes WHERE published=1 AND id IN ({placeholders})', requested,
            )}
            node_ids = [nid for nid in requested if nid in published]
            key = (tuple(node_ids), region, req_range, family)
            with self.server.live_lock:
                version = self.server.obs_version
                hit = cache.get(key)
            if hit and time.monotonic() < hit[0]:
                return self.send_blob(200, hit[1], 'application/json; charset=utf-8',
                                      precompressed_gzip=hit[2], etag=hit[3])
            detail = build_compare_latency(c, node_ids, region, req_range, family)
        raw = json.dumps(detail, ensure_ascii=False, separators=(',', ':')).encode()
        gz = gzip.compress(raw, compresslevel=5) if len(raw) > 1400 else None
        etag = _weak_etag(raw)
        with self.server.live_lock:
            # A sample may have arrived while the query was running.
            if version == self.server.obs_version:
                if len(cache) >= 128 and key not in cache:
                    cache.pop(next(iter(cache)))
                cache[key] = (time.monotonic() + 5, raw, gz, etag)
        return self.send_blob(200, raw, 'application/json; charset=utf-8', precompressed_gzip=gz, etag=etag)

    def _forwarder_ticket(self, name: str, cfg: dict, *, auto: bool = True) -> dict:
        bridge = self.app.forwarder_bridge
        issue = bridge.create_auto_enroll_ticket if auto else bridge.create_enroll_ticket
        try:
            ticket = issue({'name': name, **cfg})
        except ForwarderBridgeError as exc:
            if exc.status in (400, 409):
                reason = ('该机器名称已在转发服务中使用' if 'already exists' in exc.message
                          else f'转发接入参数无效：{exc.message}')
                raise Problem(exc.status, reason) from exc
            raise
        command, token = ticket.get('command'), ticket.get('token')
        if (not isinstance(command, str) or not command.strip() or len(command.splitlines()) != 1
                or not isinstance(token, str) or not token.strip()):
            raise Problem(502, '转发服务未返回有效的安装票据')
        return ticket

    @staticmethod
    def _unlinked_node(c: sqlite3.Connection, nid: int) -> sqlite3.Row:
        row = c.execute(
            'SELECT name,public_ipv4,public_ipv6,agent_hash,last_seen,agent_version FROM nodes WHERE id=?',
            (nid,),
        ).fetchone()
        if row is None:
            raise Problem(404, '机器不存在')
        if c.execute('SELECT 1 FROM forwarder_node_links WHERE monitor_node_id=?', (nid,)).fetchone():
            raise Problem(409, '该机器已接入转发服务')
        return row

    def _forwarder_attach(self, nid: int, body: dict) -> None:
        """Issue a forwarding ticket and auto-dispatch to the online Hop Agent when available."""
        with self.app.connection() as c:
            row = self._unlinked_node(c, nid)
        config = body.get('forwarder_config') or {}
        if not isinstance(config, dict):
            raise Problem(400, '转发配置格式错误')
        if config.get('host') in (None, ''):
            config = {**config, 'host': row['public_ipv4'] or row['public_ipv6'] or ''}
        cfg = validate_forwarder_enroll_config(config, allow_auto=True)
        ticket = self._forwarder_ticket(text(body, 'name', 100) or row['name'], cfg)
        now = int(time.time())
        with self.app.forwarder_link_lock, self.app.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row = self._unlinked_node(c, nid)
            c.execute('DELETE FROM forwarder_pending_tickets WHERE monitor_node_id=?', (nid,))
            c.execute('INSERT INTO forwarder_pending_tickets(ticket_key,forwarder_token,monitor_node_id,created_at) '
                      'VALUES (?,?,?,?)', (f"attach:{nid}:{ticket['token'][:16]}", ticket['token'], nid, now))
        auto_agent = body.get('auto_agent', True) is not False
        agent_online = bool(
            row['agent_hash'] and row['last_seen'] is not None and (now - int(row['last_seen'])) < ONLINE_SECONDS
        )
        auto_dispatched = False
        upgrading_agent = False
        panel_url = (self.app.forwarder_bridge.public_url or '').strip().rstrip('/')
        if auto_agent and agent_online and panel_url:
            rep_ver = row['agent_version'] or ''
            is_https = self.app.public_url.startswith('https://')
            needs_ota = bool(
                is_https
                and self.app.latest_agent_version
                and (not rep_ver or _parse_semver(rep_ver) < (2, 13, 0))
            )
            with self.app.live_lock:
                if needs_ota:
                    bump_node_trigger(self.app.agent_upgrade_triggers, nid, now)
                    upgrading_agent = True
                trig_ts = max(now, int((self.app.forward_enroll_tasks.get(nid) or {}).get('trigger_at', 0)) + 1)
                self.app.forward_enroll_tasks[nid] = {
                    'panel_url': panel_url,
                    'token': ticket['token'],
                    'trigger_at': trig_ts,
                    'expires_at': now + 900,
                    'status': 'queued',
                    'detail': '',
                    'upgrading_agent': upgrading_agent,
                }
                auto_dispatched = True
            self.app.settings_changed()
        return self.reply(200, {
            'ok': True,
            'forwarder_ticket': ticket,
            'command': ticket['command'],
            'agent_online': agent_online,
            'auto_dispatched': auto_dispatched,
            'upgrading_agent': upgrading_agent,
        })

    def _forwarder_ssh_deploy(self, body: dict) -> None:
        """Join the SSH result to the exact probe callback, never to a hostname or IP."""
        bridge = self.app.forwarder_bridge
        nid = body.get('node_id')
        cfg = body.get('forwarder_config', body)
        attach = 'node_id' in body
        preset = {} if attach else enrollment_preset(body)
        if attach:
            if type(nid) is not int or not 0 < nid < 2**63:
                raise Problem(400, '机器编号无效')
            with self.app.connection() as c:
                row = self._unlinked_node(c, nid)
            name = row['name']
            if isinstance(cfg, dict) and cfg.get('host') in (None, ''):
                cfg = {**cfg, 'host': row['public_ipv4'] or row['public_ipv6'] or ''}
        else:
            name = preset['name']
        ssh = validate_forwarder_node_update(cfg)
        if not ssh['secret'].strip():
            raise Problem(400, '请填写 SSH 密码或私钥')
        now = int(time.time())
        token = secret()
        key = digest(token)
        with self.app.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if nid is not None:
                self._unlinked_node(c, nid)
                if c.execute('SELECT 1 FROM forwarder_ssh_deployments WHERE monitor_node_id=?', (nid,)).fetchone():
                    raise Problem(409, '该机器正在部署转发')
            else:
                store_enrollment(c, token, now, now + REGISTER_SECONDS, bool(body.get('auto_publish', True)), preset)
            c.execute('INSERT INTO forwarder_ssh_deployments(ticket_key,monitor_node_id,created_at) VALUES (?,?,?)',
                      (key, nid, now))
        try:
            res = bridge.create_node_ssh({
                'name': name or ssh['host'], **ssh, 'install_agent': bool(body.get('install_agent', True)),
                'monitor_command': '' if attach else build_monitor_install_shell(self.app.public_url, token),
            })
            node = res.get('node')
            if not isinstance(node, dict):
                raise ForwarderBridgeError(502, '转发服务未返回机器资料')
            fid = node.get('id')
            if type(fid) is not int or not 0 < fid < 2**63:
                raise ForwarderBridgeError(502, '转发服务未返回有效的机器编号')
        except ForwarderBridgeError as exc:
            with self.app.connection() as c:
                c.execute('DELETE FROM forwarder_ssh_deployments WHERE ticket_key=?', (key,))
                c.execute('DELETE FROM quick_enrollments WHERE hash=?', (key,))
            raise Problem(exc.status if exc.status in (400, 404, 409) else 502,
                          'SSH 部署失败：' + str(exc).replace(ssh['secret'], '[已隐藏]')) from exc

        with self.app.forwarder_link_lock, self.app.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            pending = c.execute('SELECT monitor_node_id FROM forwarder_ssh_deployments WHERE ticket_key=?', (key,)).fetchone()
            if not pending:
                raise Problem(409, '部署期间机器已删除或绑定已改变，请刷新机器列表')
            nid = pending[0]
            if nid is not None:
                self._unlinked_node(c, nid)
                link_forwarder_node(c, nid, fid)
                name = c.execute('SELECT name FROM nodes WHERE id=?', (nid,)).fetchone()[0]
            else:
                c.execute('UPDATE forwarder_ssh_deployments SET forwarder_node_id=? WHERE ticket_key=?', (fid, key))
                probe = res.get('probe')
                facts = probe.get('facts') if isinstance(probe, dict) else None
                if not name and isinstance(facts, dict) and isinstance(facts.get('Hostname'), str):
                    name = facts['Hostname'].strip()[:100]
            audit(c, 'forwarder_ssh_attach' if attach else 'forwarder_ssh_deploy', nid, target_name=name or ssh['host'])
        if not attach and name and name != node.get('name', preset['name'] or ssh['host']):
            self._sync_forwarder_name(fid, name)
        result = {'ok': True, 'node_id': nid, 'forwarder_node': forwarder_admin_data(node)}
        if not attach:
            result['monitor_installed'] = bool(nid or res.get('monitor_installed'))
            if not result['monitor_installed']:
                result['forwarder_warning'] = '转发已部署，探针尚未安装成功，请检查机器状态。'
        self.app.node_changed(nid)
        return self.reply(200, result)

    def _forwarder_maintenance(self, nid: int, action: str) -> None:
        with self.app.connection() as c:
            link = c.execute('SELECT forwarder_node_id FROM forwarder_node_links WHERE monitor_node_id=?', (nid,)).fetchone()
        if not link:
            raise Problem(404, '该机器尚未开启转发')
        bridge = self.app.forwarder_bridge
        if action == 'probe':
            result = bridge.probe_node(link[0])
        else:
            result = {'realm': bridge.install_realm(link[0]), 'agent': bridge.install_agent(link[0])}
        with self.app.connection() as c:
            audit(c, 'forwarder_' + action, nid)
        return self.reply(200, {'ok': True, **forwarder_admin_data(result)})

    def _forwarder_notifications(self, method: str, path: str) -> None:
        bridge = self.app.forwarder_bridge
        if method == 'GET' and path == 'audit':
            return self.reply(200, {'entries': [forwarder_admin_data(entry) for entry in bridge.list_audit(200)]})
        if method == 'POST' and path == 'alerts/test':
            bridge.test_alert()
            return self.reply(200, {'ok': True})
        if method == 'POST' and path == 'alerts':
            result = bridge.save_alerts(self.body(65536))
            action = 'forwarder_alert_config_save'
        elif (method, path) in (('GET', 'alerts'), ('POST', 'alerts/sync-telegram')):
            with self.app.connection() as c:
                tg = load_alert_config(c)['telegram']
            if not isinstance(tg, dict):
                raise Problem(500, '告警配置读取失败，请在「系统设置」重新保存一次')
            token, chat = tg['bot_token'], tg['chat_id']
            ready = bool(TG_TOKEN_RE.fullmatch(token) and re.fullmatch(r'-?[0-9]{1,19}', chat)
                         and 0 < abs(int(chat)) < 2**63)
            if method == 'GET':
                return self.reply(200, {**forwarder_admin_data(bridge.get_alerts()),
                                        'monitor_telegram_ready': ready, 'monitor_chat_id': chat})
            if not ready:
                raise Problem(400, '请先在上方探针被动告警中保存 Bot Token 与纯数字 Chat ID')
            result = bridge.sync_telegram(token, int(chat))
            action = 'forwarder_telegram_sync'
        else:
            raise Problem(404, '页面或接口不存在')
        with self.app.connection() as c:
            audit(c, action)
        return self.reply(200, forwarder_admin_data(result))

    def _forwarder_pending(self) -> tuple[list, list]:
        """Look up tickets before taking either the link lock or a SQLite write lock."""
        with self.app.connection() as c:
            pending = c.execute('SELECT ticket_key,forwarder_token,monitor_node_id FROM forwarder_pending_tickets '
                                'WHERE created_at>=? AND monitor_node_id IS NOT NULL AND monitor_node_id '
                                'NOT IN (SELECT monitor_node_id FROM forwarder_node_links)',
                                (int(time.time()) - 86400,)).fetchall()
        used, expired = [], []
        for key, token, nid in pending:
            try:
                status = self.app.forwarder_bridge.get_enroll_ticket(token)
            except ForwarderBridgeError:
                # A transient failure must not release this node to IP-based matching.
                continue
            fid = status.get('node_id')
            if status.get('used') is True and type(fid) is int and 0 < fid < 2**63:
                used.append((key, token, nid, fid))
            elif status.get('expired') is True:
                expired.append((key, token))
        return used, expired

    def _sync_forwarder_name(self, fid: int, name: str) -> None:
        try:
            self.app.forwarder_bridge.rename_node(fid, name)
        except ForwarderBridgeError as exc:
            logging.warning('forwarder name sync failed for node %s (HTTP %s)', fid, exc.status)

    def _forwarder_inventory(self, *, manual: bool = False, pairs: list[tuple[int, int]] | None = None,
                        import_unlinked: bool = False) -> tuple[dict, dict[int, int], list[int]]:
        """Fetch before opening a write transaction and serialize link changes with deletes."""
        bridge = self.app.forwarder_bridge
        if not bridge.enabled:
            return {'online': False, 'nodes': [], 'public_url': ''}, {}, []
        imported, renames = [], []
        used, expired = self._forwarder_pending()
        with self.app.forwarder_link_lock:
            fb = bridge.list_nodes(force_refresh=manual or bool(used))
            if manual and not fb['online']:
                raise Problem(502, '转发服务暂不可用，无法同步机器')
            with self.app.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                cutoff = int(time.time()) - 86400
                c.execute('DELETE FROM forwarder_pending_tickets WHERE created_at<?', (cutoff,))
                c.execute('DELETE FROM forwarder_ssh_deployments WHERE created_at<?', (cutoff,))
                c.executemany('DELETE FROM forwarder_pending_tickets WHERE ticket_key=? AND forwarder_token=?', expired)
                try:
                    links = reconcile_forwarder_links(c, fb['nodes'], explicit_pairs=pairs, online=fb['online'])
                except ValueError as exc:
                    raise Problem(400, str(exc)) from exc

                # A consumed ticket can precede publication in /nodes. Apply it after
                # snapshot pruning so it wins over IP guesses even in that interval.
                names = {n['id']: n['name'] for n in fb['nodes']}
                manual_ids = {fid for _, fid in pairs or []}
                for key, token, nid, fid in used:
                    if nid in links or fid in manual_ids:
                        continue
                    # Recheck the token in case a refresh replaced it during the lookup.
                    row = c.execute('SELECT name FROM nodes JOIN forwarder_pending_tickets ON nodes.id=monitor_node_id '
                                    'WHERE ticket_key=? AND forwarder_token=? AND nodes.id=?', (key, token, nid)).fetchone()
                    if not row:
                        continue
                    link_forwarder_node(c, nid, fid)
                    if fid in names and names[fid] != row[0]:
                        renames.append((fid, row[0]))
                if used:
                    links = dict(c.execute('SELECT monitor_node_id,forwarder_node_id FROM forwarder_node_links'))
                if import_unlinked:
                    linked = set(links.values())
                    linked.update(row[0] for row in c.execute('SELECT forwarder_node_id FROM forwarder_ssh_deployments'))
                    for node in fb['nodes']:
                        if node['id'] in linked:
                            continue
                        nid = create_forwarder_asset(c, {'name': text(node, 'name', 100, True)})
                        c.execute('INSERT INTO forwarder_node_links(monitor_node_id,forwarder_node_id,linked_at) '
                                  'VALUES (?,?,?)', (nid, node['id'], int(time.time())))
                        links[nid] = node['id']
                        imported.append(nid)
                if manual:
                    audit(c, 'forwarder_reconcile', detail=f'显式绑定 {len(pairs or [])} 台，导入 {len(imported)} 台')
        if any(fid not in names for _, _, _, fid in used):
            # A cached pre-registration snapshot would immediately prune the new link.
            bridge.invalidate_cache()
        for fid, name in renames:
            self._sync_forwarder_name(fid, name)
        return fb, links, imported

    def _forwarder_reconcile(self, body: dict) -> None:
        """Apply administrator pairings atomically, then optionally import leftover machines."""
        raw = body.get('explicit_pairs', [])
        do_import = body.get('import_unlinked', False)
        if not isinstance(raw, list) or type(do_import) is not bool:
            raise Problem(400, '机器对齐参数格式错误')
        pairs = []
        for item in raw:
            if not isinstance(item, dict) or any(type(item.get(key)) is not int or item[key] <= 0
                                                 for key in ('monitor_node_id', 'forwarder_node_id')):
                raise Problem(400, '请指定有效的探针和转发机器编号')
            pairs.append((item['monitor_node_id'], item['forwarder_node_id']))
        _, links, imported = self._forwarder_inventory(manual=True, pairs=pairs, import_unlinked=do_import)
        self.app.node_changed()
        return self.reply(200, {'ok': True, 'linked': len(links), 'imported': len(imported),
                                'imported_node_ids': imported})

    def _forwarder_link(self, nid: int, body: dict) -> None:
        """Bind explicitly or remember the rejected pair across automatic refreshes."""
        fid = body.get('forwarder_node_id', False)
        if fid is None:
            with self.app.forwarder_link_lock, self.app.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                if not c.execute('SELECT 1 FROM nodes WHERE id=?', (nid,)).fetchone():
                    raise Problem(404, '机器不存在')
                c.execute('INSERT OR REPLACE INTO forwarder_manual_unlinks(monitor_node_id,forwarder_node_id) '
                          'SELECT monitor_node_id,forwarder_node_id FROM forwarder_node_links WHERE monitor_node_id=?', (nid,))
                c.execute('DELETE FROM forwarder_node_links WHERE monitor_node_id=?', (nid,))
                c.execute('DELETE FROM forwarder_pending_tickets WHERE monitor_node_id=?', (nid,))
                audit(c, 'forwarder_unlink', nid)
        elif type(fid) is int and fid > 0:
            self._forwarder_inventory(manual=True, pairs=[(nid, fid)])
        else:
            raise Problem(400, '转发机器编号无效')
        self.app.node_changed(nid)
        return self.reply(200, {'ok': True, 'forwarder_node_id': fid})

    def _admin_nodes(self) -> None:
        """Join forwarder only to the admin projection, outside the public snapshot cache."""
        fb, links, _ = self._forwarder_inventory()
        adj_forwarder_nodes = self.app.forwarder_orchestrator.adjust_node_route_counts(fb['nodes'])
        enabled = self.app.forwarder_bridge.enabled
        by_id = {n['id']: forwarder_admin_data(n) for n in adj_forwarder_nodes}
        linked_ids = set(links.values())
        with self.app.connection() as c:
            rows, sort_cfg, traffic, quotas, _ = self.app._node_snapshot(c, admin=True, ordered=True)
            blocks = query_block_summaries(c, [r['id'] for r in rows], public=False) if rows else {}
        nodes = []
        for row in rows:
            nid = row['id']
            fid = links.get(nid)
            if fid:
                with self.app.live_lock:
                    self.app.forward_enroll_tasks.pop(nid, None)
                info = {**by_id.get(fid, {}), 'linked': True, 'forwarder_node_id': fid}
            else:
                info = {'linked': False}
                with self.app.live_lock:
                    ft = self.app.forward_enroll_tasks.get(nid)
                    if ft:
                        info['auto_attach'] = {
                            'status': ft.get('status', ''),
                            'detail': ft.get('detail', ''),
                            'trigger_at': ft.get('trigger_at', 0),
                            'upgrading_agent': bool(ft.get('upgrading_agent')),
                        }
            nodes.append(node_json(row, True, traffic_summary=traffic.get(nid), block_summary=blocks.get(nid),
                                   latest_agent_version=self.app.latest_agent_version,
                                   traffic_quota=quotas.get(nid), forwarder_info=info if enabled else None))
        return self.reply(200, {
            'nodes': nodes, 'node_sort': sort_cfg, 'public_url': self.app.public_url,
            'latest_agent_version': self.app.latest_agent_version, 'forwarder_enabled': enabled,
            'forwarder_online': fb['online'], 'forwarder_public_url': fb.get('public_url', ''),
            'forwarder_nodes': [{'id': n['id'], 'name': n['name'], 'status': n.get('status', '')}
                           for n in adj_forwarder_nodes],
            'forwarder_unlinked_nodes': [n for fid, n in by_id.items() if fid not in linked_ids],
        })

    @contextmanager
    def _forwarder_delete_guard(self, nid: int, body: dict) -> Iterator[None]:
        """Exclude automatic and manual rebinding until the local delete is committed."""
        with self.app.forwarder_link_lock:
            self._delete_forwarder_first(nid, body)
            yield

    def _delete_forwarder_first(self, nid: int, body: dict) -> None:
        """Hold the link lock, never the heartbeat or SQLite writer lock, during remote deletion."""
        if body.get('confirm') is not True:
            raise Problem(400, '需要确认删除')
        if body.get('also_delete_forwarder', True) is False:
            return
        with self.app.connection() as c:
            link = c.execute('SELECT forwarder_node_id FROM forwarder_node_links JOIN nodes ON id=monitor_node_id '
                             'WHERE monitor_node_id=?', (nid,)).fetchone()
        if link is None:
            return
        try:
            self.app.forwarder_orchestrator.wait_for_nodes(frozenset({int(link[0])}), timeout=35.0)
        except ReservationTimeoutError as exc:
            raise Problem(504, str(exc)) from exc
        try:
            result = self.app.forwarder_bridge.delete_node(link[0], force=bool(body.get('force_forwarder')),
                                                         auto_force_unreachable=True)
            if result.get('ok') is not True:
                raise Problem(502, '转发服务未确认删除，已保留本地机器')
        except ForwarderBridgeError as exc:
            if exc.status == 404 and exc.code == 'node_not_found':
                return
            if exc.status == 409 or exc.code in ('node_in_use', 'subscription_policy'):
                raise Problem(409, f'该机器在转发服务中仍挂载着链路或订阅，请先解除后再删除：{exc.message}') from exc
            raise Problem(502, f'转发服务删除失败，已保留本地机器：{exc.message}') from exc

    def dispatch(self):
        path=self.path.split('?',1)[0]
        method=self.command
        if is_internal_bridge_path(path):
            raise Problem(404,'页面或接口不存在')
        if self.app.forwarder_bridge.enabled:
            forwarder_route = resolve_forwarder_proxy_route(
                path,
                has_public_asset=(path in self.server.public_bundle_assets),
                headers=self.headers,
            )
            if forwarder_route is not None:
                return handle_forwarder_proxy(self, forwarder_route)
        if method in ('GET','HEAD') and path in self.server.public_bundle_assets:
            blob, mime = self.server.public_bundle_assets[path]
            return self.send_blob(200, blob, f'{mime}; charset=utf-8', cache='public, max-age=31536000, immutable')
        if method in ('GET','HEAD') and path in self.server.assets:
            if path=='/favicon.ico':
                return self.send_blob(200,self.server.assets[path],'image/x-icon')
            kind={'/ui.js':'text/javascript','/ui.css':'text/css','/admin.js':'text/javascript','/admin.css':'text/css','/favicon.svg':'image/svg+xml','/agent.py':'text/plain','/install-agent.sh':'text/plain','/enroll.sh':'text/plain','/uninstall-agent.sh':'text/plain','/update-agent.sh':'text/plain','/hop-agent.service':'text/plain'}.get(path,'text/html')
            cache='no-store'
            ver=self.server.asset_versions.get(path)
            if ver and parse_qs(urlsplit(self.path).query).get('v',[''])[0]==ver:
                cache='public, max-age=31536000, immutable'
            return self.send_blob(200,self.server.assets[path],kind+'; charset=utf-8',cache=cache,
                                  allow_same_origin_frame=path == '/admin')
        if method == 'GET' and path in ('/api/nodes/stream', '/api/admin/stream'):
            admin = path == '/api/admin/stream'
            if admin:
                self.admin_auth()
            return self.server.sse.attach(self, 'admin' if admin else 'public')
        if method in ('GET','HEAD') and path in ('/healthz','/api/nodes'):
            with self.server.connection() as c:
                if path=='/healthz':
                    c.execute('SELECT 1 FROM nodes LIMIT 1').fetchone()
                    return self.reply(200,{'ok':True})
                now_epoch=int(time.time())
                is_prod=self.server.public_url.startswith('https://')
                if is_prod:
                    with self.server.live_lock:
                        pnc=self.server.public_nodes_cache
                    if pnc and now_epoch<pnc[0]:
                        return self.send_blob(200,pnc[1],'application/json; charset=utf-8',precompressed_gzip=pnc[2],etag=pnc[3])
                rows, sort_cfg, traffic_summaries, quotas_raw, _ = self.server._node_snapshot(c, ordered=True)
                pub_ids=[r['id'] for r in rows]
                t_key=_node_set_key(pub_ids)
                if not rows:
                    summaries={}
                else:
                    rep_sig=tuple(c.execute('SELECT count(*), coalesce(max(collected_at),0) FROM node_reports').fetchone())
                    with self.server.live_lock:
                        rc=self.server.report_summary_cache
                    if rc and rc[0]==(t_key,rep_sig):
                        summaries=rc[1]
                    else:
                        summaries=summarize_reports(c.execute('SELECT r.node_id,r.kind,r.family,r.collected_at,r.payload FROM node_reports r JOIN nodes n ON n.id=r.node_id WHERE n.published=1').fetchall())
                        with self.server.live_lock:
                            self.server.report_summary_cache=((t_key,rep_sig),summaries)
                net_summaries=self.server.get_network_summaries(c,pub_ids) if rows else {}
                block_summaries=query_block_summaries(c,pub_ids,public=True) if rows else {}
                site_cfg=load_site_branding(c)
                cn_cfg=load_cn_latency_display(c)
                intl_cfg=load_intl_latency_config(c)
            cn_disp=cn_cfg['items']
            cn_node_set=set(cn_cfg['node_ids'])
            cn_iv_val=int(cn_cfg['interval_sec'])
            intl_set=set(intl_cfg['node_ids'])
            today_bj=datetime.datetime.fromtimestamp(now_epoch, datetime.timezone(datetime.timedelta(hours=8))).date()
            payload={
                'nodes':[
                    node_json(
                        r,
                        report_summary=summaries.get(r['id']),
                        network_summary=net_summaries.get(r['id']),
                        traffic_summary=traffic_summaries.get(r['id']),
                        block_summary=block_summaries.get(r['id']),
                        traffic_quota=public_traffic_quota(quotas_raw.get(r['id']),today_bj),
                        cn_enabled=bool(cn_disp) and (r['id'] in cn_node_set),
                        cn_probe_interval=cn_iv_val,
                        intl_enabled=r['id'] in intl_set,
                    )
                    for r in rows
                ],
                'node_sort':sort_cfg,
                'site':site_cfg,
                'cn_display':cn_disp,
                'intl_enabled':any(r['id'] in intl_set for r in rows),
            }
            raw_bytes=json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode('utf-8')
            gz_bytes=gzip.compress(raw_bytes,compresslevel=5) if len(raw_bytes)>1400 else None
            etag=_weak_etag(raw_bytes)
            if is_prod:
                next_off=min((int(r['last_seen'])+ONLINE_SECONDS for r in rows if r['agent_hash'] and r['last_seen'] and now_epoch-r['last_seen']<ONLINE_SECONDS),default=now_epoch+60)
                with self.server.live_lock:
                    self.server.public_nodes_cache=(min(next_off,now_epoch+1),raw_bytes,gz_bytes,etag)
            return self.send_blob(200,raw_bytes,'application/json; charset=utf-8',precompressed_gzip=gz_bytes,etag=etag)
        if method=='GET' and path=='/api/nodes/live':
            now_epoch=int(time.time())
            is_prod=self.server.public_url.startswith('https://')
            if is_prod:
                with self.server.live_lock:
                    plc=self.server.public_live_cache
                if plc and now_epoch<plc[0]:
                    return self.send_blob(200,plc[1],'application/json; charset=utf-8',precompressed_gzip=plc[2],etag=plc[3])
            payload = self.server.live_payload('public')
            raw_bytes=json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode('utf-8')
            gz_bytes=gzip.compress(raw_bytes,compresslevel=5) if len(raw_bytes)>1400 else None
            etag=_weak_etag(raw_bytes)
            if is_prod:
                with self.server.live_lock:
                    self.server.public_live_cache=(now_epoch+1,raw_bytes,gz_bytes,etag)
            return self.send_blob(200,raw_bytes,'application/json; charset=utf-8',precompressed_gzip=gz_bytes,etag=etag)
        if method=='GET' and path=='/api/compare/latency':
            return self.compare_latency()
        if method=='GET' and path=='/api/nodes/pulses':
            qs=parse_qs(urlsplit(self.path).query)
            region=(qs.get('region') or [''])[0].strip()
            family=(qs.get('family') or ['ipv4'])[0].strip().lower()
            if region not in CN_PROVINCES:
                raise Problem(400,'不支持的观测省份')
            if family not in ('ipv4','ipv6'):
                raise Problem(400,'地址族仅支持 ipv4 或 ipv6')
            now_mono=time.monotonic()
            is_prod=self.server.public_url.startswith('https://')
            with self.server.connection() as c:
                pub_ids=[r['id'] for r in c.execute('SELECT id FROM nodes WHERE published=1 ORDER BY id').fetchall()]
                t_key=_node_set_key(pub_ids)
                with self.server.live_lock:
                    cur_ver=self.server.obs_version
                    ckey=(t_key,region,family)
                    p_cached=self.server.pulses_cache.get(ckey)
                if p_cached and ((not is_prod and p_cached[0]==cur_ver) or (is_prod and now_mono<p_cached[1])):
                    return self.send_blob(200,p_cached[2],'application/json; charset=utf-8',precompressed_gzip=p_cached[3],etag=p_cached[4])
                pulses=build_region_pulses(c,pub_ids,region,family)
            raw_bytes=json.dumps({'region':region,'family':family,'pulses':pulses},ensure_ascii=False,separators=(',',':')).encode('utf-8')
            gz_bytes=gzip.compress(raw_bytes,compresslevel=5) if len(raw_bytes)>1400 else None
            etag=_weak_etag(raw_bytes)
            with self.server.live_lock:
                if len(self.server.pulses_cache)>128:
                    self.server.pulses_cache.clear()
                self.server.pulses_cache[(t_key,region,family)]=(cur_ver,now_mono+5.0,raw_bytes,gz_bytes,etag)
            return self.send_blob(200,raw_bytes,'application/json; charset=utf-8',precompressed_gzip=gz_bytes,etag=etag)
        if method=='GET' and path=='/api/network/matrix':
            with self.server.connection() as c:
                pub_ids=[r['id'] for r in c.execute('SELECT id FROM nodes WHERE published=1 ORDER BY id').fetchall()]
                matrix=self.server.get_network_matrix(c,pub_ids)
            raw_bytes=json.dumps(matrix,ensure_ascii=False,separators=(',',':')).encode('utf-8')
            gz_bytes=gzip.compress(raw_bytes,compresslevel=5) if len(raw_bytes)>1400 else None
            return self.send_blob(200,raw_bytes,'application/json; charset=utf-8',precompressed_gzip=gz_bytes,etag=_weak_etag(raw_bytes))
        if path=='/api/network/probe' and method in ('GET','POST'):
            if method=='POST':
                pairs, force = _parse_probe_pairs_post(self.body(8192))
                with self.server.connection() as c:
                    res = self.server.request_peer_probes(c, pairs, force=force, enqueue=True)
                return self.reply(200, {'results': res, 'cache_seconds': PEER_PROBE_CACHE_SECONDS})
            pairs = _parse_probe_pairs_query(self.path.partition('?')[2])
            with self.server.connection() as c:
                res = self.server.request_peer_probes(c, pairs, force=False, enqueue=False)
            return self.reply(200, {'results': res, 'cache_seconds': PEER_PROBE_CACHE_SECONDS})
        public_latency=re.fullmatch(r'/api/nodes/([1-9]\d{0,14})/latency',path)
        if method=='GET' and public_latency:
            try: args=parse_qs(self.path.partition('?')[2],keep_blank_values=True,max_num_fields=8)
            except ValueError: raise Problem(400,'观测参数过多')
            req_range=args.get('range',['24h'])
            req_family=args.get('family',['ipv4'])
            req_scope=args.get('scope',['all'])
            req_fmt=args.get('fmt',['v1'])
            req_points=args.get('points',['1'])
            if req_points not in (['0'],['1']): raise Problem(400,'points 仅支持 0 或 1')
            if req_range not in (['1h'],['live'],['4h'],['6h'],['24h'],['7d'],['30d']) or req_family not in (['ipv4'],['ipv6']) or req_scope not in (['all'],['cn'],['intl'],['custom']) or req_fmt not in (['v1'],['v2']): raise Problem(400,'观测范围或地址族无效')
            i=int(public_latency[1])
            ckey=(i,req_range[0],req_family[0],req_scope[0],req_fmt[0],req_points[0])
            with self.server.live_lock:
                hit=self.server.latency_cache.get(ckey)
            if hit and time.monotonic()-hit[0]<20:
                return self.reply(200,hit[1])
            with self.server.connection() as c:
                if not c.execute('SELECT 1 FROM nodes WHERE id=? AND published=1',(i,)).fetchone(): raise Problem(404,'节点未发布或不存在')
                detail=build_node_latency_detail(c,i,req_range[0],req_family[0],scope=req_scope[0],
                                                 compact=req_fmt[0]=='v2',include_points=req_points[0]!='0')
            with self.server.live_lock:
                if len(self.server.latency_cache)>64: self.server.latency_cache.clear()
                self.server.latency_cache[ckey]=(time.monotonic(),detail)
            return self.reply(200,detail)
        public_routes=re.fullmatch(r'/api/nodes/([1-9]\d{0,14})/routes',path)
        if method=='GET' and public_routes:
            i=int(public_routes[1])
            with self.server.connection() as c:
                if not c.execute('SELECT 1 FROM nodes WHERE id=? AND published=1',(i,)).fetchone(): raise Problem(404,'节点未发布或不存在')
                rt_sig=tuple(c.execute('SELECT count(*), coalesce(max(measured_at),0) FROM route_traces WHERE node_id=?',(i,)).fetchone())
                with self.server.live_lock:
                    cache_sig=(self.server.obs_version,rt_sig)
                    hit=self.server.route_detail_cache.get(i)
                if hit and hit[0]==cache_sig:
                    return self.send_blob(200,hit[1],'application/json; charset=utf-8',precompressed_gzip=hit[2],etag=hit[3])
                routes=build_node_routes(c,i)
                changes=build_node_route_changes(c,i)
            raw_bytes=json.dumps({'routes':routes,'changes':changes},ensure_ascii=False,separators=(',',':')).encode('utf-8')
            gz_bytes=gzip.compress(raw_bytes,compresslevel=5) if len(raw_bytes)>1400 else None
            etag=_weak_etag(raw_bytes)
            with self.server.live_lock:
                if len(self.server.route_detail_cache)>=16:
                    oldest_key=next(iter(self.server.route_detail_cache),None)
                    if oldest_key is not None:
                        self.server.route_detail_cache.pop(oldest_key,None)
                self.server.route_detail_cache[i]=(cache_sig,raw_bytes,gz_bytes,etag)
            return self.send_blob(200,raw_bytes,'application/json; charset=utf-8',precompressed_gzip=gz_bytes,etag=etag)
        public_speed=re.fullmatch(r'/api/nodes/([1-9]\d{0,14})/speedtests',path)
        if method=='GET' and public_speed:
            try: args=parse_qs(self.path.partition('?')[2],keep_blank_values=True,max_num_fields=8)
            except ValueError: raise Problem(400,'观测参数过多')
            req_family=args.get('family',['ipv4'])
            if req_family not in (['ipv4'],['ipv6']): raise Problem(400,'测速地址族无效')
            with self.server.connection() as c:
                i=int(public_speed[1])
                if not c.execute('SELECT 1 FROM nodes WHERE id=? AND published=1',(i,)).fetchone(): raise Problem(404,'节点未发布或不存在')
                scfg=load_speed_config(c)
                detail=build_node_speedtests(c,i,req_family[0],configured_targets=scfg['targets'])
            return self.reply(200,detail)
        public_report=re.fullmatch(r'/api/nodes/([1-9]\d{0,14})/reports',path)
        if method=='GET' and public_report:
            return self.node_reports(int(public_report[1]),public=True)
        public_bench=re.fullmatch(r'/api/nodes/([1-9]\d{0,14})/benchmarks',path)
        if method=='GET' and public_bench:
            with self.server.connection() as c:
                i=int(public_bench[1])
                if not c.execute('SELECT 1 FROM nodes WHERE id=? AND published=1',(i,)).fetchone(): raise Problem(404,'节点未发布或不存在')
                detail=query_node_benchmarks(c,i,days=30)
            return self.reply(200,detail)
        metrics_path=re.fullmatch(r'/api/nodes/([1-9]\d{0,14})/metrics',path)
        if method=='GET' and metrics_path:
            try: args=parse_qs(self.path.partition('?')[2],keep_blank_values=True,max_num_fields=8)
            except ValueError: raise Problem(400,'观测参数过多')
            requested=args.get('range',['24h'])
            if requested not in (['live'],['1h'],['4h'],['24h'],['7d'],['30d']): raise Problem(400,'观测范围无效')
            req_name=requested[0]
            now=int(time.time())
            window={'live':3600,'1h':3600,'4h':14400,'24h':86400,'7d':7*86400,'30d':30*86400}[req_name]
            with self.server.connection() as c:
                c.execute('BEGIN')
                i=int(metrics_path[1]); published=c.execute('SELECT 1 FROM nodes WHERE id=? AND published=1',(i,)).fetchone()
                if not published: raise Problem(404,'节点未发布或不存在')
                samples=[dict(seen_at=r['metrics_at'] or r['management_probe_at'],metrics_at=r['metrics_at'],management_probe_at=r['management_probe_at'],**telemetry_data(r)) for r in c.execute('SELECT metrics_json,management_probe_json,metrics_at,management_probe_at FROM telemetry_history WHERE node_id=? AND bucket>=? ORDER BY bucket LIMIT 8641',(i,now-window))]
            if req_name=='live':
                cutoff=now-window
                with self.server.live_lock:
                    live_pts=[p for p in self.server.live_telemetry.get(i,[]) if p['seen_at']>=cutoff]
                if live_pts:
                    merged={p['seen_at']:p for p in samples if p['seen_at'] is not None and p['seen_at']>=cutoff}
                    for p in live_pts: merged[p['seen_at']]=p
                    samples=[merged[k] for k in sorted(merged)][-LIVE_TELEMETRY_LIMIT:]
                gaps = [b['seen_at'] - a['seen_at'] for a, b in zip(samples, samples[1:])]
                step = 1 if gaps and median(gaps) <= 2 else 5
                return self.reply(200,{'samples':samples,'step_seconds':step})
            return self.reply(200,{'samples':samples,'step_seconds':BUCKET_SECONDS})
        if method=='POST' and path=='/api/agent/enroll':
            body=self.body(); token=body.get('token')
            if not isinstance(token,str) or not TOKEN_RE.fullmatch(token): raise Problem(401,'注册令牌无效或已过期')
            now=int(time.time()); new=secret()
            with self.server.node_mutation() as (c, prepare):
                old=c.execute('SELECT id FROM nodes WHERE enroll_hash=? AND enroll_expires>?',(digest(token),now)).fetchone()
                if old:
                    node_id=old['id']
                    prepare(node_id)
                    c.execute('UPDATE nodes SET agent_hash=?,enroll_hash=NULL,enroll_expires=NULL,last_seen=NULL,hostname=NULL,os=NULL,agent_version=NULL,uptime_seconds=NULL,ipv6_configured=NULL,hardware_json=NULL,geo_json=NULL,metrics_json=NULL,metrics_at=NULL,management_probe_json=NULL,management_probe_at=NULL,public_ipv4=NULL,public_ipv6=NULL,public_ip_at=NULL,net_rx_cursor=NULL,net_tx_cursor=NULL,net_cursor_at=NULL WHERE id=?',(digest(new),node_id))
                else:
                    qrow=c.execute('SELECT auto_publish,preset_json FROM quick_enrollments WHERE hash=? AND expires>?',(digest(token),now)).fetchone()
                    if not qrow: raise Problem(401,'注册令牌无效或已过期')
                    c.execute('DELETE FROM quick_enrollments WHERE hash=?',(digest(token),))
                    hostname=text(body,'hostname',253)
                    preset={}
                    if qrow['preset_json']:
                        try:
                            raw_p=json.loads(qrow['preset_json'])
                            if isinstance(raw_p,dict): preset=raw_p
                        except Exception:
                            preset={}
                    p_name=(preset.get('name') or '').strip()[:100]
                    p_provider=(preset.get('provider') or '').strip()[:100]
                    p_location=(preset.get('location') or '').strip()[:100]
                    p_price=(preset.get('price') or '').strip()[:70]
                    p_group=(preset.get('group_name') or '').strip()[:80]
                    try:
                        p_expires=validate_expires_at(preset.get('expires_at', ''))
                    except Problem:
                        p_expires=''
                    try:
                        p_auto_renew=validate_auto_renew(preset.get('auto_renew', False)) if (p_expires and p_expires!='permanent') else False
                    except Problem:
                        p_auto_renew=False
                    try:
                        p_renew_cycle=validate_renew_cycle(preset.get('renew_cycle', '')) if p_auto_renew else ''
                    except Problem:
                        p_renew_cycle=''
                    try:
                        p_tr_cfg, _ = validate_traffic_config(preset.get('traffic_config'))
                    except ValueError:
                        p_tr_cfg = None
                    try:
                        p_ts_cfg = validate_tests_config(preset.get('tests_config'))
                    except ValueError:
                        p_ts_cfg = None
                    node_id=next_node_id(c)
                    next_ord=next_node_sort_order(c)
                    c.execute(
                        "INSERT INTO nodes(id,name,provider,location,specs,price,expires_at,auto_renew,renew_cycle,group_name,group_manual,auto_publish,agent_hash,hostname,sort_order,traffic_config_json,tests_config_json) VALUES (?,?,?,?,'',?,?,?,?,?,?,?,?,?,?,?,?)",
                        (node_id, p_name or hostname[:100] or '新接入节点', p_provider, p_location, p_price, p_expires, 1 if p_auto_renew else 0, p_renew_cycle, p_group, 1 if p_group else 0, 1 if qrow['auto_publish'] else 0, digest(new), hostname or None, next_ord, serialize_traffic_config(p_tr_cfg), serialize_tests_config(p_ts_cfg))
                    )
                    key = digest(token)
                    c.execute('UPDATE forwarder_pending_tickets SET monitor_node_id=? WHERE ticket_key=?', (node_id, key))
                    c.execute('UPDATE forwarder_ssh_deployments SET monitor_node_id=? WHERE ticket_key=?', (node_id, key))
                    deployment = c.execute('SELECT forwarder_node_id FROM forwarder_ssh_deployments WHERE ticket_key=?',
                                           (key,)).fetchone()
                    if deployment and deployment[0]:
                        link_forwarder_node(c, node_id, deployment[0])
                if old:
                    c.execute('DELETE FROM telemetry_history WHERE node_id=?',(node_id,))
                    c.execute('DELETE FROM node_reports WHERE node_id=?',(node_id,))
                    delete_node_samples(c, node_id)
                    c.execute('DELETE FROM route_traces WHERE node_id=?',(node_id,))
                    c.execute('DELETE FROM route_changes WHERE node_id=?',(node_id,))
                    c.execute('DELETE FROM speed_samples WHERE node_id=?',(node_id,))
                    c.execute('DELETE FROM benchmark_samples WHERE node_id=?',(node_id,))
                    c.execute('DELETE FROM scheduled_tasks WHERE node_id=?',(node_id,))
                    c.execute("DELETE FROM alert_states WHERE state_key IN (?,?,?) OR state_key LIKE ?",(f'node_online:{node_id}',f'expiry:{node_id}',f'route:{node_id}',f'block:{node_id}:%'))
                    with self.server.live_lock:
                        self.server.live_telemetry.pop(node_id,None)
                        self.server.live_latencies.pop(node_id,None)
                        self.server.speed_triggers.pop(node_id,None)
                        self.server.ipquality_triggers.pop(node_id,None)
                        self.server.benchmark_triggers.pop(node_id,None)
                        self.server.bgp_triggers.pop(node_id,None)
                        self.server.route_triggers.pop(node_id,None)
                        self.server.route_trigger_opts.pop(node_id,None)
                        self.server.agent_upgrade_triggers.pop(node_id,None)
                        self.server.forward_enroll_tasks.pop(node_id,None)
                    self.server.clear_node_peer_state(node_id)
                    self.server.clear_node_task_runs(node_id)
                    self.server.invalidate_public_nodes(clear_reports=True, clear_routes=node_id)
                audit(c,'agent_enrolled',node_id,detail='重装替换凭据' if old else '首次一键接入')
            self.server.admin_event('agent_enrolled', node_id)
            if old:
                self.server.invalidate_event('nodes', node_id)
            return self.reply(200,{'id':node_id,'token':new})
        if method=='POST' and path=='/api/agent/heartbeat':
            agent=self.bearer(); body=self.body()
            uptime=body.get('uptime_seconds'); ipv6=body.get('ipv6_configured')
            if uptime is not None and (type(uptime) is not int or not 0<=uptime<=10**12): raise Problem(400,'uptime_seconds 格式错误')
            if ipv6 is not None and type(ipv6) is not bool: raise Problem(400,'ipv6_configured 格式错误')
            hw=hardware_value(body); geo=geo_value(body); metrics,probe=telemetry_value(body)
            public_ips = public_ips_value(body, allow_loopback=self.server.public_url.startswith('http://'))
            host_val = text(body, 'hostname', 253) if 'hostname' in body else None
            os_val = text(body, 'os', 150) if 'os' in body else None
            ver_val = text(body, 'agent_version', 32) if 'agent_version' in body else None
            fields = (host_val, os_val, ver_val, uptime, ipv6)
            return self.reply(200, self.server.heartbeat(agent, body, fields, hw, geo, metrics, probe, public_ips))
        if method=='POST' and path=='/api/agent/block-check':
            agent=self.bearer(); body=self.body(65536)
            try: families=validate_block_report(body)
            except ValueError as e: raise Problem(400,str(e)) from None
            now=int(time.time())
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                row=c.execute('SELECT id FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
                if not row: raise Problem(401,'此机器的凭据无效或已撤销')
                replace_node_block_checks(c, row['id'], families, now)
                evaluate_block_alerts(c, self.server.alert_dispatcher, row['id'], families, now)
            self.server.record_task_run('block', row['id'], now)
            self.server.invalidate_public_nodes()
            return self.reply(200,{'ok':True,'families':[{'family':f['family'],'kind':f['kind'],'label':f['label']} for f in families]})
        if method=='POST' and path=='/api/agent/forward-enroll':
            agent=self.bearer(); body=self.body(32768)
            with self.server.connection() as c:
                row=c.execute('SELECT id, name FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
                if not row: raise Problem(401,'此机器的凭据无效或已撤销')
            nid=int(row['id'])
            tok=str(body.get('token') or '').strip()[:160]
            ok_flag=body.get('ok') is True
            exit_code=body.get('exit_code') if type(body.get('exit_code')) is int else -1
            raw_detail=str(body.get('detail') or '').strip()[:400]
            with self.server.live_lock:
                cur_ft=self.server.forward_enroll_tasks.get(nid)
                if cur_ft and (not tok or cur_ft.get('token') == tok):
                    if ok_flag:
                        cur_ft['status'] = 'completed'
                        cur_ft['detail'] = raw_detail
                    else:
                        cur_ft['status'] = 'failed'
                        cur_ft['detail'] = raw_detail or f'转发安装脚本返回退出码 {exit_code}'
            self.server.settings_changed()
            linked_now = False
            if ok_flag and self.server.forwarder_bridge.enabled:
                _, links_after, _ = self._forwarder_inventory()
                linked_now = nid in links_after
                if linked_now:
                    with self.server.live_lock:
                        self.server.forward_enroll_tasks.pop(nid, None)
                self.server.node_changed(nid)
            else:
                self.server.admin_event('forwarder_attach_failed', nid)
            return self.reply(200,{'ok':True,'linked':linked_now})
        if method=='POST' and path=='/api/agent/peer-probe':
            agent=self.bearer(); body=self.body(32768)
            raw_items=body.get('results')
            if not isinstance(raw_items,list) or not raw_items or len(raw_items)>16:
                raise Problem(400,'peer probe results 格式错误')
            now_epoch=int(time.time())
            with self.server.connection() as c:
                row=c.execute('SELECT id FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
                if not row: raise Problem(401,'此机器的凭据无效或已撤销')
                pub_ids={r['id'] for r in c.execute('SELECT id FROM nodes WHERE published=1').fetchall()}
            cleaned=[]
            for it in raw_items:
                if not isinstance(it,dict):
                    raise Problem(400,'单条 peer probe 结果格式错误')
                dst_id=it.get('dst_id')
                fam=it.get('family')
                st=it.get('status')
                if type(dst_id) is not int or dst_id<1 or dst_id==row['id'] or dst_id not in pub_ids:
                    continue
                if fam not in ('ipv4','ipv6') or st not in ('ok','failed'):
                    raise Problem(400,'peer probe 参数无效')
                rtt=it.get('rtt_ms')
                if st=='ok':
                    if type(rtt) not in (int,float) or not math.isfinite(rtt) or not 0<=rtt<=10000:
                        raise Problem(400,'rtt_ms 无效')
                    rtt=round(float(rtt),2)
                else:
                    rtt=None
                loss=it.get('loss_pct')
                if loss is not None:
                    if type(loss) not in (int,float) or not math.isfinite(loss) or not 0<=loss<=100:
                        loss=None
                    else:
                        loss=round(float(loss),1)
                mth=it.get('method','')
                if mth not in ('','icmp','tcp'):
                    mth=''
                err=it.get('error','')
                err=err.strip()[:80] if isinstance(err,str) else ''
                pid=it.get('probe_id','')
                pid=pid[:32] if isinstance(pid,str) else ''
                cleaned.append({'probe_id':pid,'dst_id':dst_id,'family':fam,'status':st,'rtt_ms':rtt,'loss_pct':loss,'method':mth,'error':err})
            accepted=self.server.record_peer_probe_results(row['id'], cleaned, now_epoch)
            if accepted and row['id'] in pub_ids:
                public_results = []
                for item in cleaned:
                    # Agent error strings can contain either address family or a hostname.
                    error = item['error'] if item['error'] in ('', 'timeout', '目标地址无效', '地址族不匹配', '连接超时') else '测量失败'
                    pid = item['probe_id'] if re.fullmatch(r'[\w-]{1,32}', item['probe_id']) else ''
                    public_results.append(dict(item, error=error, probe_id=pid))
                self.server.sse.emit('public', 'peer_probe', {
                    'src_id': row['id'], 'at': now_epoch, 'results': public_results,
                })
            return self.reply(200,{'ok':True,'accepted':accepted})
        if method=='POST' and path=='/api/agent/bgp':
            agent=self.bearer(); body=self.body(262144)
            family=body.get('family')
            try: data=normalize_bgp_report(body.get('report'),family)
            except (ValueError,OverflowError,RecursionError) as e: raise Problem(400,str(e)[:140]) from None
            now=int(time.time())
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                row=c.execute('SELECT id FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
                if not row: raise Problem(401,'此机器的凭据无效或已撤销')
                c.execute(
                    'INSERT INTO node_reports VALUES(?,?,?,?,?) '
                    'ON CONFLICT(node_id,kind,family) DO UPDATE SET collected_at=excluded.collected_at,payload=excluded.payload',
                    (row['id'],'bgp',family,now,json.dumps(data,ensure_ascii=False,allow_nan=False)),
                )
            self.server.record_task_run('bgp', row['id'], now)
            self.server.invalidate_public_nodes(clear_reports=True)
            return self.reply(200,{'ok':True,'family':family,'origins':len(data['origins']),'paths':len(data['paths'])})
        if method=='POST' and path=='/api/agent/benchmarks':
            agent=self.bearer(); body=self.body(65536)
            now=int(time.time())
            try: measured_at, payload = normalize_benchmark_payload(body, now)
            except ValueError as e: raise Problem(400, str(e)) from None
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                row=c.execute('SELECT id FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
                if not row: raise Problem(401,'此机器的凭据无效或已撤销')
                day, _ = record_benchmark_sample(c, row['id'], measured_at, payload, now)
            self.server.record_task_run('benchmark', row['id'], measured_at)
            return self.reply(200,{'ok':True,'day':day,'measured_at':measured_at})
        if method=='POST' and path=='/api/agent/ipquality':
            agent=self.bearer(); body=self.body(140000)
            family=body.get('family')
            try: data=normalize_ipquality(body.get('report'),family)
            except (ValueError,OverflowError,RecursionError) as e: raise Problem(400,str(e)[:140]) from None
            now=int(time.time())
            if data['measured_at']>now+300: raise Problem(400,'检测时间超出当前时间')
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                row=c.execute('SELECT id FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
                if not row: raise Problem(401,'此机器的凭据无效或已撤销')
                c.execute(
                    'INSERT INTO node_reports VALUES(?,?,?,?,?) '
                    'ON CONFLICT(node_id,kind,family) DO UPDATE SET collected_at=excluded.collected_at,payload=excluded.payload',
                    (row['id'],'ipquality',family,now,json.dumps(data,ensure_ascii=False,allow_nan=False)),
                )
            self.server.record_task_run('ipquality', row['id'], now)
            self.server.invalidate_public_nodes(clear_reports=True)
            return self.reply(200,{'ok':True,'family':family,'measured_at':data['measured_at']})
        if method=='POST' and path=='/api/agent/speedtests':
            agent=self.bearer(); body=self.body(262144)
            now=int(time.time())
            try: round_at, family, items = validate_speed_batch(body, now)
            except ValueError as e: raise Problem(400, str(e)) from None
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                row=c.execute('SELECT id FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
                if not row: raise Problem(401,'此机器的凭据无效或已撤销')
                for it in items:
                    c.execute(
                        'INSERT INTO speed_samples(node_id,round_at,family,target_name,region,carrier,direction,status,avg_mbps,max_mbps,tcp_rtt_ms,retrans_pkt,per_sec_json,measured_at) '
                        'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) '
                        'ON CONFLICT(node_id,round_at,family,target_name,direction) DO UPDATE SET '
                        'status=excluded.status,avg_mbps=excluded.avg_mbps,max_mbps=excluded.max_mbps,'
                        'tcp_rtt_ms=excluded.tcp_rtt_ms,retrans_pkt=excluded.retrans_pkt,'
                        'per_sec_json=excluded.per_sec_json,measured_at=excluded.measured_at',
                        (
                            row['id'], round_at, family, it['target_name'], it['region'], it['carrier'],
                            it['direction'], it['status'], it['avg_mbps'], it['max_mbps'],
                            it['tcp_rtt_ms'], it['retrans_pkt'],
                            json.dumps(it['per_sec'], ensure_ascii=False, allow_nan=False),
                            it['measured_at'],
                        ),
                    )
                prune_speed_rounds(c, row['id'], family, now)
            self.server.record_task_run('speedtest', row['id'], round_at)
            return self.reply(200,{'ok':True,'accepted':len(items),'round_at':round_at})
        if method=='POST' and path=='/api/agent/observations':
            agent=self.bearer(); body=self.body(262144)
            now=int(time.time()); bucket=now//OBS_BUCKET_SECONDS*OBS_BUCKET_SECONDS
            live_updates=[]
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                row=c.execute('SELECT id,published,tests_config_json FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
                if not row: raise Problem(401,'此机器的凭据无效或已撤销')
                cn_cfg=load_cn_latency_display(c)
                cn_fast_iv=int(cn_cfg['interval_sec'])
                cn_fast_active=bool(cn_cfg['items']) and (int(row['id']) in set(cn_cfg['node_ids'])) and cn_fast_iv<60
                cn_fast_items=set(cn_cfg['items']) if cn_fast_active else set()
                valid={r['id']:dict(r) for r in c.execute(
                    'SELECT t.id,t.name,t.category,t.region,t.carrier,t.trace_enabled,t.protocol,t.interval_sec '
                    'FROM observation_targets t WHERE t.enabled=1 '
                    'AND (t.peer_node_id IS NULL OR t.peer_node_id!=?) '
                    "AND (t.category!='custom' OR EXISTS(SELECT 1 FROM target_nodes tn WHERE tn.target_id=t.id AND tn.node_id=?))",
                    (row['id'], row['id']),
                )}
                try: latencies,traces=validate_observation_batch(body,valid,now)
                except ValueError as e: raise Problem(400,str(e)) from None
                stored_samples=0
                for item in latencies:
                    if item['status']=='unavailable':
                        continue
                    tgt=valid[item['target_id']]
                    cat=tgt['category']
                    if cat=='custom':
                        eff_iv=int(tgt.get('interval_sec') or 60)
                    elif cat=='cn':
                        eff_iv=cn_fast_iv if (cn_fast_active and f"{tgt.get('region') or ''}{tgt.get('carrier') or ''}" in cn_fast_items) else 60
                    else:
                        eff_iv=60
                    if eff_iv<=5:
                        step=5
                    elif eff_iv<=10:
                        step=10
                    elif eff_iv<=15:
                        step=15
                    elif eff_iv<=30:
                        step=30
                    else:
                        step=OBS_BUCKET_SECONDS
                    b=item['measured_at']//step*step
                    c.execute('INSERT INTO latency_samples(node_id,target_id,family,bucket,measured_at,status,rtt_ms,sent,lost) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(node_id,target_id,family,bucket) DO UPDATE SET measured_at=excluded.measured_at,status=excluded.status,rtt_ms=excluded.rtt_ms,sent=excluded.sent,lost=excluded.lost',(row['id'],item['target_id'],item['family'],b,item['measured_at'],item['status'],item['rtt_ms'],item['sent'],item['lost']))
                    stored_samples+=1
                    live_updates.append((tgt, item))
                route_events=[]
                for tr in traces:
                    route_events.extend(record_route_trace(c, row['id'], valid[tr['target_id']], tr))
                if route_events:
                    evaluate_route_alerts(c, self.server.alert_dispatcher, row['id'], route_events, now)
            if traces:
                self.server.record_task_run('route', row['id'], now)
            if stored_samples:
                with self.server.live_lock:
                    for ck in [k for k in self.server.latency_cache if k[0]==row['id']]:
                        self.server.latency_cache.pop(ck, None)
                    node_live=dict(self.server.live_latencies.get(row['id']) or {})
                    cn_live=dict(node_live.get('cn') or {})
                    ct_live=dict(node_live.get('custom') or {})
                    in_live=dict(node_live.get('intl') or {})
                    for tgt, item in live_updates:
                        cat=tgt['category']
                        fam=item['family']
                        at=int(item['measured_at'])
                        s_cnt=item['sent'] if type(item.get('sent')) is int and item['sent']>=1 else 1
                        ok=(item['status']=='ok' and item['rtt_ms'] is not None and float(item['rtt_ms'])<1000.0)
                        if ok:
                            ms_val=round(float(item['rtt_ms']), 2)
                            l_cnt=item['lost'] if type(item.get('lost')) is int and 0<=item['lost']<=s_cnt else 0
                            loss_val=int(round(l_cnt*100/s_cnt))
                            if loss_val>=100:
                                ok=False
                                ms_val=None
                                loss_val=100
                        else:
                            ms_val=None
                            loss_val=100
                        if cat=='cn':
                            reg=tgt['region']
                            car=tgt['carrier']
                            r_map=dict(cn_live.get(reg) or {})
                            c_map=dict(r_map.get(car) or {})
                            prev=c_map.get(fam)
                            if not prev or at>=int(prev.get('at', 0)):
                                c_map[fam]={
                                    'last_ms': ms_val if ok else (prev.get('last_ms') if prev else None),
                                    'pulse_ms': ms_val,
                                    'loss': loss_val,
                                    'status': item['status'],
                                    'at': at,
                                }
                                r_map[car]=c_map
                                cn_live[reg]=r_map
                        elif cat=='custom':
                            tid_k=str(tgt['id'])
                            prev=ct_live.get(tid_k)
                            if not prev or at>=int(prev.get('at', 0)):
                                ct_live[tid_k]={
                                    'last_ms': ms_val if ok else None,
                                    'pulse_ms': ms_val,
                                    'loss': loss_val,
                                    'status': item['status'],
                                    'family': fam,
                                    'at': at,
                                }
                        elif cat=='intl':
                            ikey=tgt['region'] or tgt.get('name') or ''
                            if ikey:
                                i_map=dict(in_live.get(ikey) or {})
                                prev=i_map.get(fam)
                                if not prev or at>=int(prev.get('at', 0)):
                                    i_map[fam]={
                                        'last_ms': ms_val if ok else (prev.get('last_ms') if prev else None),
                                        'pulse_ms': ms_val,
                                        'loss': loss_val,
                                        'status': item['status'],
                                        'at': at,
                                    }
                                    in_live[ikey]=i_map
                    next_snap={}
                    if cn_live: next_snap['cn']=cn_live
                    if ct_live: next_snap['custom']=ct_live
                    if in_live: next_snap['intl']=in_live
                    if next_snap:
                        self.server.live_latencies[row['id']]=next_snap
                    cached_sum = self.server.network_summary_cache
                    node_sum = (cached_sum[3].get(row['id']) or {}) if cached_sum else None
                    need_immediate = bool(
                        node_sum is not None and (
                            (cn_live and not node_sum.get('cn'))
                            or (in_live and not node_sum.get('intl'))
                            or (ct_live and not node_sum.get('custom'))
                        )
                    )
            if stored_samples or traces:
                self.server.bump_obs_version(invalidate=bool(stored_samples and need_immediate))
                if stored_samples and row['published']:
                    self.server.sse.emit('public', 'latency', {
                        'node_id': row['id'], 'at': now, 'live_latency': next_snap,
                    })
                self.server.admin_event('observations_done', row['id'])
            return self.reply(200,{'ok':True,'accepted_latencies':len(latencies),'accepted_traces':len(traces)})
        if path in ('/api/admin/mcp', '/api/mcp'):
            if is_public_only_host(self):
                raise Problem(404, '页面或接口不存在')
            return self.app.mcp_runtime.handle_http(self)
        if path == '/api/admin/mcp/stdio.py':
            if is_public_only_host(self):
                raise Problem(404, '页面或接口不存在')
            return self.app.mcp_runtime.handle_stdio_download(self)
        if path in ('/api/admin/session','/api/admin/session/logout'): return self.sessions(path)
        if path.startswith('/api/admin/'):
            if path == '/api/admin/mcp/tokens' or path.startswith('/api/admin/mcp/tokens/'):
                if is_public_only_host(self):
                    raise Problem(404, '页面或接口不存在')
                self.admin_auth()
                return self.app.mcp_runtime.handle_admin_tokens(self, path, method)
            self.admin_auth()
            if method == 'POST' and path == '/api/admin/forwarder/sso':
                return self.forwarder_sso()
            if method == 'POST' and path == '/api/admin/resolve-targets':
                return self._resolve_admin_targets(self.body(16384))
            forwarder_action = re.fullmatch(r'/api/admin/nodes/([1-9]\d{0,14})/forwarder-(enroll|link|probe|repair)', path)
            if path.startswith('/api/admin/forwarder/') or (method == 'POST' and (
                    forwarder_action or path == '/api/admin/nodes/ssh-deploy')):
                if not self.app.forwarder_bridge.enabled:
                    raise Problem(400, '转发服务桥接未启用')
                if method == 'POST' and path == '/api/admin/forwarder/reconcile':
                    return self._forwarder_reconcile(self.body(65536))
                if path.startswith('/api/admin/forwarder/'):
                    return self._forwarder_notifications(method, path.removeprefix('/api/admin/forwarder/'))
                if not forwarder_action:
                    return self._forwarder_ssh_deploy(self.body(65536))
                nid = int(forwarder_action[1])
                if forwarder_action[2] == 'enroll':
                    return self._forwarder_attach(nid, self.body())
                if forwarder_action[2] == 'link':
                    return self._forwarder_link(nid, self.body())
                return self._forwarder_maintenance(nid, forwarder_action[2])
            reports=re.fullmatch(r'/api/admin/nodes/([1-9]\d{0,14})/(reports|bgp|ipquality|trace)',path)
            if reports and reports[2]=='reports' and method=='GET': return self.node_reports(int(reports[1]),public=False)
            if reports and reports[2] in ('bgp','ipquality') and method=='POST': return self.collect_report(int(reports[1]),reports[2])
            if reports and reports[2]=='trace' and method=='POST': return self.import_trace(int(reports[1]))
            speed_trig=re.fullmatch(r'/api/admin/nodes/([1-9]\d{0,14})/speedtest/trigger',path)
            if speed_trig and method=='POST':
                self.body()
                nid=int(speed_trig[1])
                now=int(time.time())
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    resolve_connected_node_ids(c, [nid], now_ts=now, enforce_quota=True)
                    audit(c,'speedtest_trigger',nid)
                with self.server.live_lock:
                    trig_ts=bump_node_trigger(self.server.speed_triggers, nid, now)
                self.server.settings_changed()
                return self.reply(200,{'ok':True,'trigger_at':trig_ts})
            ipq_trig=re.fullmatch(r'/api/admin/nodes/([1-9]\d{0,14})/ipquality/trigger',path)
            if ipq_trig and method=='POST':
                self.body()
                nid=int(ipq_trig[1])
                now=int(time.time())
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    resolve_connected_node_ids(c, [nid], now_ts=now, enforce_quota=True)
                    audit(c,'ipquality_trigger',nid)
                with self.server.live_lock:
                    trig_ts=bump_node_trigger(self.server.ipquality_triggers, nid, now)
                self.server.settings_changed()
                return self.reply(200,{'ok':True,'trigger_at':trig_ts})
            bench_trig=re.fullmatch(r'/api/admin/nodes/([1-9]\d{0,14})/benchmark/trigger',path)
            if bench_trig and method=='POST':
                body=self.body()
                nid=int(bench_trig[1])
                now=int(time.time())
                inc_gb=bool(body.get('include_geekbench',False))
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    resolve_connected_node_ids(c, [nid], now_ts=now, enforce_quota=True)
                    audit(c,'benchmark_trigger',nid)
                with self.server.live_lock:
                    last = self.server.benchmark_triggers.get(nid, {}).get('trigger_at', 0)
                    now = max(now, last + 1)
                    self.server.benchmark_triggers[nid]={'trigger_at':now,'include_geekbench':inc_gb}
                self.server.settings_changed()
                return self.reply(200,{'ok':True,'trigger_at':now})
            bgp_trig=re.fullmatch(r'/api/admin/nodes/([1-9]\d{0,14})/bgp/trigger',path)
            if bgp_trig and method=='POST':
                self.body()
                nid=int(bgp_trig[1])
                now=int(time.time())
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    resolve_connected_node_ids(c, [nid], now_ts=now, enforce_quota=True)
                    audit(c,'bgp_trigger',nid)
                with self.server.live_lock:
                    now = bump_node_trigger(self.server.bgp_triggers, nid, now)
                self.server.settings_changed()
                return self.reply(200,{'ok':True,'trigger_at':now})
            route_trig=re.fullmatch(r'/api/admin/nodes/([1-9]\d{0,14})/route/trigger',path)
            if route_trig and method=='POST':
                rbody=self.body()
                route_opts=parse_route_options(rbody.get('options'))
                nid=int(route_trig[1])
                now=int(time.time())
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    resolve_connected_node_ids(c, [nid], now_ts=now, enforce_quota=True)
                    audit(c,'route_trigger',nid)
                with self.server.live_lock:
                    trig_ts=bump_node_trigger(self.server.route_triggers, nid, now)
                    self.server.route_trigger_opts[nid]=route_opts
                self.server.settings_changed()
                return self.reply(200,{'ok':True,'trigger_at':trig_ts})
            if path=='/api/admin/tasks/run' and method=='POST':
                body=self.body()
                kind=parse_task_kind(body.get('kind'))
                req_ids=parse_target_node_ids(body.get('node_ids'))
                task_opts=parse_route_options(body.get('options')) if kind=='route' else {}
                now=int(time.time())
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    valid_ids=resolve_connected_node_ids(c, req_ids, now_ts=now, enforce_quota=True)
                    for nid in valid_ids:
                        audit(c, f'{kind}_trigger', nid)
                tmap=trigger_map_for_kind(self.server, kind)
                trig_ts=now
                with self.server.live_lock:
                    for nid in valid_ids:
                        trig_ts=bump_node_trigger(tmap, nid, now)
                        if kind=='route':
                            self.server.route_trigger_opts[nid]=task_opts
                self.server.settings_changed()
                return self.reply(200,{'ok':True,'kind':kind,'triggered':len(valid_ids),'node_ids':valid_ids,'trigger_at':trig_ts,'options':task_opts})
            if path=='/api/admin/scheduled-tasks':
                if method=='GET':
                    qs=parse_qs(urlsplit(self.path).query)
                    raw_kind=(qs.get('kind') or [''])[0].strip()
                    if raw_kind and raw_kind not in SCHEDULED_TASK_KINDS:
                        raise Problem(400,'任务类型筛选参数无效')
                    now=int(time.time())
                    with self.server.connection() as c:
                        c.execute('BEGIN IMMEDIATE')
                        expire_and_prune_scheduled_tasks(c, now)
                        counts={k:0 for k in SCHEDULED_TASK_KINDS}
                        for cr in c.execute("SELECT kind, count(*) AS cnt FROM scheduled_tasks WHERE status='pending' GROUP BY kind").fetchall():
                            if cr['kind'] in counts:
                                counts[cr['kind']]=cr['cnt']
                        base_sql=(
                            "SELECT s.id,s.kind,s.node_id,s.run_at,s.status,s.created_at,s.dispatched_at,s.options_json,"
                            "n.name AS node_name,n.location AS node_location,n.group_name AS node_group,"
                            "n.geo_json,n.last_seen,n.agent_hash "
                            "FROM scheduled_tasks s LEFT JOIN nodes n ON n.id=s.node_id "
                        )
                        if raw_kind:
                            p_rows=c.execute(base_sql+"WHERE s.status='pending' AND s.kind=? ORDER BY s.run_at ASC,s.id ASC LIMIT 200",(raw_kind,)).fetchall()
                            h_rows=c.execute(base_sql+"WHERE s.status!='pending' AND s.kind=? ORDER BY COALESCE(s.dispatched_at,s.run_at) DESC,s.id DESC LIMIT 30",(raw_kind,)).fetchall()
                        else:
                            p_rows=c.execute(base_sql+"WHERE s.status='pending' ORDER BY s.run_at ASC,s.id ASC LIMIT 200").fetchall()
                            h_rows=c.execute(base_sql+"WHERE s.status!='pending' ORDER BY COALESCE(s.dispatched_at,s.run_at) DESC,s.id DESC LIMIT 40").fetchall()
                    tasks=[serialize_scheduled_task(r, now) for r in (*p_rows, *h_rows)]
                    return self.reply(200,{'tasks':tasks,'pending_counts':counts,'server_time':now})
                if method=='POST':
                    body=self.body()
                    kind=parse_task_kind(body.get('kind'))
                    req_ids=parse_target_node_ids(body.get('node_ids'), limit=100)
                    sched_opts=parse_route_options(body.get('options')) if kind=='route' else {}
                    sched_opts_json=json.dumps(sched_opts,ensure_ascii=False,separators=(',',':')) if sched_opts else None
                    run_at=body.get('run_at')
                    now=int(time.time())
                    if type(run_at) is not int:
                        raise Problem(400,'计划执行时间格式无效')
                    if run_at < now - 60:
                        raise Problem(400,'请选择未来的执行时间')
                    if run_at > now + MAX_SCHEDULE_AHEAD_SECONDS:
                        raise Problem(400,'定时预约最多支持未来 30 天内')
                    created_ids: list[int]=[]
                    updated_ids: list[int]=[]
                    with self.server.node_mutation() as (c, prepare):
                        prepare(*req_ids)
                        expire_and_prune_scheduled_tasks(c, now)
                        valid_ids=resolve_connected_node_ids(c, req_ids, now_ts=now, enforce_quota=True)
                        pending_total=c.execute("SELECT count(*) FROM scheduled_tasks WHERE status='pending'").fetchone()[0]
                        if pending_total + len(valid_ids) > MAX_PENDING_SCHEDULED_TASKS:
                            raise Problem(429,f'待执行预约任务已达上限（{MAX_PENDING_SCHEDULED_TASKS} 条），请先取消不需要的任务')
                        for nid in valid_ids:
                            dup=c.execute(
                                "SELECT id FROM scheduled_tasks WHERE kind=? AND node_id=? AND status='pending' AND abs(run_at-?)<60 AND COALESCE(options_json,'')=COALESCE(?,'') LIMIT 1",
                                (kind, nid, run_at, sched_opts_json),
                            ).fetchone()
                            if dup:
                                c.execute('UPDATE scheduled_tasks SET run_at=? WHERE id=?',(run_at, dup['id']))
                                updated_ids.append(dup['id'])
                            else:
                                tid=c.execute(
                                    "INSERT INTO scheduled_tasks(kind,node_id,run_at,status,created_at,options_json) VALUES(?,?,?,'pending',?,?)",
                                    (kind, nid, run_at, now, sched_opts_json),
                                ).lastrowid
                                created_ids.append(tid)
                            audit(c,'task_schedule',nid)
                    return self.reply(201,{'ok':True,'kind':kind,'run_at':run_at,'created':len(created_ids),'updated':len(updated_ids),'task_ids':created_ids+updated_ids})
            st_match=re.fullmatch(r'/api/admin/scheduled-tasks/([1-9]\d{0,14})/(cancel|delete)',path)
            if st_match and method=='POST':
                self.body()
                tid, st_action=int(st_match[1]), st_match[2]
                with self.server.node_mutation() as (c, prepare):
                    row=c.execute('SELECT id,node_id,status FROM scheduled_tasks WHERE id=?',(tid,)).fetchone()
                    if not row: raise Problem(404,'预约任务不存在')
                    prepare(row['node_id'])
                    if st_action=='cancel':
                        if row['status']!='pending':
                            raise Problem(409,'该预约任务已执行或已取消')
                        c.execute("UPDATE scheduled_tasks SET status='cancelled' WHERE id=?",(tid,))
                        audit(c,'task_cancel',row['node_id'])
                    else:
                        c.execute('DELETE FROM scheduled_tasks WHERE id=?',(tid,))
                        if row['status']=='pending':
                            audit(c,'task_cancel',row['node_id'])
                return self.reply(200,{'ok':True})
            if path=='/api/admin/block/overview' and method=='GET':
                with self.server.connection() as c:
                    bcfg=load_block_config(c)
                    states=query_block_summaries(c,public=False)
                return self.reply(200,{'config':bcfg,'presets':block_presets(),'blocks':{str(k):v for k,v in states.items()}})
            if path=='/api/admin/block/config':
                if method=='GET':
                    with self.server.connection() as c:
                        bcfg=load_block_config(c)
                    return self.reply(200,{'config':bcfg,'presets':block_presets()})
                if method=='POST':
                    body=self.body(65536)
                    allow_lb=self.server.public_url.startswith('http://')
                    trigger_all=bool(body.get('trigger_all',False))
                    raw_nids=body.get('node_ids')
                    target_nids=parse_target_node_ids(raw_nids) if raw_nids is not None else None
                    now=int(time.time())
                    with self.server.connection() as c:
                        c.execute('BEGIN IMMEDIATE')
                        existing=load_block_config(c)
                        try: cfg=validate_block_config(body,allow_loopback=allow_lb,existing=existing)
                        except ValueError as e: raise Problem(400,str(e)) from None
                        save_block_config(c,cfg)
                        audit(c,'block_config_save')
                        if target_nids is not None:
                            node_ids=resolve_connected_node_ids(c,target_nids)
                        elif trigger_all:
                            node_ids=[r['id'] for r in c.execute('SELECT id FROM nodes WHERE agent_hash IS NOT NULL')]
                        else:
                            node_ids=[]
                    if node_ids:
                        with self.server.live_lock:
                            for nid in node_ids:
                                bump_node_trigger(self.server.block_triggers, nid, now)
                    self.server.settings_changed()
                    return self.reply(200,{'ok':True,'config':cfg,'triggered':len(node_ids)})
            if path=='/api/admin/block/trigger' and method=='POST':
                body=self.body()
                raw_nids=body.get('node_ids')
                target_nids=parse_target_node_ids(raw_nids) if raw_nids is not None else None
                now=int(time.time())
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    if target_nids is not None:
                        node_ids=resolve_connected_node_ids(c,target_nids)
                    else:
                        node_ids=[r['id'] for r in c.execute('SELECT id FROM nodes WHERE agent_hash IS NOT NULL')]
                    audit(c,'block_trigger')
                if node_ids:
                    with self.server.live_lock:
                        for nid in node_ids:
                            bump_node_trigger(self.server.block_triggers, nid, now)
                self.server.settings_changed()
                return self.reply(200,{'ok':True,'triggered':len(node_ids)})
            block_trig=re.fullmatch(r'/api/admin/nodes/([1-9]\d{0,14})/block/trigger',path)
            if block_trig and method=='POST':
                self.body()
                nid=int(block_trig[1]); now=int(time.time())
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    node=c.execute('SELECT agent_hash FROM nodes WHERE id=?',(nid,)).fetchone()
                    if not node: raise Problem(404,'机器不存在')
                    if not node['agent_hash']: raise Problem(409,'该机器尚未接入 Agent，请先在 VPS 执行接入命令')
                    audit(c,'block_trigger',nid)
                with self.server.live_lock:
                    trig_ts=bump_node_trigger(self.server.block_triggers, nid, now)
                self.server.settings_changed()
                return self.reply(200,{'ok':True,'trigger_at':trig_ts})
            if path=='/api/admin/route/config':
                if method=='GET':
                    with self.server.connection() as c:
                        rcfg=load_route_config(c)
                    return self.reply(200,{
                        'config': rcfg,
                        'provinces': list(CN_PROVINCES),
                        'carriers': list(ROUTE_CARRIERS),
                        'total_targets': len(ALL_ROUTE_TARGETS),
                    })
                if method=='POST':
                    body=self.body()
                    trigger_all=bool(body.get('trigger_all',False))
                    legacy_direct_trigger = ('targets' not in body and 'node_ids' in body and 'trigger_all' not in body)
                    raw_trig_nids=body.get('trigger_node_ids')
                    explicit_trig_nids=parse_target_node_ids(raw_trig_nids) if raw_trig_nids is not None else None
                    now=int(time.time())
                    with self.server.connection() as c:
                        c.execute('BEGIN IMMEDIATE')
                        existing_rcfg=load_route_config(c)
                        try: cfg=validate_route_config(body, c=c, existing=existing_rcfg)
                        except ValueError as e: raise Problem(400,str(e)) from None
                        save_route_config(c,cfg)
                        audit(c,'route_config_save')
                        if not cfg['targets']:
                            node_ids=[]
                        elif explicit_trig_nids is not None:
                            node_ids=resolve_connected_node_ids(c, explicit_trig_nids)
                        elif legacy_direct_trigger and cfg['node_ids']:
                            node_ids=resolve_connected_node_ids(c, list(cfg['node_ids']))  # type: ignore[arg-type]
                        elif trigger_all:
                            if cfg['node_ids']:
                                ph=','.join('?' for _ in cfg['node_ids'])  # type: ignore[union-attr]
                                node_ids=[r['id'] for r in c.execute(f'SELECT id FROM nodes WHERE agent_hash IS NOT NULL AND id IN ({ph})', tuple(cfg['node_ids']))]  # type: ignore[arg-type]
                            else:
                                node_ids=[]
                        else:
                            node_ids=[]
                    if node_ids:
                        with self.server.live_lock:
                            for nid in node_ids:
                                bump_node_trigger(self.server.route_triggers, nid, now)
                                self.server.route_trigger_opts[nid]={}
                    self.server.settings_changed()
                    return self.reply(200,{'ok':True,'config':cfg,'triggered':len(node_ids)})
            if path=='/api/admin/ipquality/config':
                if method=='GET':
                    with self.server.connection() as c:
                        icfg=load_ipq_config(c)
                    return self.reply(200,{'config':mask_ipq_config(icfg)})
                if method=='POST':
                    body=self.body()
                    trigger_all=bool(body.get('trigger_all',False))
                    raw_nids=body.get('node_ids')
                    target_nids=parse_target_node_ids(raw_nids) if raw_nids is not None else None
                    now=int(time.time())
                    with self.server.connection() as c:
                        c.execute('BEGIN IMMEDIATE')
                        existing=load_ipq_config(c)
                        try: cfg=validate_and_merge_ipq_config(body,existing)
                        except ValueError as e: raise Problem(400,str(e)) from None
                        save_ipq_config(c,cfg)
                        audit(c,'ipquality_config_save')
                        if target_nids is not None:
                            node_ids=resolve_connected_node_ids(c, target_nids)
                        elif trigger_all:
                            node_ids=[r['id'] for r in c.execute('SELECT id FROM nodes WHERE agent_hash IS NOT NULL')]
                        else:
                            node_ids=[]
                    if node_ids:
                        with self.server.live_lock:
                            for nid in node_ids:
                                bump_node_trigger(self.server.ipquality_triggers, nid, now)
                    self.server.settings_changed()
                    return self.reply(200,{'ok':True,'config':mask_ipq_config(cfg),'triggered':len(node_ids)})
            if path=='/api/admin/speed/config':
                if method=='GET':
                    with self.server.connection() as c:
                        scfg=load_speed_config(c)
                    return self.reply(200,{
                        'config': scfg,
                        'provinces': [p for p, _ in SPEED_PROVINCES],
                        'carriers': list(SPEED_CARRIERS),
                        'max_targets': MAX_SELECTED_SPEED_TARGETS,
                    })
                if method=='POST':
                    body=self.body()
                    try: cfg=validate_speed_config(body)
                    except ValueError as e: raise Problem(400,str(e)) from None
                    trigger_all=bool(body.get('trigger_all',False))
                    raw_nids=body.get('node_ids')
                    target_nids=parse_target_node_ids(raw_nids) if raw_nids is not None else None
                    now=int(time.time())
                    with self.server.connection() as c:
                        c.execute('BEGIN IMMEDIATE')
                        save_speed_config(c,cfg)
                        audit(c,'speed_config_save')
                        if not cfg['targets']:
                            node_ids=[]
                        elif target_nids is not None:
                            node_ids=resolve_connected_node_ids(c, target_nids)
                        elif trigger_all:
                            node_ids=[r['id'] for r in c.execute('SELECT id FROM nodes WHERE agent_hash IS NOT NULL')]
                        else:
                            node_ids=[]
                    if node_ids:
                        with self.server.live_lock:
                            for nid in node_ids:
                                bump_node_trigger(self.server.speed_triggers, nid, now)
                    self.server.settings_changed()
                    return self.reply(200,{'ok':True,'config':cfg,'triggered':len(node_ids)})
            if path=='/api/admin/latency/cn-display':
                if method=='GET':
                    with self.server.connection() as c:
                        cfg=load_cn_latency_display(c)
                    return self.reply(200,{
                        'items': cfg['items'],
                        'node_ids': cfg['node_ids'],
                        'interval_sec': cfg['interval_sec'],
                        'max_fast_provinces': MAX_FAST_CN_PROVINCES,
                        'provinces': list(CN_PROVINCES),
                        'carriers': list(CN_DISPLAY_CARRIERS),
                    })
                if method=='POST':
                    body=self.body()
                    with self.server.connection() as c:
                        c.execute('BEGIN IMMEDIATE')
                        existing_cfg=load_cn_latency_display(c)
                        try: cfg=validate_cn_latency_display(c, body, existing=existing_cfg)
                        except ValueError as e: raise Problem(400,str(e)) from None
                        save_cn_latency_display(c,cfg)
                        audit(c,'cn_latency_display_save')
                    self.server.targets_changed()
                    return self.reply(200,{
                        'ok': True,
                        'items': cfg['items'],
                        'node_ids': cfg['node_ids'],
                        'interval_sec': cfg['interval_sec'],
                    })
            if path=='/api/admin/latency/intl-config':
                if method=='GET':
                    with self.server.connection() as c:
                        cfg=load_intl_latency_config(c)
                        intl_cnt=c.execute("SELECT count(*) FROM observation_targets WHERE category='intl' AND enabled=1").fetchone()[0]
                    return self.reply(200,{
                        'node_ids': cfg['node_ids'],
                        'target_count': int(intl_cnt),
                    })
                if method=='POST':
                    body=self.body()
                    with self.server.connection() as c:
                        c.execute('BEGIN IMMEDIATE')
                        try: cfg=validate_intl_latency_config(c,body)
                        except ValueError as e: raise Problem(400,str(e)) from None
                        save_intl_latency_config(c,cfg)
                        audit(c,'intl_latency_config_save',detail=f"{len(cfg['node_ids'])} 台机器" if cfg['node_ids'] else '关闭')
                    self.server.targets_changed()
                    return self.reply(200,{'ok':True,'node_ids':cfg['node_ids']})
            if path=='/api/admin/targets':
                if method=='GET':
                    with self.server.connection() as c:
                        rows=c.execute('SELECT * FROM observation_targets ORDER BY category,sort_order,region,id').fetchall()
                        counts=self.server.target_sample_counts(c)
                        tn_map={}
                        for tn in c.execute('SELECT target_id,node_id FROM target_nodes ORDER BY node_id').fetchall():
                            tn_map.setdefault(tn['target_id'],[]).append(tn['node_id'])
                        node_eps=[]
                        now_ep=int(time.time())
                        for nr in c.execute('SELECT id,name,location,last_seen,agent_hash,public_ipv4,public_ipv6 FROM nodes ORDER BY sort_order ASC, id ASC').fetchall():
                            seen=nr['last_seen']
                            st='online' if (nr['agent_hash'] and seen and now_ep-seen<ONLINE_SECONDS) else ('offline' if seen else 'pending')
                            node_eps.append({
                                'id': nr['id'],
                                'name': nr['name'],
                                'location': nr['location'],
                                'status': st,
                                'ipv4': nr['public_ipv4'] or '',
                                'ipv6': nr['public_ipv6'] or '',
                            })
                    def _target_out(r):
                        cnt=counts.get(r['id']) or {}
                        v4=int(cnt.get('ipv4',0)); v6=int(cnt.get('ipv6',0))
                        out=dict(r,trace_enabled=bool(r['trace_enabled']),enabled=bool(r['enabled']),node_ids=tn_map.get(r['id'],[]),recent_samples=v4+v6,recent_v4=v4,recent_v6=v6)
                        if r['category']=='custom':
                            out['family']=infer_custom_target_family(r['host'],r['name'],has_v4=v4>0,has_v6=v6>0)
                        return out
                    return self.reply(200,{
                        'targets':[_target_out(r) for r in rows],
                        'node_endpoints':node_eps,
                    })
                if method=='POST':
                    body=self.body(); allow_lb=self.server.public_url.startswith('http://')
                    try: cfg=validate_target(body,allow_loopback=allow_lb)
                    except ValueError as e: raise Problem(400,str(e)) from None
                    with self.server.connection() as c:
                        c.execute('BEGIN IMMEDIATE')
                        if c.execute('SELECT count(*) FROM observation_targets').fetchone()[0]>=MAX_TARGETS: raise Problem(400,f'观测端点最多支持 {MAX_TARGETS} 个，请先删除不用的自定义任务或测速点')
                        if cfg['peer_node_id'] is not None and not c.execute('SELECT 1 FROM nodes WHERE id=?',(cfg['peer_node_id'],)).fetchone(): raise Problem(400,'绑定的目标节点不存在')
                        bind_ids=cfg['node_ids'] or []
                        if cfg['category']=='custom' and bind_ids:
                            ph=','.join('?' for _ in bind_ids)
                            found={r[0] for r in c.execute(f'SELECT id FROM nodes WHERE id IN ({ph})',(*bind_ids,)).fetchall()}
                            if len(found)!=len(bind_ids): raise Problem(400,'关联机器列表中包含不存在的机器')
                        existing = custom_target_rows(c) if cfg['category']=='custom' and not cfg['sort_order'] else []
                        tid=next_target_id(c)
                        c.execute(
                            'INSERT INTO observation_targets(id,name,category,region,carrier,host,port,peer_node_id,trace_enabled,enabled,protocol,interval_sec,sort_order,created_at) '
                            'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                            (tid,cfg['name'],cfg['category'],cfg['region'],cfg['carrier'],cfg['host'],cfg['port'],cfg['peer_node_id'],cfg['trace_enabled'],cfg['enabled'],cfg['protocol'],cfg['interval_sec'],cfg['sort_order'],int(time.time())),
                        )
                        if any(int(r['sort_order'] or 0) > 0 for r in existing):
                            ordered = ordered_custom_targets(existing, self.server.target_sample_counts(c))
                            ids = [t['id'] for t in ordered]
                            pos = len(ids)
                            if infer_custom_target_family(cfg['host'], cfg['name']) == 'ipv4':
                                pos = max((i for i, t in enumerate(ordered, 1) if t['family'] == 'ipv4'), default=0)
                            ids.insert(pos, tid)
                            save_custom_order(c, ids)
                        if cfg['category']=='custom' and bind_ids:
                            c.executemany('INSERT OR IGNORE INTO target_nodes(target_id,node_id) VALUES(?,?)',[(tid,nid) for nid in bind_ids])
                            if body.get('set_as_overview') is True:
                                apply_target_to_nodes_overview(c, tid, bind_ids)
                        t_det=' · '.join(x for x in (cfg['category'], cfg['region']+cfg['carrier'], cfg['protocol'].upper(), f"{cfg['interval_sec']}s") if x)
                        audit(c,'target_create',None,target_name=f"端点「{cfg['name']}」",detail=t_det)
                    self.server.targets_changed()
                    return self.reply(201,{'id':tid})
            if method=='POST' and path=='/api/admin/targets/batch-toggle':
                body = self.body()
                raw_en = body.get('enable_ids') if body.get('enable_ids') is not None else []
                raw_dis = body.get('disable_ids') if body.get('disable_ids') is not None else []
                if (not isinstance(raw_en, list) or not isinstance(raw_dis, list)
                        or len(raw_en) > MAX_TARGETS or len(raw_dis) > MAX_TARGETS
                        or any(type(x) is not int or x < 1 for x in raw_en)
                        or any(type(x) is not int or x < 1 for x in raw_dis)):
                    raise Problem(400, '批量启停参数格式无效')
                en_set = set(raw_en)
                dis_set = set(raw_dis) - en_set
                if not en_set and not dis_set:
                    return self.reply(200, {'ok': True, 'enabled': 0, 'disabled': 0})
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    en_cnt = dis_cnt = 0
                    if en_set:
                        ph = ','.join('?' for _ in en_set)
                        en_cnt = c.execute(
                            f"UPDATE observation_targets SET enabled=1 WHERE category!='custom' AND enabled=0 AND id IN ({ph})",
                            (*sorted(en_set),),
                        ).rowcount
                    if dis_set:
                        ph = ','.join('?' for _ in dis_set)
                        dis_cnt = c.execute(
                            f"UPDATE observation_targets SET enabled=0 WHERE category!='custom' AND enabled=1 AND id IN ({ph})",
                            (*sorted(dis_set),),
                        ).rowcount
                    if en_cnt or dis_cnt:
                        audit(c, 'target_edit', None, target_name='全球测速点批量启停', detail=f'启用 {en_cnt} · 停用 {dis_cnt}')
                if en_cnt or dis_cnt:
                    self.server.targets_changed()
                return self.reply(200, {'ok': True, 'enabled': en_cnt, 'disabled': dis_cnt})
            if method=='POST' and path=='/api/admin/targets/reorder':
                body = self.body()
                mode = body.get('mode', 'manual')
                target_ids = None
                if mode != 'auto_group':
                    target_ids = body.get('target_ids')
                    if (mode != 'manual' or not isinstance(target_ids, list) or not 1 <= len(target_ids) <= MAX_TARGETS
                            or any(type(x) is not int or x < 1 for x in target_ids)):
                        raise Problem(400, '自定义任务排序列表无效')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    final_ids = reorder_custom_targets(c, self.server.target_sample_counts(c), target_ids)
                self.server.targets_changed()
                return self.reply(200, {'ok': True, 'order': final_ids})
            if method=='POST' and path=='/api/admin/targets/sync-zstatic':
                body=self.body()
                mode=body.get('mode','dualstack')
                source=body.get('source','online')
                fallback=bool(body.get('fallback_builtin',True))
                if mode not in ('dualstack','ipv4','ipv6') or source not in ('online','builtin'):
                    raise Problem(400,'同步参数无效，仅支持 dualstack / ipv4 / ipv6')
                used_source=source
                updated_at=ZSTATIC_BUILTIN_UPDATED_AT
                fallback_reason=''
                if source=='online':
                    try:
                        targets, updated_at=fetch_zstatic_catalog(mode=mode)
                    except (RuntimeError, ValueError) as exc:
                        if not fallback:
                            raise Problem(502,str(exc)) from None
                        targets=builtin_zstatic_targets(mode=mode)
                        used_source='builtin'
                        updated_at=ZSTATIC_BUILTIN_UPDATED_AT
                        fallback_reason=str(exc)
                else:
                    targets=builtin_zstatic_targets(mode=mode)
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    try: stats=sync_zstatic_targets(c, targets)
                    except ValueError as exc: raise Problem(400,str(exc)) from None
                    audit(c,'target_sync_zstatic')
                self.server.targets_changed()
                return self.reply(200,{'ok':True,'source':used_source,'mode':mode,'updated_at':updated_at,'fallback_reason':fallback_reason,**stats})
            if method=='POST' and path=='/api/admin/targets/sync-intl':
                body=self.body()
                raw_groups=body.get('groups')
                groups=None
                if raw_groups is not None:
                    if not isinstance(raw_groups,list) or not all(isinstance(g,str) for g in raw_groups):
                        raise Problem(400,'groups 参数格式无效')
                    groups=tuple(raw_groups)
                targets=builtin_intl_targets(groups)
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    try: stats=sync_intl_targets(c, targets)
                    except ValueError as exc: raise Problem(400,str(exc)) from None
                    audit(c,'target_sync_intl')
                self.server.targets_changed()
                return self.reply(200,{'ok':True,**stats})
            tmatch=re.fullmatch(r'/api/admin/targets/([1-9]\d{0,14})/(edit|delete)',path)
            if tmatch and method=='POST':
                tid, taction=int(tmatch[1]), tmatch[2]; body=self.body()
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    existing=c.execute('SELECT * FROM observation_targets WHERE id=?',(tid,)).fetchone()
                    if not existing: raise Problem(404,'观测端点不存在')
                    if taction=='delete':
                        c.execute('DELETE FROM target_nodes WHERE target_id=?',(tid,))
                        enqueue_latency_purge(c, 'target', tid)
                        c.execute('DELETE FROM route_traces WHERE target_id=?',(tid,))
                        c.execute('DELETE FROM route_changes WHERE target_id=?',(tid,))
                        c.execute('DELETE FROM observation_targets WHERE id=?',(tid,))
                        prune_overview_latency_for_target(c, tid, keep_node_ids=set())
                        audit(c,'target_delete',None,target_name=f"端点「{existing['name']}」",detail=existing['category'])
                    else:
                        merged={k:body.get(k,existing[k]) for k in ('name','category','region','carrier','host','port','peer_node_id','trace_enabled','enabled','protocol','interval_sec','sort_order')}
                        if 'target' in body: merged['target']=body['target']
                        if 'node_ids' in body: merged['node_ids']=body['node_ids']
                        try: cfg=validate_target(merged,allow_loopback=self.server.public_url.startswith('http://'))
                        except ValueError as e: raise Problem(400,str(e)) from None
                        if cfg['peer_node_id'] is not None and not c.execute('SELECT 1 FROM nodes WHERE id=?',(cfg['peer_node_id'],)).fetchone(): raise Problem(400,'绑定的目标节点不存在')
                        if cfg['category']=='custom' and cfg['node_ids'] is not None:
                            bind_ids=cfg['node_ids']
                            if bind_ids:
                                ph=','.join('?' for _ in bind_ids)
                                found={r[0] for r in c.execute(f'SELECT id FROM nodes WHERE id IN ({ph})',(*bind_ids,)).fetchall()}
                                if len(found)!=len(bind_ids): raise Problem(400,'关联机器列表中包含不存在的机器')
                            c.execute('DELETE FROM target_nodes WHERE target_id=?',(tid,))
                            if bind_ids:
                                c.executemany('INSERT OR IGNORE INTO target_nodes(target_id,node_id) VALUES(?,?)',[(tid,nid) for nid in bind_ids])
                            prune_overview_latency_for_target(c, tid, keep_node_ids=set(bind_ids))
                        elif cfg['category']!='custom':
                            c.execute('DELETE FROM target_nodes WHERE target_id=?',(tid,))
                            prune_overview_latency_for_target(c, tid, keep_node_ids=set())
                        c.execute(
                            'UPDATE observation_targets SET name=?,category=?,region=?,carrier=?,host=?,port=?,peer_node_id=?,trace_enabled=?,enabled=?,protocol=?,interval_sec=?,sort_order=? WHERE id=?',
                            (cfg['name'],cfg['category'],cfg['region'],cfg['carrier'],cfg['host'],cfg['port'],cfg['peer_node_id'],cfg['trace_enabled'],cfg['enabled'],cfg['protocol'],cfg['interval_sec'],cfg['sort_order'],tid),
                        )
                        set_as_overview = body.get('set_as_overview')
                        if cfg['category']=='custom' and isinstance(set_as_overview, bool):
                            active_nids = cfg['node_ids'] if cfg['node_ids'] is not None else [
                                r['node_id'] for r in c.execute('SELECT node_id FROM target_nodes WHERE target_id=?', (tid,)).fetchall()
                            ]
                            if set_as_overview:
                                apply_target_to_nodes_overview(c, tid, active_nids)
                            else:
                                remove_target_from_nodes_overview(c, tid, active_nids)
                        t_det=' · '.join(x for x in (cfg['category'], cfg['region']+cfg['carrier'], cfg['protocol'].upper(), f"{cfg['interval_sec']}s") if x)
                        audit(c,'target_edit',None,target_name=f"端点「{cfg['name']}」",detail=t_det)
                if taction == 'delete':
                    self.server.wake_latency_purge()
                self.server.targets_changed()
                return self.reply(200,{'ok':True})
            ncustom=re.fullmatch(r'/api/admin/nodes/([1-9]\d{0,14})/custom-targets',path)
            if ncustom and method=='POST':
                nid=int(ncustom[1]); body=self.body()
                raw_tids=body.get('target_ids')
                if not isinstance(raw_tids,list) or len(raw_tids)>MAX_TARGETS or any(type(x) is not int or x<1 for x in raw_tids):
                    raise Problem(400,'自定义任务 ID 列表格式无效')
                uniq_tids=list(dict.fromkeys(raw_tids))
                with self.server.node_mutation() as (c, prepare):
                    prepare(nid)
                    if not c.execute('SELECT 1 FROM nodes WHERE id=?',(nid,)).fetchone(): raise Problem(404,'机器不存在')
                    if uniq_tids:
                        ph=','.join('?' for _ in uniq_tids)
                        found={r[0] for r in c.execute(f"SELECT id FROM observation_targets WHERE category='custom' AND id IN ({ph})",(*uniq_tids,)).fetchall()}
                        if len(found)!=len(uniq_tids): raise Problem(400,'包含不存在或非自定义类别的任务')
                    c.execute('DELETE FROM target_nodes WHERE node_id=?',(nid,))
                    if uniq_tids:
                        c.executemany('INSERT OR IGNORE INTO target_nodes(target_id,node_id) VALUES(?,?)',[(tid,nid) for tid in uniq_tids])
                    prune_overview_latency_for_node(c, nid, set(uniq_tids))
                    audit(c,'node_custom_targets',nid)
                self.server.targets_changed(nid)
                self.server.node_changed(nid)
                return self.reply(200,{'ok':True,'target_ids':uniq_tids})
            novlat=re.fullmatch(r'/api/admin/nodes/([1-9]\d{0,14})/overview-latency',path)
            if novlat and method=='POST':
                nid=int(novlat[1]); body=self.body()
                with self.server.node_mutation() as (c, prepare):
                    prepare(nid)
                    if not c.execute('SELECT 1 FROM nodes WHERE id=?',(nid,)).fetchone(): raise Problem(404,'机器不存在')
                    cfg=validate_overview_latency_payload(c, nid, body)
                    _save_overview_latency(c, nid, cfg)
                    audit(c,'node_overview_latency',nid)
                self.server.invalidate_public_nodes()
                self.server.node_changed(nid)
                return self.reply(200,{'ok':True,'overview_latency':cfg})
            if method=='POST' and path=='/api/admin/enrollments':
                ebody=self.body(); now=int(time.time()); token=secret(); deadline=now+REGISTER_SECONDS
                bridge = self.app.forwarder_bridge
                mode = ebody.get('access_mode') or ('full' if bridge.enabled else 'probe_only')
                if mode not in ('probe_only', 'full', 'forward_only'):
                    raise Problem(400, '无效的接入模式')
                if mode != 'probe_only' and not self.app.forwarder_bridge.enabled:
                    raise Problem(400, '转发服务桥接未启用')
                auto_pub=ebody.get('auto_publish', True)
                if type(auto_pub) is not bool: raise Problem(400,'auto_publish 格式错误')
                preset = enrollment_preset(ebody)
                ticket = warning = None
                if mode == 'forward_only':
                    if not preset['name']:
                        raise Problem(400, '请填写机器名称')
                    cfg = validate_forwarder_enroll_config(ebody.get('forwarder_config'))
                    ticket = self._forwarder_ticket(preset['name'], cfg, auto=False)
                    with self.server.connection() as c:
                        nid = create_forwarder_asset(c, preset)
                    self.server.node_changed()
                    return self.reply(200, {'access_mode': mode, 'node_id': nid, 'forwarder_ticket': ticket,
                                            'combined_command': ticket['command'], 'expires_at': deadline,
                                            'public_url': self.server.public_url})
                if mode == 'full':
                    with self.server.connection() as c:
                        if c.execute('SELECT count(*) FROM quick_enrollments WHERE expires>?', (now,)).fetchone()[0] >= 256:
                            raise Problem(429, '未使用的接入命令已达上限，旧命令 15 分钟后自动失效，请稍后再生成')
                    cfg = validate_forwarder_enroll_config(ebody.get('forwarder_config'), allow_auto=True)
                    try:
                        ticket = self._forwarder_ticket(preset['name'], cfg)
                    except ForwarderBridgeError as exc:
                        if exc.status != 502 or cfg != validate_forwarder_enroll_config({}, allow_auto=True):
                            raise
                        warning = str(exc)
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    store_enrollment(c, token, now, deadline, auto_pub, preset)
                    if ticket:
                        c.execute('INSERT INTO forwarder_pending_tickets(ticket_key,forwarder_token,monitor_node_id,created_at) '
                                  'VALUES (?,?,NULL,?)', (digest(token), ticket['token'], now))
                result = {'token': token, 'expires_at': deadline, 'public_url': self.server.public_url,
                          'auto_publish': auto_pub, 'preset': preset}
                if warning:
                    result.update(access_mode='probe_only', forwarder_warning=warning)
                if ticket is not None:
                    monitor_cmd = build_monitor_install_shell(self.server.public_url, token)
                    result.update(access_mode=mode, forwarder_ticket=ticket,
                                  combined_command=build_unified_install_command(ticket['command'], monitor_cmd))
                return self.reply(200, result)
            if method=='POST' and path=='/api/admin/enrollments/preset':
                ebody=self.body(); now=int(time.time()); token=ebody.get('token')
                if not isinstance(token,str) or not TOKEN_RE.fullmatch(token): raise Problem(400,'接入令牌格式无效')
                auto_pub=ebody.get('auto_publish', True)
                if type(auto_pub) is not bool: raise Problem(400,'auto_publish 格式错误')
                preset = enrollment_preset(ebody)
                preset_blob=json.dumps(preset,ensure_ascii=False) if any(preset.values()) else None
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    cur=c.execute('UPDATE quick_enrollments SET auto_publish=?, preset_json=? WHERE hash=? AND expires>?',(1 if auto_pub else 0,preset_blob,digest(token),now))
                    if cur.rowcount==0: raise Problem(404,'接入令牌已使用或已过期，请重新生成命令')
                    pending = c.execute('SELECT forwarder_token FROM forwarder_pending_tickets WHERE ticket_key=?',
                                        (digest(token),)).fetchone()
                    bridge = self.app.forwarder_bridge
                    if pending and bridge.enabled:
                        cfg = validate_forwarder_enroll_config(ebody.get('forwarder_config'), allow_auto=True)
                if pending and bridge.enabled:
                    try:
                        bridge.update_enroll_ticket(pending[0], {'name': preset['name'], **cfg})
                    except ForwarderBridgeError as exc:
                        if exc.status != 404:
                            raise
                return self.reply(200,{'ok':True,'auto_publish':auto_pub,'preset':preset})
            if method=='GET' and path=='/api/admin/account':
                cur_hash=self.session_hash()
                with self.server.connection() as c:
                    summary=self._account_summary(c)
                    sessions=self._list_sessions(c,cur_hash)
                return self.reply(200,{'account':summary,'sessions':sessions,'reset_command':RESET_PASSWORD_COMMAND})
            if method=='POST' and path=='/api/admin/account/profile':
                payload=self.body()
                now=int(time.time())
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    row=c.execute('SELECT username,display_name,password_hash FROM admin_accounts WHERE id=1').fetchone()
                    if not row: raise Problem(500,'管理员账号未初始化')
                    next_display=text(payload,'display_name',40) if 'display_name' in payload else row['display_name']
                    if not next_display: next_display='管理员'
                    next_user=row['username']
                    if 'username' in payload:
                        cand=validate_admin_username(payload.get('username'))
                        if cand!=row['username']:
                            cur_pw=payload.get('current_password')
                            if not isinstance(cur_pw,str) or not verify_password(cur_pw,row['password_hash']):
                                raise Problem(401,'修改登录账号需要输入正确的当前密码')
                            next_user=cand
                    c.execute('UPDATE admin_accounts SET username=?, display_name=?, updated_at=? WHERE id=1',(next_user,next_display,now))
                    audit(c,'admin_profile_update')
                    summary=self._account_summary(c)
                return self.reply(200,{'ok':True,'account':summary})
            if method=='POST' and path=='/api/admin/account/password':
                payload=self.body()
                cur_pw=payload.get('current_password')
                new_pw=validate_admin_password(payload.get('new_password'),label='新密码')
                if not isinstance(cur_pw,str) or not cur_pw: raise Problem(400,'请输入当前密码')
                if new_pw==cur_pw: raise Problem(400,'新密码不能与当前密码相同')
                now=int(time.time())
                cookie=None
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    row=c.execute('SELECT password_hash FROM admin_accounts WHERE id=1').fetchone()
                    if not row or not verify_password(cur_pw,row['password_hash']):
                        raise Problem(401,'当前密码不正确')
                    c.execute('UPDATE admin_accounts SET password_hash=?, must_change_password=0, updated_at=? WHERE id=1',(hash_password(new_pw),now))
                    if self.session_hash():
                        tok=self._rotate_session(c,now,clear_all=True)
                        cookie=self.session_cookie(tok,SESSION_SECONDS)
                    else:
                        c.execute('DELETE FROM admin_sessions')
                    audit(c,'admin_password_change')
                    summary=self._account_summary(c)
                if self.app.forwarder_bridge.enabled:
                    self.app.forwarder_bridge.sync_password(
                        str(summary.get('username') or 'admin'),
                        cur_pw,
                        new_pw,
                        session_token=self.forwarder_cookie_token(),
                    )
                return self.reply(200,{'ok':True,'account':summary},cookie)
            if method=='POST' and path=='/api/admin/account/reset-password':
                payload=self.body()
                cur_pw=payload.get('current_password')
                if not isinstance(cur_pw,str) or not cur_pw: raise Problem(400,'请输入当前密码以确认重置')
                now=int(time.time())
                cookie=None
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    row=c.execute('SELECT username,password_hash FROM admin_accounts WHERE id=1').fetchone()
                    if not row or not verify_password(cur_pw,row['password_hash']):
                        raise Problem(401,'当前密码不正确')
                    new_pw=generate_admin_password(16)
                    c.execute('UPDATE admin_accounts SET password_hash=?, must_change_password=0, updated_at=? WHERE id=1',(hash_password(new_pw),now))
                    if self.session_hash():
                        tok=self._rotate_session(c,now,clear_all=True)
                        cookie=self.session_cookie(tok,SESSION_SECONDS)
                    else:
                        c.execute('DELETE FROM admin_sessions')
                    audit(c,'admin_password_reset')
                    summary=self._account_summary(c)
                    uname=row['username']
                return self.reply(200,{'ok':True,'username':uname,'new_password':new_pw,'account':summary},cookie)
            if method=='POST' and path=='/api/admin/account/sessions/revoke-others':
                self.body()
                cur_hash=self.session_hash()
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    if cur_hash:
                        removed=c.execute('DELETE FROM admin_sessions WHERE hash!=?',(cur_hash,)).rowcount
                    else:
                        removed=c.execute('DELETE FROM admin_sessions').rowcount
                    if removed: audit(c,'admin_sessions_revoke')
                    summary=self._account_summary(c)
                    sessions=self._list_sessions(c,cur_hash)
                return self.reply(200,{'ok':True,'removed':removed,'account':summary,'sessions':sessions})
            if method=='GET' and path=='/api/admin/alerts':
                with self.server.connection() as c:
                    cfg=load_alert_config(c)
                    logs=query_alert_logs(c, limit=50)
                return self.reply(200,{'config':redact_alert_config(cfg),'logs':logs})
            if method=='POST' and path=='/api/admin/alerts':
                body=self.body(32768)
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    cur_cfg=load_alert_config(c)
                    try: next_cfg=validate_alert_config(body, cur_cfg, allow_loopback=self.server.public_url.startswith('http://'))
                    except ValueError as e: raise Problem(400,str(e)) from None
                    save_alert_config(c, next_cfg)
                    audit(c,'alert_config_save')
                return self.reply(200,{'ok':True,'config':redact_alert_config(next_cfg)})
            if method=='POST' and path=='/api/admin/alerts/test':
                body=self.body(32768)
                with self.server.connection() as c:
                    cur_cfg=load_alert_config(c)
                    try:
                        test_cfg=validate_alert_config(body, cur_cfg, allow_loopback=self.server.public_url.startswith('http://')) if body else cur_cfg
                    except ValueError as e: raise Problem(400,str(e)) from None
                    rows=c.execute('SELECT last_seen,agent_hash FROM nodes').fetchall()
                    now_ts=int(time.time())
                    online_cnt=sum(1 for r in rows if r['agent_hash'] and r['last_seen'] is not None and (now_ts-int(r['last_seen']))<ONLINE_SECONDS)
                res=self.server.alert_dispatcher.send_test_now(test_cfg, node_count=len(rows), online_count=online_cnt)
                with self.server.connection() as c:
                    logs=query_alert_logs(c, limit=50)
                if not res['ok']:
                    raise Problem(502, str(res.get('error') or '测试通知发送失败'))
                return self.reply(200,{'ok':True,'results':res['results'],'logs':logs})
            if method=='GET' and path=='/api/admin/report-interval':
                with self.server.connection() as c:
                    return self.reply(200,{'interval':load_report_interval(c),'choices':list(REPORT_INTERVAL_CHOICES)})
            if method=='POST' and path=='/api/admin/report-interval':
                seconds=self.body(1024).get('interval')
                if type(seconds) is not int or seconds not in REPORT_INTERVAL_CHOICES: raise Problem(400,'上报间隔无效')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    save_report_interval(c, seconds)
                    audit(c,'report_interval_save',detail=f'{seconds} 秒')
                self.server.settings_changed()
                return self.reply(200,{'ok':True,'interval':seconds})
            if method=='GET' and path=='/api/admin/branding':
                with self.server.connection() as c:
                    b_site=load_site_branding(c)
                return self.reply(200,{'branding':b_site})
            if method=='POST' and path=='/api/admin/branding':
                body=self.body(8192)
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    cur_site=load_site_branding(c)
                    try: next_site=validate_site_branding(body, cur_site)
                    except ValueError as e: raise Problem(400,str(e)) from None
                    save_site_branding(c, next_site)
                    audit(c,'branding_save',detail=str(next_site['site_name']))
                with self.server.live_lock:
                    self.server.public_nodes_cache = None
                return self.reply(200,{'ok':True,'branding':next_site})
            if method=='GET' and path=='/api/admin/backups':
                with self.server.connection() as c:
                    bcfg=load_backup_config(c)
                bdir=backups_dir_for(Path(self.server.db))
                return self.reply(200,{'config':bcfg,'backups':list_local_backups(bdir)})
            if method=='POST' and path=='/api/admin/backups/config':
                body=self.body(8192)
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    cur_b=load_backup_config(c)
                    try: next_b=validate_backup_config(body, cur_b)
                    except ValueError as e: raise Problem(400,str(e)) from None
                    save_backup_config(c, next_b)
                    audit(c,'backup_config_save')
                return self.reply(200,{'ok':True,'config':next_b})
            if method=='POST' and path=='/api/admin/backups/create':
                self.body()
                with self.server.connection() as c:
                    bcfg=load_backup_config(c)
                bdir=backups_dir_for(Path(self.server.db))
                try:
                    created=create_local_backup(
                        Path(self.server.db), bdir,
                        compress=bool(bcfg.get('compress', True)),
                        retention_count=int(bcfg.get('retention_count', 7)),
                    )
                except OSError as exc:
                    raise Problem(507, str(exc)) from None
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    c.execute("INSERT INTO app_settings(key,value) VALUES('last_auto_backup_at',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(str(int(time.time())),))
                    audit(c,'backup_create',detail=str(created.get('name') or ''))
                return self.reply(200,{'ok':True,'created':created,'backups':list_local_backups(bdir)})
            if method=='POST' and path=='/api/admin/backups/delete':
                body=self.body()
                bname=body.get('name')
                bdir=backups_dir_for(Path(self.server.db))
                target_file=resolve_backup_file(bdir, bname)
                if target_file is None: raise Problem(404,'备份文件不存在或名称无效')
                target_file.unlink(missing_ok=True)
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    audit(c,'backup_delete',detail=str(bname or ''))
                return self.reply(200,{'ok':True,'backups':list_local_backups(bdir)})
            if method=='GET' and path=='/api/admin/backups/export-db':
                qs=parse_qs(urlsplit(self.path).query)
                compress=qs.get('format',['gzip'])[0]!='raw'
                try:
                    snap_file, dl_name, _ = create_temp_snapshot(Path(self.server.db), compress=compress)
                except OSError as exc:
                    raise Problem(507, str(exc)) from None
                try:
                    with self.server.connection() as c:
                        c.execute('BEGIN IMMEDIATE')
                        audit(c,'backup_export_db',detail=dl_name)
                    ctype='application/gzip' if compress else 'application/x-sqlite3'
                    return self.send_file_download(snap_file, dl_name, ctype)
                finally:
                    shutil.rmtree(snap_file.parent, ignore_errors=True)
            if method=='GET' and path=='/api/admin/backups/export-config':
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    bundle=export_config_bundle(c, app_version=self.server.latest_agent_version)
                    audit(c,'backup_export_config')
                stamp=datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y%m%d-%H%M%S')
                tmp_dir=Path(backups_dir_for(Path(self.server.db))).parent / f'.cfg-{secrets.token_hex(4)}'
                tmp_dir.mkdir(parents=True, exist_ok=True)
                try:
                    out_file=tmp_dir / f'hop-config-{stamp}.json'
                    out_file.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding='utf-8')
                    return self.send_file_download(out_file, out_file.name, 'application/json; charset=utf-8')
                finally:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
            bk_dl=re.fullmatch(r'/api/admin/backups/download/([^/]+)',path)
            if method=='GET' and bk_dl:
                fname=unquote(bk_dl[1])
                bdir=backups_dir_for(Path(self.server.db))
                target_file=resolve_backup_file(bdir, fname)
                if target_file is None: raise Problem(404,'备份文件不存在或名称无效')
                ctype='application/gzip' if fname.endswith('.gz') else 'application/x-sqlite3'
                return self.send_file_download(target_file, target_file.name, ctype)
            if method=='GET' and path=='/api/admin/audit':
                with self.server.connection() as c:
                    events=[dict(r) for r in c.execute('SELECT id,at,action,node_id,target_name,detail FROM audit_events ORDER BY id DESC LIMIT 200')]
                return self.reply(200,{'events':events})
            history=re.fullmatch(r'/api/admin/nodes/([1-9]\d{0,14})/history',path)
            if method=='GET' and history:
                with self.server.connection() as c:
                    i=int(history[1])
                    if not c.execute('SELECT 1 FROM nodes WHERE id=?',(i,)).fetchone(): raise Problem(404,'机器不存在')
                    samples=[dict(seen_at=r['seen_at'],uptime_seconds=r['uptime_seconds'],ipv6_configured=r['ipv6_configured'],**telemetry_data(r)) for r in c.execute('SELECT h.seen_at,h.uptime_seconds,h.ipv6_configured,t.metrics_json,t.management_probe_json FROM heartbeats h LEFT JOIN telemetry_history t ON h.node_id=t.node_id AND h.bucket=t.bucket WHERE h.node_id=? AND h.bucket>=? ORDER BY h.bucket DESC LIMIT 120',(i,int(time.time())-HISTORY_SECONDS))]
                for s in samples:
                    if s['ipv6_configured'] is not None: s['ipv6_configured']=bool(s['ipv6_configured'])
                return self.reply(200,{'samples':samples})
            if method=='GET' and path=='/api/admin/traffic/daily':
                qs=parse_qs(urlsplit(self.path).query)
                raw_days=(qs.get('days') or ['180'])[0]
                try:
                    days_val=int(raw_days)
                except ValueError:
                    raise Problem(400,'days 参数需为整数') from None
                raw_nid=(qs.get('node_id') or [''])[0].strip()
                nid_val: int | None = None
                if raw_nid:
                    if not re.fullmatch(r'[1-9]\d{0,14}', raw_nid):
                        raise Problem(400,'node_id 参数格式无效')
                    nid_val = int(raw_nid)
                with self.server.connection() as c:
                    if nid_val is not None and not c.execute('SELECT 1 FROM nodes WHERE id=?', (nid_val,)).fetchone():
                        raise Problem(404,'机器不存在')
                    ledger=query_daily_traffic_ledger(c, days=days_val, node_id=nid_val)
                return self.reply(200, ledger)
            if method=='GET' and path=='/api/admin/overview':
                now=int(time.time())
                window_sec=300
                cutoff=now-window_sec
                with self.server.connection() as c:
                    node_ids=[r['id'] for r in c.execute('SELECT id FROM nodes ORDER BY id').fetchall()]
                bandwidth={}
                live_total_pts=0
                with self.server.live_lock:
                    for nid in node_ids:
                        pts=[]
                        for p in self.server.live_telemetry.get(nid,()):
                            at=p.get('metrics_at') or p.get('seen_at') or 0
                            if at<cutoff:
                                continue
                            m=p.get('metrics')
                            if not isinstance(m,dict):
                                continue
                            rx=m.get('rx_bytes_per_second')
                            tx=m.get('tx_bytes_per_second')
                            if not (isinstance(rx,(int,float)) and rx>=0) and not (isinstance(tx,(int,float)) and tx>=0):
                                continue
                            pts.append([int(at),round(float(rx),1) if isinstance(rx,(int,float)) and rx>=0 else 0.0,round(float(tx),1) if isinstance(tx,(int,float)) and tx>=0 else 0.0])
                        if pts:
                            bandwidth[str(nid)]=pts
                            live_total_pts+=len(pts)
                used_fallback=False
                if live_total_pts<2 and node_ids:
                    fb_window=3600
                    fb_cutoff=now-fb_window
                    with self.server.connection() as c:
                        placeholders=','.join('?' for _ in node_ids)
                        hrows=c.execute(
                            f'SELECT node_id, bucket, metrics_at, metrics_json FROM telemetry_history '
                            f'WHERE node_id IN ({placeholders}) AND bucket >= ? AND metrics_json IS NOT NULL '
                            f'ORDER BY node_id, bucket',
                            (*node_ids, fb_cutoff),
                        ).fetchall()
                    fb_bw={}
                    for r in hrows:
                        try:
                            m=json.loads(r['metrics_json'])
                        except ValueError:
                            continue
                        if not isinstance(m,dict):
                            continue
                        rx=m.get('rx_bytes_per_second')
                        tx=m.get('tx_bytes_per_second')
                        if not (isinstance(rx,(int,float)) and rx>=0) and not (isinstance(tx,(int,float)) and tx>=0):
                            continue
                        at=int(r['metrics_at'] or r['bucket'])
                        fb_bw.setdefault(str(r['node_id']),[]).append([at,round(float(rx),1) if isinstance(rx,(int,float)) and rx>=0 else 0.0,round(float(tx),1) if isinstance(tx,(int,float)) and tx>=0 else 0.0])
                    if fb_bw:
                        for k,v in fb_bw.items():
                            merged=sorted({pt[0]:pt for pt in (v+bandwidth.get(k,[]))}.values(),key=lambda x:x[0])
                            bandwidth[k]=merged
                        window_sec=fb_window
                        used_fallback=True
                return self.reply(200,{'now':now,'window_seconds':window_sec,'step_seconds':BUCKET_SECONDS if used_fallback else 5,'source':'history' if used_fallback else 'live','bandwidth':bandwidth})
            if path=='/api/admin/nodes/sort' and method=='POST':
                body=self.body(65536)
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    cur_cfg=load_node_sort_config(c)
                    cfg, req_order=validate_node_sort_payload(body, cur_cfg)
                    all_rows=c.execute('SELECT * FROM nodes ORDER BY id').fetchall()
                    final_order: list[int] = []
                    if cfg['mode']=='manual':
                        baseline=sort_node_rows(all_rows, cur_cfg)
                        existing={int(r['id']) for r in all_rows}
                        if req_order is not None:
                            seen_ids: set[int] = set()
                            for nid in req_order:
                                if nid in existing and nid not in seen_ids:
                                    seen_ids.add(nid)
                                    final_order.append(nid)
                            for r in baseline:
                                nid=int(r['id'])
                                if nid not in seen_ids:
                                    seen_ids.add(nid)
                                    final_order.append(nid)
                            for idx, nid in enumerate(final_order, start=1):
                                c.execute('UPDATE nodes SET sort_order=? WHERE id=?', (idx, nid))
                        else:
                            has_unassigned=any(int(r['sort_order'] or 0)<=0 for r in all_rows)
                            if has_unassigned:
                                final_order=[int(r['id']) for r in baseline]
                                for idx, nid in enumerate(final_order, start=1):
                                    c.execute('UPDATE nodes SET sort_order=? WHERE id=?', (idx, nid))
                            else:
                                final_order=[int(r['id']) for r in sort_node_rows(all_rows, cfg)]
                    else:
                        final_order=[int(r['id']) for r in sort_node_rows(all_rows, cfg)]
                    save_node_sort_config(c, cfg)
                    audit(c, 'node_sort')
                    forwarder_ids = []
                    if self.app.forwarder_bridge.enabled:
                        links = dict(c.execute('SELECT monitor_node_id,forwarder_node_id FROM forwarder_node_links'))
                        forwarder_ids = [links[nid] for nid in final_order if nid in links]
                self.server.invalidate_public_nodes()
                self.server.node_changed()
                if forwarder_ids:
                    try:
                        self.app.forwarder_bridge.reorder_nodes(forwarder_ids)
                    except ForwarderBridgeError as exc:
                        logging.warning('forwarder reorder unavailable (HTTP %s)', exc.status)
                return self.reply(200, {'ok': True, 'node_sort': cfg, 'order': final_order})
            if path=='/api/admin/nodes/upgrade-agent' and method=='POST':
                body=self.body(32768) if int(self.headers.get('Content-Length') or '0')>0 else {}
                raw_ids=body.get('node_ids')
                if raw_ids is not None:
                    if not isinstance(raw_ids,list) or len(raw_ids)>500 or any(type(x) is not int or x<1 for x in raw_ids):
                        raise Problem(400,'目标机器 ID 列表格式错误')
                    req_ids=list(dict.fromkeys(raw_ids))
                else:
                    req_ids=[]
                now_ts=int(time.time())
                latest_ver=self.server.latest_agent_version or ''
                latest_tup=_parse_semver(latest_ver) if latest_ver else (0,0,0)
                with self.server.connection() as c:
                    if req_ids:
                        ph=','.join('?' for _ in req_ids)
                        rows=c.execute(f'SELECT id,name,agent_hash,agent_version,last_seen FROM nodes WHERE id IN ({ph}) ORDER BY id',(*req_ids,)).fetchall()
                    else:
                        rows=c.execute('SELECT id,name,agent_hash,agent_version,last_seen FROM nodes WHERE agent_hash IS NOT NULL ORDER BY id').fetchall()
                    queued_ids=[]
                    ota_ready_ids=[]
                    legacy_ids=[]
                    already_latest_ids=[]
                    for r in rows:
                        if not r['agent_hash']:
                            continue
                        av=r['agent_version'] or ''
                        av_tup=_parse_semver(av) if av else (0,0,0)
                        if latest_tup>(0,0,0) and av_tup>=latest_tup:
                            already_latest_ids.append(int(r['id']))
                            continue
                        nid=int(r['id'])
                        queued_ids.append(nid)
                        if av_tup>=(2,10,0):
                            ota_ready_ids.append(nid)
                        else:
                            legacy_ids.append(nid)
                    if queued_ids:
                        c.execute('BEGIN IMMEDIATE')
                        if not req_ids:
                            c.execute(
                                "INSERT INTO app_settings(key,value) VALUES('agent.ota_global_trigger',?) "
                                'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                                (str(now_ts),),
                            )
                        audit(c,'agent_upgrade_trigger',None,detail=f'远程升级 {len(queued_ids)} 台机器 → v{latest_ver}')
                if queued_ids:
                    with self.server.live_lock:
                        for nid in queued_ids:
                            bump_node_trigger(self.server.agent_upgrade_triggers, nid, now_ts)
                        self.server.settings_version += 1
                return self.reply(200,{
                    'ok': True,
                    'latest_agent_version': latest_ver,
                    'queued_ids': queued_ids,
                    'ota_ready_ids': ota_ready_ids,
                    'legacy_ids': legacy_ids,
                    'already_latest_ids': already_latest_ids,
                })
            if path=='/api/admin/nodes/batch' and method=='POST':
                body=self.body(32768)
                raw_ids=body.get('node_ids')
                if not isinstance(raw_ids,list) or not 1<=len(raw_ids)<=500 or any(type(x) is not int or x<1 for x in raw_ids):
                    raise Problem(400,'请选择 1–500 台有效机器')
                nids=list(dict.fromkeys(raw_ids))
                b_action=body.get('action')
                if b_action not in ('publish','unpublish','group'):
                    raise Problem(400,'不支持的批量操作类型')
                ph=','.join('?' for _ in nids)
                with self.server.node_mutation() as (c, prepare):
                    prepare(*nids)
                    found={r['id']:r for r in c.execute(f'SELECT id,agent_hash,last_seen,geo_json,location FROM nodes WHERE id IN ({ph})',(*nids,)).fetchall()}
                    if not found: raise Problem(404,'选中的机器均不存在')
                    updated=0; skipped=0
                    if b_action=='publish':
                        for nid in nids:
                            row=found.get(nid)
                            if not row: continue
                            if not (row['agent_hash'] and row['last_seen']):
                                skipped+=1
                                continue
                            c.execute('UPDATE nodes SET published=1,auto_publish=0 WHERE id=?',(nid,))
                            updated+=1
                    elif b_action=='unpublish':
                        for nid in nids:
                            if nid not in found: continue
                            c.execute('UPDATE nodes SET published=0,auto_publish=0 WHERE id=?',(nid,))
                            updated+=1
                    elif b_action=='group':
                        grp=text(body,'group_name',80)
                        manual=1 if grp else 0
                        for nid in nids:
                            row=found.get(nid)
                            if not row: continue
                            next_grp=grp
                            if not next_grp and row['geo_json']:
                                try: next_grp=auto_group_from_geo(json.loads(row['geo_json']), row['location'] or '')
                                except Exception: next_grp=''
                            c.execute('UPDATE nodes SET group_name=?,group_manual=? WHERE id=?',(next_grp,manual,nid))
                            updated+=1
                    b_det = f'影响 {updated} 台机器'
                    if b_action == 'group':
                        b_det += f' · 分组「{grp}」' if grp else ' · 自动归组'
                    elif skipped:
                        b_det += f'（跳过 {skipped} 台）'
                    audit(c, f'batch_{b_action}', detail=b_det)
                self.server.bump_obs_version(invalidate=True)
                self.server.node_changed()
                return self.reply(200,{'ok':True,'action':b_action,'updated':updated,'skipped':skipped})
            if path=='/api/admin/nodes':
                if method=='GET':
                    return self._admin_nodes()
                if method=='POST':
                    cbody=self.body()
                    fields=node_fields(cbody)
                    exp_val=validate_expires_at(cbody.get('expires_at',''))
                    ar_val=validate_auto_renew(cbody.get('auto_renew',False))
                    rc_val=validate_renew_cycle(cbody.get('renew_cycle',''))
                    if not exp_val or exp_val=='permanent':
                        ar_val=False; rc_val=''
                    elif not ar_val:
                        rc_val=''
                    try:
                        c_tr_cfg, c_target_used = validate_traffic_config(cbody.get('traffic_config'))
                        c_ts_cfg = validate_tests_config(cbody.get('tests_config'))
                    except ValueError as e:
                        raise Problem(400, str(e)) from None
                    if c_target_used is not None and int(c_tr_cfg['limit_bytes']) > 0:
                        c_tr_cfg = apply_cycle_used_target(None, None, c_tr_cfg, exp_val, c_target_used)
                    with self.server.connection() as c:
                        i=next_node_id(c)
                        next_ord=next_node_sort_order(c)
                        c.execute('INSERT INTO nodes(id,name,provider,location,specs,price,expires_at,auto_renew,renew_cycle,group_name,group_manual,sort_order,traffic_config_json,tests_config_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(i,*fields[:5],exp_val,1 if ar_val else 0,rc_val,fields[5],1 if fields[5] else 0,next_ord,serialize_traffic_config(c_tr_cfg),serialize_tests_config(c_ts_cfg)))
                        audit(c,'create',i,target_name=fields[0],detail=' · '.join(x for x in (fields[1],fields[2],fields[4]) if x))
                    self.server.admin_event('node_changed', i)
                    return self.reply(201,{'id':i})
            match=re.fullmatch(r'/api/admin/nodes/([1-9]\d{0,14})/(edit|publish|enrollment|revoke|delete)', path)
            if match and method=='POST':
                i, action=int(match[1]),match[2]; body=self.body(65536 if match[2] == 'edit' else 8192)
                result={'ok':True}
                bridge = self.app.forwarder_bridge
                link = validated_forwarder = None
                guard = self._forwarder_delete_guard(i, body) if action == 'delete' and bridge.enabled else nullcontext()
                with guard, self.server.node_mutation() as (c, prepare):
                    prepare(i)
                    row=c.execute('SELECT * FROM nodes WHERE id=?',(i,)).fetchone()
                    if row is None: raise Problem(404,'机器不存在')
                    if action=='edit':
                        if 'group_name' not in body:
                            body['group_name']=row['group_name']
                            manual_flag=row['group_manual']
                        else:
                            manual_flag=1 if text(body,'group_name',80) else 0
                        nf=node_fields(body)
                        if bridge.enabled:
                            link = c.execute('SELECT forwarder_node_id,sync_name FROM forwarder_node_links '
                                             'WHERE monitor_node_id=?', (i,)).fetchone()
                            if link and 'forwarder_config' in body:
                                validated_forwarder = validate_forwarder_node_update(body['forwarder_config'])
                        exp_val=validate_expires_at(body.get('expires_at')) if 'expires_at' in body else row['expires_at']
                        ar_val=validate_auto_renew(body.get('auto_renew')) if 'auto_renew' in body else bool(row['auto_renew'])
                        rc_val=validate_renew_cycle(body.get('renew_cycle')) if 'renew_cycle' in body else (row['renew_cycle'] or '')
                        if not exp_val or exp_val=='permanent':
                            ar_val=False; rc_val=''
                        elif not ar_val:
                            rc_val=''
                        if not nf[5] and not manual_flag and row['geo_json']:
                            try:
                                auto_grp=auto_group_from_geo(json.loads(row['geo_json']), nf[2])
                            except Exception:
                                auto_grp=''
                            if auto_grp: nf[5]=auto_grp
                        cur_tr_cfg = parse_traffic_config(row['traffic_config_json'])
                        cur_ts_cfg = parse_tests_config(row['tests_config_json'])
                        target_used_bytes: int | None = None
                        try:
                            if 'traffic_config' in body:
                                next_tr_cfg, target_used_bytes = validate_traffic_config(body.get('traffic_config'), cur_tr_cfg)
                            else:
                                next_tr_cfg = cur_tr_cfg
                            if 'tests_config' in body:
                                next_ts_cfg = validate_tests_config(body.get('tests_config'), cur_ts_cfg)
                            else:
                                next_ts_cfg = cur_ts_cfg
                        except ValueError as e:
                            raise Problem(400, str(e)) from None
                        if target_used_bytes is not None:
                            next_tr_cfg = apply_cycle_used_target(c, i, next_tr_cfg, exp_val, target_used_bytes)
                        if 'traffic_config' in body:
                            c.execute("DELETE FROM alert_states WHERE state_key=?", (f'traffic:{i}',))
                        c.execute('UPDATE nodes SET name=?,provider=?,location=?,specs=?,price=?,expires_at=?,auto_renew=?,renew_cycle=?,group_name=?,group_manual=?,traffic_config_json=?,tests_config_json=? WHERE id=?',(*nf[:5],exp_val,1 if ar_val else 0,rc_val,nf[5],manual_flag,serialize_traffic_config(next_tr_cfg),serialize_tests_config(next_ts_cfg),i))
                        with self.server.live_lock:
                            self.server.traffic_cache = None
                            self.server.admin_traffic_cache = None
                    elif action=='publish':
                        published=body.get('published')
                        if type(published) is not bool: raise Problem(400,'published 格式错误')
                        if published and not (row['agent_hash'] and row['last_seen']): raise Problem(409,'收到 Agent 首次心跳后才可发布')
                        c.execute('UPDATE nodes SET published=?,auto_publish=0 WHERE id=?',(published,i))
                    elif action=='enrollment':
                        token=secret(); deadline=int(time.time())+REGISTER_SECONDS
                        c.execute('UPDATE nodes SET enroll_hash=?,enroll_expires=? WHERE id=?',(digest(token),deadline,i))
                        result.update(token=token,expires_at=deadline,public_url=self.server.public_url)
                        if bridge.enabled:
                            link = c.execute('SELECT forwarder_node_id FROM forwarder_node_links WHERE monitor_node_id=?',
                                             (i,)).fetchone()
                    elif action=='revoke':
                        c.execute('UPDATE nodes SET agent_hash=NULL,enroll_hash=NULL,enroll_expires=NULL WHERE id=?',(i,))
                        c.execute("DELETE FROM alert_states WHERE state_key=?",(f'node_online:{i}',))
                    elif action=='delete':
                        if body.get('confirm') is not True: raise Problem(400,'需要确认删除')
                        c.execute('DELETE FROM heartbeats WHERE node_id=?',(i,))
                        c.execute('DELETE FROM telemetry_history WHERE node_id=?',(i,))
                        c.execute('DELETE FROM node_traffic_daily WHERE node_id=?',(i,))
                        c.execute('DELETE FROM node_reports WHERE node_id=?',(i,))
                        enqueue_latency_purge(c, 'node', i)
                        c.execute('DELETE FROM route_traces WHERE node_id=?',(i,))
                        c.execute('DELETE FROM route_changes WHERE node_id=?',(i,))
                        c.execute('DELETE FROM speed_samples WHERE node_id=?',(i,))
                        c.execute('DELETE FROM benchmark_samples WHERE node_id=?',(i,))
                        c.execute('DELETE FROM scheduled_tasks WHERE node_id=?',(i,))
                        c.execute('DELETE FROM block_checks WHERE node_id=?',(i,))
                        c.execute('DELETE FROM target_nodes WHERE node_id=?',(i,))
                        c.execute("DELETE FROM alert_states WHERE state_key IN (?,?,?,?) OR state_key LIKE ?",(f'node_online:{i}',f'expiry:{i}',f'route:{i}',f'traffic:{i}',f'block:{i}:%'))
                        peer_tids = [int(r['id']) for r in c.execute('SELECT id FROM observation_targets WHERE peer_node_id=?',(i,)).fetchall()]
                        if peer_tids:
                            peer_ph = ','.join('?' for _ in peer_tids)
                            for ptid in peer_tids:
                                enqueue_latency_purge(c, 'target', ptid)
                            c.execute(f'DELETE FROM route_traces WHERE target_id IN ({peer_ph})',(*peer_tids,))
                            c.execute(f'DELETE FROM route_changes WHERE target_id IN ({peer_ph})',(*peer_tids,))
                            c.execute(f'DELETE FROM observation_targets WHERE id IN ({peer_ph})',(*peer_tids,))
                            for ptid in peer_tids:
                                prune_overview_latency_for_target(c, ptid, keep_node_ids=set())
                        c.execute('DELETE FROM forwarder_node_links WHERE monitor_node_id=?', (i,))
                        c.execute('DELETE FROM forwarder_manual_unlinks WHERE monitor_node_id=?', (i,))
                        c.execute('DELETE FROM forwarder_pending_tickets WHERE monitor_node_id=?', (i,))
                        c.execute('DELETE FROM forwarder_ssh_deployments WHERE monitor_node_id=?', (i,))
                        cn_cur = load_cn_latency_display(c)
                        rt_cur = load_route_config(c)
                        c.execute('DELETE FROM nodes WHERE id=?',(i,))
                        if i in set(cn_cur['node_ids']):
                            cn_cur['node_ids'] = [x for x in cn_cur['node_ids'] if x != i]
                            save_cn_latency_display(c, cn_cur)
                        if i in set(rt_cur['node_ids']):  # type: ignore[arg-type]
                            rt_cur['node_ids'] = [x for x in rt_cur['node_ids'] if x != i]  # type: ignore[union-attr]
                            save_route_config(c, rt_cur)
                        with self.server.live_lock:
                            self.server.live_telemetry.pop(i,None)
                            self.server.live_latencies.pop(i,None)
                            self.server.speed_triggers.pop(i,None)
                            self.server.ipquality_triggers.pop(i,None)
                            self.server.benchmark_triggers.pop(i,None)
                            self.server.bgp_triggers.pop(i,None)
                            self.server.route_triggers.pop(i,None)
                            self.server.route_trigger_opts.pop(i,None)
                            self.server.block_triggers.pop(i,None)
                            self.server.agent_upgrade_triggers.pop(i,None)
                            self.server.forward_enroll_tasks.pop(i,None)
                            self.server.traffic_cache = None
                            self.server.admin_traffic_cache = None
                        self.server.clear_node_peer_state(i)
                        self.server.clear_node_task_runs(i)
                    snap_name = nf[0] if action == 'edit' else row['name']
                    snap_det = ''
                    if action == 'edit':
                        snap_det = ' · '.join(x for x in (nf[1], nf[2], nf[4], exp_val) if x)
                    elif action == 'delete':
                        snap_det = ' · '.join(x for x in (row['provider'], row['location']) if x)
                    audit(c, ('unpublish' if action=='publish' and not body['published'] else action), i, target_name=snap_name, detail=snap_det)
                if action == 'delete':
                    self.server.wake_latency_purge()
                if action in ('publish','delete','revoke'):
                    self.server.bump_obs_version(invalidate=True)
                elif action=='edit':
                    self.server.invalidate_public_nodes()
                    if link:
                        try:
                            if validated_forwarder:
                                bridge.update_node(link[0], {'name': nf[0], **validated_forwarder})
                            elif link['sync_name'] and nf[0] != row['name']:
                                bridge.rename_node(link[0], nf[0])
                        except ForwarderBridgeError as exc:
                            warning = str(exc)
                            if validated_forwarder and validated_forwarder['secret']:
                                warning = warning.replace(validated_forwarder['secret'], '[已隐藏]')
                            result['forwarder_warning'] = warning
                elif action == 'enrollment' and link:
                    try:
                        ft = bridge.create_reenroll_ticket(link[0])
                        command = ft.get('command')
                        if not isinstance(command, str) or not command.strip() or len(command.splitlines()) != 1:
                            raise ForwarderBridgeError(502, '转发服务未返回有效的重装命令')
                        monitor_cmd = build_monitor_install_shell(self.server.public_url, token) + ' --reinstall'
                        result.update(forwarder_ticket=ft, combined_command=build_unified_install_command(command, monitor_cmd))
                    except ForwarderBridgeError as exc:
                        result['forwarder_warning'] = str(exc)
                if action != 'enrollment':
                    self.server.node_changed(i)
                return self.reply(200,result)
        raise Problem(404,'页面或接口不存在')
    def node_reports(self,i,public):
        with self.server.connection() as c:
            c.execute('BEGIN')
            row=c.execute('SELECT published FROM nodes WHERE id=?',(i,)).fetchone()
            if not row or (public and not row['published']): raise Problem(404,'节点未发布或不存在')
            rows=c.execute('SELECT kind,family,collected_at,payload FROM node_reports WHERE node_id=? ORDER BY kind,family',(i,)).fetchall()
        return self.reply(200,{'reports':[dict(kind=r['kind'],family=r['family'],collected_at=r['collected_at'],data=json.loads(r['payload'])) for r in rows]})
    def collect_report(self,i,kind):
        body=self.body(140000 if kind=='ipquality' else 8192)
        with self.server.connection() as c:
            node=c.execute('SELECT agent_hash FROM nodes WHERE id=?',(i,)).fetchone()
            if not node: raise Problem(404,'节点不存在')
        if kind=='bgp':
            try: addr=public_address(body.get('address'))
            except ValueError: raise Problem(400,'请输入节点的公网单播 IP') from None
            family='ipv'+str(addr.version)
            if not self.server.bgp_slot.acquire(blocking=False): raise Problem(429,'另一个 BGP 查询正在进行，请几秒后重试')
            try:
                with self.server.connection() as c:
                    previous=c.execute('SELECT collected_at FROM node_reports WHERE node_id=? AND kind=? AND family=?',(i,kind,family)).fetchone()
                    if previous and time.time()-previous[0]<60: raise Problem(429,'该地址 1 分钟内已查询过，请稍后再试')
                data=collect_bgp(str(addr))
                if not data.get('origins'): raise Problem(502,'RIPE 未返回匹配前缀与起源 AS；已有结果保持不变')
            finally: self.server.bgp_slot.release()
        else:
            family=body.get('family')
            try: data=normalize_ipquality(body.get('report'),family)
            except (ValueError,OverflowError,RecursionError) as e: raise Problem(400,str(e)[:140]) from None
            if data['measured_at']>time.time()+300: raise Problem(400,'检测时间超出当前时间')
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            latest=c.execute('SELECT agent_hash FROM nodes WHERE id=?',(i,)).fetchone()
            if not latest or latest['agent_hash']!=node['agent_hash']: raise Problem(409,'节点接入身份已变化，请刷新')
            c.execute('INSERT INTO node_reports VALUES(?,?,?,?,?) ON CONFLICT(node_id,kind,family) DO UPDATE SET collected_at=excluded.collected_at,payload=excluded.payload',(i,kind,family,int(time.time()),json.dumps(data,ensure_ascii=False,allow_nan=False)))
            audit(c,'report_'+kind,i)
        self.server.invalidate_public_nodes(clear_reports=True)
        self.server.admin_event(f'{kind}_done', i)
        self.server.invalidate_event('reports', i)
        return self.reply(200,{'ok':True})
    def import_trace(self,i):
        body=self.body(131072)
        tid=body.get('target_id')
        if type(tid) is not int or tid<1: raise Problem(400,'请选择有效的国内观测端点')
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute('SELECT 1 FROM nodes WHERE id=?',(i,)).fetchone(): raise Problem(404,'节点不存在')
            target=c.execute('SELECT id,category,region,carrier FROM observation_targets WHERE id=?',(tid,)).fetchone()
            if not target: raise Problem(404,'观测端点不存在')
            try: norm=normalize_trace_payload(body,carrier=target['carrier'])
            except ValueError as e: raise Problem(400,str(e)) from None
            record_route_trace(c, i, dict(target), norm)
            audit(c,'report_trace',i)
        self.server.bump_obs_version()
        self.server.admin_event('route_done', i)
        self.server.invalidate_event('route', i)
        return self.reply(200,{'ok':True,'route_label':norm['route_label'],'hop_count':len(norm['hops'])})
    def handle_method(self):
        try:
            self.dispatch()
        except Problem as e:
            self.reply(e.code,{'error':e.message})
        except ForwarderBridgeError as exc:
            status = exc.status if exc.status in (400, 404, 409, 429) else 502
            self.reply(status, {'error': redact_forwarder_text(str(exc))})
        except (TimeoutError,ConnectionError):
            return
        except Exception:
            logging.exception('Unhandled request failure')
            try: self.reply(500,{'error':'服务暂时异常'})
            except (OSError,ValueError): pass
    do_GET=do_POST=do_PUT=do_PATCH=do_DELETE=do_HEAD=handle_method

def _validate_origin_url(url: str, env_name: str) -> str:
    """Validate an HTTPS origin URL (or HTTP loopback for local tests)."""
    cleaned = url.strip().rstrip('/')
    raw = urlsplit(cleaned)
    if (
        not re.fullmatch(r'https?://[A-Za-z0-9.\-:\[\]]+', cleaned)
        or raw.username
        or raw.path
        or raw.query
        or raw.fragment
        or not raw.hostname
        or (raw.scheme != 'https' and raw.hostname not in ('127.0.0.1', 'localhost', '::1'))
    ):
        raise SystemExit(f'{env_name} must be an HTTPS origin (HTTP loopback for local tests).')
    return cleaned

def _parse_forwarder_pair(value: str) -> tuple[int, int]:
    if not re.fullmatch(r'[1-9][0-9]*:[1-9][0-9]*', value):
        raise argparse.ArgumentTypeError('请使用 MONITOR_ID:FORWARDER_ID 格式的正整数')
    monitor_id, forwarder_id = value.split(':')
    return int(monitor_id), int(forwarder_id)


@contextmanager
def _cli_transaction(db: Path):
    # Never create an empty database if the operator supplied the wrong path.
    with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=rw', uri=True, timeout=15)) as c, c:
        c.row_factory = sqlite3.Row
        c.execute('BEGIN IMMEDIATE')
        yield c


def _issue_enrollment(ns: argparse.Namespace) -> dict:
    pub_url = _validate_origin_url(ns.public_url, 'HOP_PUBLIC_URL')
    disabled = {key.strip(): False for key in ns.disable_tests.split(',') if key.strip()}
    preset = enrollment_preset({'name': ns.name, 'provider': ns.provider, 'group_name': ns.group,
                                'tests_config': disabled})
    auto_pub = not ns.no_auto_publish
    with _cli_transaction(_resolve_cli_db(ns.db)) as c:
        now = int(time.time())
        deadline = now + REGISTER_SECONDS
        token = secret()
        store_enrollment(c, token, now, deadline, auto_pub, preset, detail='CLI 签发接入令牌')
    return {'ok': True, 'expires_at': deadline, 'auto_publish': auto_pub,
            'command': build_monitor_install_shell(pub_url, token)}


def _forwarder_reconcile(ns: argparse.Namespace) -> dict:
    bridge = ForwarderBridgeClient()
    if not bridge.enabled:
        raise SystemExit('转发服务桥接未启用')
    fb = bridge.list_nodes(force_refresh=True)
    if not fb['online']:
        raise SystemExit('转发服务离线，未变更绑定')
    with _cli_transaction(_resolve_cli_db(ns.db)) as c:
        ensure_forwarder_bridge_schema(c)
        links = reconcile_forwarder_links(c, fb['nodes'], explicit_pairs=ns.pair, online=True)
        audit(c, 'forwarder_reconcile', detail=f'CLI 对齐 {len(links)} 台机器')
    linked = set(links.values())
    return {'ok': True, 'forwarder_total': len(fb['nodes']), 'linked_count': len(links),
            'unlinked_forwarder_ids': [n['id'] for n in fb['nodes'] if n['id'] not in linked],
            'links': [{'hop_id': k, 'forwarder_id': v} for k, v in sorted(links.items())]}


def main(argv: list[str] | None = None):
    os.umask(0o077)
    args_list = list(sys.argv[1:] if argv is None else argv)
    cmd = args_list[0] if args_list and not args_list[0].startswith('-') else 'serve'
    rest = args_list[1:] if args_list and args_list[0] == cmd else args_list
    if cmd in ('reset-password', 'init-admin'):
        parser = argparse.ArgumentParser(prog=f'python3 -m hop {cmd}')
        parser.add_argument('--db', help='SQLite 数据库路径（默认读 HOP_DB 或 /var/lib/hop/hop.sqlite3）')
        parser.add_argument('--username', help='管理员账号（默认 admin 或保持当前账号）')
        parser.add_argument('--password', help='指定新密码（留空则自动生成 16 位随机密码）')
        parser.add_argument('--json', action='store_true', dest='as_json', help='以 JSON 格式输出')
        ns = parser.parse_args(rest)
        db = _resolve_cli_db(ns.db)
        if cmd == 'init-admin':
            db.parent.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(str(db), timeout=15)
            c.row_factory = sqlite3.Row
            try:
                c.execute('PRAGMA journal_mode=WAL')
                c.executescript(SCHEMA + ADMIN_SCHEMA)
                c.execute('BEGIN IMMEDIATE')
                uname, plain = ensure_admin_account(c, ns.username or 'admin', ns.password)
                if plain is not None:
                    audit(c, 'admin_init')
                c.commit()
            except Problem as e:
                raise SystemExit(e.message)
            finally:
                c.close()
            if ns.as_json:
                print(json.dumps({'username': uname, 'password': plain, 'created': plain is not None}, ensure_ascii=False))
            elif plain is not None:
                _print_credentials_box('Hop · 首次安装已自动创建管理员账号', uname, plain)
            else:
                print(f'管理员账号已存在（{uname}），未修改密码。如需重置请运行：{RESET_PASSWORD_COMMAND}')
            return
        try:
            uname, plain, created = reset_admin_password_in_db(db, username=ns.username, password=ns.password, must_change=False)
        except Problem as e:
            raise SystemExit(e.message)
        if ns.as_json:
            print(json.dumps({'username': uname, 'password': plain, 'created': created}, ensure_ascii=False))
        else:
            title = 'Hop · 已创建管理员账号' if created else 'Hop · 管理员密码已重置（所有旧会话已注销）'
            _print_credentials_box(title, uname, plain)
        return
    if cmd in ('issue-enrollment', 'forwarder-reconcile'):
        parser = argparse.ArgumentParser(prog=f'python3 -m hop {cmd}')
        parser.add_argument('--db', help='SQLite 数据库路径（默认读 HOP_DB）')
        if cmd == 'issue-enrollment':
            parser.add_argument('--public-url', default=os.environ.get('HOP_PUBLIC_URL', ''))
            parser.add_argument('--name', default='')
            parser.add_argument('--provider', default='')
            parser.add_argument('--group', default='')
            parser.add_argument('--no-auto-publish', action='store_true', help='接入后保持隐藏')
            parser.add_argument('--disable-tests', default='', help='以逗号分隔的测试开关名称')
        else:
            parser.add_argument('--pair', action='append', default=[], type=_parse_forwarder_pair,
                                metavar='MONITOR_ID:FORWARDER_ID', help='指定一对绑定，可重复传入')
        ns = parser.parse_args(rest)
        try:
            result = _issue_enrollment(ns) if cmd == 'issue-enrollment' else _forwarder_reconcile(ns)
        except Problem as exc:
            raise SystemExit(exc.message) from None
        except (ValueError, sqlite3.Error) as exc:
            raise SystemExit(str(exc)) from None
        print(json.dumps(result, ensure_ascii=False))
        return
    if cmd == 'upgrade-agents':
        parser = argparse.ArgumentParser(prog='python3 -m hop upgrade-agents')
        parser.add_argument('--db', help='SQLite 数据库路径（默认读 HOP_DB 或 /var/lib/hop/hop.sqlite3）')
        ns = parser.parse_args(rest)
        db = _resolve_cli_db(ns.db)
        latest_ver = read_latest_agent_version(AGENT_SCRIPT)
        latest_tup = _parse_semver(latest_ver) if latest_ver else (0, 0, 0)
        if latest_tup <= (0, 0, 0):
            raise SystemExit('无法解析内置 agent.py 版本号')
        now_ts = int(time.time())
        c = sqlite3.connect(str(db), timeout=15)
        c.row_factory = sqlite3.Row
        try:
            c.execute('BEGIN IMMEDIATE')
            rows = c.execute('SELECT id, agent_version FROM nodes WHERE agent_hash IS NOT NULL').fetchall()
            outdated = [int(r['id']) for r in rows if _parse_semver(r['agent_version'] or '') < latest_tup]
            c.execute(
                "INSERT INTO app_settings(key,value) VALUES('agent.ota_global_trigger',?) "
                'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                (str(now_ts),),
            )
            if outdated:
                audit(c, 'agent_upgrade_trigger', None, detail=f'CLI 远程升级 {len(outdated)} 台机器 → v{latest_ver}')
            c.commit()
        finally:
            c.close()
        print(json.dumps({'ok': True, 'latest_agent_version': latest_ver, 'queued_count': len(outdated), 'trigger_at': now_ts}, ensure_ascii=False))
        return
    if cmd != 'serve':
        raise SystemExit(f'Unknown command: {cmd}. Supported commands: serve, init-admin, reset-password, upgrade-agents, issue-enrollment, forwarder-reconcile')
    url=_validate_origin_url(os.environ.get('HOP_PUBLIC_URL','http://127.0.0.1:8080'),'HOP_PUBLIC_URL')
    raw_admin_url=os.environ.get('HOP_ADMIN_URL','').strip()
    admin_url=_validate_origin_url(raw_admin_url,'HOP_ADMIN_URL') if raw_admin_url else None
    db=Path(os.environ.get('HOP_DB',DATA_DIR / 'hop.sqlite3')); db.parent.mkdir(parents=True,exist_ok=True)
    host=os.environ.get('HOP_BIND','127.0.0.1'); port=int(os.environ.get('HOP_PORT','8080'))
    init_user=os.environ.get('HOP_ADMIN_USER','admin').strip() or 'admin'
    init_pass=os.environ.get('HOP_ADMIN_PASSWORD','').strip() or None
    try:
        thread_stack_size(524288)
    except (ValueError, RuntimeError):
        pass
    with HopServer((host,port), db, None, url, admin_url=admin_url, admin_username=init_user, admin_password=init_pass) as server:
        if server.initial_credentials:
            u, p = server.initial_credentials
            _print_credentials_box('Hop · 首次启动已自动生成管理员账号', u, p, server.admin_url + ('/' if server._admin_url else '/admin'))
        server.start_warmup()
        server.start_maintenance()
        print(f'Hop listening on {host}:{server.server_port}',flush=True)
        # Let the context manager drain buffered heartbeats on a normal service restart.
        def terminate(signum, frame):
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, terminate)
        server.serve_forever()

