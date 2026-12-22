"""Where a latency target is, looked up from its address."""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import urllib.request


def canonical_target_host(raw: object) -> str:
    """Normalize an IPv4/IPv6 literal or DNS hostname without port/brackets."""
    if not isinstance(raw, str):
        return ''
    s = raw.strip()
    if s.startswith('[') and s.endswith(']'):
        s = s[1:-1].strip()
    s = s.rstrip('.').lower()
    if not s or len(s) > 253 or any(ord(ch) <= 32 or ch in '/?#@' for ch in s):
        return ''
    try:
        return ipaddress.ip_address(s).compressed
    except ValueError:
        return s


def resolve_global_target_ip(host_key: str) -> str:
    """Resolve a normalized host/IP to a global public IP address, skipping private/reserved ranges."""
    if not host_key:
        return ''
    try:
        addr = ipaddress.ip_address(host_key)
        return addr.compressed if addr.is_global else ''
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host_key, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return ''
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        try:
            addr = ipaddress.ip_address(str(sockaddr[0]).split('%', 1)[0])
        except ValueError:
            continue
        if addr.is_global:
            return addr.compressed
    return ''


def default_geo_country_lookup(ip_str: str) -> str:
    """Lookup ISO-3166-1 alpha-2 country code for a global public IP with bounded timeouts."""
    for url, kind in (
        (f'https://api.country.is/{ip_str}', 'country_is'),
        (f'https://stat.ripe.net/data/geoloc/data.json?resource={ip_str}', 'ripe'),
    ):
        req = urllib.request.Request(
            url,
            headers={'User-Agent': 'HopObservatory/1.2', 'Accept': 'application/json'},
        )
        try:
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                payload = json.loads(resp.read(65536).decode('utf-8', errors='replace'))
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        if kind == 'country_is':
            cc = str(payload.get('country') or '').strip().upper()
            if re.fullmatch(r'[A-Z]{2}', cc):
                return cc
        else:
            locs = (payload.get('data') or {}).get('located_resources') or []
            for res in locs:
                for loc in ((res.get('locations') or []) if isinstance(res, dict) else ()):
                    cc = str((loc or {}).get('country') or '').strip().upper()
                    if re.fullmatch(r'[A-Z]{2}', cc):
                        return cc
    return ''
