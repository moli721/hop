"""Latency sample rollups, retention and tiered reads.

Raw one-minute samples are kept for ``RAW_RETENTION_SECONDS``; completed
buckets are aggregated into 5-minute and 1-hour rollup tables that share the
raw column layout (plus a ``samples`` count), so readers can treat a rollup
row exactly like one raw sample with summed ``sent``/``lost`` and a
packet-weighted average RTT.
"""
from __future__ import annotations

import sqlite3
import time
from collections import defaultdict
from itertools import groupby
from operator import itemgetter

RAW_RETENTION_SECONDS = 3 * 86400
ROLLUP_5M_RETENTION_SECONDS = 30 * 86400
ROLLUP_1H_RETENTION_SECONDS = 365 * 86400
STEP_5M = 300
STEP_1H = 3600
CHUNK_SECONDS = 1800
PURGE_BATCH = 2500
BATCH_PAUSE = 0.008
WM_5M_KEY = 'latency_rollup_5m_wm'
WM_1H_KEY = 'latency_rollup_1h_wm'
FAMILIES = ('ipv4', 'ipv6')
# A connect slower than the initial TCP SYN timeout (1 s, RFC 6298) only succeeded after a
# retransmission: its first packet was lost, so the sample counts as lost, not as a latency spike.
ANSWERED = "status='ok' AND rtt_ms<1000.0"
RAW_COLUMNS = (
    'node_id,target_id,family,measured_at,sent,'
    f'CASE WHEN {ANSWERED} THEN lost ELSE sent END,CASE WHEN {ANSWERED} THEN rtt_ms END,1'
)
ROLLUP_COLUMNS = 'node_id,target_id,family,measured_at,sent,lost,rtt_ms,samples'
# 20:00 through 01:00 the next day, UTC+8.
PEAK_HOURS = '((measured_at+28800)%86400>=72000 OR (measured_at+28800)%86400<3600)'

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

TIERS = {
    'raw': (),
    '5m': (('latency_rollup_5m', WM_5M_KEY, STEP_5M),),
    '1h': (('latency_rollup_1h', WM_1H_KEY, STEP_1H), ('latency_rollup_5m', WM_5M_KEY, STEP_5M)),
}


def ensure_rollup_schema(conn: sqlite3.Connection) -> None:
    """Create rollup tables and supporting indexes (idempotent)."""
    conn.executescript(ROLLUP_SCHEMA)


def get_watermark(conn: sqlite3.Connection, key: str) -> int | None:
    """Return the stored rollup watermark (exclusive upper bound) or None."""
    row = conn.execute('SELECT value FROM app_settings WHERE key=?', (key,)).fetchone()
    try:
        return int(row[0]) if row else None
    except ValueError:
        return None


def _set_watermark(conn: sqlite3.Connection, key: str, value: int) -> None:
    conn.execute(
        'INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
        (key, str(value)),
    )


def _roll_tier(db_connect, src: str, samples: str, dst: str, key: str, step: int, now: int) -> int:
    """Aggregate completed buckets outside write locks, then commit micro-batches in milliseconds."""
    select_sql = f'''
SELECT target_id,node_id,family,b,max(measured_at),CASE WHEN sum(answered)>0 THEN 'ok' ELSE 'failed' END,
  sum(rtt_ms*answered)/sum(answered),sum(sent),sum(sent)-sum(answered),sum(n)
FROM (SELECT target_id,node_id,family,bucket/{step}*{step} AS b,measured_at,rtt_ms,sent,{samples} AS n,
  CASE WHEN {ANSWERED} THEN sent-lost ELSE 0 END AS answered
  FROM {src} WHERE bucket>=? AND bucket<? AND status!='unavailable')
GROUP BY target_id,node_id,family,b'''
    insert_sql = (f'INSERT OR REPLACE INTO {dst}(target_id,node_id,family,bucket,measured_at,status,rtt_ms,sent,lost,samples) '
                  'VALUES(?,?,?,?,?,?,?,?,?,?)')
    end = now // step * step
    with db_connect() as c:
        wm = get_watermark(c, key)
        if wm is None:
            wm = c.execute(f'SELECT min(bucket) FROM {src}').fetchone()[0]
            if wm is None:
                c.execute('BEGIN IMMEDIATE')
                _set_watermark(c, key, end)
                return 0
    # The last finished bucket is rolled once more, for samples that arrived late.
    cur = max(0, min(wm, end - step)) // step * step
    rolled = 0
    while cur < end:
        chunk_end = min(end, cur + max(CHUNK_SECONDS, step))
        with db_connect() as c:
            rows = _tuples(c, select_sql, (cur, chunk_end))
        with db_connect() as c:
            c.execute('BEGIN IMMEDIATE')
            c.executemany(insert_sql, rows)
            _set_watermark(c, key, chunk_end)
        rolled += len(rows)
        cur = chunk_end
        if len(rows) >= 500:
            time.sleep(0.015)
    return rolled


