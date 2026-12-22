"""Validation, sanitization and statistics for real network observations."""
from __future__ import annotations

import ipaddress
import json
import math
import re
import time
from bisect import bisect_right
from collections import defaultdict
from itertools import accumulate, chain, groupby, pairwise, takewhile
from operator import itemgetter

from hop.checks.bgp import public_address
from hop.monitoring.latency_rollup import FAMILIES, PEAK_HOURS, newest_samples, tiered_samples
from hop.monitoring.latency_settings import load_cn_latency_display

CATEGORIES = frozenset(('cn', 'intl', 'mesh', 'custom'))
CN_CARRIERS = frozenset(('电信', '联通', '移动', '教育网'))
INTL_GROUPS = frozenset(('AWS', '网站', 'CDN', 'Telegram', 'IDC', '运营商'))
PROTOCOLS = frozenset(('tcp', 'icmp'))
DIRECTIONS = frozenset(('return', 'outbound'))
MAX_TARGETS = 320
MAX_LATENCIES_PER_BATCH = 512
CUSTOM_INTERVAL_MIN = 5
CUSTOM_INTERVAL_MAX = 3600
PEAK_WINDOW_SECONDS = 7 * 86400
DAY_WINDOW_SECONDS = 86400
LIVE_WINDOW_SECONDS = 2 * 3600
RANGE_WINDOWS = {
    '1h': 3600,
    'live': LIVE_WINDOW_SECONDS,
    '4h': 4 * 3600,
    '6h': 6 * 3600,
    '24h': DAY_WINDOW_SECONDS,
    '7d': PEAK_WINDOW_SECONDS,
    '30d': 30 * 86400,
}
MAX_PROBES_PER_SAMPLE = 10
INLINE_PULSE_REGIONS = frozenset(('四川', '北京', '上海', '广东'))
PULSE_LIMIT = 32
PULSE_RAW_WINDOW_SECONDS = 7200

DOMAIN_RE = re.compile(r'^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$')
IPV4_INLINE_RE = re.compile(r'\b\d{1,3}(?:\.\d{1,3}){3}\b')
IPV6_INLINE_RE = re.compile(r'(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}')

ROUTE_ASN_NAMES = {
    4809: '中国电信 CN2', 23764: '电信 CTGNet', 4134: '中国电信 163', 4811: '上海电信', 4812: '上海电信',
    4813: '上海电信', 4816: '中国电信', 23650: '江苏电信', 23724: '北京电信',
    9929: '联通 9929', 10099: '联通国际 CUG', 4837: '中国联通 169', 4808: '北京联通', 17621: '上海联通',
    17622: '广州联通', 17623: '深圳联通', 17816: '广东联通',
    58807: '移动 CMIN2', 58453: '中国移动国际 CMI', 9808: '中国移动', 24400: '上海移动', 56040: '广东移动',
    56041: '浙江移动', 56046: '江苏移动', 56048: '北京移动',
    4538: '中国教育网',
    174: 'Cogent', 2914: 'NTT', 3356: 'Lumen', 1299: 'Arelion', 3491: 'PCCW', 6453: 'TATA', 3257: 'GTT',
    6939: 'Hurricane Electric', 13335: 'Cloudflare',
}
_TRANSIT_ASNS = {
    174: 'Cogent', 2914: 'NTT', 3356: 'Lumen', 1299: 'Arelion', 3491: 'PCCW', 6453: 'TATA', 3257: 'GTT',
    6939: 'HE', 4637: 'Telstra', 4766: 'KT', 132203: 'Tencent', 45102: 'Alibaba', 13335: 'Cloudflare',
}
_ASN_CARRIER = {
    asn: carrier for carrier, asns in {
        '电信': (4134, 4809, 23764, 4811, 4812, 4813, 4816, 23650, 23724),
        '联通': (4837, 9929, 10099, 4808, 9800, 17621, 17622, 17623, 17816, 135061),
        '移动': (9808, 58453, 58807, 24400, 56040, 56041, 56042, 56044, 56046, 56047, 56048),
        '教育网': (4538,),
    }.items() for asn in asns
}
# Best line first; a route that uses none of a carrier's better lines gets its ordinary label.
_BETTER_LINES = {
    '电信': ((23764, 'CTGGIA'), (4809, 'CN2 GIA')),
    '联通': ((9929, 'AS9929'), (10099, 'CUG')),
    '移动': ((58807, 'CMIN2'), (58453, 'CMI')),
    '教育网': (),
}
_ORDINARY_LINE = {'电信': '163', '联通': 'AS4837', '移动': 'CMNET', '教育网': 'CERNET'}


def _clean_text(value, limit: int, *, required: bool = False, field: str = '字段') -> str:
    if value is None:
        value = ''
    if not isinstance(value, str) or len(value) > limit or any(ord(ch) < 32 for ch in value):
        raise ValueError(f'{field} 格式错误，最多 {limit} 字符')
    out = value.strip()
    if required and not out:
        raise ValueError(f'{field} 必填')
    return out


def _choice(body: dict, key: str, default: str, limit: int, allowed: frozenset[str], field: str, error: str) -> str:
    value = _clean_text(body.get(key, default), limit, required=True, field=field).lower()
    if value not in allowed:
        raise ValueError(error)
    return value


def _port(value) -> int:
    if type(value) is not int or not 1 <= value <= 65535:
        raise ValueError('端口必须为 1–65535 的整数')
    return value


