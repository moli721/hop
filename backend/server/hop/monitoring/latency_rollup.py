"""Latency sample rollups, retention and tiered reads.

Raw one-minute samples are kept for ``RAW_RETENTION_SECONDS``; completed
buckets are aggregated into 5-minute and 1-hour rollup tables that share the
raw column layout (plus a ``samples`` count), so readers can treat a rollup
row exactly like one raw sample with summed ``sent``/``lost`` and a
packet-weighted average RTT.
"""
from __future__ import annotations

from operator import itemgetter
import sqlite3
import time
from typing import Iterator

RAW_RETENTION_SECONDS = 3 * 86400
ROLLUP_5M_RETENTION_SECONDS = 30 * 86400
ROLLUP_1H_RETENTION_SECONDS = 365 * 86400
ROLLUP_RETENTION_SECONDS = ROLLUP_5M_RETENTION_SECONDS
STEP_5M = 300
STEP_1H = 3600
REROLL_5M_SECONDS = 5 * 60
REROLL_1H_SECONDS = 3600
CHUNK_SECONDS = 1800
PURGE_BATCH = 900
WM_5M_KEY = 'latency_rollup_5m_wm'
WM_1H_KEY = 'latency_rollup_1h_wm'
RETRANSMIT_MS = 1000.0

ROLLUP_SCHEMA = '''
CREATE TABLE IF NOT EXISTS latency_rollup_5m(target_id INTEGER NOT NULL, node_id INTEGER NOT NULL,
 family TEXT NOT NULL, bucket INTEGER NOT NULL, measured_at INTEGER NOT NULL, status TEXT NOT NULL,
 rtt_ms REAL, sent INTEGER NOT NULL, lost INTEGER NOT NULL, samples INTEGER NOT NULL,
 PRIMARY KEY(target_id,node_id,family,bucket)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS latency_rollup_5m_node ON latency_rollup_5m(node_id,bucket);
CREATE INDEX IF NOT EXISTS latency_rollup_5m_bucket ON latency_rollup_5m(bucket);
CREATE TABLE IF NOT EXISTS latency_rollup_1h(target_id INTEGER NOT NULL, node_id INTEGER NOT NULL,
 family TEXT NOT NULL, bucket INTEGER NOT NULL, measured_at INTEGER NOT NULL, status TEXT NOT NULL,
 rtt_ms REAL, sent INTEGER NOT NULL, lost INTEGER NOT NULL, samples INTEGER NOT NULL,
 PRIMARY KEY(target_id,node_id,family,bucket)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS latency_rollup_1h_node ON latency_rollup_1h(node_id,bucket);
CREATE INDEX IF NOT EXISTS latency_rollup_1h_bucket ON latency_rollup_1h(bucket);
CREATE INDEX IF NOT EXISTS latency_target_idx ON latency_samples(target_id,measured_at);
CREATE INDEX IF NOT EXISTS latency_node_bucket_idx ON latency_samples(node_id,bucket);
DROP INDEX IF EXISTS latency_node_idx;
CREATE TABLE IF NOT EXISTS latency_purge_queue(
 kind TEXT NOT NULL CHECK(kind IN ('node','target')),
 entity_id INTEGER NOT NULL,
 max_measured_at INTEGER,
 queued_at INTEGER NOT NULL,
 PRIMARY KEY(kind,entity_id)
);
CREATE TABLE IF NOT EXISTS target_id_counter(
 id INTEGER PRIMARY KEY CHECK(id=1),
 last_id INTEGER NOT NULL
);
'''

TIER_TABLES = {'5m': ('latency_rollup_5m', WM_5M_KEY), '1h': ('latency_rollup_1h', WM_1H_KEY)}


def ensure_rollup_schema(conn: sqlite3.Connection) -> None:
    """Create rollup tables and supporting indexes (idempotent)."""
    conn.executescript(ROLLUP_SCHEMA)