def _delete_samples(db_connect, table: str, where: str, args: tuple, *, limit: int = PURGE_BATCH,
                    pause: float = BATCH_PAUSE, stop_event=None) -> int:
    """Delete matching rows of one tier in tiny write transactions, until none is left or the server stops."""
    key = 'target_id,node_id,family,bucket'
    sql = f'DELETE FROM {table} WHERE ({key}) IN (SELECT {key} FROM {table} WHERE {where} LIMIT {limit})'
    removed = 0
    while not (stop_event and stop_event.is_set()):
        with db_connect() as c:
            c.execute('BEGIN IMMEDIATE')
            count = c.execute(sql, args).rowcount
        removed += count
        if count < limit:
            break
        time.sleep(pause)
    return removed


def _checkpoint(db_connect) -> None:
    try:
        with db_connect() as c:
            c.execute('PRAGMA wal_checkpoint(PASSIVE)')
    except sqlite3.Error:
        pass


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
    now = int(time.time()) if now is None else now
    if kind == 'node':
        max_measured_at = None
    else:
        conn.execute(
            'INSERT INTO target_id_counter(id,last_id) VALUES(1,?) '
            'ON CONFLICT(id) DO UPDATE SET last_id=max(target_id_counter.last_id,excluded.last_id)',
            (entity_id,),
        )
        if max_measured_at is None:
            newest = conn.execute(
                'SELECT max(measured_at) FROM latency_samples WHERE target_id=?', (entity_id,),
            ).fetchone()[0]
            max_measured_at = now if newest is None else newest
    conn.execute(
        'INSERT INTO latency_purge_queue(kind,entity_id,max_measured_at,queued_at) VALUES(?,?,?,?) '
        'ON CONFLICT(kind,entity_id) DO UPDATE SET '
        'max_measured_at=CASE WHEN excluded.max_measured_at IS NULL THEN NULL '
        'ELSE max(COALESCE(latency_purge_queue.max_measured_at,0),excluded.max_measured_at) END,'
        'queued_at=excluded.queued_at',
        (kind, entity_id, max_measured_at, now),
    )


def drain_latency_purge_queue(
    db_connect, *, stop_event=None, batch_size: int = PURGE_BATCH, sleep_sec: float = BATCH_PAUSE,
) -> int:
    """Erase the latency samples of deleted nodes and targets, job by job."""
    with db_connect() as c:
        jobs = c.execute(
            'SELECT kind,entity_id,max_measured_at FROM latency_purge_queue ORDER BY queued_at,kind,entity_id'
        ).fetchall()
    removed = 0
    for kind, entity_id, max_at in jobs:
        where, args = f'{kind}_id=?', (entity_id,)
        if max_at is not None:
            where, args = where + ' AND measured_at<=?', (entity_id, max_at)
        for table in ('latency_samples', 'latency_rollup_5m', 'latency_rollup_1h'):
            removed += _delete_samples(db_connect, table, where, args, limit=batch_size, pause=sleep_sec,
                                       stop_event=stop_event)
        if stop_event and stop_event.is_set():
            return removed
        with db_connect() as c:
            c.execute('BEGIN IMMEDIATE')
            c.execute('DELETE FROM latency_purge_queue WHERE kind=? AND entity_id=?', (kind, entity_id))
    if removed >= 5000:
        _checkpoint(db_connect)
    return removed


def run_latency_maintenance(
    db_connect,
    now: int | None = None,
    *,
    raw_retention: int = RAW_RETENTION_SECONDS,
    rollup_5m_retention: int = ROLLUP_5M_RETENTION_SECONDS,
    rollup_1h_retention: int = ROLLUP_1H_RETENTION_SECONDS,
    stop_event=None,
) -> dict[str, int]:
    """Roll raw samples into 5m/1h tiers and purge expired rows. Safe to call repeatedly."""
    now = int(time.time()) if now is None else now
    stats = {'purged_queued': drain_latency_purge_queue(db_connect, stop_event=stop_event)}
    stats['rolled_5m'] = _roll_tier(db_connect, 'latency_samples', '1', 'latency_rollup_5m', WM_5M_KEY, STEP_5M, now)
    stats['rolled_1h'] = _roll_tier(db_connect, 'latency_rollup_5m', 'samples', 'latency_rollup_1h', WM_1H_KEY, STEP_1H, now)
    with db_connect() as c:
        rolled_until = get_watermark(c, WM_5M_KEY) or now
    for name, table, cutoff in (
        ('purged_raw', 'latency_samples', min(now - raw_retention, rolled_until)),
        ('purged_5m', 'latency_rollup_5m', now - rollup_5m_retention),
        ('purged_1h', 'latency_rollup_1h', now - rollup_1h_retention),
    ):
        stats[name] = _delete_samples(db_connect, table, 'bucket<?', (cutoff,), stop_event=stop_event)
    if stats['purged_raw'] or stats['rolled_5m'] or stats['purged_queued']:
        _checkpoint(db_connect)
    return stats


