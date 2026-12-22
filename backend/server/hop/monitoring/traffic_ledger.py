#!/usr/bin/env python3
"""Persistent daily traffic ledger, per-node billing quota evaluator, and test-suite gating."""

from __future__ import annotations

import datetime as dt
import json
import math
import sqlite3
import time

from hop.nodes.renewal import BEIJING_TZ, add_months_date
from hop.schema import stored_dict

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
_NUMBER_RANGES = {
    'limit_bytes': (0, 10**18),
    'reset_day': (1, 31),
    'warn_pct': (50, 99),
    'offset_bytes': (-(10**18), 10**18),
    'cycle_reset_at': (0, 10**12),
}
_FIELD_ERRORS = {
    'mode': '流量计费方式仅支持 sum（总和）、max（双向）或 out（单向）',
    'reset_mode': '流量重置周期仅支持 auto、day 或 never',
    'reset_day': '每月重置日需为 1–31 的整数',
    'warn_pct': '流量预警百分比需为 50–99 的整数',
}

# Physical sanity ceiling per heartbeat interval: 80 Gbps (~10 GiB/s) to guard
# against virtual NIC counter wraparound / bogus UINT64 spikes in containers.
_MAX_COUNTER_RATE_BYTES_PER_SEC = 10 * (2**30)
_MAX_TOTAL_COUNTER = 2**62
_BUCKET_SECONDS = 300
_PEAKS = (('peak_rx_bps', 'peak_rx_at'), ('peak_tx_bps', 'peak_tx_at'))
_RATES = ('rx_bytes_per_second', 'tx_bytes_per_second')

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
    by_node: dict[int, dict[str, dict]] = {}
    for r in c.execute(
        'SELECT node_id, bucket, metrics_json, metrics_at FROM telemetry_history '
        'WHERE metrics_json IS NOT NULL AND node_id IN (SELECT id FROM nodes) ORDER BY node_id, bucket'
    ):
        metrics = stored_dict(r['metrics_json'])
        rx, tx = (_valid_rate(metrics.get(key)) for key in _RATES)
        span = max(5, min(_BUCKET_SECONDS, now - r['bucket']))
        _add_to_day(
            by_node.setdefault(r['node_id'], {}), _beijing_day(r['bucket']),
            _traffic_sample(rx, tx, span), r['metrics_at'] or r['bucket'],
        )
    for nid, daily in by_node.items():
        flush_accrued_traffic(
            c, nid, None, {day: v for day, v in daily.items() if v['rx_bytes'] or v['tx_bytes']},
        )


def _field_fits(key: str, value: object) -> bool:
    if key == 'offset_cycle':
        return isinstance(value, str) and len(value) <= 32
    if key in ('mode', 'reset_mode'):
        return value in (TRAFFIC_MODES if key == 'mode' else TRAFFIC_RESET_MODES)
    low, high = _NUMBER_RANGES[key]
    return type(value) is int and low <= value <= high


def parse_traffic_config(raw: str | dict | None) -> dict[str, int | str]:
    """The stored quota settings of one machine; whatever is missing or malformed has its default."""
    data = stored_dict(raw)
    return {
        key: data[key] if key in data and _field_fits(key, data[key]) else default
        for key, default in DEFAULT_TRAFFIC_CONFIG.items()
    }


def _requested_bytes(raw: dict, name: str, label: str, out_of_range: str) -> int | None:
    """`<name>_bytes` or `<name>_gb` of a request in bytes; None when it has neither."""
    for key, unit, field in ((f'{name}_bytes', 1, label), (f'{name}_gb', 1024**3, f'{label}（GB）')):
        value = raw.get(key)
        if value is None:
            continue
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f'{field}格式错误')
        amount = round(float(value) * unit)
        if not 0 <= amount <= 10**18:
            raise ValueError(out_of_range.format(field))
        return amount
    return None