def get_watermark(conn: sqlite3.Connection, key: str) -> int | None:
    """Return the stored rollup watermark (exclusive upper bound) or None."""
    try:
        row = conn.execute('SELECT value FROM app_settings WHERE key=?', (key,)).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row:
        return None
    try:
        return int(row[0])
    except (TypeError, ValueError):
        return None


def _set_watermark(conn: sqlite3.Connection, key: str, value: int) -> None:
    conn.execute(
        'INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
        (key, str(int(value))),
    )


def _rollup_select_sql(src: str, step: int, samples_expr: str) -> str:
    return f'''
SELECT target_id,node_id,family,b,max(measured_at),
  CASE WHEN sum(w)>0 THEN 'ok' ELSE 'failed' END,
  CASE WHEN sum(w)>0 THEN sum(rw)*1.0/sum(w) END,
  sum(s),sum(l),sum(n)
FROM (
  SELECT target_id,node_id,family,b,measured_at,s,l,n,
    CASE WHEN okv=1 THEN s-l ELSE 0 END AS w,
    CASE WHEN okv=1 THEN rtt_ms*(s-l) END AS rw
  FROM (
    SELECT target_id,node_id,family,b,measured_at,rtt_ms,n,s,okv,
      CASE WHEN okv=1 THEN (CASE WHEN lraw>=0 AND lraw<s THEN lraw ELSE 0 END) ELSE s END AS l
    FROM (
      SELECT target_id,node_id,family,(bucket/{step})*{step} AS b,measured_at,rtt_ms,
        {samples_expr} AS n,
        CASE WHEN sent>=1 THEN sent ELSE 1 END AS s,
        lost AS lraw,
        CASE WHEN status='ok' AND rtt_ms IS NOT NULL AND rtt_ms<{RETRANSMIT_MS} THEN 1 ELSE 0 END AS okv
      FROM {src} WHERE bucket>=? AND bucket<? AND status!='unavailable'
    )
  )
)
GROUP BY target_id,node_id,family,b'''


def _rollup_insert_sql(dst: str) -> str:
    return (
        f'INSERT OR REPLACE INTO {dst}'
        '(target_id,node_id,family,bucket,measured_at,status,rtt_ms,sent,lost,samples) '
        'VALUES(?,?,?,?,?,?,?,?,?,?)'
    )


SELECT_5M = _rollup_select_sql('latency_samples', STEP_5M, '1')
INSERT_5M = _rollup_insert_sql('latency_rollup_5m')
SELECT_1H = _rollup_select_sql('latency_rollup_5m', STEP_1H, 'samples')
INSERT_1H = _rollup_insert_sql('latency_rollup_1h')


def _roll_tier(db_connect, src_min_sql: str, select_sql: str, insert_sql: str, key: str, step: int, reroll: int, now: int) -> int:
    """Aggregate completed buckets outside write locks, then commit micro-batches in milliseconds."""
    end = now // step * step
    with db_connect() as c:
        wm = get_watermark(c, key)
        if wm is None:
            row = c.execute(src_min_sql).fetchone()
            if not row or row[0] is None:
                c.execute('BEGIN IMMEDIATE')
                _set_watermark(c, key, end)
                return 0
            wm = int(row[0]) // step * step
    start = max(0, min(wm, end - reroll))
    start = start // step * step
    chunk_span = max(CHUNK_SECONDS, step)
    rolled = 0
    cur = start
    chunks = 0
    while cur < end:
        chunk_end = min(end, cur + chunk_span)
        with db_connect() as c:
            rcur = c.cursor()
            rcur.row_factory = None
            agg_rows = rcur.execute(select_sql, (cur, chunk_end)).fetchall()
            rcur.close()
        with db_connect() as c:
            c.execute('BEGIN IMMEDIATE')
            if agg_rows:
                c.executemany(insert_sql, agg_rows)
            _set_watermark(c, key, chunk_end)
        rolled += len(agg_rows)
        cur = chunk_end
        chunks += 1
        if len(agg_rows) >= 500:
            time.sleep(0.015)
    if start >= end:
        with db_connect() as c:
            if (get_watermark(c, key) or 0) < end:
                c.execute('BEGIN IMMEDIATE')
                _set_watermark(c, key, end)
    return rolled