def _strip_ip(value: str) -> str:
    return ' '.join(IPV6_INLINE_RE.sub('', IPV4_INLINE_RE.sub('', value)).split())


def _host_literal_family(host: str | None) -> str | None:
    """Return 'ipv4' or 'ipv6' if host is an IP literal, else None for domains."""
    try:
        return f'ipv{ipaddress.ip_address(host).version}'
    except ValueError:
        return None


def validate_host(raw, *, allow_loopback: bool = False) -> str:
    host = _clean_text(raw, 253, required=True, field='目标主机')
    if host.startswith('[') and host.endswith(']'):
        host = host[1:-1]
    if _host_literal_family(host):
        ip = ipaddress.ip_address(host)
        if allow_loopback and ip.is_loopback:
            return str(ip)
        try:
            return str(public_address(str(ip)))
        except ValueError:
            raise ValueError('目标 IP 必须为公网单播地址，禁止填写内网或保留地址') from None
    lower = host.lower().rstrip('.')
    if allow_loopback and lower == 'localhost':
        return lower
    if lower == 'localhost' or lower.endswith(('.local', '.internal', '.localhost', '.home.arpa')):
        raise ValueError('禁止填写本地或内网域名')
    if not DOMAIN_RE.fullmatch(lower):
        raise ValueError('目标主机需为合法公网域名或公网 IP')
    return lower


def parse_target_spec(raw, protocol: str, default_port: int = 80, *, allow_loopback: bool = False) -> tuple[str, int]:
    """Parse 'host', 'host:port', '[ipv6]:port' or bare IPv6 into (validated_host, port)."""
    spec = _clean_text(raw, 280, required=True, field='探测目标')
    if '://' in spec or '/' in spec or any(ch.isspace() for ch in spec):
        raise ValueError('探测目标请填写纯 IP 或域名（可选 :端口），勿包含 http:// 或路径')
    host, port = spec, ''
    if spec.startswith('['):
        end = spec.find(']')
        if end < 2:
            raise ValueError('IPv6 目标格式错误，带端口请写为 [IPv6]:端口')
        host, port = spec[1:end], spec[end + 1:]
    elif spec.count(':') == 1:
        # Bare IPv6 has >= 2 colons; IPv4:port or domain:port has exactly 1 colon.
        host, port = spec[:spec.index(':')], spec[spec.index(':'):]
    if port and not (port[0] == ':' and port[1:].isdigit()):
        raise ValueError('端口必须为 1–65535 的整数')
    host = validate_host(host, allow_loopback=allow_loopback)
    if protocol == 'icmp':
        return host, 0
    return host, _port(int(port[1:]) if port else default_port)


def validate_target(body: dict, *, allow_loopback: bool = False) -> dict:
    category = _clean_text(body.get('category'), 16, required=True, field='端点类别')
    if category not in CATEGORIES:
        raise ValueError('端点类别仅支持 cn / intl / mesh / custom')
    target = {
        'name': _clean_text(body.get('name'), 80, required=True, field='端点名称'),
        'category': category,
        'region': '',
        'carrier': '',
        'peer_node_id': None,
        'trace_enabled': 0,
        'enabled': int(bool(body.get('enabled', True))),
        'protocol': 'tcp',
        'interval_sec': 60,
        'sort_order': 0,
        'node_ids': None,
    }
    if category == 'custom':
        protocol = _choice(
            {'protocol': body.get('protocol') or 'tcp'}, 'protocol', '', 16, PROTOCOLS, '探测方式', '探测方式仅支持 tcp / icmp',
        )
        raw_spec = body.get('target')
        if isinstance(raw_spec, str) and raw_spec.strip():
            host, port = parse_target_spec(raw_spec, protocol, allow_loopback=allow_loopback)
        else:
            host = validate_host(body.get('host'), allow_loopback=allow_loopback)
            port = 0 if protocol == 'icmp' else _port(body.get('port', 80))
        interval_sec = body.get('interval_sec', 60)
        if type(interval_sec) is not int or not CUSTOM_INTERVAL_MIN <= interval_sec <= CUSTOM_INTERVAL_MAX:
            raise ValueError(f'探测间隔必须为 {CUSTOM_INTERVAL_MIN}–{CUSTOM_INTERVAL_MAX} 秒的整数')
        sort_order = body.get('sort_order', 0)
        if type(sort_order) is not int or not -9999 <= sort_order <= 9999:
            raise ValueError('排序值必须为 -9999 至 9999 的整数')
        target.update(host=host, port=port, protocol=protocol, interval_sec=interval_sec, sort_order=sort_order)
        if 'node_ids' in body:
            node_ids = body['node_ids']
            if not isinstance(node_ids, list) or len(node_ids) > 256:
                raise ValueError('关联机器列表格式无效')
            if any(type(nid) is not int or nid < 1 for nid in node_ids):
                raise ValueError('关联机器 ID 无效')
            target['node_ids'] = list(dict.fromkeys(node_ids))
        return target

    required = category != 'mesh'
    target['region'] = _clean_text(body.get('region'), 60, required=required, field='地区/省份')
    target['carrier'] = _clean_text(body.get('carrier'), 40, required=required, field='运营商/分组')
    if category == 'cn' and target['carrier'] not in CN_CARRIERS:
        raise ValueError('国内端点运营商仅支持 电信 / 联通 / 移动 / 教育网')
    if category == 'intl' and target['carrier'] not in INTL_GROUPS:
        raise ValueError('国际端点分组仅支持 AWS / 网站 / CDN / Telegram / IDC / 运营商')
    target['host'] = validate_host(body.get('host'), allow_loopback=allow_loopback)
    target['port'] = _port(body.get('port', 443))
    if category == 'mesh':
        peer_node_id = body.get('peer_node_id')
        if type(peer_node_id) is not int or peer_node_id < 1:
            raise ValueError('节点互测端点必须绑定有效的目标节点')
        target['peer_node_id'] = peer_node_id
    if category == 'cn':
        target['trace_enabled'] = int(bool(body.get('trace_enabled', False)))
    return target