def validate_traffic_config(
    raw: object,
    existing: dict[str, int | str] | None = None,
) -> tuple[dict[str, int | str], int | None]:
    """Validate incoming admin traffic_config payload; returns (cleaned_config, target_used_bytes)."""
    cfg = parse_traffic_config(existing)
    if raw is None:
        return cfg, None
    if not isinstance(raw, dict):
        raise ValueError('traffic_config 格式错误')
    limit = _requested_bytes(raw, 'limit', '流量上限', '流量上限超出有效范围（0 表示不限）')
    if limit is not None:
        cfg['limit_bytes'] = limit
    for key, error in _FIELD_ERRORS.items():
        if key in raw:
            if not _field_fits(key, raw[key]):
                raise ValueError(error)
            cfg[key] = raw[key]
    if raw.get('offset_bytes') is not None:
        if not _field_fits('offset_bytes', raw['offset_bytes']):
            raise ValueError('流量校准值格式无效')
        cfg['offset_bytes'] = raw['offset_bytes']
    used = _requested_bytes(raw, 'set_used', '本周期已用流量', '{}超出有效范围（需为非负数）')
    reset_now = raw.get('reset_cycle_now', False)
    if type(reset_now) is not bool:
        raise ValueError('reset_cycle_now 须为布尔值')
    if reset_now and used is None:
        used = 0
    if not cfg['limit_bytes']:
        if used is None and 'offset_bytes' not in raw:
            cfg.update(offset_bytes=0, offset_cycle='', cycle_reset_at=0)
        used = None
    return cfg, used


def serialize_traffic_config(cfg: dict[str, int | str] | None) -> str | None:
    """Serialize traffic config to compact JSON, or None when completely disabled/default."""
    cfg = parse_traffic_config(cfg)
    if not cfg['limit_bytes'] and not cfg['offset_bytes']:
        return None
    return json.dumps(cfg, ensure_ascii=False, separators=(',', ':'))


def parse_tests_config(raw: str | dict | None) -> dict[str, bool]:
    """Which single-machine checks run; all of them unless switched off."""
    data = stored_dict(raw)
    return {key: data.get(key) is not False for key in TEST_KEYS}


def validate_tests_config(raw: object, existing: dict[str, object] | None = None) -> dict[str, bool]:
    """Validate incoming admin tests_config dictionary while ignoring legacy latency/speed keys."""
    cfg = parse_tests_config(existing)
    if raw is None:
        return cfg
    if not isinstance(raw, dict):
        raise ValueError('tests_config 格式错误')
    for key, value in raw.items():
        if key in LEGACY_IGNORED_TEST_KEYS:
            continue
        if key not in TEST_KEYS:
            raise ValueError(f'不支持的测试模块项：{key}')
        if type(value) is not bool:
            raise ValueError(f'测试开关 {key} 须为布尔值')
        cfg[key] = value
    return cfg


def serialize_tests_config(cfg: dict[str, object] | None) -> str | None:
    """Return None if all 4 per-node tests are enabled (default), else compact JSON."""
    cfg = parse_tests_config(cfg)
    return None if all(cfg.values()) else json.dumps(cfg, ensure_ascii=False, separators=(',', ':'))


def build_agent_observation_targets(
    targets: list[dict],
    *,
    node_id: int,
    cn_cfg: dict[str, object],
    intl_enabled: bool = False,
) -> list[dict]:
    """The latency targets one machine measures.

    - Custom / mesh targets are already limited to this machine by the query and always delivered.
    - Mainland targets are delivered, all 93 of them, only when this machine is chosen and at least one
      line is shown. The shown lines run at the chosen interval, the others at 60 s so that switching
      the province on the page always finds data.
    - International targets are delivered only to the machines chosen for them.
    """
    cn_active = cn_cfg['items'] and node_id in cn_cfg['node_ids']
    out = []
    for t in targets:
        if t['category'] == 'cn':
            if cn_active:
                shown = t['region'] + t['carrier'] in cn_cfg['items']
                out.append({**t, 'interval_sec': cn_cfg['interval_sec'] if shown else 60})
        elif t['category'] != 'intl' or intl_enabled:
            out.append(t)
    return out


