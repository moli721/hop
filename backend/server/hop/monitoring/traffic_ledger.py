#!/usr/bin/env python3
"""Persistent daily traffic ledger, per-node billing quota evaluator, and test-suite gating."""

from __future__ import annotations

import calendar
import datetime as dt
import json
import math
import re
import sqlite3
import time
from typing import cast

BEIJING_TZ = dt.timezone(dt.timedelta(hours=8))
_DATE_RE = re.compile(r'^(\d{4})-(\d{2})-(\d{2})$')

TRAFFIC_MODES: tuple[str, ...] = ('sum', 'max', 'out')
TRAFFIC_MODE_LABELS: dict[str, str] = {
    'sum': '总和（上行 + 下行）',
    'max': '双向（取较大值）',
    'out': '单向（仅上行出站）',
}
TRAFFIC_RESET_MODES: tuple[str, ...] = ('auto', 'day', 'never')

TEST_KEYS: tuple[str, ...] = (
    'ipquality',
    'bgp',
    'block',
    'benchmark',
)
LEGACY_IGNORED_TEST_KEYS: frozenset[str] = frozenset({
    'route',
    'latency_cn',
    'latency_intl',
    'latency_custom',
    'speedtest',
    'cn_scope',
    'cn_provinces',
    'cn_interval',
})
CN_PROVINCES: tuple[str, ...] = (
    '北京', '天津', '河北', '山西', '内蒙古',
    '辽宁', '吉林', '黑龙江',
    '上海', '江苏', '浙江', '安徽', '福建', '江西', '山东',
    '河南', '湖北', '湖南', '广东', '广西', '海南',
    '重庆', '四川', '贵州', '云南', '西藏',
    '陕西', '甘肃', '青海', '宁夏', '新疆',
)
CN_PROVINCE_SET: frozenset[str] = frozenset(CN_PROVINCES)
CN_INTERVAL_CHOICES: tuple[int, ...] = (5, 10, 15, 30, 60)
MAX_FAST_CN_PROVINCES: int = 8

DEFAULT_TESTS_CONFIG: dict[str, bool] = {k: True for k in TEST_KEYS}

DEFAULT_TRAFFIC_CONFIG: dict[str, int | str] = {
    'limit_bytes': 0,
    'mode': 'sum',
    'reset_mode': 'auto',
    'reset_day': 1,
    'warn_pct': 85,
    'offset_bytes': 0,
    'offset_cycle': '',
    'cycle_reset_at': 0,
}

# Physical sanity ceiling per heartbeat interval: 80 Gbps (~10 GiB/s) to guard
# against virtual NIC counter wraparound / bogus UINT64 spikes in containers.
_MAX_COUNTER_RATE_BYTES_PER_SEC = 10 * (2**30)
_MAX_TOTAL_COUNTER = 2**62
_BUCKET_SECONDS = 300

TRAFFIC_LEDGER_SCHEMA = """
CREATE TABLE IF NOT EXISTS node_traffic_daily(
  node_id INTEGER NOT NULL,
  day_date TEXT NOT NULL,
  rx_bytes INTEGER NOT NULL DEFAULT 0,
  tx_bytes INTEGER NOT NULL DEFAULT 0,
  peak_rx_bps REAL,
  peak_rx_at INTEGER,
  peak_tx_bps REAL,
  peak_tx_at INTEGER,
  updated_at INTEGER NOT NULL,
  PRIMARY KEY(node_id, day_date)
);
CREATE INDEX IF NOT EXISTS node_traffic_daily_date_idx ON node_traffic_daily(day_date DESC);
"""


def format_bytes_human(num_bytes: int | float) -> str:
    """Format a byte count into a human-readable IEC/SI unit string (B / KB / MB / GB / TB)."""
    val = max(0.0, float(num_bytes or 0))
    if val >= 1024**4:
        return f'{val / (1024**4):.2f} TB'
    if val >= 1024**3:
        return f'{val / (1024**3):.2f} GB'
    if val >= 1024**2:
        return f'{val / (1024**2):.1f} MB'
    if val >= 1024:
        return f'{val / 1024:.1f} KB'
    return f'{int(val)} B'


def ensure_traffic_columns_and_backfill(c: sqlite3.Connection) -> None:
    """Add node columns idempotently and backfill existing history once (caller holds transaction)."""
    cols = {r[1] for r in c.execute('PRAGMA table_info(nodes)').fetchall()}
    for col_name, col_type in (
        ('traffic_config_json', 'TEXT'),
        ('tests_config_json', 'TEXT'),
        ('net_rx_cursor', 'INTEGER'),
        ('net_tx_cursor', 'INTEGER'),
        ('net_cursor_at', 'INTEGER'),
    ):
        if col_name not in cols:
            c.execute(f'ALTER TABLE nodes ADD COLUMN {col_name} {col_type}')

    done = c.execute(
        "SELECT value FROM app_settings WHERE key='traffic_daily_backfilled_v1'"
    ).fetchone()
    if not done:
        has_rows = c.execute('SELECT 1 FROM node_traffic_daily LIMIT 1').fetchone()
        if not has_rows:
            _backfill_from_telemetry_history(c)
        c.execute(
            "INSERT INTO app_settings(key,value) VALUES('traffic_daily_backfilled_v1','1') "
            'ON CONFLICT(key) DO UPDATE SET value=excluded.value'
        )


