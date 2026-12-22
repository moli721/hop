"""Settings of the return-route check."""
from __future__ import annotations

import json
import sqlite3

from hop.monitoring.traffic_ledger import CN_PROVINCES


ROUTE_CARRIERS: tuple[str, ...] = ('电信', '联通', '移动')
ALL_ROUTE_TARGETS: tuple[str, ...] = tuple(
    f'{prov}:{car}' for prov in CN_PROVINCES for car in ROUTE_CARRIERS
)
ALL_ROUTE_TARGET_SET: frozenset[str] = frozenset(ALL_ROUTE_TARGETS)
_LEGACY_PRIORITY_PROVS: frozenset[str] = frozenset({'四川', '重庆', '北京', '上海', '广东'})
DEFAULT_ROUTE_CONFIG: dict[str, object] = {
    'enabled': True,
    'interval': 86400,
    'initial_delay': 600,
    'include_outbound': True,
    'protocols': ['tcp', 'icmp'],
    'targets': list(ALL_ROUTE_TARGETS),
    'node_ids': [],
}
ALLOWED_ROUTE_INTERVALS: frozenset[int] = frozenset({0, 3600, 10800, 21600, 43200, 86400})
ALLOWED_ROUTE_DELAYS: frozenset[int] = frozenset({0, 300, 600, 1800})
ALLOWED_ROUTE_PROTOCOLS: tuple[list[str], ...] = (['tcp', 'icmp'], ['tcp'], ['icmp'])


def _normalize_route_target_item(raw_item: object) -> str | None:
    """Normalize '省:运营商' or '省运营商' into canonical '省:运营商'."""
    if not isinstance(raw_item, str):
        return None
    s = raw_item.strip()
    if s in ALL_ROUTE_TARGET_SET:
        return s
    for car in ROUTE_CARRIERS:
        if s.endswith(car):
            prov = s[:-len(car)].rstrip(':').strip()
            cand = f'{prov}:{car}'
            if cand in ALL_ROUTE_TARGET_SET:
                return cand
    return None


def load_route_config(c: sqlite3.Connection) -> dict[str, object]:
    """Load persisted route tracing settings with safe defaults and legacy migration."""
    cfg: dict[str, object] = {
        'enabled': True,
        'interval': 86400,
        'initial_delay': 600,
        'include_outbound': True,
        'protocols': ['tcp', 'icmp'],
        'targets': list(ALL_ROUTE_TARGETS),
        'node_ids': [],
    }
    row = c.execute("SELECT value FROM app_settings WHERE key='route_config'").fetchone()
    if not row:
        return cfg
    try:
        raw = json.loads(row['value'])
    except ValueError:
        return cfg
    if not isinstance(raw, dict):
        return cfg
    if isinstance(raw.get('enabled'), bool):
        cfg['enabled'] = raw['enabled']
    if type(raw.get('interval')) is int and raw['interval'] in ALLOWED_ROUTE_INTERVALS:
        cfg['interval'] = raw['interval']
    if type(raw.get('initial_delay')) is int and raw['initial_delay'] in ALLOWED_ROUTE_DELAYS:
        cfg['initial_delay'] = raw['initial_delay']
    if isinstance(raw.get('include_outbound'), bool):
        cfg['include_outbound'] = raw['include_outbound']
    protos = raw.get('protocols')
    if isinstance(protos, list) and protos in ALLOWED_ROUTE_PROTOCOLS:
        cfg['protocols'] = list(protos)
    if isinstance(raw.get('targets'), list):
        wanted_set = set()
        for item in raw['targets']:
            norm_it = _normalize_route_target_item(item)
            if norm_it:
                wanted_set.add(norm_it)
        cfg['targets'] = [k for k in ALL_ROUTE_TARGETS if k in wanted_set]
    elif raw.get('scope') == 'priority':
        cfg['targets'] = [
            f'{p}:{car}' for p in CN_PROVINCES if p in _LEGACY_PRIORITY_PROVS for car in ROUTE_CARRIERS
        ]
    raw_nids = raw.get('node_ids')
    if isinstance(raw_nids, list):
        existing_nids = {int(r[0]) for r in c.execute('SELECT id FROM nodes').fetchall()}
        clean_nids: list[int] = []
        seen_nids: set[int] = set()
        for nid in raw_nids:
            if type(nid) is int and nid in existing_nids and nid not in seen_nids:
                seen_nids.add(nid)
                clean_nids.append(nid)
        cfg['node_ids'] = clean_nids
    return cfg