def _beijing_day(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, tz=BEIJING_TZ).date().isoformat()


def compute_billing_cycle_window(
    cfg: dict[str, int | str],
    expires_at: str | None,
    today_bj: dt.date,
) -> tuple[str | None, str | None, int | None]:
    """Compute (cycle_start_iso, next_reset_iso, anchor_day) in Beijing calendar dates."""
    if cfg['reset_mode'] == 'never':
        return None, None, None
    anchor_day = cfg['reset_day']
    if cfg['reset_mode'] == 'auto':
        try:
            anchor_day = dt.date.fromisoformat(expires_at or '').day
        except ValueError:
            anchor_day = 1
    # January has every day of the month, so the anchor is only shortened by the target month.
    january = dt.date(today_bj.year - 1, 1, anchor_day)
    months = 11 + today_bj.month
    if today_bj < add_months_date(january, months):
        months -= 1
    return (
        add_months_date(january, months).isoformat(), add_months_date(january, months + 1).isoformat(), anchor_day,
    )


def calc_billed_bytes(rx_bytes: int, tx_bytes: int, mode: str) -> int:
    """Compute billed traffic bytes under 'sum' (tx+rx), 'max' (max(tx,rx)), or 'out' (tx)."""
    if mode == 'max':
        return max(rx_bytes, tx_bytes)
    return tx_bytes if mode == 'out' else rx_bytes + tx_bytes


def _recorded_traffic(c: sqlite3.Connection, node_id: int, since: str | None = None) -> tuple[int, int, int]:
    """(received, sent, days) of one machine since a Beijing date, or since it was added."""
    return tuple(c.execute(
        'SELECT COALESCE(SUM(rx_bytes),0), COALESCE(SUM(tx_bytes),0), COUNT(*) '
        'FROM node_traffic_daily WHERE node_id=? AND day_date>=?',
        (node_id, since or ''),
    ).fetchone())


def apply_cycle_used_target(
    c: sqlite3.Connection | None,
    node_id: int | None,
    cfg: dict[str, int | str],
    expires_at: str | None,
    target_used_bytes: int = 0,
    now_ts: int | None = None,
) -> dict[str, int | str]:
    """Calibrate current cycle billed usage to target_used_bytes via cycle-scoped offset_bytes."""
    now = int(time.time()) if now_ts is None else now_ts
    start, _, _ = compute_billing_cycle_window(cfg, expires_at, dt.datetime.fromtimestamp(now, tz=BEIJING_TZ).date())
    # A machine that is still being added has no traffic of its own yet.
    rx, tx, _ = _recorded_traffic(c, node_id, start) if node_id is not None else (0, 0, 0)
    return {
        **cfg,
        'offset_bytes': target_used_bytes - calc_billed_bytes(rx, tx, cfg['mode']),
        'offset_cycle': start or 'never',
        'cycle_reset_at': now,
    }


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
    now = int(time.time()) if now_ts is None else now_ts
    today = dt.datetime.fromtimestamp(now, tz=BEIJING_TZ).date()
    out: dict[int, dict[str, object]] = {}
    for row in node_rows:
        cfg = parse_traffic_config(row['traffic_config_json'])
        limit = cfg['limit_bytes']
        if not limit:
            continue
        start, next_reset, anchor = compute_billing_cycle_window(cfg, row['expires_at'], today)
        rx, tx, _ = _recorded_traffic(c, row['id'], start)
        for day, amounts in (pending_traffic or {}).get(row['id'], {}).items():
            if day >= (start or ''):
                rx += amounts['rx_bytes']
                tx += amounts['tx_bytes']
        cycle_key = start or 'never'
        offset = cfg['offset_bytes'] if cfg['offset_cycle'] in ('', cycle_key) else 0
        used = max(0, calc_billed_bytes(rx, tx, cfg['mode']) + offset)
        out[row['id']] = {
            'enabled': True,
            'limit_bytes': limit,
            'mode': cfg['mode'],
            'mode_label': TRAFFIC_MODE_LABELS[cfg['mode']],
            'reset_mode': cfg['reset_mode'],
            'reset_day': anchor or cfg['reset_day'],
            'cycle_key': cycle_key,
            'cycle_start': start,
            'next_reset': next_reset,
            'cycle_rx_bytes': rx,
            'cycle_tx_bytes': tx,
            'used_bytes': used,
            'remaining_bytes': max(0, limit - used),
            'usage_pct': round(used / limit * 100.0, 1),
            'warn_pct': cfg['warn_pct'],
            'warn_reached': used * 100 >= limit * cfg['warn_pct'],
            'exhausted': used >= limit,
        }
    return out