def _backfill_from_telemetry_history(c: sqlite3.Connection) -> None:
    """Seed node_traffic_daily from existing 5-minute telemetry_history buckets without data loss."""
    now = int(time.time())
    cur_bucket = (now // _BUCKET_SECONDS) * _BUCKET_SECONDS
    valid_nodes = {int(r[0]) for r in c.execute('SELECT id FROM nodes').fetchall()}
    if not valid_nodes:
        return
    rows = c.execute(
        'SELECT node_id, bucket, metrics_json, metrics_at FROM telemetry_history '
        'WHERE metrics_json IS NOT NULL ORDER BY node_id, bucket'
    ).fetchall()
    agg: dict[tuple[int, str], list[object]] = {}
    for r in rows:
        nid = int(r['node_id'])
        if nid not in valid_nodes:
            continue
        try:
            m = json.loads(r['metrics_json'])
        except (ValueError, TypeError):
            continue
        if not isinstance(m, dict):
            continue
        bucket = int(r['bucket'])
        span = max(5, min(_BUCKET_SECONDS, now - bucket)) if bucket >= cur_bucket else _BUCKET_SECONDS
        at = int(r['metrics_at'] or bucket)
        day_str = dt.datetime.fromtimestamp(bucket, tz=BEIJING_TZ).date().isoformat()
        slot = agg.get((nid, day_str))
        if slot is None:
            slot = [0, 0, None, None, None, None]
            agg[(nid, day_str)] = slot
        rx = m.get('rx_bytes_per_second')
        tx = m.get('tx_bytes_per_second')
        if isinstance(rx, (int, float)) and math.isfinite(rx) and rx >= 0:
            slot[0] = int(slot[0]) + int(rx * span)  # type: ignore[arg-type]
            if slot[2] is None or float(rx) > float(slot[2]):  # type: ignore[arg-type]
                slot[2] = round(float(rx), 1)
                slot[3] = at
        if isinstance(tx, (int, float)) and math.isfinite(tx) and tx >= 0:
            slot[1] = int(slot[1]) + int(tx * span)  # type: ignore[arg-type]
            if slot[4] is None or float(tx) > float(slot[4]):  # type: ignore[arg-type]
                slot[4] = round(float(tx), 1)
                slot[5] = at
    if agg:
        c.executemany(
            'INSERT OR IGNORE INTO node_traffic_daily('
            'node_id,day_date,rx_bytes,tx_bytes,peak_rx_bps,peak_rx_at,peak_tx_bps,peak_tx_at,updated_at'
            ') VALUES(?,?,?,?,?,?,?,?,?)',
            [
                (nid, day_str, s[0], s[1], s[2], s[3], s[4], s[5], now)
                for (nid, day_str), s in agg.items()
                if (int(s[0]) > 0 or int(s[1]) > 0)  # type: ignore[arg-type]
            ],
        )


def parse_traffic_config(raw: str | dict | None) -> dict[str, int | str]:
    """Safely parse stored per-node traffic quota configuration."""
    out: dict[str, int | str] = dict(DEFAULT_TRAFFIC_CONFIG)
    if not raw:
        return out
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except ValueError:
            return out
    elif isinstance(raw, dict):
        data = raw
    else:
        return out
    if not isinstance(data, dict):
        return out
    lim = data.get('limit_bytes')
    if type(lim) is int and 0 <= lim <= 10**18:
        out['limit_bytes'] = lim
    mode = data.get('mode')
    if mode in TRAFFIC_MODES:
        out['mode'] = str(mode)
    rmode = data.get('reset_mode')
    if rmode in TRAFFIC_RESET_MODES:
        out['reset_mode'] = str(rmode)
    rday = data.get('reset_day')
    if type(rday) is int and 1 <= rday <= 31:
        out['reset_day'] = rday
    wpct = data.get('warn_pct')
    if type(wpct) is int and 50 <= wpct <= 99:
        out['warn_pct'] = wpct
    off = data.get('offset_bytes')
    if type(off) is int and -(10**18) <= off <= 10**18:
        out['offset_bytes'] = off
    ocyc = data.get('offset_cycle')
    if isinstance(ocyc, str) and len(ocyc) <= 32:
        out['offset_cycle'] = ocyc
    crat = data.get('cycle_reset_at')
    if type(crat) is int and 0 <= crat <= 10**12:
        out['cycle_reset_at'] = crat
    return out


def validate_traffic_config(
    raw: object,
    existing: dict[str, int | str] | None = None,
) -> tuple[dict[str, int | str], int | None]:
    """Validate incoming admin traffic_config payload; returns (cleaned_config, target_used_bytes)."""
    base = parse_traffic_config(existing) if existing else dict(DEFAULT_TRAFFIC_CONFIG)
    if raw is None:
        return base, None
    if not isinstance(raw, dict):
        raise ValueError('traffic_config 格式错误')

    if 'limit_bytes' in raw and raw['limit_bytes'] is not None:
        lim_raw = raw['limit_bytes']
        if type(lim_raw) not in (int, float) or isinstance(lim_raw, bool) or not math.isfinite(lim_raw):
            raise ValueError('流量上限格式错误')
        lim = int(round(float(lim_raw)))
    elif 'limit_gb' in raw and raw['limit_gb'] is not None:
        gb_raw = raw['limit_gb']
        if type(gb_raw) not in (int, float) or isinstance(gb_raw, bool) or not math.isfinite(gb_raw):
            raise ValueError('流量上限（GB）格式错误')
        lim = int(round(float(gb_raw) * (1024**3)))
    else:
        lim = int(base['limit_bytes'])
    if not 0 <= lim <= 10**18:
        raise ValueError('流量上限超出有效范围（0 表示不限）')

    mode = raw.get('mode', base['mode'])
    if not isinstance(mode, str) or mode not in TRAFFIC_MODES:
        raise ValueError('流量计费方式仅支持 sum（总和）、max（双向）或 out（单向）')

    reset_mode = raw.get('reset_mode', base['reset_mode'])
    if not isinstance(reset_mode, str) or reset_mode not in TRAFFIC_RESET_MODES:
        raise ValueError('流量重置周期仅支持 auto、day 或 never')

    reset_day = raw.get('reset_day', base['reset_day'])
    if type(reset_day) is not int or not 1 <= reset_day <= 31:
        raise ValueError('每月重置日需为 1–31 的整数')

    warn_pct = raw.get('warn_pct', base['warn_pct'])
    if type(warn_pct) is not int or not 50 <= warn_pct <= 99:
        raise ValueError('流量预警百分比需为 50–99 的整数')

    offset_bytes = int(base['offset_bytes'])
    offset_cycle = str(base['offset_cycle'])
    cycle_reset_at = int(base['cycle_reset_at'])
    if 'offset_bytes' in raw and raw['offset_bytes'] is not None:
        ob = raw['offset_bytes']
        if type(ob) is not int or not -(10**18) <= ob <= 10**18:
            raise ValueError('流量校准值格式无效')
        offset_bytes = ob

    target_used_bytes: int | None = None
    if 'set_used_bytes' in raw and raw['set_used_bytes'] is not None:
        su_raw = raw['set_used_bytes']
        if type(su_raw) not in (int, float) or isinstance(su_raw, bool) or not math.isfinite(su_raw):
            raise ValueError('本周期已用流量格式错误')
        su_val = int(round(float(su_raw)))
        if not 0 <= su_val <= 10**18:
            raise ValueError('本周期已用流量超出有效范围（需为非负数）')
        target_used_bytes = su_val
    elif 'set_used_gb' in raw and raw['set_used_gb'] is not None:
        sug_raw = raw['set_used_gb']
        if type(sug_raw) not in (int, float) or isinstance(sug_raw, bool) or not math.isfinite(sug_raw):
            raise ValueError('本周期已用流量（GB）格式错误')
        su_val = int(round(float(sug_raw) * (1024**3)))
        if not 0 <= su_val <= 10**18:
            raise ValueError('本周期已用流量（GB）超出有效范围（需为非负数）')
        target_used_bytes = su_val

    reset_now = raw.get('reset_cycle_now', False)
    if type(reset_now) is not bool:
        raise ValueError('reset_cycle_now 须为布尔值')
    if reset_now and target_used_bytes is None:
        target_used_bytes = 0

    if lim == 0 and target_used_bytes is None and 'offset_bytes' not in raw:
        offset_bytes = 0
        offset_cycle = ''
        cycle_reset_at = 0
    if lim == 0:
        target_used_bytes = None

    return (
        {
            'limit_bytes': lim,
            'mode': mode,
            'reset_mode': reset_mode,
            'reset_day': reset_day,
            'warn_pct': warn_pct,
            'offset_bytes': offset_bytes,
            'offset_cycle': offset_cycle,
            'cycle_reset_at': cycle_reset_at,
        },
        target_used_bytes,
    )


def serialize_traffic_config(cfg: dict[str, int | str] | None) -> str | None:
    """Serialize traffic config to compact JSON, or None when completely disabled/default."""
    if not cfg:
        return None
    norm = parse_traffic_config(cfg)
    if int(norm['limit_bytes']) == 0 and int(norm['offset_bytes']) == 0:
        return None
    return json.dumps(norm, ensure_ascii=False, separators=(',', ':'))


def _default_tests_dict() -> dict[str, bool]:
    return {k: True for k in TEST_KEYS}


def parse_tests_config(raw: str | dict | None) -> dict[str, bool]:
    """Parse per-node enabled single-machine probe flags (4 items; legacy route/latency/speed keys ignored)."""
    out = _default_tests_dict()
    if not raw:
        return out
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except ValueError:
            return out
    elif isinstance(raw, dict):
        data = raw
    else:
        return out
    if not isinstance(data, dict):
        return out
    for k in TEST_KEYS:
        if isinstance(data.get(k), bool):
            out[k] = bool(data[k])
    return out


def validate_tests_config(
    raw: object,
    existing: dict[str, object] | None = None,
) -> dict[str, bool]:
    """Validate incoming admin tests_config dictionary while ignoring legacy latency/speed keys."""
    base = parse_tests_config(existing) if existing else _default_tests_dict()
    if raw is None:
        return base
    if not isinstance(raw, dict):
        raise ValueError('tests_config 格式错误')
    out = dict(base)
    for k, v in raw.items():
        if k in TEST_KEYS:
            if type(v) is not bool:
                raise ValueError(f'测试开关 {k} 须为布尔值')
            out[k] = v
        elif k in LEGACY_IGNORED_TEST_KEYS:
            continue
        else:
            raise ValueError(f'不支持的测试模块项：{k}')
    return out


def serialize_tests_config(cfg: dict[str, object] | None) -> str | None:
    """Return None if all 4 per-node tests are enabled (default), else compact JSON."""
    if not cfg:
        return None
    norm = parse_tests_config(cfg)
    if all(bool(norm.get(k, True)) for k in TEST_KEYS):
        return None
    return json.dumps(norm, ensure_ascii=False, separators=(',', ':'))


def build_agent_observation_targets(
    targets: list[dict],
    *,
    node_id: int,
    cn_cfg: dict[str, object] | None = None,
    intl_enabled: bool = False,
) -> list[dict]:
    """Build dual-track observation targets for a node from unified Latency Tasks config.

    - Custom / mesh targets: already bound via target_nodes SQL filter, always delivered.
    - CN 3-carrier targets: delivered (all 93 national targets) ONLY when this node is checked
      in cn_cfg['node_ids'] AND at least one item is checked in cn_cfg['items']. Checked items
      receive high-frequency interval_sec (e.g. 5s) when configured, while remaining national
      provinces silently run at the standard 60s cadence so temporary province switching in the
      public UI always has data.
    - International targets: delivered ONLY when this node is chosen for international latency (intl_enabled).
    """
    cn_items: set[str] = set()
    cn_nodes: set[int] = set()
    cn_fast_iv = 60
    if isinstance(cn_cfg, dict):
        raw_items = cn_cfg.get('items')
        if isinstance(raw_items, (list, tuple, set)):
            cn_items = {str(x) for x in raw_items if isinstance(x, str) and x}
        raw_nids = cn_cfg.get('node_ids')
        if isinstance(raw_nids, (list, tuple, set)):
            for x in raw_nids:
                if type(x) is int and x > 0:
                    cn_nodes.add(x)
        raw_iv = cn_cfg.get('interval_sec')
        if type(raw_iv) is int and raw_iv in CN_INTERVAL_CHOICES and raw_iv < 60:
            cn_fast_iv = raw_iv

    cn_active = bool(cn_items) and (int(node_id) in cn_nodes)
    allow_intl = bool(intl_enabled)

    out: list[dict] = []
    for t in targets:
        cat = t.get('category')
        if cat == 'cn':
            if not cn_active:
                continue
            item_key = f"{t.get('region') or ''}{t.get('carrier') or ''}"
            if cn_fast_iv < 60 and item_key in cn_items:
                tc = dict(t)
                tc['interval_sec'] = cn_fast_iv
                out.append(tc)
            elif t.get('interval_sec') and int(t['interval_sec']) != 60:
                tc = dict(t)
                tc['interval_sec'] = 60
                out.append(tc)
            else:
                out.append(t)
        elif cat == 'intl':
            if allow_intl:
                out.append(t)
        elif cat in ('custom', 'mesh'):
            out.append(t)
    return out


def _clamped_month_date(year: int, month: int, anchor_day: int) -> dt.date:
    last_day = calendar.monthrange(year, month)[1]
    return dt.date(year, month, min(max(1, anchor_day), last_day))


def compute_billing_cycle_window(
    cfg: dict[str, int | str],
    expires_at: str | None,
    today_bj: dt.date,
) -> tuple[str | None, str | None, int | None]:
    """Compute (cycle_start_iso, next_reset_iso, anchor_day) in Beijing calendar dates."""
    reset_mode = str(cfg.get('reset_mode') or 'auto')
    if reset_mode == 'never':
        return None, None, None

    anchor_day = 1
    if reset_mode == 'day':
        anchor_day = max(1, min(31, int(cfg.get('reset_day') or 1)))
    else:
        exp_str = (expires_at or '').strip()
        m = _DATE_RE.fullmatch(exp_str)
        if m:
            try:
                exp_date = dt.date(int(m[1]), int(m[2]), int(m[3]))
                anchor_day = exp_date.day
            except ValueError:
                anchor_day = 1

    this_reset = _clamped_month_date(today_bj.year, today_bj.month, anchor_day)
    if today_bj >= this_reset:
        cycle_start = this_reset
        ny, nm = (today_bj.year + 1, 1) if today_bj.month == 12 else (today_bj.year, today_bj.month + 1)
        next_reset = _clamped_month_date(ny, nm, anchor_day)
    else:
        py, pm = (today_bj.year - 1, 12) if today_bj.month == 1 else (today_bj.year, today_bj.month - 1)
        cycle_start = _clamped_month_date(py, pm, anchor_day)
        next_reset = this_reset
    return cycle_start.isoformat(), next_reset.isoformat(), anchor_day


def calc_billed_bytes(rx_bytes: int, tx_bytes: int, mode: str) -> int:
    """Compute billed traffic bytes under 'sum' (tx+rx), 'max' (max(tx,rx)), or 'out' (tx)."""
    rx = max(0, int(rx_bytes or 0))
    tx = max(0, int(tx_bytes or 0))
    if mode == 'max':
        return max(rx, tx)
    if mode == 'out':
        return tx
    return rx + tx


def apply_cycle_used_target(
    c: sqlite3.Connection | None,
    node_id: int | None,
    cfg: dict[str, int | str],
    expires_at: str | None,
    target_used_bytes: int = 0,
    now_ts: int | None = None,
) -> dict[str, int | str]:
    """Calibrate current cycle billed usage to target_used_bytes via cycle-scoped offset_bytes."""
    ts = int(time.time()) if now_ts is None else int(now_ts)
    today_bj = dt.datetime.fromtimestamp(ts, tz=BEIJING_TZ).date()
    c_start, _, _ = compute_billing_cycle_window(cfg, expires_at, today_bj)
    cycle_key = c_start or 'never'
    raw_rx = 0
    raw_tx = 0
    if c is not None and node_id is not None:
        if c_start:
            row = c.execute(
                'SELECT COALESCE(SUM(rx_bytes),0), COALESCE(SUM(tx_bytes),0) '
                'FROM node_traffic_daily WHERE node_id=? AND day_date>=?',
                (node_id, c_start),
            ).fetchone()
        else:
            row = c.execute(
                'SELECT COALESCE(SUM(rx_bytes),0), COALESCE(SUM(tx_bytes),0) '
                'FROM node_traffic_daily WHERE node_id=?',
                (node_id,),
            ).fetchone()
        raw_rx = int(row[0] or 0) if row else 0
        raw_tx = int(row[1] or 0) if row else 0
    raw_billed = calc_billed_bytes(raw_rx, raw_tx, str(cfg.get('mode') or 'sum'))
    target = max(0, int(target_used_bytes))
    updated = dict(cfg)
    updated['offset_bytes'] = target - raw_billed
    updated['offset_cycle'] = cycle_key
    updated['cycle_reset_at'] = ts
    return updated


def apply_cycle_reset_offset(
    c: sqlite3.Connection,
    node_id: int,
    cfg: dict[str, int | str],
    expires_at: str | None,
    now_ts: int | None = None,
) -> dict[str, int | str]:
    """Snapshot current cycle raw usage as a negative offset so cycle usage becomes 0 immediately."""
    return apply_cycle_used_target(c, node_id, cfg, expires_at, target_used_bytes=0, now_ts=now_ts)


def evaluate_quotas_batch(
    c: sqlite3.Connection,
    node_rows: list[sqlite3.Row | dict[str, object]],
    now_ts: int | None = None,
    *,
    pending_traffic: dict[int, dict[str, dict]] | None = None,
) -> dict[int, dict[str, object]]:
    """Evaluate active traffic quota progress and exhaustion state for a batch of node rows."""
    ts = int(time.time()) if now_ts is None else int(now_ts)
    today_bj = dt.datetime.fromtimestamp(ts, tz=BEIJING_TZ).date()

    configured: list[tuple[int, dict[str, int | str], str | None, str | None, int | None]] = []
    min_date: str | None = None
    need_all_time = False

    for r in node_rows:
        keys = r.keys() if hasattr(r, 'keys') else ()
        raw_cfg = r['traffic_config_json'] if 'traffic_config_json' in keys else None
        if not raw_cfg:
            continue
        cfg = parse_traffic_config(raw_cfg)  # type: ignore[arg-type]
        limit_bytes = int(cfg['limit_bytes'])
        if limit_bytes <= 0:
            continue
        nid = int(r['id'])  # type: ignore[arg-type]
        exp = str(r['expires_at'] or '') if 'expires_at' in keys else ''
        c_start, n_reset, anchor = compute_billing_cycle_window(cfg, exp, today_bj)
        configured.append((nid, cfg, c_start, n_reset, anchor))
        if c_start is None:
            need_all_time = True
        elif min_date is None or c_start < min_date:
            min_date = c_start

    if not configured:
        return {}

    nids = [item[0] for item in configured]
    ph = ','.join('?' for _ in nids)
    if need_all_time or min_date is None:
        drows = c.execute(
            f'SELECT node_id, day_date, rx_bytes, tx_bytes FROM node_traffic_daily '
            f'WHERE node_id IN ({ph})',
            (*nids,),
        ).fetchall()
    else:
        drows = c.execute(
            f'SELECT node_id, day_date, rx_bytes, tx_bytes FROM node_traffic_daily '
            f'WHERE node_id IN ({ph}) AND day_date >= ?',
            (*nids, min_date),
        ).fetchall()

    by_node: dict[int, list[tuple[str, int, int]]] = {}
    for dr in drows:
        by_node.setdefault(int(dr['node_id']), []).append(
            (str(dr['day_date']), int(dr['rx_bytes'] or 0), int(dr['tx_bytes'] or 0))
        )
    if pending_traffic:
        for nid in set(nids):
            for day, values in pending_traffic.get(nid, {}).items():
                by_node.setdefault(nid, []).append(
                    (day, int(values.get('rx_bytes', 0)), int(values.get('tx_bytes', 0)))
                )

    out: dict[int, dict[str, object]] = {}
    for nid, cfg, c_start, n_reset, anchor in configured:
        limit_bytes = int(cfg['limit_bytes'])
        mode = str(cfg['mode'])
        warn_pct = int(cfg['warn_pct'])
        cyc_rx = 0
        cyc_tx = 0
        for d_str, rx_b, tx_b in by_node.get(nid, ()):
            if c_start is None or d_str >= c_start:
                cyc_rx += rx_b
                cyc_tx += tx_b
        raw_billed = calc_billed_bytes(cyc_rx, cyc_tx, mode)
        cycle_key = c_start or 'never'
        off_cyc = str(cfg.get('offset_cycle') or '')
        eff_offset = int(cfg.get('offset_bytes') or 0) if (not off_cyc or off_cyc == cycle_key) else 0
        used_bytes = max(0, raw_billed + eff_offset)
        remaining_bytes = max(0, limit_bytes - used_bytes)
        usage_pct = round((used_bytes / limit_bytes) * 100.0, 1) if limit_bytes > 0 else 0.0
        warn_reached = bool(limit_bytes > 0 and (used_bytes * 100 >= limit_bytes * warn_pct))
        exhausted = bool(limit_bytes > 0 and used_bytes >= limit_bytes)
        out[nid] = {
            'enabled': True,
            'limit_bytes': limit_bytes,
            'mode': mode,
            'mode_label': TRAFFIC_MODE_LABELS.get(mode, mode),
            'reset_mode': str(cfg['reset_mode']),
            'reset_day': anchor if anchor is not None else int(cfg['reset_day']),
            'cycle_key': cycle_key,
            'cycle_start': c_start,
            'next_reset': n_reset,
            'cycle_rx_bytes': cyc_rx,
            'cycle_tx_bytes': cyc_tx,
            'used_bytes': used_bytes,
            'remaining_bytes': remaining_bytes,
            'usage_pct': usage_pct,
            'warn_pct': warn_pct,
            'warn_reached': warn_reached,
            'exhausted': exhausted,
        }
    return out


def compute_traffic_delta(
    prev_rx: int | None,
    prev_tx: int | None,
    prev_at: int | None,
    raw_metrics: object,
    now_ts: int,
    uptime_seconds: int | None = None,
) -> dict[str, object]:
    """Compute a single counter delta without touching either the ledger or the input."""
    if not isinstance(raw_metrics, dict):
        raw_metrics = {}

    rx_rate_raw = raw_metrics.get('rx_bytes_per_second')
    tx_rate_raw = raw_metrics.get('tx_bytes_per_second')
    rx_rate = (
        float(rx_rate_raw)
        if isinstance(rx_rate_raw, (int, float))
        and not isinstance(rx_rate_raw, bool)
        and 0 <= rx_rate_raw <= _MAX_COUNTER_RATE_BYTES_PER_SEC
        else None
    )
    tx_rate = (
        float(tx_rate_raw)
        if isinstance(tx_rate_raw, (int, float))
        and not isinstance(tx_rate_raw, bool)
        and 0 <= tx_rate_raw <= _MAX_COUNTER_RATE_BYTES_PER_SEC
        else None
    )

    rx_tot_raw = raw_metrics.get('rx_total_bytes')
    tx_tot_raw = raw_metrics.get('tx_total_bytes')
    has_totals = (
        type(rx_tot_raw) is int
        and type(tx_tot_raw) is int
        and 0 <= rx_tot_raw <= _MAX_TOTAL_COUNTER
        and 0 <= tx_tot_raw <= _MAX_TOTAL_COUNTER
    )

    delta_rx = 0
    delta_tx = 0
    elapsed = max(1, min(86400, now_ts - int(prev_at))) if prev_at is not None else 15
    max_sane_delta = max(15, elapsed) * _MAX_COUNTER_RATE_BYTES_PER_SEC

    if has_totals and prev_rx is not None and prev_tx is not None:
        reboot_likely = (
            uptime_seconds is not None
            and prev_at is not None
            and uptime_seconds <= max(600, (now_ts - int(prev_at)) + 120)
        )
        if rx_tot_raw >= prev_rx:
            cand_rx = rx_tot_raw - prev_rx
            if cand_rx <= max_sane_delta:
                delta_rx = cand_rx
        elif reboot_likely and rx_tot_raw <= max_sane_delta:
            delta_rx = rx_tot_raw

        if tx_tot_raw >= prev_tx:
            cand_tx = tx_tot_raw - prev_tx
            if cand_tx <= max_sane_delta:
                delta_tx = cand_tx
        elif reboot_likely and tx_tot_raw <= max_sane_delta:
            delta_tx = tx_tot_raw
    else:
        # Bridge the first counter-enabled sample just like a rate-only heartbeat.
        dt_step = 5 if prev_at is None else max(0, min(15, now_ts - int(prev_at)))
        if rx_rate is not None and dt_step > 0:
            delta_rx = int(rx_rate * dt_step)
        if tx_rate is not None and dt_step > 0:
            delta_tx = int(tx_rate * dt_step)

    return {
        'delta_rx': delta_rx,
        'delta_tx': delta_tx,
        'next_rx_cursor': rx_tot_raw if has_totals else prev_rx,
        'next_tx_cursor': tx_tot_raw if has_totals else prev_tx,
        'has_totals': has_totals,
        'peak_rx_bps': round(rx_rate, 1) if rx_rate is not None else None,
        'peak_tx_bps': round(tx_rate, 1) if tx_rate is not None else None,
        'day_str': dt.datetime.fromtimestamp(now_ts, tz=BEIJING_TZ).date().isoformat(),
    }


def _merge_peaks(entry: dict, sample: dict, at: int | None = None) -> None:
    """Match the upsert's strict comparison, preserving the earliest peak on ties."""
    for peak, when in (('peak_rx_bps', 'peak_rx_at'), ('peak_tx_bps', 'peak_tx_at')):
        rate = sample.get(peak)
        if rate is not None and (entry.get(peak) is None or rate > entry[peak]):
            entry[peak] = rate
            entry[when] = at if at is not None else sample.get(when)


def accrue_traffic_delta(
    daily_deltas: dict[str, dict],
    delta: dict,
    now_ts: int,
) -> tuple[int | None, int | None, int, bool]:
    """Fold a computed sample into one Beijing day and return the latest cursor."""
    rx, tx = delta['delta_rx'], delta['delta_tx']
    if rx or tx or delta['peak_rx_bps'] is not None or delta['peak_tx_bps'] is not None:
        key = delta['day_str']
        if key not in daily_deltas:
            daily_deltas[key] = {
                'rx_bytes': 0, 'tx_bytes': 0,
                'peak_rx_bps': None, 'peak_rx_at': None,
                'peak_tx_bps': None, 'peak_tx_at': None,
            }
        day = daily_deltas[key]
        day['rx_bytes'] += rx
        day['tx_bytes'] += tx
        day['updated_at'] = now_ts
        _merge_peaks(day, delta, now_ts)
    return delta['next_rx_cursor'], delta['next_tx_cursor'], now_ts, delta['has_totals']


def flush_accrued_traffic(
    c: sqlite3.Connection,
    node_id: int,
    cursor_update: tuple[int | None, int | None, int, bool] | None,
    daily_deltas: dict[str, dict[str, object]],
) -> None:
    """Write a whole batch inside the caller's transaction, without consuming it."""
    if cursor_update is not None:
        rx, tx, at, has_totals = cursor_update
        # A rate-only final sample can carry counters from earlier in this batch.
        if has_totals or (rx is not None and tx is not None):
            c.execute(
                'UPDATE nodes SET net_rx_cursor=?, net_tx_cursor=?, net_cursor_at=? WHERE id=?',
                (rx, tx, at, node_id),
            )
        else:
            c.execute('UPDATE nodes SET net_cursor_at=? WHERE id=?', (at, node_id))

    if daily_deltas:
        c.executemany(
            'INSERT INTO node_traffic_daily('
            'node_id,day_date,rx_bytes,tx_bytes,peak_rx_bps,peak_rx_at,peak_tx_bps,peak_tx_at,updated_at'
            ') VALUES(?,?,?,?,?,?,?,?,?) '
            'ON CONFLICT(node_id,day_date) DO UPDATE SET '
            'rx_bytes = node_traffic_daily.rx_bytes + excluded.rx_bytes, '
            'tx_bytes = node_traffic_daily.tx_bytes + excluded.tx_bytes, '
            'peak_rx_bps = CASE '
            '  WHEN excluded.peak_rx_bps IS NOT NULL AND '
            '       (node_traffic_daily.peak_rx_bps IS NULL OR excluded.peak_rx_bps > node_traffic_daily.peak_rx_bps) '
            '  THEN excluded.peak_rx_bps ELSE node_traffic_daily.peak_rx_bps END, '
            'peak_rx_at = CASE '
            '  WHEN excluded.peak_rx_bps IS NOT NULL AND '
            '       (node_traffic_daily.peak_rx_bps IS NULL OR excluded.peak_rx_bps > node_traffic_daily.peak_rx_bps) '
            '  THEN excluded.peak_rx_at ELSE node_traffic_daily.peak_rx_at END, '
            'peak_tx_bps = CASE '
            '  WHEN excluded.peak_tx_bps IS NOT NULL AND '
            '       (node_traffic_daily.peak_tx_bps IS NULL OR excluded.peak_tx_bps > node_traffic_daily.peak_tx_bps) '
            '  THEN excluded.peak_tx_bps ELSE node_traffic_daily.peak_tx_bps END, '
            'peak_tx_at = CASE '
            '  WHEN excluded.peak_tx_bps IS NOT NULL AND '
            '       (node_traffic_daily.peak_tx_bps IS NULL OR excluded.peak_tx_bps > node_traffic_daily.peak_tx_bps) '
            '  THEN excluded.peak_tx_at ELSE node_traffic_daily.peak_tx_at END, '
            'updated_at = excluded.updated_at',
            (
                (node_id, day_str, day['rx_bytes'], day['tx_bytes'],
                 day.get('peak_rx_bps'), day.get('peak_rx_at'),
                 day.get('peak_tx_bps'), day.get('peak_tx_at'), day['updated_at'])
                for day_str, day in daily_deltas.items()
            ),
        )


def record_heartbeat_traffic(
    c: sqlite3.Connection,
    node_row: sqlite3.Row | dict[str, object],
    raw_metrics: object,
    now_ts: int,
    uptime_seconds: int | None = None,
) -> tuple[int, int]:
    """Record a single heartbeat using the same arithmetic as the buffered path."""
    if not isinstance(raw_metrics, dict):
        return 0, 0
    keys = node_row.keys()
    delta = compute_traffic_delta(
        cast(int | None, node_row['net_rx_cursor']) if 'net_rx_cursor' in keys else None,
        cast(int | None, node_row['net_tx_cursor']) if 'net_tx_cursor' in keys else None,
        cast(int | None, node_row['net_cursor_at']) if 'net_cursor_at' in keys else None,
        raw_metrics, now_ts, uptime_seconds,
    )
    daily: dict[str, dict[str, object]] = {}
    cursor = accrue_traffic_delta(daily, delta, now_ts)
    node_id = int(cast(int | str, node_row['id']))
    flush_accrued_traffic(c, node_id, cursor, daily)
    return cast(int, delta['delta_rx']), cast(int, delta['delta_tx'])


def build_ledger_traffic_summaries(
    c: sqlite3.Connection,
    node_ids: list[int],
    live_telemetry: dict[int, list[dict]],
    now_ts: int | None = None,
    *,
    pending_traffic: dict[int, dict[str, dict]] | None = None,
) -> dict[int, dict[str, int | float | None]]:
    """Aggregate today and permanent all-time traffic totals + Beijing-day peaks from node_traffic_daily."""
    if not node_ids:
        return {}
    now = int(time.time()) if now_ts is None else int(now_ts)
    bj_now = dt.datetime.fromtimestamp(now, tz=BEIJING_TZ)
    today_str = bj_now.date().isoformat()
    day_start = int(bj_now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())

    out: dict[int, dict[str, int | float | None]] = {
        nid: {
            'today_rx_bytes': 0,
            'today_tx_bytes': 0,
            'total_rx_bytes': 0,
            'total_tx_bytes': 0,
            'period_rx_bytes': 0,
            'period_tx_bytes': 0,
            'days_recorded': 0,
            'peak_rx_bps': None,
            'peak_rx_at': None,
            'peak_tx_bps': None,
            'peak_tx_at': None,
        }
        for nid in node_ids
    }
    ph = ','.join('?' for _ in node_ids)
    agg_rows = c.execute(
        f'SELECT node_id, '
        f'COALESCE(SUM(rx_bytes), 0) AS tot_rx, '
        f'COALESCE(SUM(tx_bytes), 0) AS tot_tx, '
        f'COUNT(*) AS days_cnt '
        f'FROM node_traffic_daily WHERE node_id IN ({ph}) GROUP BY node_id',
        (*node_ids,),
    ).fetchall()
    for r in agg_rows:
        entry = out.get(int(r['node_id']))
        if entry is None:
            continue
        tot_rx = int(r['tot_rx'] or 0)
        tot_tx = int(r['tot_tx'] or 0)
        entry['total_rx_bytes'] = tot_rx
        entry['total_tx_bytes'] = tot_tx
        entry['period_rx_bytes'] = tot_rx
        entry['period_tx_bytes'] = tot_tx
        entry['days_recorded'] = int(r['days_cnt'] or 0)

    # A batch can span midnight. Count each pending day only if it has no row yet.
    days = {today_str}
    if pending_traffic:
        for nid in out:
            days.update(pending_traffic.get(nid, {}))
    day_ph = ','.join('?' for _ in days)
    day_rows = c.execute(
        f'SELECT node_id, day_date, rx_bytes, tx_bytes, peak_rx_bps, peak_rx_at, peak_tx_bps, peak_tx_at '
        f'FROM node_traffic_daily WHERE day_date IN ({day_ph}) AND node_id IN ({ph})',
        (*days, *node_ids),
    ).fetchall()
    recorded = set()
    for r in day_rows:
        recorded.add((r['node_id'], r['day_date']))
        if r['day_date'] != today_str:
            continue
        entry = out.get(int(r['node_id']))
        if entry is None:
            continue
        entry['today_rx_bytes'] = int(r['rx_bytes'] or 0)
        entry['today_tx_bytes'] = int(r['tx_bytes'] or 0)
        if r['peak_rx_bps'] is not None:
            entry['peak_rx_bps'] = round(float(r['peak_rx_bps']), 1)
            entry['peak_rx_at'] = int(r['peak_rx_at']) if r['peak_rx_at'] else None
        if r['peak_tx_bps'] is not None:
            entry['peak_tx_bps'] = round(float(r['peak_tx_bps']), 1)
            entry['peak_tx_at'] = int(r['peak_tx_at']) if r['peak_tx_at'] else None

    for nid, entry in out.items():
        if pending_traffic:
            for day, values in pending_traffic.get(nid, {}).items():
                for direction in ('rx', 'tx'):
                    amount = int(values.get(f'{direction}_bytes', 0))
                    total = f'total_{direction}_bytes'
                    entry[total] = int(entry[total] or 0) + amount
                    entry[f'period_{direction}_bytes'] = entry[total]
                    if day == today_str:
                        today = f'today_{direction}_bytes'
                        entry[today] = int(entry[today] or 0) + amount
                if (nid, day) not in recorded:
                    entry['days_recorded'] = int(entry['days_recorded'] or 0) + 1
                if day == today_str:
                    _merge_peaks(entry, values)
        for p in live_telemetry.get(nid) or ():
            at = p.get('metrics_at') or p.get('seen_at') or 0
            if at < day_start:
                continue
            m = p.get('metrics')
            if not isinstance(m, dict):
                continue
            rx = m.get('rx_bytes_per_second')
            tx = m.get('tx_bytes_per_second')
            if isinstance(rx, (int, float)) and rx >= 0:
                if entry['peak_rx_bps'] is None or float(rx) > float(entry['peak_rx_bps']):
                    entry['peak_rx_bps'] = round(float(rx), 1)
                    entry['peak_rx_at'] = int(at)
            if isinstance(tx, (int, float)) and tx >= 0:
                if entry['peak_tx_bps'] is None or float(tx) > float(entry['peak_tx_bps']):
                    entry['peak_tx_bps'] = round(float(tx), 1)
                    entry['peak_tx_at'] = int(at)
    return out


def query_daily_traffic_ledger(
    c: sqlite3.Connection,
    *,
    days: int = 180,
    node_id: int | None = None,
    now_ts: int | None = None,
) -> dict[str, object]:
    """Query daily cluster-wide and per-node permanent traffic ledger records."""
    now = int(time.time()) if now_ts is None else int(now_ts)
    today_bj = dt.datetime.fromtimestamp(now, tz=BEIJING_TZ).date()
    today_str = today_bj.isoformat()
    clamped_days = max(7, min(3650, int(days)))
    cutoff_date = (today_bj - dt.timedelta(days=clamped_days - 1)).isoformat()

    daily_totals = [
        {
            'date': str(r['day_date']),
            'rx_bytes': int(r['rx_b'] or 0),
            'tx_bytes': int(r['tx_b'] or 0),
            'total_bytes': int(r['rx_b'] or 0) + int(r['tx_b'] or 0),
            'node_count': int(r['n_cnt'] or 0),
        }
        for r in c.execute(
            'SELECT d.day_date, COALESCE(SUM(d.rx_bytes),0) AS rx_b, '
            'COALESCE(SUM(d.tx_bytes),0) AS tx_b, COUNT(*) AS n_cnt '
            'FROM node_traffic_daily d JOIN nodes n ON n.id=d.node_id '
            'WHERE d.day_date >= ? GROUP BY d.day_date ORDER BY d.day_date DESC',
            (cutoff_date,),
        ).fetchall()
    ]

    if node_id is not None:
        rows = c.execute(
            'SELECT node_id, day_date, rx_bytes, tx_bytes, peak_rx_bps, peak_rx_at, peak_tx_bps, peak_tx_at '
            'FROM node_traffic_daily WHERE node_id=? AND day_date >= ? ORDER BY day_date DESC',
            (node_id, cutoff_date),
        ).fetchall()
    else:
        rows = c.execute(
            'SELECT d.node_id, d.day_date, d.rx_bytes, d.tx_bytes, d.peak_rx_bps, d.peak_rx_at, d.peak_tx_bps, d.peak_tx_at '
            'FROM node_traffic_daily d JOIN nodes n ON n.id=d.node_id '
            'WHERE d.day_date >= ? ORDER BY d.day_date DESC, (d.rx_bytes + d.tx_bytes) DESC',
            (cutoff_date,),
        ).fetchall()

    per_node: dict[str, list[dict[str, object]]] = {}
    for r in rows:
        rx_b = int(r['rx_bytes'] or 0)
        tx_b = int(r['tx_bytes'] or 0)
        per_node.setdefault(str(r['node_id']), []).append({
            'date': str(r['day_date']),
            'rx_bytes': rx_b,
            'tx_bytes': tx_b,
            'total_bytes': rx_b + tx_b,
            'peak_rx_bps': round(float(r['peak_rx_bps']), 1) if r['peak_rx_bps'] is not None else None,
            'peak_rx_at': int(r['peak_rx_at']) if r['peak_rx_at'] else None,
            'peak_tx_bps': round(float(r['peak_tx_bps']), 1) if r['peak_tx_bps'] is not None else None,
            'peak_tx_at': int(r['peak_tx_at']) if r['peak_tx_at'] else None,
        })

    grand = c.execute(
        'SELECT COALESCE(SUM(d.rx_bytes),0), COALESCE(SUM(d.tx_bytes),0) '
        'FROM node_traffic_daily d JOIN nodes n ON n.id=d.node_id'
    ).fetchone()
    today_grand = c.execute(
        'SELECT COALESCE(SUM(d.rx_bytes),0), COALESCE(SUM(d.tx_bytes),0) '
        'FROM node_traffic_daily d JOIN nodes n ON n.id=d.node_id WHERE d.day_date=?',
        (today_str,),
    ).fetchone()

    return {
        'today': today_str,
        'days': clamped_days,
        'today_rx_bytes': int(today_grand[0] or 0) if today_grand else 0,
        'today_tx_bytes': int(today_grand[1] or 0) if today_grand else 0,
        'total_rx_bytes': int(grand[0] or 0) if grand else 0,
        'total_tx_bytes': int(grand[1] or 0) if grand else 0,
        'daily_totals': daily_totals,
        'node_daily': per_node,
    }