def _purge(db_connect, table: str, cutoff: int, rowid: bool) -> int:
    """Purge expired rows in tiny write transactions after reading target rowids lock-free."""
    removed = 0
    while True:
        if rowid:
            with db_connect() as c:
                rcur = c.cursor()
                rcur.row_factory = None
                rids = [
                    r[0]
                    for r in rcur.execute(
                        f'SELECT rowid FROM {table} INDEXED BY latency_expiry WHERE bucket<? LIMIT {PURGE_BATCH}',
                        (cutoff,),
                    ).fetchall()
                ]
                rcur.close()
            if not rids:
                return removed
            ph = ','.join('?' for _ in rids)
            with db_connect() as c:
                c.execute('BEGIN IMMEDIATE')
                n = c.execute(f'DELETE FROM {table} WHERE rowid IN ({ph})', rids).rowcount
            removed += n or 0
            if len(rids) < PURGE_BATCH:
                return removed
            time.sleep(0.015)
        else:
            with db_connect() as c:
                c.execute('BEGIN IMMEDIATE')
                n = c.execute(f'DELETE FROM {table} WHERE bucket<?', (cutoff,)).rowcount
            removed += n or 0
            return removed


def enqueue_latency_purge(
    conn: sqlite3.Connection,
    kind: str,
    entity_id: int,
    *,
    now: int | None = None,
    max_measured_at: int | None = None,
) -> None:
    """Persist an asynchronous background purge job for a deleted node or target."""
    if kind not in ('node', 'target'):
        raise ValueError(f'Unsupported purge kind: {kind}')
    eid = int(entity_id)
    now_val = int(time.time()) if now is None else int(now)
    max_at: int | None = None
    if kind == 'target':
        conn.execute(
            'INSERT INTO target_id_counter(id,last_id) VALUES(1,?) '
            'ON CONFLICT(id) DO UPDATE SET last_id=max(target_id_counter.last_id,excluded.last_id)',
            (eid,),
        )
        if max_measured_at is None:
            row = conn.execute(
                'SELECT max(measured_at) FROM latency_samples WHERE target_id=?',
                (eid,),
            ).fetchone()
            max_at = int(row[0]) if (row and row[0] is not None) else now_val
        else:
            max_at = int(max_measured_at)
    conn.execute(
        'INSERT INTO latency_purge_queue(kind,entity_id,max_measured_at,queued_at) VALUES(?,?,?,?) '
        'ON CONFLICT(kind,entity_id) DO UPDATE SET '
        'max_measured_at=CASE WHEN excluded.max_measured_at IS NULL THEN NULL '
        'ELSE max(COALESCE(latency_purge_queue.max_measured_at,0),excluded.max_measured_at) END,'
        'queued_at=excluded.queued_at',
        (kind, eid, max_at, now_val),
    )


def _sleep_interruptible(stop_event, seconds: float) -> bool:
    """Sleep briefly between micro-batches; return True if shutdown was signaled."""
    if stop_event is not None:
        return bool(stop_event.wait(seconds))
    if seconds > 0:
        time.sleep(seconds)
    return False


