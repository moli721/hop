"""Checks started by hand or on a schedule."""
from __future__ import annotations

import json
import re
import sqlite3
from typing import TYPE_CHECKING

from hop.errors import Problem
from hop.monitoring.traffic_ledger import evaluate_quotas_batch
from hop.nodes.agents import ONLINE_SECONDS

if TYPE_CHECKING:
    from hop.server import HopServer


SCHEDULED_TASK_KINDS: frozenset[str] = frozenset({'ipquality', 'speedtest', 'route', 'block'})
SCHEDULE_GRACE_SECONDS: int = 1800
MAX_PENDING_SCHEDULED_TASKS: int = 200
MAX_SCHEDULE_AHEAD_SECONDS: int = 30 * 86400


def parse_task_kind(value: object) -> str:
    """Validate manual/scheduled task kind."""
    if not isinstance(value, str) or value not in SCHEDULED_TASK_KINDS:
        raise Problem(400, '任务类型仅支持 ipquality、speedtest 或 route')
    return value


ROUTE_FILTER_CARRIERS: tuple[str, ...] = ('电信', '联通', '移动', '教育网')
ROUTE_REGION_RE = re.compile(r'[\u4e00-\u9fff]{2,8}')


def parse_route_options(value: object) -> dict[str, list[str]]:
    """Validate an optional route-trace scope: provinces, carriers and protocols (empty = all)."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise Problem(400, '追踪范围参数格式无效')
    regions_raw = value.get('regions') or []
    carriers_raw = value.get('carriers') or []
    protocols_raw = value.get('protocols') or []
    if not all(isinstance(x, list) for x in (regions_raw, carriers_raw, protocols_raw)):
        raise Problem(400, '追踪范围参数格式无效')
    if not all(isinstance(x, str) for x in (*carriers_raw, *protocols_raw)):
        raise Problem(400, '追踪范围参数格式无效')
    if len(regions_raw) > 40:
        raise Problem(400, '省份最多选择 40 个')
    regions: list[str] = []
    for r in regions_raw:
        if not isinstance(r, str) or not ROUTE_REGION_RE.fullmatch(r.strip()):
            raise Problem(400, '省份名称无效')
        if r.strip() not in regions:
            regions.append(r.strip())
    carriers = [c for c in ROUTE_FILTER_CARRIERS if c in carriers_raw]
    if len(carriers) != len({c for c in carriers_raw}):
        raise Problem(400, '运营商仅支持 电信 / 联通 / 移动 / 教育网')
    protocols = [p for p in ('tcp', 'icmp') if p in protocols_raw]
    if len(protocols) != len({p for p in protocols_raw}):
        raise Problem(400, '协议仅支持 tcp / icmp')
    out: dict[str, list[str]] = {}
    if regions:
        out['regions'] = regions
    if carriers:
        out['carriers'] = carriers
    if protocols and len(protocols) < 2:
        out['protocols'] = protocols
    return out


def parse_target_node_ids(value: object, *, limit: int = 256) -> list[int]:
    """Validate and deduplicate target node ID list while preserving order."""
    if not isinstance(value, list) or not value:
        raise Problem(400, '请至少选择 1 台目标机器')
    if len(value) > limit:
        raise Problem(400, f'单次最多选择 {limit} 台机器')
    out: list[int] = []
    seen: set[int] = set()
    for item in value:
        if type(item) is not int or item < 1 or item > 10**14:
            raise Problem(400, '节点编号格式无效')
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def trigger_map_for_kind(server: HopServer, kind: str) -> dict[int, int]:
    """Return the in-memory trigger timestamp dictionary for a task kind."""
    if kind == 'ipquality':
        return server.ipquality_triggers
    if kind == 'speedtest':
        return server.speed_triggers
    if kind == 'block':
        return server.block_triggers
    return server.route_triggers


def bump_node_trigger(trigger_map: dict[int, int], node_id: int, now: int) -> int:
    """Set a strictly increasing trigger timestamp so Agents never miss rapid re-triggers."""
    next_ts = max(now, trigger_map.get(node_id, 0) + 1)
    trigger_map[node_id] = next_ts
    return next_ts


def resolve_connected_node_ids(
    c: sqlite3.Connection,
    node_ids: list[int],
    *,
    now_ts: int | None = None,
    enforce_quota: bool = False,
) -> list[int]:
    """Verify every requested node exists, has an enrolled Agent, and optionally is not quota-paused."""
    placeholders = ','.join('?' for _ in node_ids)
    rows = {
        r['id']: r
        for r in c.execute(
            f'SELECT id, name, agent_hash, expires_at, traffic_config_json FROM nodes WHERE id IN ({placeholders})',
            node_ids,
        ).fetchall()
    }
    missing = [nid for nid in node_ids if nid not in rows]
    if missing:
        raise Problem(404, f'所选机器不存在（#{missing[0]}）')
    unconnected = [rows[nid]['name'] or f'#{nid}' for nid in node_ids if not rows[nid]['agent_hash']]
    if unconnected:
        raise Problem(409, f'节点「{unconnected[0]}」尚未接入 Agent，无法执行')
    if enforce_quota:
        qmap = evaluate_quotas_batch(c, list(rows.values()), now_ts=now_ts)
        exhausted = [
            rows[nid]['name'] or f'#{nid}'
            for nid in node_ids
            if qmap.get(nid, {}).get('exhausted')
        ]
        if exhausted:
            raise Problem(409, f'节点「{exhausted[0]}」本周期流量已耗尽并处于停测保护中，请先调整流量限额或重置周期流量')
    return node_ids


def expire_and_prune_scheduled_tasks(c: sqlite3.Connection, now: int) -> None:
    """Mark overdue offline tasks as expired and prune old finished task records."""
    c.execute(
        "UPDATE scheduled_tasks SET status='expired' WHERE status='pending' AND run_at<?",
        (now - SCHEDULE_GRACE_SECONDS,),
    )
    c.execute(
        "DELETE FROM scheduled_tasks WHERE status='pending' AND node_id NOT IN (SELECT id FROM nodes WHERE agent_hash IS NOT NULL)"
    )
    c.execute(
        "DELETE FROM scheduled_tasks WHERE status!='pending' AND created_at<?",
        (now - 14 * 86400,),
    )


def serialize_scheduled_task(row: sqlite3.Row, now: int) -> dict[str, object]:
    """Convert a joined scheduled_tasks + nodes row into an admin API object."""
    seen = row['last_seen']
    node_status = (
        'pending'
        if seen is None
        else ('online' if row['agent_hash'] and now - seen < ONLINE_SECONDS else 'offline')
    )
    geo = None
    if row['geo_json']:
        try:
            geo = json.loads(row['geo_json'])
        except ValueError:
            geo = None
    opts: dict[str, object] = {}
    try:
        raw_opts = row['options_json']
    except (IndexError, KeyError):
        raw_opts = None
    if raw_opts:
        try:
            loaded = json.loads(raw_opts)
            if isinstance(loaded, dict):
                opts = loaded
        except ValueError:
            opts = {}
    return {
        'id': row['id'],
        'kind': row['kind'],
        'node_id': row['node_id'],
        'node_name': row['node_name'] or f"#{row['node_id']}",
        'node_location': row['node_location'] or '',
        'node_group': row['node_group'] or '',
        'node_geo': geo,
        'node_status': node_status,
        'run_at': row['run_at'],
        'status': row['status'],
        'created_at': row['created_at'],
        'dispatched_at': row['dispatched_at'],
        'options': opts,
    }
