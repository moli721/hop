"""Which machines measure which mainland and international latency."""
from __future__ import annotations

import json
import sqlite3

from hop.monitoring.traffic_ledger import CN_INTERVAL_CHOICES, CN_PROVINCES, MAX_FAST_CN_PROVINCES


CN_DISPLAY_SETTING_KEY = 'cn_latency_display'
INTL_LATENCY_SETTING_KEY = 'intl_latency_config'
CN_DISPLAY_CARRIERS: tuple[str, ...] = ('电信', '联通', '移动')
ALL_CN_DISPLAY_ITEMS: tuple[str, ...] = tuple(
    f'{prov}{car}' for prov in CN_PROVINCES for car in CN_DISPLAY_CARRIERS
)
CN_DISPLAY_ORDER: dict[str, int] = {name: idx for idx, name in enumerate(ALL_CN_DISPLAY_ITEMS)}
CN_ITEM_PROVINCE: dict[str, str] = {
    f'{prov}{car}': prov for prov in CN_PROVINCES for car in CN_DISPLAY_CARRIERS
}


def load_cn_latency_display(c: sqlite3.Connection) -> dict[str, object]:
    """Load unified CN 3-carrier task & display configuration (default all-empty = zero probing & zero display)."""
    default_cfg: dict[str, object] = {'items': [], 'node_ids': [], 'interval_sec': 60}
    row = c.execute(
        'SELECT value FROM app_settings WHERE key=?',
        (CN_DISPLAY_SETTING_KEY,),
    ).fetchone()
    if not row:
        return default_cfg
    try:
        raw = json.loads(row['value'])
    except (ValueError, TypeError):
        return default_cfg
    if not isinstance(raw, dict):
        return default_cfg

    items: list[str] = []
    if isinstance(raw.get('items'), list):
        seen: set[str] = set()
        for x in raw['items']:
            if isinstance(x, str) and x in CN_DISPLAY_ORDER and x not in seen:
                seen.add(x)
                items.append(x)
        items.sort(key=lambda n: CN_DISPLAY_ORDER[n])

    node_ids: list[int] = []
    if isinstance(raw.get('node_ids'), list) and raw['node_ids']:
        existing_nids = {int(r[0]) for r in c.execute('SELECT id FROM nodes').fetchall()}
        seen_n: set[int] = set()
        for nid in raw['node_ids']:
            if type(nid) is int and nid in existing_nids and nid not in seen_n:
                seen_n.add(nid)
                node_ids.append(nid)
        node_ids.sort()

    raw_iv = raw.get('interval_sec', 60)
    iv = raw_iv if (type(raw_iv) is int and raw_iv in CN_INTERVAL_CHOICES) else 60
    provs = {CN_ITEM_PROVINCE[it] for it in items if it in CN_ITEM_PROVINCE}
    if iv < 60 and len(provs) > MAX_FAST_CN_PROVINCES:
        iv = 60

    return {'items': items, 'node_ids': node_ids, 'interval_sec': iv}