def drain_latency_purge_queue(
    db_connect,
    *,
    stop_event=None,
    batch_size: int = 2500,
    sleep_sec: float = 0.008,
) -> int:
    """Incrementally erase raw and rollup latency rows for deleted nodes/targets in tiny write locks."""
    limit = max(100, int(batch_size))
    try:
        with db_connect() as c:
            jobs = [
                (str(r[0]), int(r[1]), None if r[2] is None else int(r[2]))
                for r in c.execute(
                    'SELECT kind,entity_id,max_measured_at FROM latency_purge_queue '
                    'ORDER BY queued_at ASC, kind ASC, entity_id ASC'
                ).fetchall()
            ]
    except sqlite3.OperationalError:
        return 0
    if not jobs:
        return 0

    total_removed = 0
    for kind, eid, max_at in jobs:
        if stop_event is not None and stop_event.is_set():
            return total_removed
        is_node = kind == 'node'
        if is_node:
            raw_sql = (
                f'SELECT rowid FROM latency_samples INDEXED BY latency_node_bucket_idx '
                f'WHERE node_id=? LIMIT {limit}'
            )
            raw_args: tuple = (eid,)
        elif max_at is not None:
            raw_sql = (
                f'SELECT rowid FROM latency_samples INDEXED BY latency_target_idx '
                f'WHERE target_id=? AND measured_at<=? LIMIT {limit}'
            )
            raw_args = (eid, max_at)
        else:
            raw_sql = (
                f'SELECT rowid FROM latency_samples INDEXED BY latency_target_idx '
                f'WHERE target_id=? LIMIT {limit}'
            )
            raw_args = (eid,)

        while True:
            if stop_event is not None and stop_event.is_set():
                return total_removed
            with db_connect() as c:
                rcur = c.cursor()
                rcur.row_factory = None
                rids = [r[0] for r in rcur.execute(raw_sql, raw_args).fetchall()]
                rcur.close()
            if not rids:
                break
            ph = ','.join('?' for _ in rids)
            with db_connect() as c:
                c.execute('BEGIN IMMEDIATE')
                n = c.execute(f'DELETE FROM latency_samples WHERE rowid IN ({ph})', rids).rowcount
            total_removed += int(n or 0)
            if len(rids) < limit:
                break
            if _sleep_interruptible(stop_event, sleep_sec):
                return total_removed

        for rtable, node_idx in (
            ('latency_rollup_5m', 'latency_rollup_5m_node'),
            ('latency_rollup_1h', 'latency_rollup_1h_node'),
        ):
            if is_node:
                sel_sql = (
                    f'SELECT target_id,node_id,family,bucket FROM {rtable} INDEXED BY {node_idx} '
                    f'WHERE node_id=? LIMIT {limit}'
                )
                sel_args: tuple = (eid,)
            elif max_at is not None:
                sel_sql = (
                    f'SELECT target_id,node_id,family,bucket FROM {rtable} '
                    f'WHERE target_id=? AND measured_at<=? LIMIT {limit}'
                )
                sel_args = (eid, max_at)
            else:
                sel_sql = (
                    f'SELECT target_id,node_id,family,bucket FROM {rtable} '
                    f'WHERE target_id=? LIMIT {limit}'
                )
                sel_args = (eid,)
            del_sql = f'DELETE FROM {rtable} WHERE target_id=? AND node_id=? AND family=? AND bucket=?'
            while True:
                if stop_event is not None and stop_event.is_set():
                    return total_removed
                with db_connect() as c:
                    rcur = c.cursor()
                    rcur.row_factory = None
                    pks = rcur.execute(sel_sql, sel_args).fetchall()
                    rcur.close()
                if not pks:
                    break
                with db_connect() as c:
                    c.execute('BEGIN IMMEDIATE')
                    c.executemany(del_sql, pks)
                total_removed += len(pks)
                if len(pks) < limit:
                    break
                if _sleep_interruptible(stop_event, sleep_sec):
                    return total_removed

        if stop_event is not None and stop_event.is_set():
            return total_removed
        with db_connect() as c:
            c.execute('BEGIN IMMEDIATE')
            c.execute('DELETE FROM latency_purge_queue WHERE kind=? AND entity_id=?', (kind, eid))

    if total_removed >= 5000:
        try:
            with db_connect() as c:
                c.execute('PRAGMA wal_checkpoint(PASSIVE)')
        except sqlite3.Error:
            pass
    return total_removed


