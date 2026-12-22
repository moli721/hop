"""Zstatic CDN public China 3-carrier (31 provinces) target catalog and sync."""
from __future__ import annotations

import json
import re
import urllib.request

from hop.catalogs.targets import sync_targets
from hop.monitoring.observations import MAX_TARGETS, validate_target

ZSTATIC_API_URL = 'https://www.zstaticcdn.com/api/v1/DescribeAllNodes'
ZSTATIC_BUILTIN_UPDATED_AT = '2026-11-29T11:22:24Z'
ZSTATIC_MAX_BYTES = 524_288
ZSTATIC_ENDPOINT_RE = re.compile(r'([a-z0-9-]+)-(?:v4|v6|dualstack)\.ip\.zstaticcdn\.com(?::(\d+))?')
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


def _host_suffix(mode: str) -> str:
    if mode not in MODE_SUFFIX:
        raise ValueError('协议模式仅支持 dualstack / ipv4 / ipv6')
    return f'-{MODE_SUFFIX[mode]}.ip.zstaticcdn.com'


def _province_target(province: str, carrier: str, host: str, port: int = 80) -> dict:
    return validate_target({
        'name': f'{province}{carrier}',
        'category': 'cn',
        'region': province,
        'carrier': carrier,
        'host': host,
        'port': port,
        'trace_enabled': any(province == known for known, _ in BUILTIN_PROVINCE_CODES),
    })


def builtin_zstatic_targets(mode: str = 'dualstack') -> list[dict]:
    """Return the 93 built-in Zstatic CDN province targets (31 provinces x 3 carriers)."""
    suffix = _host_suffix(mode)
    return [
        _province_target(province, carrier, f'{code}-{carrier_code}{suffix}')
        for province, code in BUILTIN_PROVINCE_CODES for carrier, carrier_code in CARRIER_MAP.values()
    ]


def parse_zstatic_catalog(payload: dict, mode: str = 'dualstack') -> tuple[list[dict], str]:
    """Parse and strictly validate a DescribeAllNodes JSON document."""
    suffix = _host_suffix(mode)
    if not isinstance(payload, dict) or not isinstance(payload.get('ProvinceNodes'), list):
        raise ValueError('Zstatic CDN 目录格式无效')
    targets: dict[tuple[str, str], dict] = {}
    for entry in payload['ProvinceNodes']:
        if not isinstance(entry, dict):
            continue
        province, carriers = entry.get('province'), entry.get('carriers')
        province = province.strip() if isinstance(province, str) else ''
        if not 1 <= len(province) <= 30 or not isinstance(carriers, dict):
            continue
        for key, (carrier, _) in CARRIER_MAP.items():
            endpoint = carriers.get(key)
            m = ZSTATIC_ENDPOINT_RE.fullmatch(endpoint.strip().lower()) if isinstance(endpoint, str) else None
            port = int(m[2] or 80) if m else 0
            if 1 <= port <= 65535 and (province, carrier) not in targets:
                targets[province, carrier] = _province_target(province, carrier, m[1] + suffix, port)
    if not targets:
        raise ValueError('Zstatic CDN 未返回有效的省级三网节点')
    updated_at = payload.get('UpdatedAt')
    return list(targets.values()), updated_at.strip()[:64] if isinstance(updated_at, str) else ''


def fetch_zstatic_catalog(mode: str = 'dualstack', timeout: float = 10.0) -> tuple[list[dict], str]:
    """Fetch and parse live official Zstatic CDN DescribeAllNodes over HTTPS."""
    opener = urllib.request.build_opener(_NoRedirect())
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
    except OSError as exc:
        raise RuntimeError(f'无法连接 Zstatic CDN 目录接口：{exc}') from None
    if len(raw) > ZSTATIC_MAX_BYTES:
        raise ValueError('Zstatic CDN 响应体超出大小上限')
    try:
        payload = json.loads(raw.decode('utf-8'))
    except (ValueError, RecursionError):
        raise ValueError('Zstatic CDN 返回了无效 JSON') from None
    return parse_zstatic_catalog(payload, mode=mode)


def sync_zstatic_targets(conn, targets: list[dict], now: int | None = None) -> dict:
    """Idempotently upsert Zstatic CDN province targets into observation_targets."""
    stored = {}
    for row in conn.execute("SELECT * FROM observation_targets WHERE category='cn' ORDER BY id"):
        key = (row['region'], row['carrier'])
        # Prefer matching an existing zstaticcdn entry if multiple exist for same province/carrier.
        if key not in stored or row['host'].endswith('.ip.zstaticcdn.com'):
            stored[key] = row
    return sync_targets(
        conn, targets, lambda t: stored.get((t['region'], t['carrier'])),
        f'观测端点总数将超出上限（{MAX_TARGETS}）', now,
    )
