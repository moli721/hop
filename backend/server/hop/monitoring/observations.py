"""Validation, sanitization and statistics for real network observations."""
from __future__ import annotations

import ipaddress
import json
import math
import re
import time
from collections import defaultdict
from operator import itemgetter

from hop.checks.bgp import public_address
from hop.monitoring.latency_rollup import stream_summary_rows, tiered_rows

CATEGORIES = frozenset(('cn', 'intl', 'mesh', 'custom'))
CN_CARRIERS = frozenset(('电信', '联通', '移动', '教育网'))
INTL_GROUPS = frozenset(('AWS', '网站', 'CDN', 'Telegram', 'IDC', '运营商'))
FAMILIES = frozenset(('ipv4', 'ipv6'))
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
MESH_FRESH_SECONDS = 3600
# TCP initial SYN RTO (RFC 6298). Slower connects only succeeded via retransmission.
RETRANSMIT_MS = 1000.0
MAX_PROBES_PER_SAMPLE = 10
INLINE_PULSE_REGIONS = frozenset(('四川', '北京', '上海', '广东'))
PULSE_LIMIT = 32
PULSE_RAW_WINDOW_SECONDS = 7200

DOMAIN_RE = re.compile(r'^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$')
IPV4_INLINE_RE = re.compile(r'\b\d{1,3}(?:\.\d{1,3}){3}\b')
IPV6_INLINE_RE = re.compile(r'(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}')

KNOWN_ROUTE_ASNS = {
    4809: ('CN2 GIA', '中国电信 CN2'),
    23764: ('CTGNet', '电信 CTGNet'),
    9929: ('AS9929', '联通 9929'),
    10099: ('CUG', '联通国际 CUG'),
    4837: ('AS4837', '中国联通 169'),
    58807: ('CMIN2', '移动 CMIN2'),
    58453: ('CMI', '中国移动国际 CMI'),
    4134: ('163', '中国电信 163'),
    9808: ('CMNET', '中国移动'),
    4538: ('CERNET', '中国教育网'),
    4812: ('163', '上海电信'),
    4811: ('163', '上海电信'),
    4813: ('163', '上海电信'),
    4816: ('163', '中国电信'),
    23650: ('163', '江苏电信'),
    23724: ('163', '北京电信'),
    4808: ('AS4837', '北京联通'),
    17621: ('AS4837', '上海联通'),
    17622: ('AS4837', '广州联通'),
    17623: ('AS4837', '深圳联通'),
    17816: ('AS4837', '广东联通'),
    24400: ('CMNET', '上海移动'),
    56040: ('CMNET', '广东移动'),
    56041: ('CMNET', '浙江移动'),
    56046: ('CMNET', '江苏移动'),
    56048: ('CMNET', '北京移动'),
    174: ('Cogent', 'Cogent'),
    2914: ('NTT', 'NTT'),
    3356: ('Lumen', 'Lumen'),
    1299: ('Arelion', 'Arelion'),
    3491: ('PCCW', 'PCCW'),
    6453: ('TATA', 'TATA'),
    3257: ('GTT', 'GTT'),
    6939: ('HE', 'Hurricane Electric'),
    13335: ('Cloudflare', 'Cloudflare'),
}

_CN_CARRIER_FAMILIES = {
    4134: '电信', 4809: '电信', 23764: '电信', 4811: '电信', 4812: '电信', 4813: '电信',
    4816: '电信', 23650: '电信', 23724: '电信',
    4837: '联通', 9929: '联通', 10099: '联通', 4808: '联通', 9800: '联通',
    17621: '联通', 17622: '联通', 17623: '联通', 17816: '联通', 135061: '联通',
    9808: '移动', 58453: '移动', 58807: '移动', 24400: '移动', 56040: '移动',
    56041: '移动', 56042: '移动', 56044: '移动', 56046: '移动', 56047: '移动', 56048: '移动',
    4538: '教育网',
}


def _clean_text(value, limit: int, *, required: bool = False, field: str = '字段') -> str:
    if value is None:
        value = ''
    if not isinstance(value, str) or len(value) > limit or any(ord(ch) < 32 for ch in value):
        raise ValueError(f'{field} 格式错误，最多 {limit} 字符')
    out = value.strip()
    if required and not out:
        raise ValueError(f'{field} 必填')
    return out


def _strip_ip(value: str) -> str:
    cleaned = IPV4_INLINE_RE.sub('', value)
    cleaned = IPV6_INLINE_RE.sub('', cleaned)
    return ' '.join(cleaned.split())


def validate_host(raw, *, allow_loopback: bool = False) -> str:
    host = _clean_text(raw, 253, required=True, field='目标主机')
    if host.startswith('[') and host.endswith(']'):
        host = host[1:-1]
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if allow_loopback and ip.is_loopback:
            return str(ip)
        try:
            return str(public_address(str(ip)))
        except ValueError:
            raise ValueError('目标 IP 必须为公网单播地址，禁止填写内网或保留地址') from None
    lower = host.lower().rstrip('.')
    if allow_loopback and lower == 'localhost':
        return lower
    if lower in ('localhost',) or lower.endswith(('.local', '.internal', '.localhost', '.home.arpa')):
        raise ValueError('禁止填写本地或内网域名')
    if not DOMAIN_RE.fullmatch(lower):
        raise ValueError('目标主机需为合法公网域名或公网 IP')
    return lower


def parse_target_spec(raw, protocol: str, default_port: int = 80, *, allow_loopback: bool = False) -> tuple[str, int]:
    """Parse 'host', 'host:port', '[ipv6]:port' or bare IPv6 into (validated_host, port)."""
    spec = _clean_text(raw, 280, required=True, field='探测目标')
    if '://' in spec or '/' in spec or any(ch.isspace() for ch in spec):
        raise ValueError('探测目标请填写纯 IP 或域名（可选 :端口），勿包含 http:// 或路径')
    host_part = spec
    port_val: int | None = None
    if spec.startswith('['):
        end = spec.find(']')
        if end < 2:
            raise ValueError('IPv6 目标格式错误，带端口请写为 [IPv6]:端口')
        host_part = spec[1:end]
        rest = spec[end + 1:]
        if rest:
            if not rest.startswith(':') or not rest[1:].isdigit():
                raise ValueError('端口必须为 1–65535 的整数')
            port_val = int(rest[1:])
    else:
        # Bare IPv6 has >= 2 colons; IPv4:port or domain:port has exactly 1 colon.
        if spec.count(':') == 1:
            left, right = spec.rsplit(':', 1)
            if not right.isdigit():
                raise ValueError('端口必须为 1–65535 的整数')
            host_part = left
            port_val = int(right)
    host = validate_host(host_part, allow_loopback=allow_loopback)
    if protocol == 'icmp':
        return host, 0
    port = default_port if port_val is None else port_val
    if not 1 <= port <= 65535:
        raise ValueError('端口必须为 1–65535 的整数')
    return host, port


