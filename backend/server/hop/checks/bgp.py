"""Read-only RIPEstat/RIS BGP snapshots for one registered public IP."""
from __future__ import annotations

import http.client
import ipaddress
import json
from collections import Counter
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

SOURCE = 'RIPEstat / RIS'
BASE = 'https://stat.ripe.net/data/'
ENDPOINTS = frozenset(('network-info', 'looking-glass', 'rpki-validation'))
MAX_BODY = 4 * 1024 * 1024
TIMEOUT = 5
MAX_ORIGINS = 8
MAX_PATHS = 256
MAX_PATH_LENGTH = 64
MAX_ROWS = 4096
EXCLUDED_V6 = tuple(ipaddress.ip_network(n) for n in (
    '2001:db8::/32', '3fff::/20', '2002::/16', '2001::/32', 'fec0::/10',
))


class BGPSourceError(RuntimeError):
    """Data source unavailable or response malformed; no upstream text exposed."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def public_address(address):
    """Return a canonical global-unicast address or raise ValueError."""
    if not isinstance(address, str) or len(address) > 64 or '%' in address:
        raise ValueError('Expected a global unicast IPv4 or IPv6 address')
    try:
        ip = ipaddress.ip_address(address.strip())
    except ValueError:
        raise ValueError('Expected a global unicast IPv4 or IPv6 address') from None
    if (not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_link_local
            or ip.is_loopback or ip.is_unspecified or (ip.version == 6 and
            (ip.ipv4_mapped or any(ip in net for net in EXCLUDED_V6)))):
        raise ValueError('Expected a global unicast IPv4 or IPv6 address')
    return ip


def _fetch(endpoint, params):
    if endpoint not in ENDPOINTS:
        raise BGPSourceError('Unknown RIPEstat endpoint')
    url = BASE + endpoint + '/data.json?' + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={'Accept': 'application/json',
                                               'User-Agent': 'Hop/RIPEstat'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    end = time.monotonic() + TIMEOUT
    try:
        with opener.open(req, timeout=TIMEOUT) as response:
            if response.status != 200 or response.geturl() != url:
                raise BGPSourceError('Unexpected RIPEstat response')
            content_length = response.headers.get('Content-Length')
            if content_length is not None and (not content_length.isdecimal() or int(content_length) > MAX_BODY):
                raise BGPSourceError('RIPEstat response too large')
            buf = bytearray()
            while len(buf) <= MAX_BODY:
                if time.monotonic() > end:
                    raise BGPSourceError('RIPEstat response timed out')
                chunk = response.read1(min(65536, MAX_BODY + 1 - len(buf)))
                if not chunk:
                    break
                buf.extend(chunk)
            if len(buf) > MAX_BODY:
                raise BGPSourceError('RIPEstat response too large')
            return json.loads(buf)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise BGPSourceError('RIPEstat request failed') from None
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        raise BGPSourceError('RIPEstat request failed') from None


def _data(get, endpoint, params):
    try:
        payload = get(endpoint, params)
    except (OSError, ValueError, RecursionError, BGPSourceError):
        raise BGPSourceError(endpoint + ' unavailable') from None
    if not isinstance(payload, dict) or payload.get('status', 'ok') != 'ok' or not isinstance(payload.get('data'), dict):
        raise BGPSourceError(endpoint + ' unavailable')
    return payload['data']


def _asn(value):
    if type(value) is int:
        return value if 0 < value < 4294967295 else None
    if isinstance(value, str) and re.fullmatch(r'(?:AS)?[0-9]{1,10}', value, re.I):
        return _asn(int(re.sub('^AS', '', value, flags=re.I)))
    return None


def _prefix(text):
    if not isinstance(text, str) or len(text) > 64 or '/' not in text or '%' in text:
        return None
    try:
        return ipaddress.ip_network(text, strict=True)
    except ValueError:
        return None


def _epoch(value):
    if type(value) is int:
        return value if 0 <= value <= 2**40 else None
    if not isinstance(value, str) or not 10 <= len(value) <= 40:
        return None
    try:
        date = datetime.fromisoformat(value.replace('Z', '+00:00'))
        # RIPEstat expresses naive timestamps in UTC.
        return int((date if date.tzinfo else date.replace(tzinfo=timezone.utc)).timestamp())
    except (ValueError, OverflowError, OSError):
        return None


def _path(value):
    if isinstance(value, str) and len(value) <= 1024:
        value = value.split()
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_PATH_LENGTH:
        return None
    path = [_asn(a) for a in value]
    return path if all(path) else None


def _collector_name(value):
    return value.lower() if isinstance(value, str) and re.fullmatch(r'rrc[0-9]{2,3}', value, re.I) else None


def _distinct_routes(entries, origins, latest):
    """Keep the valid, distinct routes to one of the origins, from (collector, AS path, time) entries."""
    paths, seen, truncated = [], set(), False
    for scanned, (collector, as_path, at) in enumerate(entries):
        if len(paths) >= MAX_PATHS or scanned >= MAX_ROWS:
            truncated = True
            break
        path = _path(as_path)
        if not collector or not path or path[-1] not in origins:
            continue
        if at is not None and (latest is None or at > latest):
            latest = at
        if (collector, *path) not in seen:
            seen.add((collector, *path))
            paths.append({'as_path': path, 'collector': collector, 'observed_at': at})
    appearances = Counter(asn for path in paths for asn in set(path['as_path']))
    return {
        'paths': paths,
        'collectors': sorted({path['collector'] for path in paths}),
        'observed_at': latest,
        'top_asns': [
            {'asn': asn, 'path_count': n}
            for asn, n in sorted(appearances.items(), key=lambda item: (-item[1], item[0]))[:32]
        ],
    }, truncated


def _glass_entries(rrcs, prefix):
    for rrc in rrcs[:128]:
        collector = _collector_name(rrc.get('rrc')) if isinstance(rrc, dict) else None
        peers = rrc.get('peers') if collector else None
        for peer in peers if isinstance(peers, list) else ():
            if isinstance(peer, dict) and _prefix(peer.get('prefix')) == prefix:
                # RIPEstat misspells latest_time in some answers.
                at = _epoch(peer.get('latest_time')) or _epoch(peer.get('lastest_time')) or _epoch(peer.get('last_updated'))
                yield collector, peer.get('as_path'), at
            else:
                yield None, None, None


def collect_bgp(address, get=None):
    """Fetch bounded, read-only public BGP data. ``get(endpoint, params)`` is injectable.

    Returns numeric AS paths in the order reported by RIS (peer to origin).
    No queried address, peer address, next hop, or upstream response is returned.
    On missing routes, the verified prefix and origins are retained.
    Raises ValueError for invalid input; query failures get a structured status.
    """
    ip = public_address(address)
    get = get or _fetch
    out = {'source': SOURCE, 'family': 'ipv4' if ip.version == 4 else 'ipv6',
           'status': 'unavailable', 'prefix': None, 'prefix_length': None, 'origins': [], 'paths': [],
           'rpki': {}, 'observed_at': None, 'collectors': [], 'truncated': False,
           'warnings': [], 'top_asns': [], 'fetched_at': int(time.time())}
    try:
        data = _data(get, 'network-info', {'resource': str(ip)})
    except BGPSourceError:
        out['warnings'].append('network_info_unavailable')
        return out
    net = _prefix(data.get('prefix'))
    raw_asns = data.get('asns')
    if net is None or net.prefixlen == 0 or net.version != ip.version or ip not in net or not isinstance(raw_asns, list):
        out['warnings'].append('no_matching_prefix')
        return out
    asns = sorted({asn for raw in raw_asns[:MAX_ROWS] if (asn := _asn(raw)) is not None})
    if not asns:
        out['warnings'].append('no_origin_asn')
        return out
    host_route = net.prefixlen == net.max_prefixlen
    out.update(prefix=None if host_route else str(net), prefix_length=net.prefixlen,
               origins=asns[:MAX_ORIGINS], status='partial',
               truncated=len(asns) > MAX_ORIGINS or len(raw_asns) > MAX_ROWS)
    if host_route:
        out['warnings'].append('host_prefix_redacted')
    try:
        glass = _data(get, 'looking-glass', {'resource': str(net)})
        rrcs = glass.get('rrcs', [])
        if not isinstance(rrcs, list):
            raise BGPSourceError('Invalid looking-glass response')
        latest = _epoch(glass.get('latest_time')) or _epoch(glass.get('lastest_time'))
        routes, truncated = _distinct_routes(_glass_entries(rrcs, net), out['origins'], latest)
        out.update(routes, truncated=out['truncated'] or truncated or len(rrcs) > 128)
        if out['paths']:
            out['status'] = 'ok'
        else:
            out['warnings'].append('no_observed_paths')
    except BGPSourceError:
        out['warnings'].append('looking_glass_unavailable')
    for asn in out['origins']:
        try:
            row = _data(get, 'rpki-validation', {'resource': str(asn), 'prefix': str(net)})
            status = row.get('status')
            if (status not in ('valid', 'invalid_asn', 'invalid_length', 'unknown')
                    or ('prefix' in row and _prefix(row['prefix']) != net)
                    or ('resource' in row and _asn(row['resource']) != asn)):
                raise BGPSourceError('Invalid RPKI response')
            out['rpki'][str(asn)] = status
        except BGPSourceError:
            out['rpki'][str(asn)] = 'unavailable'
    if 'unavailable' in out['rpki'].values():
        out['warnings'].append('rpki_partial')
    return out


_ALLOWED_RPKI = frozenset(('valid', 'invalid_asn', 'invalid_length', 'unknown', 'unavailable'))
_ALLOWED_WARNINGS = frozenset((
    'network_info_unavailable', 'no_matching_prefix', 'no_origin_asn',
    'host_prefix_redacted', 'no_observed_paths', 'looking_glass_unavailable',
    'rpki_partial',
))


def normalize_bgp_report(raw: object, expected_family: str) -> dict:
    """Validate and sanitize an agent-submitted BGP snapshot without storing any host IP."""
    if expected_family not in ('ipv4', 'ipv6'):
        raise ValueError('地址族仅支持 ipv4 或 ipv6')
    if not isinstance(raw, dict):
        raise ValueError('BGP 报告格式无效')
    want_ver = 4 if expected_family == 'ipv4' else 6
    max_len = 32 if want_ver == 4 else 128

    raw_origins = raw.get('origins')
    origins = [_asn(item) for item in raw_origins[:MAX_ORIGINS]] if isinstance(raw_origins, list) else []
    origins = list(dict.fromkeys(asn for asn in origins if asn is not None))
    if not origins:
        raise ValueError('BGP 报告缺少有效的起源 ASN')

    prefix_out: str | None = None
    prefix_len: int | None = None
    raw_prefix = raw.get('prefix')
    if raw_prefix is not None:
        net = _prefix(raw_prefix)
        if net is None or net.version != want_ver or net.prefixlen == 0:
            raise ValueError('BGP 前缀格式无效或与地址族不匹配')
        if net.prefixlen < max_len:
            prefix_out = str(net)
        prefix_len = net.prefixlen
    elif type(raw.get('prefix_length')) is int and 1 <= raw['prefix_length'] <= max_len:
        prefix_len = raw['prefix_length']

    raw_paths = raw.get('paths')
    if raw_paths is None:
        raw_paths = []
    if not isinstance(raw_paths, list):
        raise ValueError('BGP 路径列表格式无效')
    routes, _ = _distinct_routes(
        (
            (_collector_name(entry.get('collector')), entry.get('as_path'), _epoch(entry.get('observed_at')))
            for entry in raw_paths[:MAX_PATHS] if isinstance(entry, dict)
        ),
        origins, _epoch(raw.get('observed_at')),
    )

    rpki: dict[str, str] = {}
    raw_rpki = raw.get('rpki')
    if isinstance(raw_rpki, dict):
        for asn in origins:
            st = raw_rpki.get(str(asn))
            if isinstance(st, str) and st in _ALLOWED_RPKI:
                rpki[str(asn)] = st

    warnings = [w for w in (raw.get('warnings') or []) if isinstance(w, str) and w in _ALLOWED_WARNINGS][:12]
    if prefix_len == max_len and 'host_prefix_redacted' not in warnings:
        warnings.append('host_prefix_redacted')

    return {
        'source': SOURCE,
        'family': expected_family,
        'status': 'ok' if routes['paths'] else 'partial',
        'prefix': prefix_out,
        'prefix_length': prefix_len,
        'origins': origins,
        **routes,
        'rpki': rpki,
        'truncated': bool(raw.get('truncated', False)) or len(raw_paths) > MAX_PATHS,
        'warnings': warnings,
        'fetched_at': _epoch(raw.get('fetched_at')) or int(time.time()),
    }
