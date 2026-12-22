"""The order machines are listed in."""
from __future__ import annotations

import json
import re
import sqlite3
import time

from hop.errors import Problem
from hop.nodes.agents import ONLINE_SECONDS
from hop.nodes.renewal import infer_price_months


DEFAULT_NODE_SORT_CONFIG: dict[str, str] = {
    'mode': 'auto',
    'by': 'group_region',
    'dir': 'asc',
}
ALLOWED_NODE_SORT_MODES = ('auto', 'manual')
ALLOWED_NODE_SORT_FIELDS = ('group_region', 'name', 'status', 'price', 'expires_at', 'created')
ALLOWED_NODE_SORT_DIRS = ('asc', 'desc')
PRICE_CNY_RATES: dict[str, float] = {
    '¥': 1.0, '￥': 1.0, 'CN¥': 1.0, 'RMB': 1.0, 'CNY': 1.0,
    '$': 7.2, '＄': 7.2, 'USD': 7.2,
    '€': 7.8, 'EUR': 7.8,
    '£': 9.1, 'GBP': 9.1,
    'HK$': 0.92, 'HKD': 0.92,
    'NT$': 0.22, 'TWD': 0.22,
    'JP¥': 0.048, 'JPY': 0.048,
}
_NAT_TOKEN_RE = re.compile(r'(\d+)')
_PRICE_PARSE_RE = re.compile(
    r'^(HK\$|NT\$|JP¥|CN¥|RMB|CNY|USD|EUR|GBP|HKD|TWD|JPY|[¥￥$＄€£])?\s*([0-9]+(?:\.[0-9]+)?)\s*(.*)$',
    re.IGNORECASE,
)


def load_node_sort_config(c: sqlite3.Connection) -> dict[str, str]:
    """Load persisted node list sort settings with safe defaults."""
    cfg = dict(DEFAULT_NODE_SORT_CONFIG)
    row = c.execute("SELECT value FROM app_settings WHERE key='node_sort_config'").fetchone()
    if not row:
        return cfg
    try:
        raw = json.loads(row['value'])
    except ValueError:
        return cfg
    if not isinstance(raw, dict):
        return cfg
    if raw.get('mode') in ALLOWED_NODE_SORT_MODES:
        cfg['mode'] = str(raw['mode'])
    if raw.get('by') in ALLOWED_NODE_SORT_FIELDS:
        cfg['by'] = str(raw['by'])
    if raw.get('dir') in ALLOWED_NODE_SORT_DIRS:
        cfg['dir'] = str(raw['dir'])
    return cfg


def save_node_sort_config(c: sqlite3.Connection, cfg: dict[str, str]) -> None:
    """Persist validated node sort configuration to app_settings."""
    c.execute(
        "INSERT INTO app_settings(key,value) VALUES('node_sort_config',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (json.dumps(cfg, ensure_ascii=False, separators=(',', ':')),),
    )


def validate_node_sort_payload(
    body: dict[str, object],
    current: dict[str, str],
) -> tuple[dict[str, str], list[int] | None]:
    """Validate POST /api/admin/nodes/sort payload and return (config, optional_order)."""
    mode = body.get('mode', current['mode'])
    if not isinstance(mode, str) or mode not in ALLOWED_NODE_SORT_MODES:
        raise Problem(400, '排序模式仅支持 auto 或 manual')
    by = body.get('by', current['by'])
    if not isinstance(by, str) or by not in ALLOWED_NODE_SORT_FIELDS:
        raise Problem(400, '不支持的自动排序字段')
    direction = body.get('dir', current['dir'])
    if not isinstance(direction, str) or direction not in ALLOWED_NODE_SORT_DIRS:
        raise Problem(400, '排序方向仅支持 asc 或 desc')
    order: list[int] | None = None
    if 'order' in body and body['order'] is not None:
        raw_order = body['order']
        if not isinstance(raw_order, list) or len(raw_order) > 5000:
            raise Problem(400, 'order 必须为节点 ID 数组')
        seen: set[int] = set()
        cleaned: list[int] = []
        for item in raw_order:
            if type(item) is not int or item <= 0:
                raise Problem(400, 'order 中包含无效节点 ID')
            if item not in seen:
                seen.add(item)
                cleaned.append(item)
        order = cleaned
    return {'mode': mode, 'by': by, 'dir': direction}, order


def next_node_sort_order(c: sqlite3.Connection) -> int:
    """Return trailing sort_order for newly created nodes when manual order is active."""
    max_ord = int(c.execute('SELECT COALESCE(MAX(sort_order), 0) FROM nodes').fetchone()[0] or 0)
    return max_ord + 1 if max_ord > 0 else 0


