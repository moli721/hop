"""Benchmark data normalization and 30-day trend persistence helpers."""
import datetime as dt
import json
import math
import time

from hop.nodes.renewal import BEIJING_TZ

BENCH_RETENTION_DAYS = 31
DISK_BLOCKS = ('4k', '64k', '512k', '1m')
BENCH_KINDS = ('geekbench5', 'geekbench6', 'sysbench', 'memory', 'disk')


def _pos_num(val, limit=1e9):
    """Return a finite non-negative float rounded to 2 decimals, or None."""
    if val is None or type(val) not in (int, float):
        return None
    if not math.isfinite(val) or val < 0 or val > limit:
        return None
    return round(float(val), 2)


def normalize_benchmark_payload(body, now=None):
    """Validate and normalize a node benchmark upload payload."""
    if not isinstance(body, dict):
        raise ValueError('基准测试载荷格式错误')
    now = int(time.time()) if now is None else int(now)
    measured_at = body.get('measured_at', now)
    if type(measured_at) is not int or not (now - 86400 * 35 <= measured_at <= now + 300):
        raise ValueError('基准测试时间超出有效范围')

    out = {}
    for kind, limits in (
        ('geekbench5', {'single': 100000, 'multi': 1000000}),
        ('geekbench6', {'single': 100000, 'multi': 1000000}),
        ('sysbench', {'single': 1e7, 'multi': 1e8}),
        ('memory', {'read_mibs': 1e7, 'write_mibs': 1e7}),
    ):
        raw = body.get(kind)
        if not isinstance(raw, dict):
            continue
        values = {key: _pos_num(raw.get(key), limit) for key, limit in limits.items()}
        if any(v is not None for v in values.values()):
            if kind in ('sysbench', 'memory'):
                values['tool'] = 'python' if raw.get('tool') == 'python' else 'sysbench'
            out[kind] = values

    raw = body.get('disk')
    if isinstance(raw, dict):
        disk = {}
        for block in DISK_BLOCKS:
            item = raw.get(block)
            if not isinstance(item, dict):
                continue
            values = {}
            for unit, limit in (('mbs', 1e6), ('iops', 1e8)):
                read, write = (_pos_num(item.get(f'{way}_{unit}'), limit) for way in ('read', 'write'))
                total = _pos_num(item.get(f'total_{unit}'), 2 * limit)
                if total is None and read is not None and write is not None:
                    total = round(read + write, 2)
                values.update({f'read_{unit}': read, f'write_{unit}': write, f'total_{unit}': total})
            if any(v is not None for v in values.values()):
                disk[block] = values
        if disk:
            out['disk'] = {**disk, 'tool': 'python' if raw.get('tool') == 'python' else 'fio'}

    if not out:
        raise ValueError('至少需要一项有效的基准测试结果')
    return measured_at, out


def day_bucket_cst(ts):
    """Map epoch timestamp to YYYY-MM-DD in UTC+8."""
    return dt.datetime.fromtimestamp(ts, BEIJING_TZ).strftime('%Y-%m-%d')


def _stored(raw):
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def record_benchmark_sample(conn, node_id, measured_at, payload, now=None):
    """Merge a benchmark payload into the node's daily bucket and prune old rows."""
    now = int(time.time()) if now is None else int(now)
    day = day_bucket_cst(measured_at)
    prev = conn.execute(
        'SELECT payload_json FROM benchmark_samples WHERE node_id=? AND day_bucket=?',
        (node_id, day),
    ).fetchone()
    old = _stored(prev['payload_json']) if prev else {}
    merged = {**old, **payload}
    if isinstance(old.get('disk'), dict) and 'disk' in payload:
        merged['disk'] = {**old['disk'], **payload['disk']}
    conn.execute(
        'INSERT INTO benchmark_samples(node_id,day_bucket,measured_at,payload_json) VALUES(?,?,?,?) '
        'ON CONFLICT(node_id,day_bucket) DO UPDATE SET measured_at=excluded.measured_at,payload_json=excluded.payload_json',
        (node_id, day, measured_at, json.dumps(merged, ensure_ascii=False, allow_nan=False)),
    )
    cutoff_day = day_bucket_cst(now - BENCH_RETENTION_DAYS * 86400)
    conn.execute('DELETE FROM benchmark_samples WHERE node_id=? AND day_bucket<?', (node_id, cutoff_day))
    return day, merged


def query_node_benchmarks(conn, node_id, days=30, now=None):
    """Return 30-day benchmark series and latest per-category readings."""
    now = int(time.time()) if now is None else int(now)
    cutoff_day = day_bucket_cst(now - max(1, min(31, int(days))) * 86400)
    rows = conn.execute(
        'SELECT day_bucket, measured_at, payload_json FROM benchmark_samples '
        'WHERE node_id=? AND day_bucket>=? ORDER BY day_bucket ASC',
        (node_id, cutoff_day),
    ).fetchall()
    series = []
    latest = dict.fromkeys(BENCH_KINDS)
    for r in rows:
        data = _stored(r['payload_json'])
        if not data:
            continue
        series.append({'day': r['day_bucket'], 'measured_at': r['measured_at'], **{k: data.get(k) for k in BENCH_KINDS}})
        latest.update({k: data[k] for k in BENCH_KINDS if data.get(k)})
    return {
        'days': days,
        'latest_at': max((s['measured_at'] for s in series), default=None),
        'latest': latest,
        'series': series,
    }