def delete_node_samples(conn: sqlite3.Connection, node_id: int) -> None:
    """Remove every tier of samples for one node."""
    for table in ('latency_samples', 'latency_rollup_5m', 'latency_rollup_1h'):
        conn.execute(f'DELETE FROM {table} WHERE node_id=?', (node_id,))


def _tuples(conn: sqlite3.Connection, sql: str, args: tuple) -> list[tuple]:
    """Query without the connection's row factory; plain tuples are much cheaper for this many rows."""
    cur = conn.cursor()
    cur.row_factory = None
    return cur.execute(sql, args).fetchall()


def tiered_samples(conn: sqlite3.Connection, tier: str, since: int, node_ids, target_ids,
                   families=FAMILIES, only: str = '1') -> dict[tuple[int, int, str], list[tuple]]:
    """Samples of each (node, target, family), oldest first, narrowed by the SQL condition ``only``.

    A sample is (node, target, family, measured_at, sent, lost, rtt_ms, samples); rtt_ms is None when no
    packet was answered. ``tier='raw'`` reads one-minute samples only. ``'5m'``/``'1h'`` read the rollup
    tables up to their watermarks and raw samples above, so results stay complete between maintenance runs
    and on a fresh database.
    """
    reads = []
    start = since
    for table, key, step in TIERS[tier]:
        wm = get_watermark(conn, key)
        if wm is None:
            break
        reads.append((f'SELECT {ROLLUP_COLUMNS} FROM {table} WHERE bucket>=? AND bucket<?', (start // step * step, wm)))
        start = max(start, wm)
    reads.append((
        f"SELECT {RAW_COLUMNS} FROM latency_samples WHERE bucket>=? AND +measured_at>=? AND status!='unavailable'",
        (start // 60 * 60, since),
    ))
    # Naming every column of the primary key lets SQLite walk just the wanted series.
    series = ' AND '.join(
        f"{column} IN ({','.join('?' * len(values))})"
        for column, values in (('node_id', node_ids), ('target_id', target_ids), ('family', families))
    )
    samples = defaultdict(list)
    for sql, bounds in reads:
        rows = _tuples(conn, f'{sql} AND {series} AND {only}', (*bounds, *node_ids, *target_ids, *families))
        for key, group in groupby(rows, itemgetter(0, 1, 2)):
            samples[key].extend(group)
    return samples


def newest_samples(conn: sqlite3.Connection, node_id: int, target_id: int, family: str, since: int, limit: int) -> list[tuple]:
    """The last raw samples of one series, newest first."""
    return _tuples(
        conn,
        f"SELECT {RAW_COLUMNS} FROM latency_samples WHERE node_id=? AND target_id=? AND family=? AND bucket>=? "
        "AND status!='unavailable' ORDER BY bucket DESC LIMIT ?",
        (node_id, target_id, family, since, limit),
    )


def recent_sample_counts(conn: sqlite3.Connection, since: int) -> dict[int, dict[str, int]]:
    """Return {target_id: {'ipv4': n, 'ipv6': n}} sample counts since ``since``.

    Uses the hourly tier for whole hours, the 5-minute tier up to its watermark
    and raw samples for the tail, so the cost stays tiny regardless of raw volume.
    """
    wm5, wm1 = get_watermark(conn, WM_5M_KEY), get_watermark(conn, WM_1H_KEY)
    if wm5 is None or wm1 is None:
        reads = [('count(*)', 'latency_samples', since, None)]
    else:
        hour = (since + STEP_1H - 1) // STEP_1H * STEP_1H
        reads = [
            ('sum(samples)', 'latency_rollup_5m', since // STEP_5M * STEP_5M, min(hour, wm1)),
            ('sum(samples)', 'latency_rollup_1h', hour, wm1),
            ('sum(samples)', 'latency_rollup_5m', max(hour, wm1), wm5),
            ('count(*)', 'latency_samples', wm5, None),
        ]
    counts = defaultdict(lambda: {'ipv4': 0, 'ipv6': 0})
    for count, table, start, end in reads:
        for target_id, family, n in _tuples(
            conn,
            f"SELECT target_id,family,{count} FROM {table} WHERE bucket>=? AND bucket<COALESCE(?,1<<40) "
            "AND status!='unavailable' GROUP BY target_id,family",
            (start, end),
        ):
            counts[target_id][family] += n
    return counts