def _bounded_float(value, limit: float) -> float | None:
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= limit:
        raise ValueError('数值超出有效范围')
    return round(float(value), 3)


def _parse_asn(value) -> int | None:
    if isinstance(value, str):
        m = re.fullmatch(r'(?:AS)?(\d{1,10})', value.strip(), re.I)
        value = int(m.group(1)) if m else None
    return value if type(value) is int and 1 <= value <= 4294967294 else None


def infer_route_label(hops: list[dict]) -> str:
    """Name the line by the first Chinese carrier network entered, so that a 163 entry
    handed over to Unicom is not taken for 4837."""
    asns = [h['asn'] for h in hops if h.get('asn')]
    entry = next((i for i, asn in enumerate(asns) if asn in _ASN_CARRIER), None)
    if entry is None:
        return ''
    carrier = _ASN_CARRIER[asns[entry]]
    crossed = set(takewhile(lambda asn: _ASN_CARRIER.get(asn, carrier) == carrier, asns[entry:]))
    for asn, label in _BETTER_LINES[carrier]:
        if asn in crossed:
            return 'CN2 GT' if asn == 4809 and 4134 in crossed else label
    return _ORDINARY_LINE[carrier]


MAX_HOP_ROWS = 160
HOSTNAME_RE = re.compile(r'^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,118}[A-Za-z0-9])?$')


def _public_hop_ip(value) -> str:
    """Return a normalized global router IP, or '' for private/invalid addresses."""
    if not isinstance(value, str) or not value.strip() or len(value) > 64:
        return ''
    try:
        addr = ipaddress.ip_address(value.strip())
    except ValueError:
        return ''
    return str(addr) if addr.is_global else ''


def _soft_text(value, limit: int) -> str:
    """Lenient single-line text cleaner used for optional hop descriptors."""
    if not isinstance(value, str):
        return ''
    out = ''.join(ch for ch in value if ord(ch) >= 32)
    return ' '.join(out.split())[:limit]


def normalize_hops(raw_hops) -> list[dict]:
    if not isinstance(raw_hops, list) or not 1 <= len(raw_hops) <= MAX_HOP_ROWS:
        raise ValueError(f'回程逐跳列表需包含 1–{MAX_HOP_ROWS} 行')
    cleaned = []
    for idx, item in enumerate(raw_hops, 1):
        if not isinstance(item, dict):
            raise ValueError('逐跳记录格式错误')

        def label(limit: int, field: str, *keys: str) -> str:
            raw = next((item[k] for k in keys if item.get(k)), '')
            return _strip_ip(_clean_text(raw, limit, field=field)) if isinstance(raw, str) else ''

        def number(limit: float, *keys: str) -> float | None:
            return _bounded_float(next((item[k] for k in keys if k in item), None), limit)

        hop_no = item.get('hop', item.get('count', idx))
        if type(hop_no) is not int or not 1 <= hop_no <= 64:
            hop_no = idx
        asn = _parse_asn(item.get('asn', item.get('ASN')))
        country = item.get('country_code') or item.get('cc')
        country = country.strip().upper() if isinstance(country, str) else ''
        rec = {
            'hop': hop_no,
            'asn': asn,
            'org': label(100, '归属机构', 'org', 'as_org', 'owner') or ROUTE_ASN_NAMES.get(asn, ''),
            'country_code': country if len(country) == 2 and country.isalpha() else '',
            'location': label(80, '跳点位置', 'location', 'geo'),
            'loss_pct': number(100.0, 'loss_pct', 'Loss%', 'loss'),
            'last_ms': number(60000.0, 'last_ms', 'Last'),
            'avg_ms': number(60000.0, 'avg_ms', 'Avg'),
            'best_ms': number(60000.0, 'best_ms', 'Best'),
            'wrst_ms': number(60000.0, 'wrst_ms', 'Wrst'),
        }
        ip = _public_hop_ip(item.get('ip'))
        if ip:
            rec['ip'] = ip
            host = _soft_text(item.get('hostname'), 120)
            if HOSTNAME_RE.fullmatch(host) and host != ip:
                rec['hostname'] = host
        for key, limit in (('whois', 40), ('isp', 60)):
            if value := _strip_ip(_soft_text(item.get(key), limit)):
                rec[key] = value
        cleaned.append(rec)
    return cleaned


def normalize_trace_payload(body: dict, *, now: int | None = None) -> dict:
    now = int(time.time()) if now is None else now
    trace = {
        'direction': _choice(body, 'direction', 'return', 12, DIRECTIONS, '方向', '路由方向仅支持 return / outbound'),
        'protocol': _choice(body, 'protocol', 'tcp', 8, PROTOCOLS, '协议', '路由协议仅支持 tcp / icmp'),
        'family': _choice(body, 'family', 'ipv4', 8, FAMILIES, '地址族', '地址族仅支持 ipv4 / ipv6'),
    }
    raw_hops = body.get('hops')
    if raw_hops is None and isinstance(body.get('report'), dict):
        # Support direct `mtr -j` report JSON import.
        raw_hops = body['report'].get('hubs')
    hops = normalize_hops(raw_hops)
    label = _clean_text(body.get('route_label', ''), 40, field='线路标签')
    measured = body.get('measured_at', now)
    if type(measured) is not int or not 946684800 <= measured <= now + 300:
        measured = now
    return {**trace, 'route_label': label or infer_route_label(hops), 'measured_at': measured, 'hops': hops}