def natural_sort_key(value: str) -> tuple[tuple[int, int | str], ...]:
    """Build a case-insensitive natural sort key supporting embedded integers."""
    parts = _NAT_TOKEN_RE.split((value or '').strip().lower())
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts if p)


def parse_price_monthly_cny(raw: str) -> float | None:
    """Estimate normalized monthly CNY price for sorting; returns None if unparseable."""
    s = (raw or '').strip()
    if not s:
        return None
    if re.fullmatch(r'(?:免费|free)', s, re.IGNORECASE):
        return 0.0
    m = _PRICE_PARSE_RE.match(s)
    if not m:
        return None
    cur_raw, num_raw, rest = m.group(1) or '¥', m.group(2), (m.group(3) or '').strip()
    try:
        amount = float(num_raw)
    except ValueError:
        return None
    rate = PRICE_CNY_RATES.get(cur_raw.upper(), PRICE_CNY_RATES.get(cur_raw, 1.0))
    months = infer_price_months(rest) if rest else None
    if months is None and re.search(r'(?:一次性|永久|买断|once|lifetime)', rest, re.IGNORECASE):
        months = 12
    return round((amount * rate) / (months or 1), 4)


def _node_row_status_rank(row: sqlite3.Row, now_ts: float) -> int:
    """Return status priority: online(0) < pending(1) < offline(2)."""
    seen = row['last_seen']
    if seen is None:
        return 1
    return 0 if (row['agent_hash'] and now_ts - seen < ONLINE_SECONDS) else 2


def _node_row_region_label(row: sqlite3.Row) -> str:
    """Return group/region label for group_region auto sorting."""
    grp = (row['group_name'] or '').strip()
    if grp:
        return grp
    loc = (row['location'] or '').strip()
    if loc:
        return loc
    if row['geo_json']:
        try:
            geo = json.loads(row['geo_json'])
            if isinstance(geo, dict):
                return str(geo.get('country') or geo.get('country_code') or '').strip()
        except ValueError:
            pass
    return ''


def sort_node_rows(
    rows: list[sqlite3.Row],
    cfg: dict[str, str],
    now_ts: float | None = None,
) -> list[sqlite3.Row]:
    """Sort node rows deterministically according to persisted auto/manual sort settings."""
    if len(rows) <= 1:
        return list(rows)
    mode = cfg.get('mode', 'auto')
    if mode == 'manual':
        return sorted(
            rows,
            key=lambda r: (
                int(r['sort_order']) if ('sort_order' in r.keys() and int(r['sort_order'] or 0) > 0) else 10**9,
                int(r['id']),
            ),
        )
    by = cfg.get('by', 'group_region')
    desc = cfg.get('dir', 'asc') == 'desc'
    now_val = time.time() if now_ts is None else now_ts
    # Base deterministic tie-breaker: natural name ascending, then node id ascending
    base = sorted(rows, key=lambda r: (natural_sort_key(r['name'] or ''), int(r['id'])))
    if by == 'name':
        return sorted(base, key=lambda r: natural_sort_key(r['name'] or ''), reverse=desc)
    if by == 'created':
        return sorted(base, key=lambda r: int(r['id']), reverse=desc)
    if by == 'status':
        return sorted(base, key=lambda r: _node_row_status_rank(r, now_val), reverse=desc)
    if by == 'group_region':
        valid: list[tuple[tuple[tuple[int, int | str], ...], sqlite3.Row]] = []
        missing: list[sqlite3.Row] = []
        for r in base:
            lbl = _node_row_region_label(r)
            if lbl:
                valid.append((natural_sort_key(lbl), r))
            else:
                missing.append(r)
        valid.sort(key=lambda pair: pair[0], reverse=desc)
        return [r for _, r in valid] + missing
    if by == 'price':
        valid_p: list[tuple[float, sqlite3.Row]] = []
        missing_p: list[sqlite3.Row] = []
        for r in base:
            val = parse_price_monthly_cny(r['price'] or '')
            if val is not None:
                valid_p.append((val, r))
            else:
                missing_p.append(r)
        valid_p.sort(key=lambda pair: pair[0], reverse=desc)
        return [r for _, r in valid_p] + missing_p
    if by == 'expires_at':
        valid_e: list[tuple[tuple[int, str], sqlite3.Row]] = []
        missing_e: list[sqlite3.Row] = []
        for r in base:
            exp = (r['expires_at'] or '').strip()
            if not exp:
                missing_e.append(r)
            elif exp == 'permanent':
                valid_e.append(((1, '9999-12-31'), r))
            else:
                valid_e.append(((0, exp), r))
        valid_e.sort(key=lambda pair: pair[0], reverse=desc)
        return [r for _, r in valid_e] + missing_e
    return base
