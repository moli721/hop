"""Which custom latency targets a machine shows on its card."""
from __future__ import annotations

import json
import sqlite3

from hop.errors import Problem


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


def save_overview_latency(c: sqlite3.Connection, node_id: int, cfg: dict[str, object]) -> None:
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
        save_overview_latency(c, node_id, {'mode': 'cn', 'target_ids': []})
        return
    prev_ids = list(cur['target_ids'])
    if prev_ids:
        kept = [tid for tid in prev_ids if tid in allowed_ids]
        if kept != prev_ids:
            if kept:
                save_overview_latency(c, node_id, {'mode': 'custom', 'target_ids': kept})
            else:
                save_overview_latency(c, node_id, {'mode': 'cn', 'target_ids': []})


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
                save_overview_latency(c, nid, {'mode': 'custom', 'target_ids': kept})
            else:
                save_overview_latency(c, nid, {'mode': 'cn', 'target_ids': []})
        elif not prev_ids:
            has_any = c.execute(
                "SELECT 1 FROM target_nodes tn JOIN observation_targets t ON t.id=tn.target_id "
                "WHERE tn.node_id=? AND t.category='custom' LIMIT 1",
                (nid,),
            ).fetchone()
            if not has_any:
                save_overview_latency(c, nid, {'mode': 'cn', 'target_ids': []})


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
                save_overview_latency(c, nid, {'mode': 'custom', 'target_ids': tids})
        else:
            save_overview_latency(c, nid, {'mode': 'custom', 'target_ids': [target_id]})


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
            save_overview_latency(c, nid, {'mode': 'custom', 'target_ids': kept})
        else:
            save_overview_latency(c, nid, {'mode': 'cn', 'target_ids': []})
