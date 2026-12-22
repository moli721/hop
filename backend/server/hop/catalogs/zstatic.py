"""Zstatic CDN public China 3-carrier (31 provinces) target catalog and sync."""
from __future__ import annotations

import json
import re
import ssl
import time
import urllib.error
import urllib.request

from hop.monitoring.observations import MAX_TARGETS, validate_target

ZSTATIC_API_URL = 'https://www.zstaticcdn.com/api/v1/DescribeAllNodes'
ZSTATIC_BUILTIN_UPDATED_AT = '2026-11-29T11:22:24Z'
ZSTATIC_MAX_BYTES = 524_288
ZSTATIC_HOST_RE = re.compile(
    r'^(?P<prefix>[a-z0-9-]+)-(?P<proto>v4|v6|dualstack)\.ip\.zstaticcdn\.com$'
)
CARRIER_MAP = {
    'telecom': ('电信', 'ct'),
    'unicom': ('联通', 'cu'),
    'mobile': ('移动', 'cm'),
}
MODE_SUFFIX = {
    'dualstack': 'dualstack',
    'ipv4': 'v4',
    'ipv6': 'v6',
}
DEFAULT_TRACE_PROVINCES = frozenset((
    '北京', '上海', '广东', '浙江', '江苏', '四川', '湖北', '山东', '福建', '河南',
    '河北', '湖南', '安徽', '江西', '广西', '云南', '陕西', '重庆', '辽宁', '吉林',
    '黑龙江', '山西', '贵州', '甘肃', '海南', '内蒙古', '宁夏', '青海', '新疆', '西藏', '天津',
))

