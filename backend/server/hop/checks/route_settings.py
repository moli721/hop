"""Settings of the return-route check."""
from __future__ import annotations

import re
import sqlite3

from hop.monitoring.traffic_ledger import CN_PROVINCES
from hop.schema import read_setting, stored_node_ids, write_setting


ROUTE_CARRIERS: tuple[str, ...] = ('电信', '联通', '移动')
ALL_ROUTE_TARGETS: tuple[str, ...] = tuple(
    f'{prov}:{car}' for prov in CN_PROVINCES for car in ROUTE_CARRIERS
)
_PRIORITY_TARGETS = [t for t in ALL_ROUTE_TARGETS if t.split(':')[0] in ('四川', '重庆', '北京', '上海', '广东')]
DEFAULT_ROUTE_CONFIG: dict[str, object] = {
    'enabled': True,
    'interval': 86400,
    'initial_delay': 600,
    'include_outbound': True,
    'protocols': ['tcp', 'icmp'],
    'targets': list(ALL_ROUTE_TARGETS),
    'node_ids': [],
}
_SIMPLE_FIELDS = {
    'enabled': (bool, (True, False), 'enabled 须为布尔值'),
    'interval': (int, (0, 3600, 10800, 21600, 43200, 86400), '路由追踪周期不支持'),
    'initial_delay': (int, (0, 300, 600, 1800), '新机首次追踪延迟不支持'),
    'include_outbound': (bool, (True, False), 'include_outbound 须为布尔值'),
}


def _route_target(item: object) -> str | None:
    """Return the canonical '省:运营商' of a target written with or without the colon."""
    if isinstance(item, str):
        name = re.sub(r'[\s:]', '', item)
        if f'{name[:-2]}:{name[-2:]}' in ALL_ROUTE_TARGETS:
            return f'{name[:-2]}:{name[-2:]}'
    return None


def _in_order(targets) -> list[str]:
    return [t for t in ALL_ROUTE_TARGETS if t in targets]


def load_route_config(c: sqlite3.Connection) -> dict[str, object]:
    """Load persisted route tracing settings with safe defaults and legacy migration."""
    raw = read_setting(c, 'route_config')
    cfg = {**DEFAULT_ROUTE_CONFIG, 'targets': list(ALL_ROUTE_TARGETS), 'node_ids': stored_node_ids(c, raw.get('node_ids'))}
    for key, (kind, choices, _) in _SIMPLE_FIELDS.items():
        if type(raw.get(key)) is kind and raw[key] in choices:
            cfg[key] = raw[key]
    if raw.get('protocols') in (['tcp', 'icmp'], ['tcp'], ['icmp']):
        cfg['protocols'] = raw['protocols']
    if isinstance(raw.get('targets'), list):
        cfg['targets'] = _in_order({_route_target(item) for item in raw['targets']})
    elif raw.get('scope') == 'priority':
        cfg['targets'] = list(_PRIORITY_TARGETS)
    return cfg


def save_route_config(c: sqlite3.Connection, cfg: dict[str, object]) -> None:
    write_setting(c, 'route_config', cfg)


def validate_route_config(body: dict[str, object], c: sqlite3.Connection, existing: dict[str, object]) -> dict[str, object]:
    """Validate the administrator's route settings; fields left out keep their value."""
    cfg = {**existing, **{key: body[key] for key in (*_SIMPLE_FIELDS, 'protocols') if key in body}}
    for key, (kind, choices, error) in _SIMPLE_FIELDS.items():
        if type(cfg[key]) is not kind or cfg[key] not in choices:
            raise ValueError(error)
    protocols = cfg['protocols']
    if isinstance(protocols, str):
        protocols = ['tcp', 'icmp'] if protocols == 'both' else [protocols]
    if not isinstance(protocols, list):
        raise ValueError('追踪协议格式无效')
    cfg['protocols'] = [p for p in ('tcp', 'icmp') if p in protocols]
    if not cfg['protocols']:
        raise ValueError('至少需选择 TCP 或 ICMP 一种追踪协议')
    if 'targets' in body:
        if not isinstance(body['targets'], list):
            raise ValueError('targets 须为列表')
        wanted = {}
        for item in body['targets']:
            wanted[_route_target(item)] = item
            if None in wanted:
                raise ValueError(f'不支持的路由追踪省份运营商：{item}')
        cfg['targets'] = _in_order(wanted)
    elif 'scope' in body:
        if body['scope'] not in ('all', 'priority'):
            raise ValueError('追踪范围仅支持 all 或 priority')
        cfg['targets'] = list(_PRIORITY_TARGETS if body['scope'] == 'priority' else ALL_ROUTE_TARGETS)
    else:
        cfg['targets'] = cfg['targets'] or list(ALL_ROUTE_TARGETS)
    if 'node_ids' in body:
        if not isinstance(body['node_ids'], list):
            raise ValueError('node_ids 须为节点编号列表')
        existing_ids = {r[0] for r in c.execute('SELECT id FROM nodes')}
        for item in body['node_ids']:
            if type(item) is not int or not 1 <= item <= 10**14:
                raise ValueError('节点编号格式无效')
            if item not in existing_ids:
                raise ValueError(f'所选机器不存在（#{item}）')
        cfg['node_ids'] = list(dict.fromkeys(body['node_ids']))
    return cfg