def validate_cn_latency_display(
    c: sqlite3.Connection,
    body: object,
    existing: dict[str, object] | None = None,
) -> dict[str, object]:
    """Validate admin-submitted unified CN 3-carrier task & display configuration."""
    if not isinstance(body, dict):
        raise ValueError('全国三网延迟配置格式错误')
    if not any(k in body for k in ('items', 'node_ids', 'interval_sec')):
        raise ValueError('全国三网延迟配置缺少有效字段')
    base = existing if isinstance(existing, dict) else load_cn_latency_display(c)

    if 'items' in body:
        raw_items = body.get('items')
        if not isinstance(raw_items, list) or len(raw_items) > len(ALL_CN_DISPLAY_ITEMS):
            raise ValueError(f'全国三网选项须为数组（最多 {len(ALL_CN_DISPLAY_ITEMS)} 项）')
        seen: set[str] = set()
        items: list[str] = []
        for x in raw_items:
            if not isinstance(x, str) or x not in CN_DISPLAY_ORDER:
                raise ValueError(f'不支持的国内三网项：{x}')
            if x not in seen:
                seen.add(x)
                items.append(x)
        items.sort(key=lambda n: CN_DISPLAY_ORDER[n])
    else:
        items = list(base.get('items') or [])  # type: ignore[arg-type]

    if 'node_ids' in body:
        raw_nids = body.get('node_ids')
        if not isinstance(raw_nids, list) or len(raw_nids) > 1000:
            raise ValueError('检测机器列表格式错误')
        existing_nids = {int(r[0]) for r in c.execute('SELECT id FROM nodes').fetchall()}
        seen_n: set[int] = set()
        node_ids: list[int] = []
        for x in raw_nids:
            if type(x) is not int or x <= 0:
                raise ValueError('检测机器 ID 须为正整数')
            if x not in existing_nids:
                raise ValueError(f'所选检测机器不存在（#{x}）')
            if x not in seen_n:
                seen_n.add(x)
                node_ids.append(x)
        node_ids.sort()
    else:
        node_ids = list(base.get('node_ids') or [])  # type: ignore[arg-type]

    if 'interval_sec' in body:
        iv = body.get('interval_sec')
        if type(iv) is not int or iv not in CN_INTERVAL_CHOICES:
            raise ValueError('三网探测频率仅支持 5 / 10 / 15 / 30 / 60 秒')
    else:
        iv = int(base.get('interval_sec') or 60)  # type: ignore[arg-type]

    provs = {CN_ITEM_PROVINCE[it] for it in items if it in CN_ITEM_PROVINCE}
    if iv < 60 and len(provs) > MAX_FAST_CN_PROVINCES:
        raise ValueError(
            f'秒级高频模式（5–30 秒）最多同时勾选 {MAX_FAST_CN_PROVINCES} 个省份（其余全国省份仍由后台每 60 秒自动静默检测）；如需默认展示更多省份请将频率设为每 60 秒'
        )
    return {'items': items, 'node_ids': node_ids, 'interval_sec': iv}


def save_cn_latency_display(c: sqlite3.Connection, cfg: dict[str, object]) -> None:
    """Persist unified CN 3-carrier task & display configuration into app_settings."""
    c.execute(
        'INSERT INTO app_settings(key,value) VALUES(?,?) '
        'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
        (CN_DISPLAY_SETTING_KEY, json.dumps(cfg, ensure_ascii=False, separators=(',', ':'))),
    )


def load_intl_latency_config(c: sqlite3.Connection) -> dict[str, list[int]]:
    """Machines that measure the international nodes; an empty list means the feature is off."""
    row = c.execute(
        'SELECT value FROM app_settings WHERE key=?',
        (INTL_LATENCY_SETTING_KEY,),
    ).fetchone()
    try:
        raw = json.loads(row['value']) if row else None
    except (ValueError, TypeError):
        raw = None
    nids = raw.get('node_ids') if isinstance(raw, dict) else None
    if not isinstance(nids, list):
        return {'node_ids': []}
    return {'node_ids': sorted({x for x in nids if type(x) is int and x > 0})}


def validate_intl_latency_config(c: sqlite3.Connection, body: object) -> dict[str, list[int]]:
    """Validate the admin's choice of machines for international latency."""
    raw = body.get('node_ids') if isinstance(body, dict) else None
    if not isinstance(raw, list) or len(raw) > 1000:
        raise ValueError('检测机器列表格式错误')
    existing = {int(r[0]) for r in c.execute('SELECT id FROM nodes').fetchall()}
    picked: set[int] = set()
    for x in raw:
        if type(x) is not int or x <= 0:
            raise ValueError('检测机器 ID 须为正整数')
        if x not in existing:
            raise ValueError(f'所选检测机器不存在（#{x}）')
        picked.add(x)
    return {'node_ids': sorted(picked)}


def save_intl_latency_config(c: sqlite3.Connection, cfg: dict[str, list[int]]) -> None:
    """Persist the machines chosen for international latency into app_settings."""
    c.execute(
        'INSERT INTO app_settings(key,value) VALUES(?,?) '
        'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
        (INTL_LATENCY_SETTING_KEY, json.dumps(cfg, ensure_ascii=False, separators=(',', ':'))),
    )
