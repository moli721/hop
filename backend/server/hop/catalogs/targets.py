"""Writes the built-in latency targets next to the administrator's own."""
from __future__ import annotations

import time
from collections.abc import Callable

from hop.monitoring.observations import MAX_TARGETS

COLUMNS = ('name', 'region', 'carrier', 'host', 'port')


def sync_targets(conn, targets: list[dict], find_stored: Callable, full_error: str, now: int | None = None) -> dict:
    """Create missing targets and correct changed ones; everything else stays as it is."""
    now = int(time.time()) if now is None else now
    pairs = [(target, find_stored(target)) for target in targets]
    missing = sum(1 for _, stored in pairs if stored is None)
    if missing and conn.execute('SELECT count(*) FROM observation_targets').fetchone()[0] + missing > MAX_TARGETS:
        raise ValueError(full_error)
    result = {'total': len(targets), 'created': missing, 'updated': 0, 'unchanged': 0}
    for target, stored in pairs:
        values = [target[column] for column in COLUMNS]
        if stored is None:
            conn.execute(
                f"INSERT INTO observation_targets({','.join(COLUMNS)},category,trace_enabled,enabled,created_at) "
                'VALUES(?,?,?,?,?,?,?,?,?)',
                (*values, target['category'], target['trace_enabled'], target['enabled'], now),
            )
        elif values == [stored[column] for column in COLUMNS]:
            result['unchanged'] += 1
        else:
            conn.execute(
                f"UPDATE observation_targets SET {'=?,'.join(COLUMNS)}=? WHERE id=?", (*values, stored['id']),
            )
            result['updated'] += 1
    return result