def save_route_config(c: sqlite3.Connection, cfg: dict[str, object]) -> None:
    """Persist validated route tracing settings to app_settings."""
    c.execute(
        "INSERT INTO app_settings(key,value) VALUES('route_config',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (json.dumps(cfg, ensure_ascii=False, separators=(',', ':')),),
    )


def validate_route_config(
    body: dict[str, object],
    *,
    c: sqlite3.Connection | None = None,
    existing: dict[str, object] | None = None,
) -> dict[str, object]:
    """Validate incoming admin route configuration payload."""
    base = existing or DEFAULT_ROUTE_CONFIG
    enabled = body.get('enabled', base.get('enabled', True))
    if type(enabled) is not bool:
        raise ValueError('enabled 须为布尔值')
    interval = body.get('interval', base.get('interval', 86400))
    if type(interval) is not int or interval not in ALLOWED_ROUTE_INTERVALS:
        raise ValueError('路由追踪周期不支持')
    initial_delay = body.get('initial_delay', base.get('initial_delay', 600))
    if type(initial_delay) is not int or initial_delay not in ALLOWED_ROUTE_DELAYS:
        raise ValueError('新机首次追踪延迟不支持')
    include_outbound = body.get('include_outbound', base.get('include_outbound', True))
    if type(include_outbound) is not bool:
        raise ValueError('include_outbound 须为布尔值')
    raw_protos = body.get('protocols', base.get('protocols', ['tcp', 'icmp']))
    if isinstance(raw_protos, str):
        raw_protos = ['tcp', 'icmp'] if raw_protos == 'both' else [raw_protos]
    if not isinstance(raw_protos, list):
        raise ValueError('追踪协议格式无效')
    norm_protos = [p for p in ('tcp', 'icmp') if p in raw_protos]
    if norm_protos not in ALLOWED_ROUTE_PROTOCOLS:
        raise ValueError('至少需选择 TCP 或 ICMP 一种追踪协议')
    if 'targets' in body:
        raw_targets = body.get('targets')
        if not isinstance(raw_targets, list):
            raise ValueError('targets 须为列表')
        wanted_set: set[str] = set()
        for item in raw_targets:
            norm_it = _normalize_route_target_item(item)
            if not norm_it:
                raise ValueError(f'不支持的路由追踪省份运营商：{item}')
            wanted_set.add(norm_it)
        norm_targets = [k for k in ALL_ROUTE_TARGETS if k in wanted_set]
    elif 'scope' in body:
        scope = body.get('scope')
        if scope not in ('all', 'priority'):
            raise ValueError('追踪范围仅支持 all 或 priority')
        norm_targets = (
            [f'{p}:{car}' for p in CN_PROVINCES if p in _LEGACY_PRIORITY_PROVS for car in ROUTE_CARRIERS]
            if scope == 'priority'
            else list(ALL_ROUTE_TARGETS)
        )
    else:
        norm_targets = list(base.get('targets') or ALL_ROUTE_TARGETS)  # type: ignore[arg-type]
    if 'node_ids' in body:
        raw_nids = body.get('node_ids')
        if not isinstance(raw_nids, list):
            raise ValueError('node_ids 须为节点编号列表')
        existing_nids = (
            {int(r[0]) for r in c.execute('SELECT id FROM nodes').fetchall()}
            if c is not None
            else None
        )
        norm_nids: list[int] = []
        seen_nids: set[int] = set()
        for item in raw_nids:
            if type(item) is not int or item < 1 or item > 10**14:
                raise ValueError('节点编号格式无效')
            if existing_nids is not None and item not in existing_nids:
                raise ValueError(f'所选机器不存在（#{item}）')
            if item not in seen_nids:
                seen_nids.add(item)
                norm_nids.append(item)
    else:
        norm_nids = list(base.get('node_ids') or [])  # type: ignore[arg-type]
    return {
        'enabled': enabled,
        'interval': interval,
        'initial_delay': initial_delay,
        'include_outbound': include_outbound,
        'protocols': norm_protos,
        'targets': norm_targets,
        'node_ids': norm_nids,
    }
