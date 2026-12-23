"""Which machines measure which mainland and international latency."""
from __future__ import annotations

import sqlite3

from hop.monitoring.traffic_ledger import CN_INTERVAL_CHOICES, CN_PROVINCES, MAX_FAST_CN_PROVINCES
from hop.schema import read_setting, stored_node_ids, write_setting


CN_DISPLAY_SETTING_KEY = 'cn_latency_display'
INTL_LATENCY_SETTING_KEY = 'intl_latency_config'
# How often the international nodes may be measured. All of them, over both families, are some
# 240 KB a round for one machine.
INTL_INTERVAL_CHOICES = (60, 300, 600, 1800)
INTL_DEFAULT_INTERVAL = 300
CN_DISPLAY_CARRIERS: tuple[str, ...] = ('电信', '联通', '移动')
ALL_CN_DISPLAY_ITEMS: tuple[str, ...] = tuple(
    f'{prov}{car}' for prov in CN_PROVINCES for car in CN_DISPLAY_CARRIERS
)


_CN_FIELDS = ('items', 'node_ids', 'interval_sec', 'default_province')


def _in_catalog_order(items) -> list[str]:
    return [name for name in ALL_CN_DISPLAY_ITEMS if name in items]


def _picked_province(province: object, items: list[str]) -> str:
    return province if any(name[:-2] == province for name in items) else ''


def _too_many_fast(items: list[str], interval_sec: int) -> bool:
    provinces = {name[:-2] for name in items}
    return interval_sec < 60 and len(provinces) > MAX_FAST_CN_PROVINCES


def _chosen_node_ids(c: sqlite3.Connection, chosen: object) -> list[int]:
    if not isinstance(chosen, list) or len(chosen) > 1000:
        raise ValueError('检测机器列表格式错误')
    existing = {r[0] for r in c.execute('SELECT id FROM nodes')}
    for x in chosen:
        if type(x) is not int or x <= 0:
            raise ValueError('检测机器 ID 须为正整数')
        if x not in existing:
            raise ValueError(f'所选检测机器不存在（#{x}）')
    return sorted(set(chosen))


def load_cn_latency_display(c: sqlite3.Connection) -> dict[str, object]:
    """The mainland lines that are measured, by which machines and how often. The pages show these lines
    and no others; `default_province` is the one they open on, '' when the administrator chose none."""
    raw = read_setting(c, CN_DISPLAY_SETTING_KEY)
    items = _in_catalog_order(raw['items'] if isinstance(raw.get('items'), list) else ())
    interval = raw.get('interval_sec')
    if type(interval) is not int or interval not in CN_INTERVAL_CHOICES or _too_many_fast(items, interval):
        interval = 60
    return {
        'items': items, 'node_ids': sorted(stored_node_ids(c, raw.get('node_ids'))), 'interval_sec': interval,
        'default_province': _picked_province(raw.get('default_province'), items),
    }


def public_cn_display(cfg: dict[str, object]) -> dict[str, object]:
    """What the public pages are told: the lines, those of the default province first."""
    default = cfg['default_province']
    return {'cn_display': sorted(cfg['items'], key=lambda name: name[:-2] != default), 'cn_default': default}


def validate_cn_latency_display(c: sqlite3.Connection, body: dict, existing: dict[str, object]) -> dict[str, object]:
    """Validate admin-submitted unified CN 3-carrier task & display configuration."""
    cfg = {**existing, **{key: body[key] for key in _CN_FIELDS if key in body}}
    if not cfg.keys() & body.keys():
        raise ValueError('全国三网延迟配置缺少有效字段')
    if not isinstance(cfg['items'], list) or len(cfg['items']) > len(ALL_CN_DISPLAY_ITEMS):
        raise ValueError(f'全国三网选项须为数组（最多 {len(ALL_CN_DISPLAY_ITEMS)} 项）')
    for x in cfg['items']:
        if x not in ALL_CN_DISPLAY_ITEMS:
            raise ValueError(f'不支持的国内三网项：{x}')
    cfg['items'] = _in_catalog_order(cfg['items'])
    cfg['node_ids'] = _chosen_node_ids(c, cfg['node_ids'])
    if type(cfg['interval_sec']) is not int or cfg['interval_sec'] not in CN_INTERVAL_CHOICES:
        raise ValueError('三网探测频率仅支持 5 / 10 / 15 / 30 / 60 秒')
    if cfg['default_province'] not in ('', *CN_PROVINCES):
        raise ValueError('默认省份须为全国 31 省之一')
    cfg['default_province'] = _picked_province(cfg['default_province'], cfg['items'])
    if _too_many_fast(cfg['items'], cfg['interval_sec']):
        raise ValueError(
            f'秒级高频模式（5–30 秒）最多同时勾选 {MAX_FAST_CN_PROVINCES} 个省份；如需默认展示更多省份请将频率设为每 60 秒'
        )
    return cfg


def save_cn_latency_display(c: sqlite3.Connection, cfg: dict[str, object]) -> None:
    write_setting(c, CN_DISPLAY_SETTING_KEY, cfg)


def load_intl_latency_config(c: sqlite3.Connection) -> dict[str, object]:
    """Machines that measure the international nodes, and how often; no machine means the feature is off."""
    raw = read_setting(c, INTL_LATENCY_SETTING_KEY)
    nids, interval = raw.get('node_ids'), raw.get('interval_sec')
    return {
        'node_ids': sorted({x for x in nids if type(x) is int and x > 0}) if isinstance(nids, list) else [],
        'interval_sec': interval if interval in INTL_INTERVAL_CHOICES else INTL_DEFAULT_INTERVAL,
    }


def validate_intl_latency_config(c: sqlite3.Connection, body: dict, existing: dict[str, object]) -> dict[str, object]:
    interval = body.get('interval_sec', existing['interval_sec'])
    if type(interval) is not int or interval not in INTL_INTERVAL_CHOICES:
        raise ValueError('国际节点检测间隔仅支持 1 / 5 / 10 / 30 分钟')
    return {'node_ids': _chosen_node_ids(c, body.get('node_ids')), 'interval_sec': interval}


def save_intl_latency_config(c: sqlite3.Connection, cfg: dict[str, object]) -> None:
    write_setting(c, INTL_LATENCY_SETTING_KEY, cfg)