def validate_observation_batch(body: dict, valid_targets: dict[int, dict], now: int | None = None) -> tuple[list[dict], list[dict]]:
    now = int(time.time()) if now is None else now
    latencies_in = body.get('latencies') or []
    traces_in = body.get('traces') or []
    if not isinstance(latencies_in, list) or len(latencies_in) > MAX_LATENCIES_PER_BATCH:
        raise ValueError('延迟观测批次格式无效或超出上限')
    if not isinstance(traces_in, list) or len(traces_in) > 64:
        raise ValueError('路由观测批次格式无效或超出上限')
    latencies = []
    for item in latencies_in:
        if not isinstance(item, dict):
            raise ValueError('单条延迟观测格式错误')
        tid = item.get('target_id')
        if type(tid) is not int or tid not in valid_targets:
            continue
        family = item.get('family')
        status = item.get('status')
        if family not in FAMILIES or status not in ('ok', 'failed', 'unavailable'):
            raise ValueError('延迟观测地址族或状态无效')
        rtt = _bounded_float(item.get('rtt_ms'), 60000.0)
        if (status == 'ok') != (rtt is not None):
            raise ValueError('延迟状态与 RTT 不一致')
        measured = item.get('measured_at', now)
        if type(measured) is not int or abs(measured - now) > 600:
            measured = now
        sent = item.get('sent')
        if type(sent) is not int or not 1 <= sent <= MAX_PROBES_PER_SAMPLE:
            sent = 1
        lost = item.get('lost')
        if type(lost) is not int or not 0 <= lost <= sent:
            lost = 0 if status == 'ok' else sent
        if status == 'ok':
            lost = min(lost, sent - 1)
        elif status == 'failed':
            lost = sent
        else:
            sent = lost = 0
        latencies.append({
            'target_id': tid,
            'family': family,
            'status': status,
            'rtt_ms': rtt,
            'measured_at': measured,
            'sent': sent,
            'lost': lost,
        })
    traces = []
    for item in traces_in:
        if not isinstance(item, dict):
            raise ValueError('单条回程观测格式错误')
        tid = item.get('target_id')
        if type(tid) is not int or tid not in valid_targets:
            continue
        if valid_targets[tid].get('trace_enabled'):
            traces.append({**normalize_trace_payload(item, now=now), 'target_id': tid})
    return latencies, traces


def _quantiles(answered: list[tuple[float, int]], *ratios: float) -> list[float]:
    """Packet-weighted quantiles of sorted (rtt, answered packets) pairs."""
    upto = list(accumulate(packets for _, packets in answered))
    out = []
    for ratio in ratios:
        at = (upto[-1] - 1) * ratio
        low, high = (answered[bisect_right(upto, i)][0] for i in (math.floor(at), math.ceil(at)))
        out.append(round(low + (high - low) * (at - math.floor(at)), 2))
    return out


def _fail_rate(rows: list[tuple]) -> float | None:
    sent = sum(r[4] for r in rows)
    return round(sum(r[5] for r in rows) / sent * 100, 2) if sent else None


def compute_stats(rows: list[tuple]) -> dict:
    """Packet-level stats of one series of samples, matching Komari / LuminaPlus summarizePingRecords."""
    answered = [(r[6], r[4] - r[5]) for r in rows if r[6] is not None]
    stats = dict.fromkeys(('median_ms', 'avg_ms', 'p95_ms', 'jitter_ms', 'last_ms', 'min_ms', 'max_ms'))
    if answered:
        jumps = [abs(b[0] - a[0]) for a, b in pairwise(answered)]
        stats.update(
            avg_ms=round(sum(rtt * n for rtt, n in answered) / sum(n for _, n in answered), 2),
            jitter_ms=round(sum(jumps) / len(jumps), 2) if jumps else 0.0,
            last_ms=round(answered[-1][0], 2),
        )
        answered.sort()
        stats['median_ms'], stats['p95_ms'] = _quantiles(answered, 0.5, 0.95)
        stats.update(min_ms=round(answered[0][0], 2), max_ms=round(answered[-1][0], 2))
    return {
        **stats,
        'fail_rate': _fail_rate(rows),
        'ok_count': len(answered),
        'fail_count': len(rows) - len(answered),
        'sample_count': len(rows),
        'sent': sum(r[4] for r in rows),
        'lost': sum(r[5] for r in rows),
        'last_at': max((r[3] for r in rows), default=None),
    }


def _summary(rows: list[tuple]) -> dict:
    answered = sorted((r[6], r[4] - r[5]) for r in rows if r[6] is not None)
    return {
        'median_ms': _quantiles(answered, 0.5)[0] if answered else None,
        'fail_rate': _fail_rate(rows),
        'samples': sum(r[7] for r in rows),
    }


def _last_answer(rows: list[tuple]) -> float | None:
    return next((round(r[6], 2) for r in reversed(rows) if r[6] is not None), None)