def validate_target(body: dict, *, allow_loopback: bool = False) -> dict:
    category = _clean_text(body.get('category'), 16, required=True, field='端点类别')
    if category not in CATEGORIES:
        raise ValueError('端点类别仅支持 cn / intl / mesh / custom')
    name = _clean_text(body.get('name'), 80, required=True, field='端点名称')
    if category == 'custom':
        protocol = _clean_text(body.get('protocol') or 'tcp', 16, required=True, field='探测方式').lower()
        if protocol not in PROTOCOLS:
            raise ValueError('探测方式仅支持 tcp / icmp')
        raw_spec = body.get('target')
        if isinstance(raw_spec, str) and raw_spec.strip():
            host, port = parse_target_spec(raw_spec, protocol, default_port=80, allow_loopback=allow_loopback)
        else:
            host = validate_host(body.get('host'), allow_loopback=allow_loopback)
            if protocol == 'icmp':
                port = 0
            else:
                raw_port = body.get('port', 80)
                if type(raw_port) is not int or not 1 <= raw_port <= 65535:
                    raise ValueError('端口必须为 1–65535 的整数')
                port = raw_port
        interval_sec = body.get('interval_sec', 60)
        if type(interval_sec) is not int or not CUSTOM_INTERVAL_MIN <= interval_sec <= CUSTOM_INTERVAL_MAX:
            raise ValueError(f'探测间隔必须为 {CUSTOM_INTERVAL_MIN}–{CUSTOM_INTERVAL_MAX} 秒的整数')
        sort_order = body.get('sort_order', 0)
        if type(sort_order) is not int or not -9999 <= sort_order <= 9999:
            raise ValueError('排序值必须为 -9999 至 9999 的整数')
        node_ids = None
        if 'node_ids' in body:
            raw_ids = body.get('node_ids')
            if not isinstance(raw_ids, list) or len(raw_ids) > 256:
                raise ValueError('关联机器列表格式无效')
            cleaned_ids: list[int] = []
            seen_ids: set[int] = set()
            for item in raw_ids:
                if type(item) is not int or item < 1:
                    raise ValueError('关联机器 ID 无效')
                if item not in seen_ids:
                    seen_ids.add(item)
                    cleaned_ids.append(item)
            node_ids = cleaned_ids
        enabled = bool(body.get('enabled', True))
        return {
            'name': name,
            'category': 'custom',
            'region': '',
            'carrier': '',
            'host': host,
            'port': port,
            'peer_node_id': None,
            'trace_enabled': 0,
            'enabled': 1 if enabled else 0,
            'protocol': protocol,
            'interval_sec': interval_sec,
            'sort_order': sort_order,
            'node_ids': node_ids,
        }

    region = _clean_text(body.get('region'), 60, required=(category != 'mesh'), field='地区/省份')
    carrier = _clean_text(body.get('carrier'), 40, required=(category != 'mesh'), field='运营商/分组')
    if category == 'cn' and carrier not in CN_CARRIERS:
        raise ValueError('国内端点运营商仅支持 电信 / 联通 / 移动 / 教育网')
    if category == 'intl' and carrier not in INTL_GROUPS:
        raise ValueError('国际端点分组仅支持 AWS / 网站 / CDN / Telegram / IDC / 运营商')
    host = validate_host(body.get('host'), allow_loopback=allow_loopback)
    port = body.get('port', 443)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('端口必须为 1–65535 的整数')
    peer_node_id = body.get('peer_node_id')
    if category == 'mesh':
        if type(peer_node_id) is not int or peer_node_id < 1:
            raise ValueError('节点互测端点必须绑定有效的目标节点')
    else:
        peer_node_id = None
    trace_enabled = bool(body.get('trace_enabled', False)) if category == 'cn' else False
    enabled = bool(body.get('enabled', True))
    return {
        'name': name,
        'category': category,
        'region': region,
        'carrier': carrier,
        'host': host,
        'port': port,
        'peer_node_id': peer_node_id,
        'trace_enabled': 1 if trace_enabled else 0,
        'enabled': 1 if enabled else 0,
        'protocol': 'tcp',
        'interval_sec': 60,
        'sort_order': 0,
        'node_ids': None,
    }


def _bounded_float(value, limit: float) -> float | None:
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= limit:
        raise ValueError('数值超出有效范围')
    return round(float(value), 3)


def _parse_asn(value) -> int | None:
    if value is None or value == '':
        return None
    if type(value) is int:
        return value if 1 <= value <= 4294967294 else None
    if isinstance(value, str):
        m = re.fullmatch(r'(?:AS)?(\d{1,10})', value.strip(), re.I)
        if m:
            n = int(m.group(1))
            return n if 1 <= n <= 4294967294 else None
    return None


def infer_route_label(hops: list[dict], carrier: str = '') -> str:
    asns = [h.get('asn') for h in hops if h.get('asn')]
    if not asns:
        return ''
    # Identify the first Chinese carrier network entered so cross-carrier handoffs
    # do not misclassify a 163 entry handed to Unicom as 4837.
    entry_idx = next((i for i, a in enumerate(asns) if a in _CN_CARRIER_FAMILIES), -1)
    if entry_idx >= 0:
        entry_fam = _CN_CARRIER_FAMILIES[asns[entry_idx]]
        seg = []
        for a in asns[entry_idx:]:
            fam = _CN_CARRIER_FAMILIES.get(a)
            if fam and fam != entry_fam:
                break
            seg.append(a)
        seg_set = set(seg)
        if entry_fam == '电信':
            if 23764 in seg_set:
                return 'CTGGIA'
            if 4809 in seg_set:
                return 'CN2 GIA' if 4134 not in seg_set else 'CN2 GT'
            if 4134 in seg_set or seg_set:
                return '163'
        elif entry_fam == '联通':
            if 9929 in seg_set:
                return 'AS9929'
            if 10099 in seg_set:
                return 'CUG'
            if 4837 in seg_set or seg_set:
                return 'AS4837'
        elif entry_fam == '移动':
            if 58807 in seg_set:
                return 'CMIN2'
            if 58453 in seg_set:
                return 'CMI'
            if 9808 in seg_set or seg_set:
                return 'CMNET'
        elif entry_fam == '教育网':
            return 'CERNET'
    seen = set(asns)
    if 23764 in seen:
        return 'CTGGIA'
    if 4809 in seen:
        return 'CN2 GIA' if 4134 not in seen else 'CN2 GT'
    if 58807 in seen:
        return 'CMIN2'
    if 9929 in seen:
        return 'AS9929'
    if 10099 in seen and carrier == '联通':
        return 'CUG'
    if 4837 in seen:
        return 'AS4837'
    if 58453 in seen:
        return 'CMI'
    if 4134 in seen:
        return '163'
    if 4538 in seen:
        return 'CERNET'
    if 9808 in seen:
        return 'CMNET'
    return ''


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
        hop_no = item.get('hop', item.get('count', idx))
        if type(hop_no) is not int or not 1 <= hop_no <= 64:
            hop_no = idx
        asn = _parse_asn(item.get('asn', item.get('ASN')))
        org_raw = item.get('org') or item.get('as_org') or item.get('owner') or ''
        org = _strip_ip(_clean_text(org_raw, 100, field='归属机构')) if isinstance(org_raw, str) else ''
        if not org and asn in KNOWN_ROUTE_ASNS:
            org = KNOWN_ROUTE_ASNS[asn][1]
        loc_raw = item.get('location') or item.get('geo') or ''
        location = _strip_ip(_clean_text(loc_raw, 80, field='跳点位置')) if isinstance(loc_raw, str) else ''
        cc_raw = item.get('country_code') or item.get('cc') or ''
        cc = cc_raw.strip().upper() if isinstance(cc_raw, str) else ''
        if len(cc) != 2 or not cc.isalpha():
            cc = ''
        loss = _bounded_float(item.get('loss_pct', item.get('Loss%', item.get('loss'))), 100.0)
        last_ms = _bounded_float(item.get('last_ms', item.get('Last')), 60000.0)
        avg_ms = _bounded_float(item.get('avg_ms', item.get('Avg')), 60000.0)
        best_ms = _bounded_float(item.get('best_ms', item.get('Best')), 60000.0)
        wrst_ms = _bounded_float(item.get('wrst_ms', item.get('Wrst')), 60000.0)
        rec = {
            'hop': hop_no,
            'asn': asn,
            'org': org,
            'country_code': cc,
            'location': location,
            'loss_pct': loss,
            'last_ms': last_ms,
            'avg_ms': avg_ms,
            'best_ms': best_ms,
            'wrst_ms': wrst_ms,
        }
        ip_s = _public_hop_ip(item.get('ip'))
        if ip_s:
            rec['ip'] = ip_s
            host = _soft_text(item.get('hostname'), 120)
            if host and HOSTNAME_RE.fullmatch(host) and host != ip_s:
                rec['hostname'] = host
        whois = _strip_ip(_soft_text(item.get('whois'), 40))
        if whois:
            rec['whois'] = whois
        isp = _strip_ip(_soft_text(item.get('isp'), 60))
        if isp:
            rec['isp'] = isp
        cleaned.append(rec)
    return cleaned