def run_latency_maintenance(
    db_connect,
    now: int | None = None,
    *,
    raw_retention: int | None = None,
    rollup_5m_retention: int | None = None,
    rollup_1h_retention: int | None = None,
    stop_event=None,
) -> dict[str, int]:
    """Roll raw samples into 5m/1h tiers and purge expired rows. Safe to call repeatedly."""
    now = int(time.time()) if now is None else now
    if raw_retention is None:
        raw_retention = RAW_RETENTION_SECONDS
    if rollup_5m_retention is None:
        rollup_5m_retention = ROLLUP_5M_RETENTION_SECONDS
    if rollup_1h_retention is None:
        rollup_1h_retention = ROLLUP_1H_RETENTION_SECONDS
    purged_queued = drain_latency_purge_queue(db_connect, stop_event=stop_event)
    rolled_5m = _roll_tier(db_connect, 'SELECT min(bucket) FROM latency_samples', SELECT_5M, INSERT_5M, WM_5M_KEY, STEP_5M, REROLL_5M_SECONDS, now)
    rolled_1h = _roll_tier(db_connect, 'SELECT min(bucket) FROM latency_rollup_5m', SELECT_1H, INSERT_1H, WM_1H_KEY, STEP_1H, REROLL_1H_SECONDS, now)
    with db_connect() as c:
        wm5 = get_watermark(c, WM_5M_KEY) or now
    raw_cut = min(now - raw_retention, wm5)
    purged_raw = _purge(db_connect, 'latency_samples', raw_cut, True)
    purged_5m = _purge(db_connect, 'latency_rollup_5m', now - rollup_5m_retention, False)
    purged_1h = _purge(db_connect, 'latency_rollup_1h', now - rollup_1h_retention, False)
    if purged_raw > 0 or rolled_5m > 0 or purged_queued > 0:
        try:
            with db_connect() as c:
                c.execute('PRAGMA wal_checkpoint(PASSIVE)')
        except sqlite3.Error:
            pass
    return {
        'rolled_5m': rolled_5m,
        'rolled_1h': rolled_1h,
        'purged_raw': purged_raw,
        'purged_5m': purged_5m,
        'purged_1h': purged_1h,
        'purged_queued': purged_queued,
    }


def delete_target_samples(conn: sqlite3.Connection, target_id: int) -> None:
    """Remove every tier of samples for one target (all indexed by target_id)."""
    conn.execute('DELETE FROM latency_samples WHERE target_id=?', (target_id,))
    conn.execute('DELETE FROM latency_rollup_5m WHERE target_id=?', (target_id,))
    conn.execute('DELETE FROM latency_rollup_1h WHERE target_id=?', (target_id,))


def delete_node_samples(conn: sqlite3.Connection, node_id: int) -> None:
    """Remove every tier of samples for one node."""
    conn.execute('DELETE FROM latency_samples WHERE node_id=?', (node_id,))
    conn.execute('DELETE FROM latency_rollup_5m WHERE node_id=?', (node_id,))
    conn.execute('DELETE FROM latency_rollup_1h WHERE node_id=?', (node_id,))