def _valid_rate(value: object) -> float | None:
    return float(value) if type(value) in (int, float) and 0 <= value <= _MAX_COUNTER_RATE_BYTES_PER_SEC else None


def _traffic_sample(rx_rate: float | None, tx_rate: float | None, seconds: int) -> dict[str, object]:
    """The traffic of a span that is only known by its speed."""
    return {
        'delta_rx': int((rx_rate or 0) * seconds),
        'delta_tx': int((tx_rate or 0) * seconds),
        'peak_rx_bps': None if rx_rate is None else round(rx_rate, 1),
        'peak_tx_bps': None if tx_rate is None else round(tx_rate, 1),
    }


def compute_traffic_delta(
    prev_rx: int | None,
    prev_tx: int | None,
    prev_at: int | None,
    metrics: dict,
    now_ts: int,
    uptime_seconds: int | None = None,
) -> dict[str, object]:
    """Compute a single counter delta without touching either the ledger or the input."""
    rx_total, tx_total = metrics.get('rx_total_bytes'), metrics.get('tx_total_bytes')
    has_totals = all(type(total) is int and 0 <= total <= _MAX_TOTAL_COUNTER for total in (rx_total, tx_total))
    elapsed = 0 if prev_at is None else now_ts - prev_at
    # Without earlier counters the traffic is estimated from the speed, for at most 15 seconds.
    sample = _traffic_sample(
        *(_valid_rate(metrics.get(key)) for key in _RATES), 5 if prev_at is None else max(0, min(15, elapsed)),
    )
    if has_totals and prev_rx is not None and prev_tx is not None:
        ceiling = max(15, min(86400, elapsed)) * _MAX_COUNTER_RATE_BYTES_PER_SEC
        rebooted = uptime_seconds is not None and prev_at is not None and uptime_seconds <= max(600, elapsed + 120)
        for key, total, previous in (('delta_rx', rx_total, prev_rx), ('delta_tx', tx_total, prev_tx)):
            grown = total - previous if total >= previous else total if rebooted else 0
            sample[key] = grown if grown <= ceiling else 0
    return {
        **sample,
        'next_rx_cursor': rx_total if has_totals else prev_rx,
        'next_tx_cursor': tx_total if has_totals else prev_tx,
        'has_totals': has_totals,
        'day_str': _beijing_day(now_ts),
    }


def _merge_peaks(entry: dict, sample: dict, at: int | None = None) -> None:
    """Match the upsert's strict comparison, preserving the earliest peak on ties."""
    for peak, when in _PEAKS:
        rate = sample[peak]
        if rate is not None and (entry[peak] is None or rate > entry[peak]):
            entry[peak] = rate
            entry[when] = sample[when] if at is None else at


def _add_to_day(daily_deltas: dict[str, dict], day_date: str, sample: dict, at: int) -> None:
    if not (sample['delta_rx'] or sample['delta_tx']) and all(sample[peak] is None for peak, _ in _PEAKS):
        return
    day = daily_deltas.setdefault(day_date, {
        'rx_bytes': 0, 'tx_bytes': 0,
        'peak_rx_bps': None, 'peak_rx_at': None,
        'peak_tx_bps': None, 'peak_tx_at': None,
    })
    day['rx_bytes'] += sample['delta_rx']
    day['tx_bytes'] += sample['delta_tx']
    day['updated_at'] = at
    _merge_peaks(day, sample, at)


