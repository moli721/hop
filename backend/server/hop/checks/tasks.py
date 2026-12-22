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
    regions, carriers, protocols = (value.get(key) or [] for key in ('regions', 'carriers', 'protocols'))
    if not all(isinstance(x, list) for x in (regions, carriers, protocols)):
        raise Problem(400, '追踪范围参数格式无效')
    if not all(isinstance(x, str) for x in (*carriers, *protocols)):
        raise Problem(400, '追踪范围参数格式无效')
    if len(regions) > 40:
        raise Problem(400, '省份最多选择 40 个')
    if not all(isinstance(r, str) and ROUTE_REGION_RE.fullmatch(r.strip()) for r in regions):
        raise Problem(400, '省份名称无效')
    if not set(carriers) <= set(ROUTE_FILTER_CARRIERS):
        raise Problem(400, '运营商仅支持 电信 / 联通 / 移动 / 教育网')
    if not set(protocols) <= {'tcp', 'icmp'}:
        raise Problem(400, '协议仅支持 tcp / icmp')
    options = {
        'regions': list(dict.fromkeys(r.strip() for r in regions)),
        'carriers': [c for c in ROUTE_FILTER_CARRIERS if c in carriers],
        'protocols': list(set(protocols)) if len(set(protocols)) == 1 else [],
    }
    return {key: chosen for key, chosen in options.items() if chosen}


def parse_target_node_ids(value: object, *, limit: int = 256) -> list[int]:
    """Validate and deduplicate target node ID list while preserving order."""
    if not isinstance(value, list) or not value:
        raise Problem(400, '请至少选择 1 台目标机器')
    if len(value) > limit:
        raise Problem(400, f'单次最多选择 {limit} 台机器')
    if any(type(item) is not int or not 1 <= item <= 10**14 for item in value):
        raise Problem(400, '节点编号格式无效')
    return list(dict.fromkeys(value))


def trigger_map_for_kind(server: HopServer, kind: str) -> dict[int, int]:
    """Return the in-memory trigger timestamp dictionary for a task kind."""
    return {
        'ipquality': server.ipquality_triggers,
        'speedtest': server.speed_triggers,
        'block': server.block_triggers,
        'bgp': server.bgp_triggers,
        'route': server.route_triggers,
    }[kind]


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
    for nid in node_ids:
        if nid not in rows:
            raise Problem(404, f'所选机器不存在（#{nid}）')
    for nid in node_ids:
        if not rows[nid]['agent_hash']:
            raise Problem(409, f"节点「{rows[nid]['name'] or f'#{nid}'}」尚未接入 Agent，无法执行")
    quotas = evaluate_quotas_batch(c, list(rows.values()), now_ts=now_ts) if enforce_quota else {}
    for nid in node_ids:
        if quotas.get(nid, {}).get('exhausted'):
            raise Problem(409, f"节点「{rows[nid]['name'] or f'#{nid}'}」本周期流量已耗尽并处于停测保护中，请先调整流量限额或重置周期流量")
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


def _json_or_none(raw: str | None) -> object:
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def serialize_scheduled_task(row: sqlite3.Row, now: int) -> dict[str, object]:
    """Convert a joined scheduled_tasks + nodes row into an admin API object."""
    seen = row['last_seen']
    online = row['agent_hash'] and seen is not None and now - seen < ONLINE_SECONDS
    options = _json_or_none(row['options_json'])
    return {
        **{key: row[key] for key in ('id', 'kind', 'node_id', 'run_at', 'status', 'created_at', 'dispatched_at')},
        'node_name': row['node_name'] or f"#{row['node_id']}",
        'node_location': row['node_location'] or '',
        'node_group': row['node_group'] or '',
        'node_geo': _json_or_none(row['geo_json']),
        'node_status': 'pending' if seen is None else 'online' if online else 'offline',
        'options': options if isinstance(options, dict) else {},
    }