def tiered_rows(
    conn: sqlite3.Connection,
    tier: str,
    since: int,
    *,
    node_ids: list[int] | None = None,
    family: str | None = None,
    target_ids: list[int] | None = None,
) -> Iterator[tuple]:
    """Yield (node_id,target_id,family,measured_at,status,rtt_ms,sent,lost,samples) ordered by time.

    ``tier='raw'`` reads one-minute samples only. ``'5m'``/``'1h'`` read the
    rollup table for buckets below its watermark and raw samples above it, so
    results stay complete even between maintenance runs. Without a watermark
    (fresh database / maintenance disabled) raw samples are used.
    """
    if (node_ids is not None and not node_ids) or (target_ids is not None and not target_ids):
        return iter(())

    # Compute the same disjoint bucket ranges for both access paths.
    raw_lo = since // 60 * 60
    rollups = []
    if tier in TIER_TABLES:
        table, key = TIER_TABLES[tier]
        wm = get_watermark(conn, key)
        if wm is not None:
            step = STEP_5M if tier == '5m' else STEP_1H
            rollups.append((table, since // step * step, wm))
            if tier == '1h':
                wm5 = get_watermark(conn, WM_5M_KEY)
                if wm5 is not None and wm5 > wm:
                    rollups.append(('latency_rollup_5m', max(wm, since // STEP_5M * STEP_5M), wm5))
            raw_lo = max(raw_lo, rollups[-1][2])

    cur = conn.cursor()
    cur.row_factory = None
    cols = 'node_id,target_id,family,measured_at,status,rtt_ms,sent,lost'
    raw_filter = "bucket>=? AND +measured_at>=? AND status!='unavailable'"
    rows: list[tuple] = []
    if node_ids is not None and target_ids is not None and family is not None:
        # Bind each primary-key prefix separately. Preserve IN semantics for duplicates.
        nodes = tuple(dict.fromkeys(node_ids))
        targets = tuple(dict.fromkeys(target_ids))
        for table, lo, hi in rollups:
            sql = (f'SELECT {cols},samples FROM {table} WHERE target_id=? AND node_id=? '
                   'AND family=? AND bucket>=? AND bucket<?')
            for tid in targets:
                for nid in nodes:
                    rows.extend(cur.execute(sql, (tid, nid, family, lo, hi)))
        sql = (f'SELECT {cols},1 FROM latency_samples WHERE node_id=? AND target_id=? '
               f'AND family=? AND {raw_filter}')
        for nid in nodes:
            for tid in targets:
                rows.extend(cur.execute(sql, (nid, tid, family, raw_lo, since)))
    else:
        extra = ''
        params: list = []
        if node_ids is not None:
            extra += f" AND node_id IN ({','.join('?' for _ in node_ids)})"
            params.extend(node_ids)
        if family is not None:
            extra += ' AND family=?'
            params.append(family)
        if target_ids is not None:
            extra += f" AND target_id IN ({','.join('?' for _ in target_ids)})"
            params.extend(target_ids)
        for table, lo, hi in rollups:
            rows.extend(cur.execute(
                f'SELECT {cols},samples FROM {table} WHERE bucket>=? AND bucket<?{extra}',
                (lo, hi, *params),
            ))
        sql = f'SELECT {cols},1 FROM latency_samples WHERE {raw_filter}{extra}'
        if not rollups:
            return cur.execute(sql + ' ORDER BY measured_at', (raw_lo, since, *params))
        rows.extend(cur.execute(sql, (raw_lo, since, *params)))
    cur.close()
    rows.sort(key=itemgetter(3))
    return iter(rows)


def stream_summary_rows(
    conn: sqlite3.Connection,
    published_ids: list[int],
    since_peak: int,
    since_day: int,
) -> Iterator[tuple]:
    """Stream (node,target,family,at,status,rtt,sent,lost,n) across 1h/5m/raw tiers in O(1) memory.

    Pushes the 24h-or-CST-peak predicate into SQLite so non-peak rows from days 2..7
    are skipped in C without allocating hundreds of thousands of Python tuples.
    """
    if not published_ids:
        return
    node_ph = ','.join('?' for _ in published_ids)
    win_pred = (
        ' AND (measured_at>=? OR ((measured_at+28800)%86400)>=72000 OR ((measured_at+28800)%86400)<3600)'
    )
    cols = 'node_id,target_id,family,measured_at,status,rtt_ms,sent,lost'
    wm1 = get_watermark(conn, WM_1H_KEY)
    raw_floor = (since_peak // 60) * 60
    cur = conn.cursor()
    cur.row_factory = None
    try:
        if wm1 is None:
            for row in cur.execute(
                f"SELECT {cols},1 FROM latency_samples "
                f"WHERE bucket>=? AND +measured_at>=? AND status!='unavailable' "
                f"AND node_id IN ({node_ph}){win_pred}",
                (raw_floor, since_peak, *published_ids, since_day),
            ):
                yield row
            return
        lo1 = since_peak // STEP_1H * STEP_1H
        for row in cur.execute(
            f"SELECT {cols},samples FROM latency_rollup_1h "
            f"WHERE bucket>=? AND bucket<? AND node_id IN ({node_ph}){win_pred}",
            (lo1, wm1, *published_ids, since_day),
        ):
            yield row
        tail_wm = wm1
        wm5 = get_watermark(conn, WM_5M_KEY)
        if wm5 is not None and wm5 > wm1:
            lo5 = max(wm1, since_peak // STEP_5M * STEP_5M)
            for row in cur.execute(
                f"SELECT {cols},samples FROM latency_rollup_5m "
                f"WHERE bucket>=? AND bucket<? AND node_id IN ({node_ph}){win_pred}",
                (lo5, wm5, *published_ids, since_day),
            ):
                yield row
            tail_wm = wm5
        raw_lo = max(tail_wm, raw_floor)
        for row in cur.execute(
            f"SELECT {cols},1 FROM latency_samples "
            f"WHERE bucket>=? AND +measured_at>=? AND status!='unavailable' "
            f"AND node_id IN ({node_ph}){win_pred}",
            (raw_lo, since_peak, *published_ids, since_day),
        ):
            yield row
    finally:
        cur.close()


def recent_sample_counts(conn: sqlite3.Connection, since: int) -> dict[int, dict[str, int]]:
    """Return {target_id: {'ipv4': n, 'ipv6': n}} sample counts since ``since``.

    Uses the hourly tier for whole hours, the 5-minute tier up to its watermark
    and raw samples for the tail, so the cost stays tiny regardless of raw volume.
    """
    out: dict[int, dict[str, int]] = {}
    wm5 = get_watermark(conn, WM_5M_KEY)
    wm1 = get_watermark(conn, WM_1H_KEY)
    if wm5 is None or wm1 is None:
        rows = conn.execute(
            'SELECT target_id,family,count(*) FROM latency_samples WHERE measured_at>=? GROUP BY target_id,family',
            (since,),
        ).fetchall()
    else:
        lo1 = (since + STEP_1H - 1) // STEP_1H * STEP_1H
        lo5 = since // STEP_5M * STEP_5M
        rows = conn.execute(
            'SELECT target_id,family,sum(samples) FROM latency_rollup_1h INDEXED BY latency_rollup_1h_bucket WHERE bucket>=? AND bucket<? GROUP BY target_id,family '
            'UNION ALL SELECT target_id,family,sum(samples) FROM latency_rollup_5m INDEXED BY latency_rollup_5m_bucket WHERE bucket>=? AND bucket<? GROUP BY target_id,family '
            'UNION ALL SELECT target_id,family,sum(samples) FROM latency_rollup_5m INDEXED BY latency_rollup_5m_bucket WHERE bucket>=? AND bucket<? GROUP BY target_id,family '
            "UNION ALL SELECT target_id,family,count(*) FROM latency_samples INDEXED BY latency_expiry WHERE bucket>=? AND status!='unavailable' GROUP BY target_id,family",
            (lo1, wm1, lo5, min(lo1, wm1), max(lo1, wm1), wm5, wm5),
        ).fetchall()
    for tid, fam, n in rows:
        slot = out.setdefault(int(tid), {'ipv4': 0, 'ipv6': 0})
        if fam in slot:
            slot[fam] += int(n or 0)
    return out