def accrue_traffic_delta(
    daily_deltas: dict[str, dict],
    delta: dict,
    now_ts: int,
) -> tuple[int | None, int | None, int, bool]:
    """Fold a computed sample into one Beijing day and return the latest cursor."""
    _add_to_day(daily_deltas, delta['day_str'], delta, now_ts)
    return delta['next_rx_cursor'], delta['next_tx_cursor'], now_ts, delta['has_totals']


_UPSERT_DAY = (
    'INSERT INTO node_traffic_daily('
    'node_id,day_date,rx_bytes,tx_bytes,peak_rx_bps,peak_rx_at,peak_tx_bps,peak_tx_at,updated_at'
    ') VALUES(:node_id,:day_date,:rx_bytes,:tx_bytes,:peak_rx_bps,:peak_rx_at,:peak_tx_bps,:peak_tx_at,:updated_at) '
    'ON CONFLICT(node_id,day_date) DO UPDATE SET '
    'rx_bytes = node_traffic_daily.rx_bytes + excluded.rx_bytes, '
    'tx_bytes = node_traffic_daily.tx_bytes + excluded.tx_bytes, '
    + ''.join(
        f'{column} = CASE WHEN excluded.{peak} > COALESCE(node_traffic_daily.{peak}, -1) '
        f'THEN excluded.{column} ELSE node_traffic_daily.{column} END, '
        for peak, when in _PEAKS for column in (peak, when)
    )
    + 'updated_at = excluded.updated_at'
)


def flush_accrued_traffic(
    c: sqlite3.Connection,
    node_id: int,
    cursor_update: tuple[int | None, int | None, int, bool] | None,
    daily_deltas: dict[str, dict[str, object]],
) -> None:
    """Write a whole batch inside the caller's transaction, without consuming it."""
    if cursor_update is not None:
        c.execute(
            'UPDATE nodes SET net_rx_cursor=?, net_tx_cursor=?, net_cursor_at=? WHERE id=?',
            (*cursor_update[:3], node_id),
        )
    c.executemany(_UPSERT_DAY, [{**day, 'node_id': node_id, 'day_date': date} for date, day in daily_deltas.items()])


def record_heartbeat_traffic(
    c: sqlite3.Connection,
    node_row: sqlite3.Row | dict[str, object],
    metrics: dict,
    now_ts: int,
    uptime_seconds: int | None = None,
) -> tuple[int, int]:
    """Record a single heartbeat using the same arithmetic as the buffered path."""
    delta = compute_traffic_delta(
        node_row['net_rx_cursor'], node_row['net_tx_cursor'], node_row['net_cursor_at'],
        metrics, now_ts, uptime_seconds,
    )
    daily: dict[str, dict[str, object]] = {}
    cursor = accrue_traffic_delta(daily, delta, now_ts)
    flush_accrued_traffic(c, node_row['id'], cursor, daily)
    return delta['delta_rx'], delta['delta_tx']