def normalize_trace_payload(body: dict, *, carrier: str = '', now: int | None = None) -> dict:
    now = int(time.time()) if now is None else now
    direction = _clean_text(body.get('direction', 'return'), 12, required=True, field='方向').lower()
    if direction not in DIRECTIONS:
        raise ValueError('路由方向仅支持 return / outbound')
    protocol = _clean_text(body.get('protocol', 'tcp'), 8, required=True, field='协议').lower()
    if protocol not in PROTOCOLS:
        raise ValueError('路由协议仅支持 tcp / icmp')
    family = _clean_text(body.get('family', 'ipv4'), 8, required=True, field='地址族').lower()
    if family not in FAMILIES:
        raise ValueError('地址族仅支持 ipv4 / ipv6')
    raw_hops = body.get('hops')
    if raw_hops is None and isinstance(body.get('report'), dict):
        # Support direct `mtr -j` report JSON import.
        raw_hops = body['report'].get('hubs')
    hops = normalize_hops(raw_hops)
    label = _clean_text(body.get('route_label', ''), 40, field='线路标签')
    if not label:
        label = infer_route_label(hops, carrier)
    measured = body.get('measured_at', now)
    if type(measured) is not int or not 946684800 <= measured <= now + 300:
        measured = now
    return {
        'direction': direction,
        'protocol': protocol,
        'family': family,
        'route_label': label,
        'measured_at': measured,
        'hops': hops,
    }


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
        if status == 'ok' and lost >= sent:
            lost = sent - 1
        if status != 'ok':
            lost = sent
        if status == 'unavailable':
            sent = 0
            lost = 0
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
        target = valid_targets[tid]
        if not target.get('trace_enabled'):
            continue
        norm = normalize_trace_payload(item, carrier=target.get('carrier', ''), now=now)
        norm['target_id'] = tid
        traces.append(norm)
    return latencies, traces


def is_peak_cst(epoch: int) -> bool:
    """UTC+8 20:00 through 01:00 next day."""
    sec_in_day = (epoch + 8 * 3600) % 86400
    return sec_in_day >= 20 * 3600 or sec_in_day < 1 * 3600


def sample_counts(r) -> tuple[int, int, float | None]:
    """Return (sent, lost, valid_avg_rtt) for one stored sample, Komari-style.

    Legacy single-probe rows have no sent/lost columns. A TCP connect that takes
    longer than the initial SYN RTO (1 s, RFC 6298) only succeeded after a SYN
    retransmission, i.e. the first packet was lost; ICMP-based Komari would have
    counted it as loss, so it is reclassified here instead of becoming a spike.
    """
    status = r['status']
    if status == 'unavailable':
        return 0, 0, None
    try:
        sent = r['sent']
    except (KeyError, IndexError):
        sent = None
    try:
        lost = r['lost']
    except (KeyError, IndexError):
        lost = None
    rtt = r['rtt_ms']
    if not isinstance(sent, int) or sent < 1:
        sent = 1
    if status != 'ok' or rtt is None:
        return sent, sent, None
    if not isinstance(lost, int) or not 0 <= lost < sent:
        lost = 0
    rtt = float(rtt)
    if rtt >= RETRANSMIT_MS:
        # Only retransmitted connects left; treat the whole sample as lost.
        return sent, sent, None
    return sent, lost, rtt


def _weighted_quantile(pairs: list[tuple[float, int]], ratio: float) -> float | None:
    total = sum(w for _, w in pairs)
    if total <= 0:
        return None
    idx = (total - 1) * ratio
    lo_i, hi_i = math.floor(idx), math.ceil(idx)

    def at(i: int) -> float:
        acc = 0
        for v, w in pairs:
            acc += w
            if i < acc:
                return v
        return pairs[-1][0]

    lo_v, hi_v = at(lo_i), at(hi_i)
    return lo_v + (hi_v - lo_v) * (idx - lo_i)


def compute_stats(rows: list[dict]) -> dict:
    """Packet-level stats matching Komari / LuminaPlus summarizePingRecords."""
    valid_pairs: list[tuple[float, int]] = []
    series: list[float] = []
    total_sent = 0
    total_lost = 0
    ok_count = 0
    fail_count = 0
    last_ms = None
    last_at = None
    for r in rows:
        sent, lost, rtt = sample_counts(r)
        if sent <= 0:
            continue
        total_sent += sent
        total_lost += lost
        if rtt is not None:
            ok_count += 1
            valid_pairs.append((rtt, sent - lost))
            series.append(rtt)
            last_ms = rtt
        else:
            fail_count += 1
        if last_at is None or r['measured_at'] >= last_at:
            last_at = r['measured_at']
    fail_rate = round(total_lost / total_sent * 100, 2) if total_sent else None
    base = {
        'fail_rate': fail_rate,
        'ok_count': ok_count,
        'fail_count': fail_count,
        'sample_count': ok_count + fail_count,
        'sent': total_sent,
        'lost': total_lost,
        'last_at': last_at,
    }
    if not valid_pairs:
        return {'median_ms': None, 'avg_ms': None, 'p95_ms': None, 'jitter_ms': None,
                'last_ms': None, 'min_ms': None, 'max_ms': None, **base}
    valid_total = sum(w for _, w in valid_pairs)
    avg = sum(v * w for v, w in valid_pairs) / valid_total
    ordered = sorted(valid_pairs)
    p50 = _weighted_quantile(ordered, 0.5)
    p95 = _weighted_quantile(ordered, 0.95)
    jitter = (
        sum(abs(series[i] - series[i - 1]) for i in range(1, len(series))) / (len(series) - 1)
        if len(series) > 1 else 0.0
    )
    return {
        'median_ms': round(p50, 2),
        'avg_ms': round(avg, 2),
        'p95_ms': round(p95, 2),
        'jitter_ms': round(jitter, 2),
        'last_ms': round(last_ms, 2) if last_ms is not None else None,
        'min_ms': round(ordered[0][0], 2),
        'max_ms': round(ordered[-1][0], 2),
        **base,
    }


