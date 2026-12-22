"""Benchmark data normalization and 30-day trend persistence helpers."""
import datetime as dt
import json
import math
import time

BENCH_RETENTION_DAYS = 31
DISK_BLOCKS = ('4k', '64k', '512k', '1m')
_CST = dt.timezone(dt.timedelta(hours=8))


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

    for gb_key in ('geekbench5', 'geekbench6'):
        gb = body.get(gb_key)
        if isinstance(gb, dict):
            s = _pos_num(gb.get('single'), 100000)
            m = _pos_num(gb.get('multi'), 1000000)
            if s is not None or m is not None:
                out[gb_key] = {'single': s, 'multi': m}

    sb = body.get('sysbench')
    if isinstance(sb, dict):
        s = _pos_num(sb.get('single'), 1e7)
        m = _pos_num(sb.get('multi'), 1e8)
        if s is not None or m is not None:
            tool = sb.get('tool') if sb.get('tool') in ('sysbench', 'python') else 'sysbench'
            out['sysbench'] = {'single': s, 'multi': m, 'tool': tool}

    mem = body.get('memory')
    if isinstance(mem, dict):
        r = _pos_num(mem.get('read_mibs'), 1e7)
        w = _pos_num(mem.get('write_mibs'), 1e7)
        if r is not None or w is not None:
            tool = mem.get('tool') if mem.get('tool') in ('sysbench', 'python') else 'sysbench'
            out['memory'] = {'read_mibs': r, 'write_mibs': w, 'tool': tool}

    disk_raw = body.get('disk')
    if isinstance(disk_raw, dict):
        disk_out = {}
        tool = disk_raw.get('tool') if disk_raw.get('tool') in ('fio', 'python') else 'fio'
        for blk in DISK_BLOCKS:
            item = disk_raw.get(blk)
            if not isinstance(item, dict):
                continue
            rm = _pos_num(item.get('read_mbs'), 1e6)
            wm = _pos_num(item.get('write_mbs'), 1e6)
            tm = _pos_num(item.get('total_mbs'), 2e6)
            if tm is None and rm is not None and wm is not None:
                tm = round(rm + wm, 2)
            ri = _pos_num(item.get('read_iops'), 1e8)
            wi = _pos_num(item.get('write_iops'), 1e8)
            ti = _pos_num(item.get('total_iops'), 2e8)
            if ti is None and ri is not None and wi is not None:
                ti = round(ri + wi, 2)
            if any(x is not None for x in (rm, wm, tm, ri, wi, ti)):
                disk_out[blk] = {
                    'read_mbs': rm,
                    'write_mbs': wm,
                    'total_mbs': tm,
                    'read_iops': ri,
                    'write_iops': wi,
                    'total_iops': ti,
                }
        if disk_out:
            disk_out['tool'] = tool
            out['disk'] = disk_out

    if not out:
        raise ValueError('至少需要一项有效的基准测试结果')
    return measured_at, out


def day_bucket_cst(ts):
    """Map epoch timestamp to YYYY-MM-DD in UTC+8."""
    return dt.datetime.fromtimestamp(int(ts), _CST).strftime('%Y-%m-%d')


def record_benchmark_sample(conn, node_id, measured_at, payload, now=None):
    """Merge a benchmark payload into the node's daily bucket and prune old rows."""
    now = int(time.time()) if now is None else int(now)
    day = day_bucket_cst(measured_at)
    prev = conn.execute(
        'SELECT payload_json FROM benchmark_samples WHERE node_id=? AND day_bucket=?',
        (node_id, day),
    ).fetchone()
    merged = {}
    if prev:
        try:
            old = json.loads(prev['payload_json'])
            if isinstance(old, dict):
                merged.update(old)
        except ValueError:
            pass
    for k, v in payload.items():
        if k == 'disk' and isinstance(merged.get('disk'), dict) and isinstance(v, dict):
            dcopy = dict(merged['disk'])
            dcopy.update(v)
            merged['disk'] = dcopy
        else:
            merged[k] = v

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
    latest = {'geekbench5': None, 'geekbench6': None, 'sysbench': None, 'memory': None, 'disk': None}
    latest_at = None
    for r in rows:
        try:
            data = json.loads(r['payload_json'])
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        series.append({
            'day': r['day_bucket'],
            'measured_at': r['measured_at'],
            'geekbench5': data.get('geekbench5'),
            'geekbench6': data.get('geekbench6'),
            'sysbench': data.get('sysbench'),
            'memory': data.get('memory'),
            'disk': data.get('disk'),
        })
        if latest_at is None or r['measured_at'] > latest_at:
            latest_at = r['measured_at']
        for k in ('geekbench5', 'geekbench6', 'sysbench', 'memory', 'disk'):
            if data.get(k):
                latest[k] = data[k]
    return {
        'days': days,
        'latest_at': latest_at,
        'latest': latest,
        'series': series,
    }