def build_ledger_traffic_summaries(
    c: sqlite3.Connection,
    node_ids: list[int],
    live_telemetry: dict[int, list[dict]],
    now_ts: int | None = None,
    *,
    pending_traffic: dict[int, dict[str, dict]] | None = None,
) -> dict[int, dict[str, int | float | None]]:
    """Aggregate today and permanent all-time traffic totals + Beijing-day peaks from node_traffic_daily."""
    now = int(time.time()) if now_ts is None else now_ts
    midnight = dt.datetime.fromtimestamp(now, tz=BEIJING_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    today = midnight.date().isoformat()

    def stored_day(nid: int, date: str) -> sqlite3.Row | None:
        return c.execute('SELECT * FROM node_traffic_daily WHERE node_id=? AND day_date=?', (nid, date)).fetchone()

    out: dict[int, dict[str, int | float | None]] = {}
    for nid in node_ids:
        # Counters that are not written yet; a batch can span midnight.
        pending = (pending_traffic or {}).get(nid, {})
        rx, tx, days = _recorded_traffic(c, nid)
        rx += sum(day['rx_bytes'] for day in pending.values())
        tx += sum(day['tx_bytes'] for day in pending.values())
        today_parts = [dict(day) for day in (stored_day(nid, today), pending.get(today)) if day]
        entry = {
            'today_rx_bytes': sum(day['rx_bytes'] for day in today_parts),
            'today_tx_bytes': sum(day['tx_bytes'] for day in today_parts),
            'total_rx_bytes': rx,
            'total_tx_bytes': tx,
            'period_rx_bytes': rx,
            'period_tx_bytes': tx,
            'days_recorded': days + sum(1 for date in pending if not stored_day(nid, date)),
            'peak_rx_bps': None,
            'peak_rx_at': None,
            'peak_tx_bps': None,
            'peak_tx_at': None,
        }
        for day in today_parts:
            _merge_peaks(entry, day)
        for point in live_telemetry.get(nid) or ():
            at = point.get('metrics_at') or point.get('seen_at') or 0
            if at >= midnight.timestamp():
                metrics = point.get('metrics') or {}
                _merge_peaks(entry, {peak: metrics.get(rate) for (peak, _), rate in zip(_PEAKS, _RATES)}, at)
        for peak, _ in _PEAKS:
            if entry[peak] is not None:
                entry[peak] = round(float(entry[peak]), 1)
        out[nid] = entry
    return out


def query_daily_traffic_ledger(
    c: sqlite3.Connection,
    *,
    days: int = 180,
    node_id: int | None = None,
    now_ts: int | None = None,
) -> dict[str, object]:
    """Query daily cluster-wide and per-node permanent traffic ledger records."""
    now = int(time.time()) if now_ts is None else now_ts
    today = dt.datetime.fromtimestamp(now, tz=BEIJING_TZ).date()
    days = max(7, min(3650, days))
    since = (today - dt.timedelta(days=days - 1)).isoformat()
    ledger = 'FROM node_traffic_daily d JOIN nodes n ON n.id=d.node_id'
    daily_totals = [
        dict(r) for r in c.execute(
            'SELECT d.day_date AS date, SUM(d.rx_bytes) AS rx_bytes, SUM(d.tx_bytes) AS tx_bytes, '
            f'SUM(d.rx_bytes)+SUM(d.tx_bytes) AS total_bytes, COUNT(*) AS node_count {ledger} '
            'WHERE d.day_date>=? GROUP BY d.day_date ORDER BY d.day_date DESC',
            (since,),
        )
    ]
    per_node: dict[str, list[dict[str, object]]] = {}
    for r in c.execute(
        'SELECT d.node_id, d.day_date AS date, d.rx_bytes, d.tx_bytes, d.rx_bytes+d.tx_bytes AS total_bytes, '
        f'd.peak_rx_bps, d.peak_rx_at, d.peak_tx_bps, d.peak_tx_at {ledger} '
        f"WHERE d.day_date>=? {'' if node_id is None else 'AND d.node_id=?'} ORDER BY d.day_date DESC, total_bytes DESC",
        (since,) if node_id is None else (since, node_id),
    ):
        day = dict(r)
        per_node.setdefault(str(day.pop('node_id')), []).append(day)
    totals = c.execute(
        'SELECT COALESCE(SUM(CASE WHEN d.day_date=? THEN d.rx_bytes END),0) AS today_rx_bytes, '
        'COALESCE(SUM(CASE WHEN d.day_date=? THEN d.tx_bytes END),0) AS today_tx_bytes, '
        f'COALESCE(SUM(d.rx_bytes),0) AS total_rx_bytes, COALESCE(SUM(d.tx_bytes),0) AS total_tx_bytes {ledger}',
        (today.isoformat(), today.isoformat()),
    ).fetchone()
    return {
        'today': today.isoformat(),
        'days': days,
        **dict(totals),
        'daily_totals': daily_totals,
        'node_daily': per_node,
    }
