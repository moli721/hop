"""Site-wide settings: branding and how often machines report."""
from __future__ import annotations

import json
import sqlite3


DEFAULT_SITE_BRANDING: dict[str, object] = {
    'site_name': 'Hop',
    'deck_enabled': True,
    'deck_title': '实时脉冲',
    'deck_tag1': '自建节点',
    'deck_tag2': '网络探针',
    'deck_bubble': '仅供参考',
}


def load_site_branding(c: sqlite3.Connection) -> dict[str, object]:
    """Load public site branding and hero plaque labels merged over open-source defaults."""
    cfg = dict(DEFAULT_SITE_BRANDING)
    row = c.execute("SELECT value FROM app_settings WHERE key='site_branding'").fetchone()
    if not row:
        return cfg
    try:
        raw = json.loads(row['value'])
    except (ValueError, TypeError):
        return cfg
    if not isinstance(raw, dict):
        return cfg
    if isinstance(raw.get('deck_enabled'), bool):
        cfg['deck_enabled'] = raw['deck_enabled']
    for key, max_len in (('site_name', 24), ('deck_title', 16), ('deck_tag1', 16), ('deck_tag2', 16), ('deck_bubble', 16)):
        val = raw.get(key)
        if isinstance(val, str):
            cleaned = ''.join(ch for ch in val.strip() if ch >= ' ')[:max_len]
            if cleaned:
                cfg[key] = cleaned
    return cfg


def validate_site_branding(body: object, current: dict[str, object]) -> dict[str, object]:
    """Validate admin site branding update payload."""
    if not isinstance(body, dict):
        raise ValueError('品牌配置格式错误')
    deck_enabled = body.get('deck_enabled', current.get('deck_enabled', True))
    if type(deck_enabled) is not bool:
        raise ValueError('deck_enabled 须为布尔值')
    out: dict[str, object] = {'deck_enabled': deck_enabled}
    labels = {
        'site_name': ('站点名称', 24),
        'deck_title': ('展牌主标题', 16),
        'deck_tag1': ('展牌左铭牌', 16),
        'deck_tag2': ('展牌右铭牌', 16),
        'deck_bubble': ('展牌气泡语', 16),
    }
    for key, (label, max_len) in labels.items():
        raw_val = body.get(key, current.get(key, DEFAULT_SITE_BRANDING[key]))
        if not isinstance(raw_val, str):
            raise ValueError(f'{label}格式错误')
        cleaned = ''.join(ch for ch in raw_val.strip() if ch >= ' ')
        if not cleaned or len(cleaned) > max_len:
            raise ValueError(f'{label}长度须在 1–{max_len} 个字符之间')
        out[key] = cleaned
    return out


def load_report_interval(c: sqlite3.Connection) -> int:
    """Seconds between two reports from each machine (Komari's default is 3)."""
    row = c.execute("SELECT value FROM app_settings WHERE key='report_interval'").fetchone()
    value = int(row[0]) if row and str(row[0]).isdigit() else REPORT_INTERVAL_DEFAULT
    return value if value in REPORT_INTERVAL_CHOICES else REPORT_INTERVAL_DEFAULT


def save_report_interval(c: sqlite3.Connection, seconds: int) -> None:
    c.execute(
        "INSERT INTO app_settings(key,value) VALUES('report_interval',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(seconds),),
    )


def save_site_branding(c: sqlite3.Connection, cfg: dict[str, object]) -> None:
    """Persist public site branding in app_settings."""
    c.execute(
        "INSERT INTO app_settings(key,value) VALUES('site_branding',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (json.dumps(cfg, ensure_ascii=False, separators=(',', ':')),),
    )


REPORT_INTERVAL_DEFAULT = 3
REPORT_INTERVAL_CHOICES = (1, 2, 3, 5, 10, 30, 60)
