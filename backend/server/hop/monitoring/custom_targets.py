"""The administrator's own latency targets and their order."""
from __future__ import annotations

import sqlite3

from hop.audit import audit
from hop.monitoring.observations import (
    custom_carrier_rank, custom_target_sort_key, infer_custom_target_family,
)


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