def _spark(rows: list[tuple], limit: int = 24) -> list[float]:
    """Average RTT over the last day for the small chart on a card: hourly, or per 5 minutes on a new machine."""
    for step in (3600, 300):
        slots = defaultdict(lambda: [0.0, 0])
        for _, _, _, at, sent, lost, rtt, _ in rows:
            if rtt is not None:
                slot = slots[at // step]
                slot[0] += rtt * (sent - lost)
                slot[1] += sent - lost
        if len(slots) >= 4:
            break
    if len(slots) < 2:
        return []
    keys = sorted(slots)
    if len(keys) > limit:
        keys = [keys[round(i * (len(keys) - 1) / (limit - 1))] for i in range(limit)]
    return [round(slots[k][0] / slots[k][1], 1) for k in keys]


def infer_custom_target_family(
    host: str | None, name: str | None = '', *, has_v4: bool = False, has_v6: bool = False,
) -> str:
    literal = _host_literal_family(host)
    if literal:
        return literal
    if has_v4 != has_v6:
        return 'ipv6' if has_v6 else 'ipv4'
    marker = r'(?i)(?:^|[-_.\s]|(?<=[\u4e00-\u9fff]))(?:ipv6|v6)(?:$|[-_.\s])'
    return 'ipv6' if re.search(marker, f"{host or ''} {name or ''}") else 'ipv4'


def custom_carrier_rank(name: str | None) -> int:
    for rank, carrier in enumerate(('电信', '联通', '移动')):
        if carrier in (name or ''):
            return rank
    return 3


def custom_target_sort_key(
    sort_order: int | None, family: str, name: str | None, target_id: int,
) -> tuple[int, int, int, int]:
    return (int(sort_order or 0), int(family == 'ipv6'), custom_carrier_rank(name), int(target_id))


def _custom_item_key(item: dict) -> tuple[int, int, int, int]:
    return custom_target_sort_key(item['sort_order'], item['family'], item['name'], item['target_id'])


def _custom_series(samples: dict, node_id: int, target) -> tuple[str, list[tuple]]:
    """The address family a custom target is shown with, and its samples: an IP literal's own family,
    else the first one that answered, else the first one that was tried."""
    series = {family: samples.get((node_id, target['id'], family), []) for family in ('ipv4', 'ipv6')}
    family = _host_literal_family(target['host'])
    if not family:
        answered = (f for f, rows in series.items() if any(r[6] is not None for r in rows))
        tried = (f for f, rows in series.items() if rows)
        family = next(chain(answered, tried), None) or infer_custom_target_family(target['host'], target['name'])
    return family, series[family]


def _pulses(conn, node_id: int, target_ids: list[int], family: str, now: int) -> list[list]:
    """The most recent raw samples as [rtt_ms or None, loss in percent] bars, oldest first."""
    since = (now - PULSE_RAW_WINDOW_SECONDS) // 60 * 60
    rows = [r for tid in target_ids for r in newest_samples(conn, node_id, tid, family, since, PULSE_LIMIT)]
    rows.sort(key=itemgetter(3))
    return [
        [None, 100] if rtt is None else [round(rtt, 1), round(lost * 100 / sent)]
        for *_, sent, lost, rtt, _ in rows[-PULSE_LIMIT:]
    ]


def build_region_pulses(
    conn, published_ids: list[int], region: str, family: str = 'ipv4', now: int | None = None,
) -> dict[str, dict[str, list[list]]]:
    """The pulse bars of one mainland province for all published machines."""
    now = int(time.time()) if now is None else now
    carriers = defaultdict(list)
    for t in conn.execute(
        "SELECT id,carrier FROM observation_targets WHERE enabled=1 AND category='cn' AND region=?", (region,),
    ):
        carriers[t['carrier']].append(t['id'])
    out = {}
    for nid in published_ids:
        bars = {carrier: _pulses(conn, nid, tids, family, now) for carrier, tids in carriers.items()}
        if any(bars.values()):
            out[str(nid)] = {carrier: pulses for carrier, pulses in bars.items() if pulses}
    return out


def _last_day(conn, node_ids, target_ids, now: int) -> dict:
    since = now - DAY_WINDOW_SECONDS
    return tiered_samples(conn, '1h', since, node_ids, target_ids, only=f'measured_at>={since}')


def _evening_peaks(conn, node_ids, target_ids, now: int, families=FAMILIES) -> dict:
    return tiered_samples(conn, '1h', now - PEAK_WINDOW_SECONDS, node_ids, target_ids, families, PEAK_HOURS)


def _join(samples: dict, places: dict[int, tuple]) -> dict[tuple, list[tuple]]:
    """Put the series of all targets of one place together as (node, *place, family), oldest sample first."""
    joined = defaultdict(list)
    for (nid, tid, family), rows in samples.items():
        if tid in places:
            joined[(nid, *places[tid], family)] += rows
    for rows in joined.values():
        rows.sort(key=itemgetter(3))
    return joined


def build_network_summaries(conn, published_ids: list[int], now: int | None = None) -> dict[int, dict]:
    """What the pages show per machine: mainland, international and custom latency."""
    now = int(time.time()) if now is None else now
    targets = {
        r['id']: r for r in conn.execute(
            'SELECT id,name,category,region,carrier,host,protocol,sort_order,interval_sec '
            "FROM observation_targets WHERE enabled=1 AND category IN ('cn','intl','custom')"
        )
    }
    if not published_ids or not targets:
        return {}
    cn = {tid: (t['region'], t['carrier']) for tid, t in targets.items() if t['category'] == 'cn'}
    intl = {tid: (t['region'] or t['name'],) for tid, t in targets.items() if t['category'] == 'intl'}
    marks = ','.join('?' * len(published_ids))
    labels = {
        tuple(r)[:4]: r['route_label'] for r in conn.execute(
            'SELECT r.node_id,t.region,t.carrier,r.family,r.route_label '
            'FROM route_traces r JOIN observation_targets t ON t.id=r.target_id '
            f"WHERE r.node_id IN ({marks}) AND r.direction='return' AND r.route_label!='' "
            "AND t.enabled=1 AND t.category='cn' ORDER BY r.measured_at",
            published_ids,
        )
    }
    day = _last_day(conn, published_ids, targets, now)
    cn_day = _join(day, cn)
    cn_peak = _join(_evening_peaks(conn, published_ids, cn, now), cn)
    shown = load_cn_latency_display(conn)['items']
    pulse_regions = INLINE_PULSE_REGIONS | {region for region, carrier in cn.values() if region + carrier in shown}

    result: dict[int, dict] = {}

    def box(nid: int) -> dict:
        return result.setdefault(nid, {'cn': {}, 'intl': {}, 'custom': []})

    for key in cn_day.keys() | cn_peak.keys() | labels.keys():
        nid, region, carrier, family = key
        rows = cn_day.get(key, [])
        entry = {
            'all': _summary(rows),
            'peak': _summary(cn_peak.get(key, [])),
            'route_label': labels.get(key, ''),
        }
        if rows:
            entry['all']['last_at'] = rows[-1][3]
        if (last_ms := _last_answer(rows)) is not None:
            entry['all']['last_ms'] = last_ms
        if spark := _spark(rows):
            entry['spark'] = spark
        if region in pulse_regions:
            tids = [tid for tid, place in cn.items() if place == (region, carrier)]
            if pulses := _pulses(conn, nid, tids, family, now):
                entry['pulses'] = pulses
        box(nid)['cn'].setdefault(region, {}).setdefault(carrier, {})[family] = entry
    for (nid, region, family), rows in _join(day, intl).items():
        box(nid)['intl'].setdefault(region, {})[family] = _summary(rows)
    for nid, tid in conn.execute(
        f'SELECT node_id,target_id FROM target_nodes WHERE node_id IN ({marks})', published_ids,
    ).fetchall():
        t = targets.get(tid)
        if not t or t['category'] != 'custom':
            continue
        family, rows = _custom_series(day, nid, t)
        item = {
            'target_id': tid,
            'name': t['name'],
            'protocol': t['protocol'] or 'tcp',
            'family': family,
            'last_ms': _last_answer(rows),
            **_summary(rows),
            'last_at': rows[-1][3] if rows else None,
            'sort_order': t['sort_order'],
            'interval_sec': t['interval_sec'] or 60,
        }
        if spark := _spark(rows):
            item['spark'] = spark
        if pulses := _pulses(conn, nid, [tid], family, now):
            item['pulses'] = pulses
        box(nid)['custom'].append(item)
    for node in result.values():
        node['custom'].sort(key=_custom_item_key)
    return result


def build_network_matrix(conn, published_ids: list[int], summaries: dict[int, dict], now: int | None = None) -> dict:
    """Latency from each mainland province to each machine (from the summaries), and between machines."""
    now = int(time.time()) if now is None else now
    origin_to_node, node_to_node = {}, {}

    def cell(day: dict, peak: dict, last_at: int | None) -> dict | None:
        if day['median_ms'] is None and peak['median_ms'] is None:
            return None
        return {'rtt_ms': day['median_ms'], 'peak_ms': peak['median_ms'], 'fail_rate': day['fail_rate'], 'last_at': last_at}

    for nid, node in summaries.items():
        for region, carriers in node['cn'].items():
            for carrier, families in carriers.items():
                for family, entry in families.items():
                    if value := cell(entry['all'], entry['peak'], entry['all'].get('last_at')):
                        row = origin_to_node.setdefault(region, {}).setdefault(carrier, {})
                        row.setdefault(str(nid), {})[family] = value
    peers = {
        r['id']: (r['peer_node_id'],) for r in conn.execute(
            "SELECT id,peer_node_id FROM observation_targets WHERE enabled=1 AND category='mesh'"
        ) if r['peer_node_id'] in published_ids
    }
    if peers:
        day = _join(_last_day(conn, published_ids, peers, now), peers)
        peak = _join(_evening_peaks(conn, published_ids, peers, now), peers)
        for key in day.keys() | peak.keys():
            src, dst, family = key
            rows = day.get(key, [])
            value = cell(_summary(rows), _summary(peak.get(key, [])), rows[-1][3] if rows else None)
            if value and src != dst:
                node_to_node.setdefault(f'{src}->{dst}', {})[family] = value
    return {'origin_to_node': origin_to_node, 'node_to_node': node_to_node, 'generated_at': now}


def _chart_points(rows: list[tuple], window_seconds: int, packed: bool) -> list:
    """Full resolution up to 750 points (covers 1h at 5s high-freq or 6h at 1m); bucket larger sets evenly
    across the window. Packed points are [at, rtt_ms or None, sent, lost], ~4x smaller than dicts."""
    points = [r[3:7] for r in rows]
    if len(points) > 750:
        if window_seconds <= 6 * 3600:
            step = max(5, math.ceil(window_seconds / 3000) * 5)
        elif window_seconds <= 86400:
            step = 300
        elif window_seconds <= 7 * 86400:
            step = 1800
        else:
            step = 3600
        groups = [list(group) for _, group in groupby(points, lambda p: p[0] // step)]
        points = []
        for group in groups:
            sent, lost = sum(p[1] for p in group), sum(p[2] for p in group)
            weighted = sum(p[3] * (p[1] - p[2]) for p in group if p[3] is not None)
            points.append((group[-1][0], sent, lost, weighted / (sent - lost) if sent > lost else None))
    points = [(at, sent, lost, None if rtt is None else round(rtt, 2)) for at, sent, lost, rtt in points]
    if packed:
        return [[at, None if rtt is None else round(rtt, 1), sent, lost] for at, sent, lost, rtt in points]
    return [{
        'at': at, 'status': 'failed' if rtt is None else 'ok', 'rtt_ms': rtt,
        'sent': sent, 'lost': lost, 'loss': round(lost / sent * 100, 2),
    } for at, sent, lost, rtt in points]


def _chart_tier(window_seconds: int) -> str:
    """Use raw samples through 6h, five-minute buckets through 7d, then hourly buckets."""
    if window_seconds <= 6 * 3600:
        return 'raw'
    return '5m' if window_seconds <= 7 * 86400 else '1h'


def build_compare_latency(conn, node_ids: list[int], region: str, range_name: str, family: str,
                          now: int | None = None) -> dict:
    """Return only the selected province's public chart data for published nodes."""
    now = int(time.time()) if now is None else now
    window = RANGE_WINDOWS.get(range_name, DAY_WINDOW_SECONDS)
    targets = conn.execute(
        "SELECT id,name,region,carrier FROM observation_targets "
        "WHERE enabled=1 AND category='cn' AND region=? ORDER BY id", (region,),
    ).fetchall()
    samples = tiered_samples(conn, _chart_tier(window), now - window, node_ids, [t['id'] for t in targets], (family,))
    nodes = {}
    for nid in node_ids:
        nodes[str(nid)] = per_node = []
        for t in targets:
            rows = samples.get((nid, t['id'], family), [])
            per_node.append({
                'target_id': t['id'], 'name': t['name'], 'region': t['region'], 'carrier': t['carrier'],
                'stats': compute_stats(rows),
                'points': _chart_points(rows, window, packed=True),
            })
    return {
        'range': range_name, 'family': family, 'region': region, 'now': now,
        'window_seconds': window, 'point_format': 'v2', 'nodes': nodes,
    }


def build_node_latency_detail(conn, node_id: int, range_name: str, family: str, now: int | None = None,
                              scope: str = 'all', compact: bool = False, include_points: bool = True) -> dict:
    now = int(time.time()) if now is None else now
    window = RANGE_WINDOWS.get(range_name, DAY_WINDOW_SECONDS)
    detail = {
        'range': range_name,
        'family': family,
        'now': now,
        'window_seconds': window,
        'scope': scope,
        'point_format': 'v2' if compact else 'v1',
        'cn_targets': [],
        'province_map': {},
        'intl_groups': {},
    }

    def read(targets, families) -> dict:
        return tiered_samples(conn, _chart_tier(window), now - window, [node_id], [t['id'] for t in targets], families)

    def chart(rows: list[tuple]) -> list:
        return _chart_points(rows, window, compact) if include_points else []

    if scope == 'custom':
        targets = conn.execute(
            'SELECT t.id,t.name,t.host,t.protocol,t.interval_sec,t.sort_order '
            'FROM observation_targets t JOIN target_nodes tn ON tn.target_id=t.id '
            "WHERE tn.node_id=? AND t.enabled=1 AND t.category='custom'",
            (node_id,),
        ).fetchall()
        samples = read(targets, FAMILIES)
        detail['custom_targets'] = items = []
        for t in targets:
            shown_family, rows = _custom_series(samples, node_id, t)
            items.append({
                'target_id': t['id'],
                'name': t['name'],
                'protocol': t['protocol'] or 'tcp',
                'interval_sec': t['interval_sec'] or 60,
                'sort_order': t['sort_order'] or 0,
                'family': shown_family,
                'stats': compute_stats(rows),
                'points': chart(rows),
            })
        items.sort(key=_custom_item_key)
        return detail

    targets = [t for t in conn.execute(
        "SELECT id,name,category,region,carrier,host FROM observation_targets "
        "WHERE enabled=1 AND category IN ('cn','intl') ORDER BY id"
    ) if scope not in ('cn', 'intl') or t['category'] == scope]
    samples = read(targets, (family,))
    peaks = _evening_peaks(conn, [node_id], [t['id'] for t in targets if t['category'] == 'cn'], now, (family,))
    provinces: dict[str, dict[str, dict]] = defaultdict(dict)
    for t in targets:
        rows = samples.get((node_id, t['id'], family), [])
        item = {'target_id': t['id'], 'name': t['name'], 'region': t['region'], 'stats': compute_stats(rows)}
        if t['category'] == 'intl':
            from hop.catalogs.intl import intl_target_meta
            meta = intl_target_meta(t['host'], t['region'])
            points = chart(rows[-150:])
            detail['intl_groups'].setdefault(t['carrier'] or 'AWS', []).append({
                **item,
                'continent': meta['continent'] or t['region'],
                'country': meta['country'],
                'region_code': meta['region_code'],
                'group': t['carrier'],
                'recent': points[-10:],
                'points': points,
            })
            continue
        stats, peak_stats = item['stats'], compute_stats(peaks.get((node_id, t['id'], family), []))
        detail['cn_targets'].append({
            **item, 'carrier': t['carrier'], 'peak_stats': peak_stats, 'points': chart(rows),
        })
        if stats['sample_count'] or peak_stats['median_ms'] is not None:
            carriers = provinces[t['region']]
            if t['carrier'] not in carriers or stats['sample_count'] > carriers[t['carrier']]['sample_count']:
                carriers[t['carrier']] = {
                    'median_ms': stats['median_ms'],
                    'fail_rate': stats['fail_rate'],
                    'sample_count': stats['sample_count'],
                    'peak_median_ms': peak_stats['median_ms'],
                    'peak_fail_rate': peak_stats['fail_rate'],
                }
    # Compute overall ("综合" = fastest measured carrier median, matching PickMyVPS docs)
    for region, carriers in provinces.items():
        overall = {
            key: min((c[key] for c in carriers.values() if c[key] is not None), default=None)
            for key in ('median_ms', 'peak_median_ms')
        }
        detail['province_map'][region] = {'综合': overall, **carriers}
    return detail


def _primary_transit(hops) -> str:
    return next((_TRANSIT_ASNS[h['asn']] for h in hops if h.get('asn') in _TRANSIT_ASNS), '')


def _record_route_change(conn, node_id: int, target_id: int, at: int, change: dict) -> dict | None:
    """Log one label change; a change back to the previous label closes the open one instead."""
    if not change['old_label'] or not change['new_label'] or change['old_label'] == change['new_label']:
        return None
    row = {**change, 'node_id': node_id, 'target_id': target_id, 'at': at}
    last = conn.execute(
        'SELECT id,old_label FROM route_changes WHERE node_id=:node_id AND target_id=:target_id AND direction=:direction '
        'AND protocol=:protocol AND family=:family AND scope=:scope AND recovered_at IS NULL ORDER BY id DESC LIMIT 1',
        row,
    ).fetchone()
    if last and last['old_label'] == change['new_label']:
        conn.execute('UPDATE route_changes SET recovered_at=? WHERE id=?', (at, last['id']))
        return {**change, 'recovered': True}
    conn.execute(
        'INSERT INTO route_changes(node_id,target_id,direction,region,carrier,protocol,family,scope,old_label,new_label,changed_at) '
        'VALUES(:node_id,:target_id,:direction,:region,:carrier,:protocol,:family,:scope,:old_label,:new_label,:at)',
        row,
    )
    conn.execute(
        'DELETE FROM route_changes WHERE node_id=? AND id NOT IN ('
        'SELECT id FROM route_changes WHERE node_id=? ORDER BY id DESC LIMIT 120)',
        (node_id, node_id),
    )
    return {**change, 'recovered': False}


def _load_hops(raw: str) -> list:
    try:
        hops = json.loads(raw)
    except ValueError:
        return []
    return hops if isinstance(hops, list) else []


def record_route_trace(conn, node_id: int, target: dict, tr: dict) -> list[dict[str, object]]:
    """Upsert a route trace, log carrier/transit changes, and return detected change events."""
    path = (node_id, target['id'], tr['direction'], tr['protocol'], tr['family'])
    prev = conn.execute(
        'SELECT route_label, hops_json FROM route_traces '
        'WHERE node_id=? AND target_id=? AND direction=? AND protocol=? AND family=?',
        path,
    ).fetchone()
    events = []
    if prev is not None:
        for scope, old_label, new_label in (
            ('cn', prev['route_label'], tr['route_label']),
            ('transit', _primary_transit(_load_hops(prev['hops_json'])), _primary_transit(tr['hops'])),
        ):
            event = _record_route_change(conn, node_id, target['id'], tr['measured_at'], {
                'direction': tr['direction'],
                'region': target['region'],
                'carrier': target['carrier'],
                'protocol': tr['protocol'],
                'family': tr['family'],
                'scope': scope,
                'old_label': old_label,
                'new_label': new_label,
            })
            if event:
                events.append(event)
    conn.execute(
        'INSERT INTO route_traces(node_id,target_id,direction,protocol,family,measured_at,route_label,hops_json) '
        'VALUES(?,?,?,?,?,?,?,?) '
        'ON CONFLICT(node_id,target_id,direction,protocol,family) DO UPDATE SET '
        'measured_at=excluded.measured_at,route_label=excluded.route_label,hops_json=excluded.hops_json',
        (*path, tr['measured_at'], tr['route_label'], json.dumps(tr['hops'], ensure_ascii=False, allow_nan=False)),
    )
    return events


def build_node_routes(conn, node_id: int) -> list[dict]:
    rows = conn.execute(
        'SELECT r.target_id,t.name AS target_name,t.region,t.carrier,t.port,r.direction,r.protocol,r.family,'
        'r.measured_at,r.route_label,r.hops_json '
        'FROM route_traces r JOIN observation_targets t ON t.id=r.target_id '
        'WHERE r.node_id=? ORDER BY r.direction,t.region,t.carrier,r.protocol,r.family',
        (node_id,),
    ).fetchall()
    routes = [dict(r) for r in rows]
    for route in routes:
        route['hops'] = _load_hops(route.pop('hops_json'))
    return routes


def build_node_route_changes(conn, node_id: int, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        'SELECT id,direction,region,carrier,protocol,family,scope,old_label,new_label,changed_at,recovered_at '
        'FROM route_changes WHERE node_id=? ORDER BY changed_at DESC, id DESC LIMIT ?',
        (node_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]