class _SummaryBucket:
    """Lightweight packet-level accumulator for summary median/loss and 24h sparkline."""

    __slots__ = (
        'pairs', 'sent', 'lost', 'samples', 'last_at', 'last_ok_ms', 'last_ok_at',
        'track_spark', 'hourly', 'fine',
    )

    def __init__(self, track_spark: bool = False) -> None:
        self.pairs: list[tuple[float, int]] = []
        self.sent = 0
        self.lost = 0
        self.samples = 0
        self.last_at: int | None = None
        self.last_ok_ms: float | None = None
        self.last_ok_at: int | None = None
        self.track_spark = track_spark
        self.hourly: dict[int, list[float]] | None = {} if track_spark else None
        self.fine: dict[int, list[float]] | None = {} if track_spark else None

    def add(self, status: str, rtt_ms, sent, lost, measured_at: int, n: int = 1) -> None:
        if status == 'unavailable':
            return
        s = sent if type(sent) is int and sent >= 1 else 1
        cnt = n if type(n) is int and n >= 1 else 1
        if status != 'ok' or rtt_ms is None:
            self.sent += s
            self.lost += s
            self.samples += cnt
        else:
            l = lost if type(lost) is int and 0 <= lost < s else 0
            val = float(rtt_ms)
            if val >= RETRANSMIT_MS:
                self.sent += s
                self.lost += s
                self.samples += cnt
            else:
                ok_w = s - l
                self.sent += s
                self.lost += l
                self.samples += cnt
                self.pairs.append((val, ok_w))
                if self.track_spark and ok_w > 0:
                    hk = measured_at // 3600
                    acc = self.hourly.get(hk)  # type: ignore[union-attr]
                    if acc is None:
                        self.hourly[hk] = [val * ok_w, float(ok_w)]  # type: ignore[index]
                    else:
                        acc[0] += val * ok_w
                        acc[1] += ok_w
                    fk = measured_at // 300
                    facc = self.fine.get(fk)  # type: ignore[union-attr]
                    if facc is None:
                        self.fine[fk] = [val * ok_w, float(ok_w)]  # type: ignore[index]
                    else:
                        facc[0] += val * ok_w
                        facc[1] += ok_w
                if self.last_ok_at is None or measured_at >= self.last_ok_at:
                    self.last_ok_at = measured_at
                    self.last_ok_ms = round(val, 2)
        if self.last_at is None or measured_at > self.last_at:
            self.last_at = measured_at

    def spark_points(self, limit: int = 24) -> list[float]:
        """Return chronological 24h average RTT points for compact card sparklines."""
        if not self.track_spark or not self.hourly:
            return []
        src = self.hourly if len(self.hourly) >= 4 else (self.fine or self.hourly)
        if len(src) < 2:
            return []
        keys = sorted(src.keys())
        if len(keys) > limit:
            step = (len(keys) - 1) / (limit - 1)
            keys = [keys[round(i * step)] for i in range(limit)]
        return [round(src[k][0] / src[k][1], 1) for k in keys if src[k][1] > 0]

    def finish(self) -> tuple[float | None, float | None, int, int | None]:
        fail_rate = round(self.lost / self.sent * 100, 2) if self.sent else None
        if not self.pairs:
            return None, fail_rate, self.samples, self.last_at
        self.pairs.sort()
        med = _weighted_quantile(self.pairs, 0.5)
        return (round(med, 2) if med is not None else None), fail_rate, self.samples, self.last_at


def _host_literal_family(host: str | None) -> str | None:
    """Return 'ipv4' or 'ipv6' if host is an IP literal, else None for domains."""
    if not host:
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    return 'ipv6' if ip.version == 6 else 'ipv4'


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
    s = (name or '').strip()
    for rank, carrier in enumerate(('电信', '联通', '移动')):
        if carrier in s:
            return rank
    return 3


def custom_target_sort_key(
    sort_order: int | None, family: str, name: str | None, target_id: int,
) -> tuple[int, int, int, int]:
    return (int(sort_order or 0), int(family == 'ipv6'), custom_carrier_rank(name), int(target_id))


def _custom_item_key(item: dict) -> tuple[int, int, int, int]:
    return custom_target_sort_key(item['sort_order'], item['family'], item['name'], item['target_id'])


def _format_pulse_entry(status: str, rtt_ms, sent, lost) -> list:
    """Encode one latency observation into compact [rtt_ms|None, loss_pct_int] pulse bar slot."""
    if status == 'unavailable':
        return []
    s = sent if type(sent) is int and sent >= 1 else 1
    if status != 'ok' or rtt_ms is None:
        return [None, 100]
    val = float(rtt_ms)
    if not math.isfinite(val) or val >= RETRANSMIT_MS:
        return [None, 100]
    l = lost if type(lost) is int and 0 <= lost <= s else 0
    loss_pct = int(round(l * 100 / s))
    if loss_pct >= 100:
        return [None, 100]
    return [round(val, 1), loss_pct]


