"""Site-wide settings: branding and how often machines report."""
from __future__ import annotations

import json
import sqlite3


DEFAULT_SITE_NAME = 'Hop'
SITE_NAME_MAX = 24


def load_site_branding(c: sqlite3.Connection) -> dict[str, str]:
    """The site name shown on the public pages."""
    row = c.execute("SELECT value FROM app_settings WHERE key='site_branding'").fetchone()
    name = json.loads(row['value']).get('site_name') if row else ''
    return {'site_name': name or DEFAULT_SITE_NAME}


def validate_site_branding(body: object) -> dict[str, str]:
    name = body.get('site_name') if isinstance(body, dict) else None
    if not isinstance(name, str):
        raise ValueError('站点名称格式错误')
    name = ''.join(ch for ch in name.strip() if ch >= ' ')
    if not name or len(name) > SITE_NAME_MAX:
        raise ValueError(f'站点名称长度须在 1–{SITE_NAME_MAX} 个字符之间')
    return {'site_name': name}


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
