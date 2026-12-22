"""Which custom latency targets a machine shows on its card."""
from __future__ import annotations

import json
import sqlite3

from hop.errors import Problem


MAX_OVERVIEW_CUSTOM_TARGETS: int = 6


def _choice(target_ids: list[int]) -> dict[str, object]:
    """Show these custom targets, or the mainland lines when none is left."""
    return {'mode': 'custom' if target_ids else 'cn', 'target_ids': target_ids}


def parse_overview_latency(raw: str | None) -> dict[str, object]:
    """Read a stored preference; custom mode without targets means all of the machine's custom targets."""
    try:
        data = json.loads(raw or '{}')
    except ValueError:
        data = None
    if not isinstance(data, dict) or data.get('mode') != 'custom':
        return _choice([])
    ids = data.get('target_ids')
    valid = [x for x in ids if type(x) is int and 1 <= x <= 10**14] if isinstance(ids, list) else []
    return {'mode': 'custom', 'target_ids': list(dict.fromkeys(valid))[:MAX_OVERVIEW_CUSTOM_TARGETS]}


def _bound_targets(c: sqlite3.Connection, node_id: int) -> list[int]:
    return [r[0] for r in c.execute(
        "SELECT tn.target_id FROM target_nodes tn JOIN observation_targets t ON t.id=tn.target_id "
        "WHERE tn.node_id=? AND t.category='custom' ORDER BY t.sort_order ASC, t.id ASC",
        (node_id,),
    )]


def validate_overview_latency_payload(
    c: sqlite3.Connection,
    node_id: int,
    body: dict,
) -> dict[str, object]:
    """Validate POST /api/admin/nodes/<id>/overview-latency payload against node custom bindings."""
    mode = body.get('mode', 'cn')
    if mode not in ('cn', 'custom'):
        raise Problem(400, 'mode 仅支持 cn 或 custom')
    if mode == 'cn':
        return _choice([])
    raw_ids = body.get('target_ids', [])
    if not isinstance(raw_ids, list):
        raise Problem(400, 'target_ids 必须为整数数组')
    if len(raw_ids) > MAX_OVERVIEW_CUSTOM_TARGETS:
        raise Problem(400, f'概览页最多固定展示 {MAX_OVERVIEW_CUSTOM_TARGETS} 个自定义延迟目标')
    if any(type(x) is not int or not 1 <= x <= 10**14 for x in raw_ids):
        raise Problem(400, '自定义延迟目标 ID 格式无效')
    uniq_ids = list(dict.fromkeys(raw_ids))
    bound = _bound_targets(c, node_id)
    if not bound:
        raise Problem(409, '请先为该机器绑定至少 1 个自定义延迟任务')
    for tid in uniq_ids:
        if tid not in bound:
            raise Problem(400, f'自定义任务 #{tid} 未绑定到当前机器或不存在')
    return {'mode': 'custom', 'target_ids': uniq_ids}


def save_overview_latency(c: sqlite3.Connection, node_id: int, cfg: dict[str, object]) -> None:
    blob = None if cfg.get('mode') == 'cn' else json.dumps(cfg, separators=(',', ':'))
    c.execute('UPDATE nodes SET overview_latency_json=? WHERE id=?', (blob, node_id))


def _custom_choices(c: sqlite3.Connection, node_ids=None) -> list[tuple[int, list[int]]]:
    """(machine, targets) of the machines that show custom targets."""
    rows = c.execute('SELECT id, overview_latency_json FROM nodes WHERE overview_latency_json IS NOT NULL').fetchall()
    chosen = [(r['id'], parse_overview_latency(r['overview_latency_json'])) for r in rows]
    return [
        (nid, cfg['target_ids']) for nid, cfg in chosen
        if cfg['mode'] == 'custom' and (node_ids is None or nid in node_ids)
    ]


def prune_overview_latency_for_node(c: sqlite3.Connection, node_id: int, allowed_ids: set[int]) -> None:
    """Keep a node's overview_latency_json consistent after its custom target bindings change."""
    for nid, shown in _custom_choices(c, (node_id,)):
        kept = [tid for tid in shown if tid in allowed_ids]
        if kept != shown or not allowed_ids:
            save_overview_latency(c, nid, _choice(kept))


def prune_overview_latency_for_target(
    c: sqlite3.Connection,
    target_id: int,
    keep_node_ids: set[int],
) -> None:
    """Remove a deleted or unbound custom target from any affected node's overview config."""
    for nid, shown in _custom_choices(c):
        if nid in keep_node_ids:
            continue
        if target_id in shown or not shown and not _bound_targets(c, nid):
            save_overview_latency(c, nid, _choice([tid for tid in shown if tid != target_id]))


def apply_target_to_nodes_overview(c: sqlite3.Connection, target_id: int, node_ids: list[int]) -> None:
    """Pin a custom target into each selected node's overview latency card default."""
    custom = dict(_custom_choices(c, node_ids))
    for nid in node_ids:
        shown = custom.get(nid)
        if shown is None:
            save_overview_latency(c, nid, _choice([target_id]))
        elif shown and target_id not in shown:  # none pinned means all are shown already
            save_overview_latency(c, nid, _choice([*shown[-(MAX_OVERVIEW_CUSTOM_TARGETS - 1):], target_id]))


def remove_target_from_nodes_overview(c: sqlite3.Connection, target_id: int, node_ids: list[int]) -> None:
    """Unpin a custom target without changing the node's task bindings."""
    for nid, shown in _custom_choices(c, node_ids):
        if not shown or target_id in shown:
            # None pinned means all are shown: name the remaining ones.
            kept = [tid for tid in shown or _bound_targets(c, nid) if tid != target_id]
            save_overview_latency(c, nid, _choice(kept[:MAX_OVERVIEW_CUSTOM_TARGETS]))