def query_recent_pulses(
    conn,
    published_ids: list[int],
    *,
    targets: dict[int, tuple] | None = None,
    custom_bound_pairs: set[tuple[int, int]] | None = None,
    regions: set[str] | frozenset[str] | None = None,
    per_node_cn_regions: dict[int, set[str]] | None = None,
    family: str | None = None,
    include_custom: bool = True,
    limit: int = PULSE_LIMIT,
    now: int | None = None,
) -> tuple[dict[tuple, list[list]], dict[tuple, list[list]]]:
    """Collect the most recent ``limit`` raw pulse points [rtt_ms|None, loss_pct] via PK reverse lookups."""
    if not published_ids or limit <= 0:
        return {}, {}
    now = int(time.time()) if now is None else now
    if targets is None:
        targets = {
            r['id']: (r['category'], r['region'], r['carrier'], r['name'], r['host'], r['protocol'], r['sort_order'], r['interval_sec'])
            for r in conn.execute(
                "SELECT id,name,category,region,carrier,host,protocol,sort_order,interval_sec "
                "FROM observation_targets WHERE enabled=1 AND category IN ('cn','custom')"
            )
        }
    if not targets:
        return {}, {}
    pub_list = [int(nid) for nid in published_ids]
    pub_set = set(pub_list)
    if include_custom and custom_bound_pairs is None:
        placeholders = ','.join('?' for _ in pub_list)
        custom_bound_pairs = {
            (br['node_id'], br['target_id'])
            for br in conn.execute(
                f'SELECT tn.node_id, tn.target_id FROM target_nodes tn '
                f'JOIN observation_targets t ON t.id=tn.target_id '
                f"WHERE tn.node_id IN ({placeholders}) AND t.enabled=1 AND t.category='custom'",
                (*pub_list,),
            ).fetchall()
        }
    custom_pairs = custom_bound_pairs or set()
    base_regions = set(regions) if regions is not None else set(INLINE_PULSE_REGIONS)
    fams = (family,) if family in FAMILIES else ('ipv4', 'ipv6')
    since_bucket = ((now - PULSE_RAW_WINDOW_SECONDS) // 60) * 60
    fetch_lim = limit + 4
    pk_sql = (
        "SELECT measured_at, status, rtt_ms, sent, lost "
        "FROM latency_samples "
        "WHERE node_id=? AND target_id=? AND family=? AND bucket>=? AND status!='unavailable' "
        "ORDER BY bucket DESC LIMIT ?"
    )

    cn_raw: dict[tuple, list[tuple[int, list]]] = defaultdict(list)
    ct_raw: dict[tuple, list[tuple[int, list]]] = defaultdict(list)
    cur = conn.cursor()
    cur.row_factory = None
    try:
        for tid, meta in targets.items():
            if meta[0] != 'cn':
                continue
            reg, carrier = meta[1], meta[2]
            in_base = reg in base_regions
            for nid in pub_list:
                if not in_base:
                    node_regs = per_node_cn_regions.get(nid) if per_node_cn_regions else None
                    if not node_regs or reg not in node_regs:
                        continue
                for fam in fams:
                    rows = cur.execute(pk_sql, (nid, tid, fam, since_bucket, fetch_lim)).fetchall()
                    if not rows:
                        continue
                    dest = cn_raw[(nid, reg, carrier, fam)]
                    for mat, status, rtt_ms, sent, lost in reversed(rows):
                        item = _format_pulse_entry(status, rtt_ms, sent, lost)
                        if item:
                            dest.append((mat, item))
        if include_custom and custom_pairs:
            for nid, tid in custom_pairs:
                if nid not in pub_set:
                    continue
                t = targets.get(tid)
                if not t or t[0] != 'custom':
                    continue
                lit_fam = _host_literal_family(t[4])
                c_fams = (lit_fam,) if (lit_fam in fams) else (() if lit_fam else fams)
                for fam in c_fams:
                    rows = cur.execute(pk_sql, (nid, tid, fam, since_bucket, fetch_lim)).fetchall()
                    if not rows:
                        continue
                    dest = ct_raw[(nid, tid, fam)]
                    for mat, status, rtt_ms, sent, lost in reversed(rows):
                        item = _format_pulse_entry(status, rtt_ms, sent, lost)
                        if item:
                            dest.append((mat, item))
    finally:
        cur.close()

    cn_out: dict[tuple, list[list]] = {}
    for key, arr in cn_raw.items():
        arr.sort(key=itemgetter(0))
        if len(arr) > limit:
            arr = arr[-limit:]
        cn_out[key] = [x[1] for x in arr]
    ct_out: dict[tuple, list[list]] = {}
    for key, arr in ct_raw.items():
        arr.sort(key=itemgetter(0))
        if len(arr) > limit:
            arr = arr[-limit:]
        ct_out[key] = [x[1] for x in arr]
    return cn_out, ct_out


def build_region_pulses(
    conn,
    published_ids: list[int],
    region: str,
    family: str = 'ipv4',
    *,
    limit: int = PULSE_LIMIT,
    now: int | None = None,
) -> dict[str, dict[str, list[list]]]:
    """Build on-demand 32-slot pulse arrays for one CN province across all published nodes."""
    if not published_ids or not region or family not in FAMILIES:
        return {}
    cn_pulses, _ = query_recent_pulses(
        conn,
        published_ids,
        regions={region},
        family=family,
        include_custom=False,
        limit=limit,
        now=now,
    )
    out: dict[str, dict[str, list[list]]] = {}
    for (nid, _reg, carrier, _fam), pulses in cn_pulses.items():
        if pulses:
            out.setdefault(str(nid), {})[carrier] = pulses
    return out


def _fetch_summary_rows(conn, published_ids: list[int], since_peak: int, since_day: int):
    """Yield (node,target,family,at,status,rtt,sent,lost,n) inside the 24h window or 7d CST peak window.

    Streams the hourly/5m rollup tiers plus the raw tail in O(1) memory without full-list materialization.
    """
    return stream_summary_rows(conn, published_ids, since_peak, since_day)


def build_network_summaries(conn, published_ids: list[int], now: int | None = None) -> dict[int, dict]:
    if not published_ids:
        return {}
    now = int(time.time()) if now is None else now
    targets = {
        r['id']: (r['category'], r['region'], r['carrier'], r['name'], r['host'], r['protocol'], r['sort_order'], r['interval_sec'])
        for r in conn.execute(
            "SELECT id,name,category,region,carrier,host,protocol,sort_order,interval_sec "
            "FROM observation_targets WHERE enabled=1 AND category IN ('cn','intl','custom')"
        )
    }
    if not targets:
        return {}
    placeholders = ','.join('?' for _ in published_ids)
    custom_bindings: dict[int, list[int]] = defaultdict(list)
    custom_bound_pairs: set[tuple[int, int]] = set()
    for br in conn.execute(
        f'SELECT tn.node_id, tn.target_id FROM target_nodes tn '
        f'JOIN observation_targets t ON t.id=tn.target_id '
        f"WHERE tn.node_id IN ({placeholders}) AND t.enabled=1 AND t.category='custom' "
        f'ORDER BY t.sort_order, t.id',
        (*published_ids,),
    ).fetchall():
        nid_b, tid_b = br['node_id'], br['target_id']
        custom_bindings[nid_b].append(tid_b)
        custom_bound_pairs.add((nid_b, tid_b))

    pulse_regions = set(INLINE_PULSE_REGIONS)
    try:
        cn_row = conn.execute("SELECT value FROM app_settings WHERE key='cn_latency_display'").fetchone()
        if cn_row and cn_row[0]:
            cn_raw = json.loads(cn_row[0])
            if isinstance(cn_raw, dict) and isinstance(cn_raw.get('items'), list):
                cfg_items = {str(x) for x in cn_raw['items'] if isinstance(x, str) and x}
                if cfg_items:
                    for _tid, meta in targets.items():
                        if meta[0] == 'cn' and f'{meta[1]}{meta[2]}' in cfg_items and meta[1]:
                            pulse_regions.add(str(meta[1]))
    except Exception:
        pass

    cn_pulses, custom_pulses = query_recent_pulses(
        conn,
        published_ids,
        targets=targets,
        custom_bound_pairs=custom_bound_pairs,
        regions=pulse_regions,
        per_node_cn_regions=None,
        include_custom=True,
        limit=PULSE_LIMIT,
        now=now,
    )

    since_peak = now - PEAK_WINDOW_SECONDS
    since_day = now - DAY_WINDOW_SECONDS
    trace_rows = conn.execute(
        f"SELECT node_id,target_id,family,route_label FROM route_traces "
        f"WHERE node_id IN ({placeholders}) AND direction='return' ORDER BY measured_at",
        (*published_ids,),
    ).fetchall()

    trace_labels = {}
    for tr in trace_rows:
        t = targets.get(tr['target_id'])
        if t and t[0] == 'cn' and tr['route_label']:
            trace_labels[(tr['node_id'], t[1], t[2], tr['family'])] = tr['route_label']

    grouped_day: dict[tuple, _SummaryBucket] = {}
    grouped_peak: dict[tuple, _SummaryBucket] = {}
    intl_day: dict[tuple, _SummaryBucket] = {}
    custom_day: dict[tuple, _SummaryBucket] = {}
    cur = _fetch_summary_rows(conn, published_ids, since_peak, since_day)
    for nid, tid, fam, mat, status, rtt_ms, sent, lost, n in cur:
        t = targets.get(tid)
        if not t:
            continue
        cat = t[0]
        if cat == 'cn':
            key = (nid, t[1], t[2], fam)
            if mat >= since_day:
                b = grouped_day.get(key)
                if b is None:
                    b = _SummaryBucket(track_spark=True)
                    grouped_day[key] = b
                b.add(status, rtt_ms, sent, lost, mat, n)
            sec_in_day = (mat + 28800) % 86400
            if sec_in_day >= 72000 or sec_in_day < 3600:
                b = grouped_peak.get(key)
                if b is None:
                    b = _SummaryBucket()
                    grouped_peak[key] = b
                b.add(status, rtt_ms, sent, lost, mat, n)
        elif cat == 'intl' and mat >= since_day:
            ikey = (nid, t[1] or t[3], fam)
            b = intl_day.get(ikey)
            if b is None:
                b = _SummaryBucket()
                intl_day[ikey] = b
            b.add(status, rtt_ms, sent, lost, mat, n)
        elif cat == 'custom' and mat >= since_day and (nid, tid) in custom_bound_pairs:
            ckey = (nid, tid, fam)
            b = custom_day.get(ckey)
            if b is None:
                b = _SummaryBucket(track_spark=True)
                custom_day[ckey] = b
            b.add(status, rtt_ms, sent, lost, mat, n)

    result: dict[int, dict] = {}
    all_cn_keys = set(grouped_day.keys()) | set(grouped_peak.keys()) | set(trace_labels.keys())
    for nid, region, carrier, family in all_cn_keys:
        db = grouped_day.get((nid, region, carrier, family))
        pb = grouped_peak.get((nid, region, carrier, family))
        d_med, d_fr, d_cnt, d_last_at = db.finish() if db else (None, None, 0, None)
        d_last_ms = db.last_ok_ms if db else None
        p_med, p_fr, p_cnt, _ = pb.finish() if pb else (None, None, 0, None)
        spark = db.spark_points() if db else []
        node_box = result.setdefault(nid, {'cn': {}, 'intl': {}, 'custom': []})
        slot = node_box['cn'].setdefault(region, {}).setdefault(carrier, {})
        all_stat = {'median_ms': d_med, 'fail_rate': d_fr, 'samples': d_cnt}
        if d_last_ms is not None:
            all_stat['last_ms'] = d_last_ms
        if d_last_at is not None:
            all_stat['last_at'] = d_last_at
        entry = {
            'all': all_stat,
            'peak': {'median_ms': p_med, 'fail_rate': p_fr, 'samples': p_cnt},
            'route_label': trace_labels.get((nid, region, carrier, family), ''),
        }
        if spark:
            entry['spark'] = spark
        pulses = cn_pulses.get((nid, region, carrier, family))
        if pulses:
            entry['pulses'] = pulses
        slot[family] = entry
    for (nid, region, family), bucket in intl_day.items():
        med, fr, cnt, _ = bucket.finish()
        node_box = result.setdefault(nid, {'cn': {}, 'intl': {}, 'custom': []})
        node_box['intl'].setdefault(region, {})[family] = {
            'median_ms': med,
            'fail_rate': fr,
            'samples': cnt,
        }
    for nid, tids in custom_bindings.items():
        node_box = result.setdefault(nid, {'cn': {}, 'intl': {}, 'custom': []})
        for tid in tids:
            t = targets.get(tid)
            if not t:
                continue
            lit_fam = _host_literal_family(t[4])
            b4 = custom_day.get((nid, tid, 'ipv4'))
            b6 = custom_day.get((nid, tid, 'ipv6'))
            if lit_fam == 'ipv6':
                chosen_fam, bucket = 'ipv6', b6
            elif lit_fam == 'ipv4':
                chosen_fam, bucket = 'ipv4', b4
            elif b4 and b4.pairs:
                chosen_fam, bucket = 'ipv4', b4
            elif b6 and b6.pairs:
                chosen_fam, bucket = 'ipv6', b6
            elif b4 and b4.samples:
                chosen_fam, bucket = 'ipv4', b4
            elif b6 and b6.samples:
                chosen_fam, bucket = 'ipv6', b6
            else:
                chosen_fam, bucket = infer_custom_target_family(t[4], t[3]), None
            if bucket:
                med, fr, cnt, last_at = bucket.finish()
                last_ms = bucket.last_ok_ms
                c_spark = bucket.spark_points()
                c_pulses = custom_pulses.get((nid, tid, chosen_fam)) or []
            else:
                med, fr, cnt, last_at, last_ms, c_spark, c_pulses = None, None, 0, None, None, [], []
            c_item = {
                'target_id': tid,
                'name': t[3],
                'protocol': t[5] or 'tcp',
                'family': chosen_fam,
                'last_ms': last_ms,
                'median_ms': med,
                'fail_rate': fr,
                'samples': cnt,
                'last_at': last_at,
                'sort_order': t[6],
                'interval_sec': int(t[7] or 60),
            }
            if c_spark:
                c_item['spark'] = c_spark
            if c_pulses:
                c_item['pulses'] = c_pulses
            node_box['custom'].append(c_item)
        node_box['custom'].sort(key=_custom_item_key)
    return result


def _chart_point(at: int, sent: int, lost: int, rtt: float | None) -> dict:
    return {
        'at': at,
        'status': 'ok' if rtt is not None else 'failed',
        'rtt_ms': round(rtt, 2) if rtt is not None else None,
        'sent': sent,
        'lost': lost,
        'loss': round(lost / sent * 100, 2) if sent else 0.0,
    }


def _compact_chart_points(pts: list[dict], window_seconds: int) -> list[dict]:
    """Full resolution up to 750 points (covers 1h at 5s high-freq or 6h at 1m); bucket larger sets evenly across window."""
    if not pts:
        return []
    if len(pts) <= 750:
        out = []
        for p in pts:
            sent, lost, rtt = sample_counts(p)
            if sent:
                out.append(_chart_point(p['at'], sent, lost, rtt))
        return out
    if window_seconds <= 6 * 3600:
        step = max(5, int(math.ceil(window_seconds / 600.0 / 5.0)) * 5)
    elif window_seconds <= 86400:
        step = 300
    elif window_seconds <= 7 * 86400:
        step = 1800
    else:
        step = 3600
    buckets: dict[int, list[dict]] = defaultdict(list)
    for p in pts:
        buckets[(int(p['at']) // step) * step].append(p)
    out = []
    for b in sorted(buckets.keys()):
        group = buckets[b]
        sent_sum = lost_sum = 0
        weighted = 0.0
        valid = 0
        for x in group:
            sent, lost, rtt = sample_counts(x)
            sent_sum += sent
            lost_sum += lost
            if rtt is not None:
                weighted += rtt * (sent - lost)
                valid += sent - lost
        if not sent_sum:
            continue
        out.append(_chart_point(group[-1]['at'], sent_sum, lost_sum, weighted / valid if valid else None))
    return out


def _pack_points(points: list[dict]) -> list[list]:
    """Compact wire format [at, rtt_ms|null, sent, lost] (~4x smaller than dicts)."""
    return [[p['at'], None if p['rtt_ms'] is None else round(p['rtt_ms'], 1), p['sent'], p['lost']] for p in points]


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
    samples = defaultdict(list)
    if targets and node_ids:
        for nid, tid, _, at, status, rtt, sent, lost, _ in tiered_rows(
            conn, _chart_tier(window), now - window, node_ids=node_ids, family=family,
            target_ids=[t['id'] for t in targets],
        ):
            samples[nid, tid].append({
                'at': at, 'measured_at': at, 'status': status, 'rtt_ms': rtt, 'sent': sent, 'lost': lost,
            })

    nodes = {}
    for nid in node_ids:
        per_node = []
        for t in targets:
            pts = samples.get((nid, t['id']), [])
            per_node.append({
                'target_id': t['id'], 'name': t['name'], 'region': t['region'], 'carrier': t['carrier'],
                'stats': compute_stats(pts),
                'points': _pack_points(_compact_chart_points(pts, window)),
            })
        nodes[str(nid)] = per_node
    return {
        'range': range_name, 'family': family, 'region': region, 'now': now,
        'window_seconds': window, 'point_format': 'v2', 'nodes': nodes,
    }


def build_node_latency_detail(conn, node_id: int, range_name: str, family: str, now: int | None = None,
                              scope: str = 'all', compact: bool = False, include_points: bool = True) -> dict:
    now = int(time.time()) if now is None else now
    window = RANGE_WINDOWS.get(range_name, DAY_WINDOW_SECONDS)
    since = now - window
    since_peak = now - PEAK_WINDOW_SECONDS
    if scope == 'custom':
        custom_rows = [
            dict(r) for r in conn.execute(
                'SELECT t.id,t.name,t.host,t.protocol,t.interval_sec,t.sort_order '
                'FROM observation_targets t JOIN target_nodes tn ON tn.target_id=t.id '
                "WHERE tn.node_id=? AND t.enabled=1 AND t.category='custom' "
                'ORDER BY t.sort_order, t.id',
                (node_id,),
            )
        ]
        custom_targets = []
        if custom_rows:
            by_tf: dict[tuple[int, str], list[dict]] = defaultdict(list)
            for _nid, tid_r, fam_r, mat_r, st_r, rtt_r, sent_r, lost_r, _n in tiered_rows(
                conn, _chart_tier(window), since, node_ids=[node_id], target_ids=[r['id'] for r in custom_rows],
            ):
                by_tf[(tid_r, fam_r)].append({
                    'at': mat_r,
                    'measured_at': mat_r,
                    'status': st_r,
                    'rtt_ms': rtt_r,
                    'sent': sent_r,
                    'lost': lost_r,
                })
            for t in custom_rows:
                lit_fam = _host_literal_family(t['host'])
                p4 = by_tf.get((t['id'], 'ipv4'), [])
                p6 = by_tf.get((t['id'], 'ipv6'), [])
                ok4 = any(x['status'] == 'ok' and x['rtt_ms'] is not None for x in p4)
                ok6 = any(x['status'] == 'ok' and x['rtt_ms'] is not None for x in p6)
                if lit_fam == 'ipv6':
                    chosen_fam, pts = 'ipv6', p6
                elif lit_fam == 'ipv4':
                    chosen_fam, pts = 'ipv4', p4
                elif ok4:
                    chosen_fam, pts = 'ipv4', p4
                elif ok6:
                    chosen_fam, pts = 'ipv6', p6
                elif p4:
                    chosen_fam, pts = 'ipv4', p4
                elif p6:
                    chosen_fam, pts = 'ipv6', p6
                else:
                    chosen_fam, pts = infer_custom_target_family(t['host'], t['name']), []
                stats = compute_stats(pts)
                cpts = _compact_chart_points(pts, window) if include_points else []
                custom_targets.append({
                    'target_id': t['id'],
                    'name': t['name'],
                    'protocol': t['protocol'] or 'tcp',
                    'interval_sec': t['interval_sec'] or 60,
                    'sort_order': t['sort_order'] or 0,
                    'family': chosen_fam,
                    'stats': stats,
                    'points': _pack_points(cpts) if compact else cpts,
                })
        custom_targets.sort(key=_custom_item_key)
        return {
            'range': range_name,
            'family': family,
            'now': now,
            'window_seconds': window,
            'scope': 'custom',
            'point_format': 'v2' if compact else 'v1',
            'custom_targets': custom_targets,
            'cn_targets': [],
            'province_map': {},
            'intl_groups': {},
        }

    cats = {'cn': ("'cn'",), 'intl': ("'intl'",)}.get(scope, ("'cn'", "'intl'"))
    targets = [
        dict(r) for r in conn.execute(
            f"SELECT id,name,category,region,carrier,host,port FROM observation_targets WHERE enabled=1 AND category IN ({','.join(cats)}) ORDER BY id"
        )
    ]
    by_target = defaultdict(list)
    peak_by_target = defaultdict(list)
    for _nid, tid_r, _fam, mat_r, st_r, rtt_r, sent_r, lost_r, _n in tiered_rows(
        conn, _chart_tier(window), since, node_ids=[node_id], family=family,
        target_ids=[t['id'] for t in targets],
    ):
        by_target[tid_r].append({
            'at': mat_r, 'measured_at': mat_r, 'status': st_r,
            'rtt_ms': rtt_r, 'sent': sent_r, 'lost': lost_r,
        })
    if scope != 'intl':
        # Peak-hour stats span 7 days; read the hourly tier instead of raw samples.
        cn_ids = [t['id'] for t in targets if t['category'] == 'cn']
        if cn_ids:
            for _nid, tid_r, _fam, mat_r, st_r, rtt_r, sent_r, lost_r, _n in tiered_rows(
                conn, '1h', since_peak, node_ids=[node_id], family=family, target_ids=cn_ids,
            ):
                if is_peak_cst(mat_r):
                    peak_by_target[tid_r].append({
                        'at': mat_r, 'measured_at': mat_r, 'status': st_r,
                        'rtt_ms': rtt_r, 'sent': sent_r, 'lost': lost_r,
                    })

    cn_targets = []
    province_carrier: dict[str, dict[str, dict]] = defaultdict(dict)
    intl_groups: dict[str, list[dict]] = defaultdict(list)

    for t in targets:
        pts = by_target.get(t['id'], [])
        stats = compute_stats(pts)
        if t['category'] == 'cn':
            peak_stats = compute_stats(peak_by_target.get(t['id'], []))
            cn_targets.append({
                'target_id': t['id'],
                'name': t['name'],
                'region': t['region'],
                'carrier': t['carrier'],
                'stats': stats,
                'peak_stats': peak_stats,
                'points': _compact_chart_points(pts, window) if include_points else [],
            })
            if stats['median_ms'] is not None or stats['fail_rate'] is not None or peak_stats['median_ms'] is not None:
                prev = province_carrier[t['region']].get(t['carrier'])
                if prev is None or (stats['sample_count'] or 0) > (prev['sample_count'] or 0):
                    province_carrier[t['region']][t['carrier']] = {
                        'median_ms': stats['median_ms'],
                        'fail_rate': stats['fail_rate'],
                        'sample_count': stats['sample_count'],
                        'peak_median_ms': peak_stats['median_ms'],
                        'peak_fail_rate': peak_stats['fail_rate'],
                    }
        elif t['category'] == 'intl':
            from hop.catalogs.intl import intl_target_meta
            meta = intl_target_meta(t.get('host', ''), t.get('region', ''))
            pts_compact = _compact_chart_points(pts[-150:], 0) if include_points else []
            intl_groups[t['carrier'] or 'AWS'].append({
                'target_id': t['id'],
                'name': t['name'],
                'region': t['region'],
                'continent': meta['continent'] or t['region'],
                'country': meta['country'],
                'region_code': meta['region_code'],
                'group': t['carrier'],
                'stats': stats,
                'recent': pts_compact[-10:],
                'points': pts_compact,
            })

    # Compute overall ("综合" = fastest measured carrier median, matching PickMyVPS docs)
    province_map = {}
    for prov, carriers in province_carrier.items():
        valid_meds = [c['median_ms'] for c in carriers.values() if c['median_ms'] is not None]
        valid_peaks = [c['peak_median_ms'] for c in carriers.values() if c.get('peak_median_ms') is not None]
        province_map[prov] = {
            '综合': {
                'median_ms': min(valid_meds) if valid_meds else None,
                'peak_median_ms': min(valid_peaks) if valid_peaks else None,
            },
            **carriers,
        }

    if compact and include_points:
        for t in cn_targets:
            t['points'] = _pack_points(t['points'])
        for items in intl_groups.values():
            for it in items:
                it['points'] = _pack_points(it['points'])
                it['recent'] = _pack_points(it['recent'])
    return {
        'range': range_name,
        'family': family,
        'now': now,
        'window_seconds': window,
        'scope': scope,
        'point_format': 'v2' if compact else 'v1',
        'cn_targets': cn_targets,
        'province_map': province_map,
        'intl_groups': dict(intl_groups),
    }


_TRANSIT_ASNS = {
    174: 'Cogent',
    2914: 'NTT',
    3356: 'Lumen',
    1299: 'Arelion',
    3491: 'PCCW',
    6453: 'TATA',
    3257: 'GTT',
    6939: 'HE',
    4637: 'Telstra',
    4766: 'KT',
    132203: 'Tencent',
    45102: 'Alibaba',
    13335: 'Cloudflare',
}


def _primary_transit(hops: list[dict]) -> str:
    for h in hops:
        asn = h.get('asn')
        if asn in _TRANSIT_ASNS:
            return _TRANSIT_ASNS[asn]
    return ''


def _record_single_change(
    conn, node_id: int, target_id: int, direction: str, region: str, carrier: str,
    protocol: str, family: str, scope: str, old_val: str, new_val: str, at: int,
) -> dict[str, object] | None:
    if not old_val or not new_val or old_val == new_val:
        return None
    prev_open = conn.execute(
        'SELECT id, old_label FROM route_changes '
        'WHERE node_id=? AND target_id=? AND direction=? AND protocol=? AND family=? AND scope=? AND recovered_at IS NULL '
        'ORDER BY id DESC LIMIT 1',
        (node_id, target_id, direction, protocol, family, scope),
    ).fetchone()
    if prev_open and prev_open['old_label'] == new_val:
        conn.execute('UPDATE route_changes SET recovered_at=? WHERE id=?', (at, prev_open['id']))
        return {
            'direction': direction,
            'region': region,
            'carrier': carrier,
            'protocol': protocol,
            'family': family,
            'scope': scope,
            'old_label': old_val,
            'new_label': new_val,
            'recovered': True,
        }
    conn.execute(
        'INSERT INTO route_changes(node_id,target_id,direction,region,carrier,protocol,family,scope,old_label,new_label,changed_at,recovered_at) '
        'VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL)',
        (node_id, target_id, direction, region, carrier, protocol, family, scope, old_val, new_val, at),
    )
    conn.execute(
        'DELETE FROM route_changes WHERE node_id=? AND id NOT IN ('
        'SELECT id FROM route_changes WHERE node_id=? ORDER BY id DESC LIMIT 120)',
        (node_id, node_id),
    )
    return {
        'direction': direction,
        'region': region,
        'carrier': carrier,
        'protocol': protocol,
        'family': family,
        'scope': scope,
        'old_label': old_val,
        'new_label': new_val,
        'recovered': False,
    }


def record_route_trace(conn, node_id: int, target: dict, tr: dict) -> list[dict[str, object]]:
    """Upsert a route trace, log carrier/transit changes, and return detected change events."""
    direction = tr.get('direction', 'return')
    prev = conn.execute(
        'SELECT route_label, hops_json FROM route_traces '
        'WHERE node_id=? AND target_id=? AND direction=? AND protocol=? AND family=?',
        (node_id, target['id'], direction, tr['protocol'], tr['family']),
    ).fetchone()
    events: list[dict[str, object]] = []
    if prev is not None:
        old_label = prev['route_label'] or ''
        new_label = tr.get('route_label') or ''
        ev_cn = _record_single_change(
            conn, node_id, target['id'], direction, target.get('region', ''), target.get('carrier', ''),
            tr['protocol'], tr['family'], 'cn', old_label, new_label, tr['measured_at'],
        )
        if ev_cn is not None:
            events.append(ev_cn)
        try:
            old_hops = json.loads(prev['hops_json'])
        except ValueError:
            old_hops = []
        old_tr = _primary_transit(old_hops if isinstance(old_hops, list) else [])
        new_tr = _primary_transit(tr.get('hops') or [])
        ev_tr = _record_single_change(
            conn, node_id, target['id'], direction, target.get('region', ''), target.get('carrier', ''),
            tr['protocol'], tr['family'], 'transit', old_tr, new_tr, tr['measured_at'],
        )
        if ev_tr is not None:
            events.append(ev_tr)
    conn.execute(
        'INSERT INTO route_traces(node_id,target_id,direction,protocol,family,measured_at,route_label,hops_json) '
        'VALUES(?,?,?,?,?,?,?,?) '
        'ON CONFLICT(node_id,target_id,direction,protocol,family) DO UPDATE SET '
        'measured_at=excluded.measured_at,route_label=excluded.route_label,hops_json=excluded.hops_json',
        (
            node_id, target['id'], direction, tr['protocol'], tr['family'],
            tr['measured_at'], tr['route_label'],
            json.dumps(tr['hops'], ensure_ascii=False, allow_nan=False),
        ),
    )
    return events


def build_node_routes(conn, node_id: int) -> list[dict]:
    rows = conn.execute(
        'SELECT r.target_id,r.direction,r.protocol,r.family,r.measured_at,r.route_label,r.hops_json,'
        't.name,t.region,t.carrier,t.port '
        'FROM route_traces r JOIN observation_targets t ON t.id=r.target_id '
        'WHERE r.node_id=? ORDER BY r.direction,t.region,t.carrier,r.protocol,r.family',
        (node_id,),
    ).fetchall()
    out = []
    for r in rows:
        try:
            hops = json.loads(r['hops_json'])
        except ValueError:
            hops = []
        out.append({
            'target_id': r['target_id'],
            'target_name': r['name'],
            'region': r['region'],
            'carrier': r['carrier'],
            'port': r['port'],
            'direction': r['direction'],
            'protocol': r['protocol'],
            'family': r['family'],
            'measured_at': r['measured_at'],
            'route_label': r['route_label'],
            'hops': hops,
        })
    return out


def build_node_route_changes(conn, node_id: int, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        'SELECT id,direction,region,carrier,protocol,family,scope,old_label,new_label,changed_at,recovered_at '
        'FROM route_changes WHERE node_id=? ORDER BY changed_at DESC, id DESC LIMIT ?',
        (node_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def build_network_matrix(conn, published_ids: list[int], now: int | None = None) -> dict:
    now = int(time.time()) if now is None else now
    if not published_ids:
        return {'origin_to_node': {}, 'node_to_node': {}, 'generated_at': now}
    pub_set = set(published_ids)
    targets = {
        r['id']: (r['category'], r['region'], r['carrier'], r['peer_node_id'])
        for r in conn.execute("SELECT id,category,region,carrier,peer_node_id FROM observation_targets WHERE enabled=1 AND category IN ('cn','mesh')")
    }
    if not targets:
        return {'origin_to_node': {}, 'node_to_node': {}, 'generated_at': now}
    since_peak = now - PEAK_WINDOW_SECONDS
    since_day = now - DAY_WINDOW_SECONDS
    cn_day: dict[tuple, _SummaryBucket] = {}
    cn_peak: dict[tuple, _SummaryBucket] = {}
    mesh_day: dict[tuple, _SummaryBucket] = {}
    mesh_peak: dict[tuple, _SummaryBucket] = {}

    cur = _fetch_summary_rows(conn, published_ids, since_peak, since_day)
    for nid, tid, fam, mat, status, rtt_ms, sent, lost, n in cur:
        t = targets.get(tid)
        if not t:
            continue
        cat = t[0]
        is_day = mat >= since_day
        sec_in_day = (mat + 28800) % 86400
        is_pk = sec_in_day >= 72000 or sec_in_day < 3600
        if cat == 'cn':
            key = (t[1], t[2], nid, fam)
            if is_day:
                b = cn_day.get(key)
                if b is None:
                    b = _SummaryBucket()
                    cn_day[key] = b
                b.add(status, rtt_ms, sent, lost, mat, n)
            if is_pk:
                b = cn_peak.get(key)
                if b is None:
                    b = _SummaryBucket()
                    cn_peak[key] = b
                b.add(status, rtt_ms, sent, lost, mat, n)
        elif cat == 'mesh' and t[3] in pub_set and t[3] != nid:
            key = (nid, t[3], fam)
            if is_day:
                b = mesh_day.get(key)
                if b is None:
                    b = _SummaryBucket()
                    mesh_day[key] = b
                b.add(status, rtt_ms, sent, lost, mat, n)
            if is_pk:
                b = mesh_peak.get(key)
                if b is None:
                    b = _SummaryBucket()
                    mesh_peak[key] = b
                b.add(status, rtt_ms, sent, lost, mat, n)

    origin_to_node = {}
    for region, carrier, nid, family in set(cn_day.keys()) | set(cn_peak.keys()):
        db = cn_day.get((region, carrier, nid, family))
        pb = cn_peak.get((region, carrier, nid, family))
        d_med, d_fr, _, d_last = db.finish() if db else (None, None, 0, None)
        p_med, _, _, _ = pb.finish() if pb else (None, None, 0, None)
        if d_med is None and p_med is None:
            continue
        origin_to_node.setdefault(region, {}).setdefault(carrier, {}).setdefault(str(nid), {})[family] = {
            'rtt_ms': d_med,
            'peak_ms': p_med,
            'fail_rate': d_fr,
            'last_at': d_last,
        }

    node_to_node = {}
    for src, dst, family in set(mesh_day.keys()) | set(mesh_peak.keys()):
        db = mesh_day.get((src, dst, family))
        pb = mesh_peak.get((src, dst, family))
        d_med, d_fr, _, d_last = db.finish() if db else (None, None, 0, None)
        p_med, _, _, _ = pb.finish() if pb else (None, None, 0, None)
        if d_med is None and p_med is None:
            continue
        node_to_node.setdefault(f'{src}->{dst}', {})[family] = {
            'rtt_ms': d_med,
            'peak_ms': p_med,
            'fail_rate': d_fr,
            'last_at': d_last,
        }

    return {
        'origin_to_node': origin_to_node,
        'node_to_node': node_to_node,
        'generated_at': now,
    }