# Official 31 mainland China provinces from https://www.zstaticcdn.com/api/v1/DescribeAllNodes
BUILTIN_PROVINCE_CODES: tuple[tuple[str, str], ...] = (
    ('北京', 'bj'),
    ('上海', 'sh'),
    ('广东', 'gd'),
    ('浙江', 'zj'),
    ('江苏', 'js'),
    ('四川', 'sc'),
    ('湖北', 'hb'),
    ('山东', 'sd'),
    ('福建', 'fj'),
    ('河南', 'ha'),
    ('河北', 'he'),
    ('湖南', 'hn'),
    ('安徽', 'ah'),
    ('江西', 'jx'),
    ('广西', 'gx'),
    ('云南', 'yn'),
    ('陕西', 'sn'),
    ('重庆', 'cq'),
    ('辽宁', 'ln'),
    ('吉林', 'jl'),
    ('黑龙江', 'hl'),
    ('山西', 'sx'),
    ('贵州', 'gz'),
    ('甘肃', 'gs'),
    ('海南', 'hi'),
    ('内蒙古', 'nm'),
    ('宁夏', 'nx'),
    ('青海', 'qh'),
    ('新疆', 'xj'),
    ('西藏', 'xz'),
    ('天津', 'tj'),
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _rewrite_zstatic_endpoint(endpoint: str, mode: str) -> tuple[str, int] | None:
    if not isinstance(endpoint, str):
        return None
    raw = endpoint.strip().lower()
    host, sep, port_str = raw.rpartition(':')
    if not sep:
        host, port = raw, 80
    else:
        if not port_str.isdigit():
            return None
        port = int(port_str)
    if not 1 <= port <= 65535:
        return None
    m = ZSTATIC_HOST_RE.fullmatch(host)
    if not m:
        return None
    suffix = MODE_SUFFIX[mode]
    return f"{m.group('prefix')}-{suffix}.ip.zstaticcdn.com", port


def builtin_zstatic_targets(mode: str = 'dualstack') -> list[dict]:
    """Return the 93 built-in Zstatic CDN province targets (31 provinces x 3 carriers)."""
    if mode not in MODE_SUFFIX:
        raise ValueError('协议模式仅支持 dualstack / ipv4 / ipv6')
    suffix = MODE_SUFFIX[mode]
    out: list[dict] = []
    for province, code in BUILTIN_PROVINCE_CODES:
        trace_flag = province in DEFAULT_TRACE_PROVINCES
        for _, (carrier_cn, carrier_code) in CARRIER_MAP.items():
            host = f'{code}-{carrier_code}-{suffix}.ip.zstaticcdn.com'
            out.append(validate_target({
                'name': f'{province}{carrier_cn}',
                'category': 'cn',
                'region': province,
                'carrier': carrier_cn,
                'host': host,
                'port': 80,
                'trace_enabled': trace_flag,
                'enabled': True,
            }))
    return out


def parse_zstatic_catalog(payload: dict, mode: str = 'dualstack') -> tuple[list[dict], str]:
    """Parse and strictly validate a DescribeAllNodes JSON document."""
    if mode not in MODE_SUFFIX:
        raise ValueError('协议模式仅支持 dualstack / ipv4 / ipv6')
    if not isinstance(payload, dict) or not isinstance(payload.get('ProvinceNodes'), list):
        raise ValueError('Zstatic CDN 目录格式无效')
    updated_at = payload.get('UpdatedAt')
    updated_str = updated_at.strip()[:64] if isinstance(updated_at, str) else ''
    seen: set[tuple[str, str]] = set()
    targets: list[dict] = []
    for entry in payload['ProvinceNodes']:
        if not isinstance(entry, dict):
            continue
        province = entry.get('province')
        carriers = entry.get('carriers')
        if not isinstance(province, str) or not province.strip() or not isinstance(carriers, dict):
            continue
        province = province.strip()
        if len(province) > 30:
            continue
        trace_flag = province in DEFAULT_TRACE_PROVINCES
        for key, (carrier_cn, _) in CARRIER_MAP.items():
            ep = carriers.get(key)
            if not ep:
                continue
            parsed = _rewrite_zstatic_endpoint(ep, mode)
            if not parsed:
                continue
            dedup_key = (province, carrier_cn)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            host, port = parsed
            targets.append(validate_target({
                'name': f'{province}{carrier_cn}',
                'category': 'cn',
                'region': province,
                'carrier': carrier_cn,
                'host': host,
                'port': port,
                'trace_enabled': trace_flag,
                'enabled': True,
            }))
    if not targets:
        raise ValueError('Zstatic CDN 未返回有效的省级三网节点')
    return targets, updated_str


def fetch_zstatic_catalog(mode: str = 'dualstack', timeout: float = 10.0) -> tuple[list[dict], str]:
    """Fetch and parse live official Zstatic CDN DescribeAllNodes over HTTPS."""
    opener = urllib.request.build_opener(
        _NoRedirect(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )
    req = urllib.request.Request(
        ZSTATIC_API_URL,
        headers={
            'Accept': 'application/json',
            'User-Agent': 'HopObservatory/1.4 (+https://www.zstaticcdn.com/)',
        },
        method='GET',
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(ZSTATIC_MAX_BYTES + 1)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise RuntimeError(f'无法连接 Zstatic CDN 目录接口：{exc}') from None
    if len(raw) > ZSTATIC_MAX_BYTES:
        raise ValueError('Zstatic CDN 响应体超出大小上限')
    try:
        payload = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ValueError('Zstatic CDN 返回了无效 JSON') from None
    return parse_zstatic_catalog(payload, mode=mode)


def sync_zstatic_targets(conn, targets: list[dict], now: int | None = None) -> dict:
    """Idempotently upsert Zstatic CDN province targets into observation_targets."""
    now = int(time.time()) if now is None else now
    existing_rows = conn.execute(
        "SELECT id,region,carrier,host,port,name FROM observation_targets WHERE category='cn' ORDER BY id"
    ).fetchall()
    existing_by_key: dict[tuple[str, str], dict] = {}
    for row in existing_rows:
        key = (row['region'], row['carrier'])
        # Prefer matching an existing zstaticcdn entry if multiple exist for same province/carrier.
        if key not in existing_by_key or str(row['host']).endswith('.ip.zstaticcdn.com'):
            existing_by_key[key] = dict(row)

    total_count = conn.execute('SELECT count(*) FROM observation_targets').fetchone()[0]
    created = 0
    updated = 0
    unchanged = 0
    for item in targets:
        key = (item['region'], item['carrier'])
        prev = existing_by_key.get(key)
        if prev is not None:
            if prev['host'] != item['host'] or prev['port'] != item['port'] or prev['name'] != item['name']:
                conn.execute(
                    'UPDATE observation_targets SET name=?,host=?,port=? WHERE id=?',
                    (item['name'], item['host'], item['port'], prev['id']),
                )
                updated += 1
            else:
                unchanged += 1
            continue
        if total_count >= MAX_TARGETS:
            raise ValueError(f'观测端点总数将超出上限（{MAX_TARGETS}）')
        conn.execute(
            'INSERT INTO observation_targets(name,category,region,carrier,host,port,peer_node_id,trace_enabled,enabled,created_at) '
            'VALUES(?,?,?,?,?,?,?,?,?,?)',
            (
                item['name'],
                item['category'],
                item['region'],
                item['carrier'],
                item['host'],
                item['port'],
                None,
                item['trace_enabled'],
                item['enabled'],
                now,
            ),
        )
        total_count += 1
        created += 1
    return {
        'total': len(targets),
        'created': created,
        'updated': updated,
        'unchanged': unchanged,
    }
