"""Sing-box IPv6/dual-stack/NAT profile persistence, export/subscription rewriting, and batch ops."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import datetime as dt
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from hop.backups import forwarder_db_for

VALID_ADDRESS_FAMILIES = frozenset({'ipv4', 'ipv6', 'dual'})
VALID_BATCH_ACTIONS = frozenset({
    'delete',
    'extend_expiry',
    'set_expiry',
    'top_up',
    'reduce_quota',
    'set_quota',
    'reset_usage',
    'enable',
    'disable',
})
MAX_BATCH_USERS = 200
_HOSTNAME_RE = re.compile(
    r'^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+'
    r'[A-Za-z]{2,63}\.?$'
)

SINGBOX_PROFILE_SCHEMA = """
CREATE TABLE IF NOT EXISTS singbox_user_profiles (
    forwarder_user_id   INTEGER PRIMARY KEY,
    address_family TEXT NOT NULL DEFAULT 'ipv4',
    public_host    TEXT NOT NULL DEFAULT '',
    public_port    INTEGER NOT NULL DEFAULT 0,
    updated_at     INTEGER NOT NULL
)
"""


def ensure_singbox_profile_schema(conn: sqlite3.Connection) -> None:
    """Ensure the singbox_user_profiles metadata table exists in hop.sqlite3."""
    conn.execute(SINGBOX_PROFILE_SCHEMA)


def _is_ula_ipv6(addr: ipaddress.IPv6Address) -> bool:
    """Return True for RFC 4193 Unique Local Addresses (fc00::/7)."""
    return (int(addr) >> 121) == 0b1111110


def normalize_public_host(raw: Any, *, allow_loopback: bool = False) -> tuple[str, str]:
    """Validate and normalize a public entry host (IPv4, global IPv6, or FQDN).

    Returns ``(normalized_host_without_brackets, kind)`` where ``kind`` is one of
    ``'empty'``, ``'ipv4'``, ``'ipv6'``, or ``'domain'``. Raises ``ValueError``
    when the address is link-local (``fe80::/10``), ULA (``fc00::/7``), loopback,
    unspecified, multicast, or malformed.
    """
    if raw is None:
        return '', 'empty'
    if not isinstance(raw, str):
        raise ValueError('公网入口地址格式无效')
    host = raw.strip()
    if not host:
        return '', 'empty'
    if host.startswith('[') and host.endswith(']'):
        host = host[1:-1].strip()
    if not host or any(ch in host for ch in '/\\@?#% \t\r\n'):
        raise ValueError('公网入口地址不能包含协议、路径、端口或空白字符')

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if ip_obj.is_unspecified or ip_obj.is_multicast:
            raise ValueError('公网入口地址不能为未指定地址或组播地址')
        if ip_obj.is_link_local:
            raise ValueError('链路本地地址（如 fe80::/10）无法作为客户端公网连接入口')
        if ip_obj.is_loopback and not allow_loopback:
            raise ValueError('回环地址无法作为客户端公网连接入口')
        if isinstance(ip_obj, ipaddress.IPv6Address):
            if _is_ula_ipv6(ip_obj):
                raise ValueError('内部 ULA 地址（fc00::/7，如 fd00::）无法直接作为公网客户端入口，请填写服务商映射公网 IPv6')
            return ip_obj.compressed, 'ipv6'
        return str(ip_obj), 'ipv4'

    if ':' in host:
        raise ValueError('公网入口地址不应附带端口，外部端口请在「外部公网端口」中单独填写')
    if allow_loopback and host.lower() == 'localhost':
        return 'localhost', 'domain'
    if not _HOSTNAME_RE.fullmatch(host):
        raise ValueError('公网入口地址必须是有效的公网 IPv4、公网 IPv6 或完整域名')
    return host.rstrip('.'), 'domain'


def validate_singbox_profile_input(
    payload: dict[str, Any],
    *,
    allow_loopback: bool = False,
) -> dict[str, Any] | None:
    """Extract and validate optional Hop sing-box profile fields from a create/update body.

    Returns ``None`` when no profile fields were supplied (e.g. legacy caller),
    or a normalized dict ``{'address_family', 'public_host', 'public_port', 'host_kind'}``.
    """
    has_any = any(
        k in payload for k in ('address_family', 'public_host', 'public_port')
    )
    if not has_any:
        return None

    raw_family = payload.get('address_family')
    family = 'ipv4' if raw_family in (None, '') else str(raw_family).strip().lower()
    if family not in VALID_ADDRESS_FAMILIES:
        raise ValueError('入口地址族必须为 ipv4、ipv6 或 dual')

    public_host, host_kind = normalize_public_host(
        payload.get('public_host', ''), allow_loopback=allow_loopback
    )
    if host_kind == 'ipv4' and family == 'ipv6':
        raise ValueError('入口地址族选为 IPv6 时，自定义公网入口不能填写 IPv4 字面量')
    if host_kind == 'ipv6' and family == 'ipv4':
        raise ValueError('入口地址族选为 IPv4 时，自定义公网入口不能填写 IPv6 字面量')

    raw_port = payload.get('public_port', 0)
    if raw_port in (None, '', 0):
        public_port = 0
    elif type(raw_port) is int and 1 <= raw_port <= 65535:
        public_port = raw_port
    elif isinstance(raw_port, str) and raw_port.strip().isdigit():
        parsed_port = int(raw_port.strip())
        if not 0 <= parsed_port <= 65535:
            raise ValueError('外部公网端口必须在 1–65535 之间（留空或 0 表示与监听端口一致）')
        public_port = parsed_port
    else:
        raise ValueError('外部公网端口必须在 1–65535 之间（留空或 0 表示与监听端口一致）')

    return {
        'address_family': family,
        'public_host': public_host,
        'public_port': public_port,
        'host_kind': host_kind,
    }


def strip_profile_fields(payload: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow copy of payload without Hop-specific sing-box extension keys."""
    out = dict(payload)
    for k in ('address_family', 'public_host', 'public_port'):
        out.pop(k, None)
    return out


def save_singbox_profile(
    conn: sqlite3.Connection,
    forwarder_user_id: int,
    *,
    address_family: str,
    public_host: str = '',
    public_port: int = 0,
) -> None:
    """Upsert address family and NAT public endpoint metadata for a managed sing-box user."""
    now = int(time.time())
    conn.execute(
        'INSERT INTO singbox_user_profiles(forwarder_user_id, address_family, public_host, public_port, updated_at) '
        'VALUES(?, ?, ?, ?, ?) '
        'ON CONFLICT(forwarder_user_id) DO UPDATE SET '
        'address_family=excluded.address_family, '
        'public_host=excluded.public_host, '
        'public_port=excluded.public_port, '
        'updated_at=excluded.updated_at',
        (int(forwarder_user_id), address_family, public_host, int(public_port), now),
    )


def delete_singbox_profiles(conn: sqlite3.Connection, user_ids: list[int] | set[int]) -> None:
    """Remove persisted sing-box profile metadata for deleted user IDs."""
    ids = [int(x) for x in user_ids if int(x) > 0]
    if not ids:
        return
    ph = ','.join('?' for _ in ids)
    conn.execute(f'DELETE FROM singbox_user_profiles WHERE forwarder_user_id IN ({ph})', (*ids,))


def load_singbox_profiles(conn: sqlite3.Connection) -> dict[int, dict[str, Any]]:
    """Return a mapping of forwarder_user_id -> profile dict from hop.sqlite3."""
    ensure_singbox_profile_schema(conn)
    rows = conn.execute(
        'SELECT forwarder_user_id, address_family, public_host, public_port, updated_at '
        'FROM singbox_user_profiles'
    ).fetchall()
    out: dict[int, dict[str, Any]] = {}
    for r in rows:
        uid = int(r[0])
        out[uid] = {
            'address_family': str(r[1] or 'ipv4'),
            'public_host': str(r[2] or ''),
            'public_port': int(r[3] or 0),
            'updated_at': int(r[4] or 0),
        }
    return out


def load_linked_monitor_ips(conn: sqlite3.Connection) -> dict[int, dict[str, str]]:
    """Map forwarder_node_id -> {'ipv4': ..., 'ipv6': ...} from linked Hop probe nodes."""
    try:
        rows = conn.execute(
            'SELECT l.forwarder_node_id, n.public_ipv4, n.public_ipv6 '
            'FROM forwarder_node_links l JOIN nodes n ON n.id = l.monitor_node_id'
        ).fetchall()
    except sqlite3.Error:
        return {}
    out: dict[int, dict[str, str]] = {}
    for fid, v4, v6 in rows:
        c_v4 = _clean_ip_literal(v4, want_version=4)
        c_v6 = _clean_ip_literal(v6, want_version=6)
        out[int(fid)] = {'ipv4': c_v4, 'ipv6': c_v6}
    return out


def _clean_ip_literal(raw: Any, *, want_version: int | None = None) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return ''
    txt = raw.strip()
    if txt.startswith('[') and txt.endswith(']'):
        txt = txt[1:-1].strip()
    try:
        ip_obj = ipaddress.ip_address(txt)
    except ValueError:
        return ''
    if ip_obj.is_unspecified or ip_obj.is_link_local or ip_obj.is_multicast:
        return ''
    if isinstance(ip_obj, ipaddress.IPv6Address) and _is_ula_ipv6(ip_obj):
        return ''
    if want_version is not None and ip_obj.version != want_version:
        return ''
    return ip_obj.compressed if isinstance(ip_obj, ipaddress.IPv6Address) else str(ip_obj)


def _clean_host_or_ip(raw: Any) -> tuple[str, str]:
    """Return (clean_host, 'ipv4'|'ipv6'|'domain'|'')."""
    if not isinstance(raw, str) or not raw.strip():
        return '', ''
    txt = raw.strip()
    if txt.startswith('[') and txt.endswith(']'):
        txt = txt[1:-1].strip()
    v4 = _clean_ip_literal(txt, want_version=4)
    if v4:
        return v4, 'ipv4'
    v6 = _clean_ip_literal(txt, want_version=6)
    if v6:
        return v6, 'ipv6'
    if ':' not in txt and _HOSTNAME_RE.fullmatch(txt):
        return txt.rstrip('.'), 'domain'
    return '', ''


def resolve_node_endpoints(
    forwarder_node: dict[str, Any] | None,
    monitor_ips: dict[str, str] | None = None,
) -> dict[str, str]:
    """Resolve best available public IPv4 and IPv6 endpoints for one forwarder machine."""
    fnode = forwarder_node or {}
    pips = monitor_ips or {}
    host_val, host_kind = _clean_host_or_ip(fnode.get('host'))

    ipv4 = ''
    if host_kind in ('ipv4', 'domain'):
        ipv4 = host_val
    if not ipv4:
        ipv4 = pips.get('ipv4') or ''

    ipv6 = (
        _clean_ip_literal(fnode.get('ipv6_entry'), want_version=6)
        or _clean_ip_literal(fnode.get('ipv6_address'), want_version=6)
        or (host_val if host_kind == 'ipv6' else '')
        or (pips.get('ipv6') or '')
    )
    return {'ipv4': ipv4, 'ipv6': ipv6}


def enrich_nodes_list(
    nodes_payload: Any,
    linked_ips: dict[int, dict[str, str]],
) -> Any:
    """Attach resolved dual-stack public addresses to GET /api/nodes items for the UI."""
    if not isinstance(nodes_payload, list):
        return nodes_payload
    out: list[Any] = []
    for item in nodes_payload:
        if not isinstance(item, dict):
            out.append(item)
            continue
        fid = item.get('id')
        eps = resolve_node_endpoints(
            item, linked_ips.get(fid) if type(fid) is int else None
        )
        enriched = dict(item)
        enriched['resolved_ipv4'] = eps['ipv4']
        enriched['resolved_ipv6'] = eps['ipv6']
        out.append(enriched)
    return out


def enrich_singbox_users_list(
    users_payload: Any,
    profiles: dict[int, dict[str, Any]],
    nodes_by_id: dict[int, dict[str, Any]],
    linked_ips: dict[int, dict[str, str]],
) -> Any:
    """Attach address_family, public_host, public_port, and resolved endpoints to users list."""
    if not isinstance(users_payload, list):
        return users_payload
    out: list[Any] = []
    for item in users_payload:
        if not isinstance(item, dict):
            out.append(item)
            continue
        uid = item.get('id')
        nid = item.get('node_id')
        eps = resolve_node_endpoints(
            nodes_by_id.get(nid) if type(nid) is int else None,
            linked_ips.get(nid) if type(nid) is int else None,
        )
        prof = profiles.get(uid) if type(uid) is int else None
        if prof is not None:
            family = prof['address_family']
            pub_host = prof['public_host']
            pub_port = prof['public_port']
        else:
            family = 'ipv6' if (eps['ipv6'] and not eps['ipv4']) else 'ipv4'
            pub_host = ''
            pub_port = 0

        listen_port = int(item.get('port') or 0)
        eff_port = pub_port if pub_port > 0 else listen_port
        if pub_host:
            eff_host = pub_host
        elif family == 'ipv6':
            eff_host = eps['ipv6'] or eps['ipv4']
        else:
            eff_host = eps['ipv4'] or eps['ipv6']

        enriched = dict(item)
        enriched['address_family'] = family
        enriched['public_host'] = pub_host
        enriched['public_port'] = pub_port
        enriched['effective_host'] = eff_host
        enriched['effective_port'] = eff_port
        enriched['node_ipv4'] = eps['ipv4']
        enriched['node_ipv6'] = eps['ipv6']
        out.append(enriched)
    return out


def resolve_export_targets(
    *,
    listen_port: int,
    profile: dict[str, Any] | None,
    endpoints: dict[str, str],
    requested_family: str = '',
) -> tuple[str, int, str, list[str]]:
    """Determine ``(target_host, target_port, chosen_family, available_families)`` for export."""
    prof_family = str((profile or {}).get('address_family') or '').strip().lower()
    pub_host = str((profile or {}).get('public_host') or '').strip()
    pub_port = int((profile or {}).get('public_port') or 0)
    target_port = pub_port if 1 <= pub_port <= 65535 else int(listen_port)

    v4 = endpoints.get('ipv4') or ''
    v6 = endpoints.get('ipv6') or ''
    if pub_host:
        _, hkind = _clean_host_or_ip(pub_host)
        if hkind == 'ipv4':
            v4 = pub_host
            if prof_family != 'dual':
                v6 = ''
        elif hkind == 'ipv6':
            v6 = pub_host
            if prof_family != 'dual':
                v4 = ''
        else:
            # Custom domain name serves whichever family the node was configured for.
            if prof_family == 'ipv6':
                v6 = pub_host
                v4 = ''
            elif prof_family == 'dual':
                v4 = pub_host
                v6 = v6 or pub_host
            else:
                v4 = pub_host
                v6 = ''

    available: list[str] = []
    if v4:
        available.append('ipv4')
    if v6 and (v6 != v4 or not available):
        available.append('ipv6')
    elif v6 and prof_family == 'dual' and 'ipv6' not in available:
        available.append('ipv6')

    req = requested_family.strip().lower()
    if req and req not in ('ipv4', 'ipv6'):
        raise ValueError('地址类型必须为 ipv4 或 ipv6')

    if req:
        chosen = req
    elif prof_family == 'ipv6' and v6:
        chosen = 'ipv6'
    elif v4:
        chosen = 'ipv4'
    elif v6:
        chosen = 'ipv6'
    else:
        raise ValueError('该机器暂无可导出的公网地址')

    if chosen == 'ipv4':
        if not v4:
            raise ValueError('该节点没有可导出的 IPv4 地址')
        return v4, target_port, 'ipv4', available
    if not v6:
        raise ValueError('该节点没有可导出的 IPv6 地址')
    return v6, target_port, 'ipv6', available


def format_uri_hostport(host: str, port: int) -> str:
    """Format host:port for URIs, wrapping IPv6 literals in square brackets."""
    clean = host.strip()
    if clean.startswith('[') and clean.endswith(']'):
        clean = clean[1:-1]
    if ':' in clean:
        return f'[{clean}]:{int(port)}'
    return f'{clean}:{int(port)}'


def rewrite_share_uri(
    link: str,
    target_host: str,
    target_port: int,
    *,
    fragment_Override: str | None = None,
) -> str:
    """Rewrite server address, port, and optional display name in any sing-box share URI."""
    raw = (link or '').strip()
    if not raw:
        return raw
    clean_host = target_host.strip().strip('[]')

    if raw.lower().startswith('vmess://'):
        b64_part = raw[8:].strip()
        pad = '=' * ((4 - len(b64_part) % 4) % 4)
        try:
            decoded = base64.b64decode(b64_part + pad).decode('utf-8')
            doc = json.loads(decoded)
        except (ValueError, UnicodeDecodeError):
            return raw
        if not isinstance(doc, dict):
            return raw
        doc['add'] = clean_host
        doc['port'] = str(int(target_port))
        if fragment_Override is not None:
            doc['ps'] = fragment_Override
        encoded = base64.b64encode(
            json.dumps(doc, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        ).decode('ascii').rstrip('=')
        return f'vmess://{encoded}'

    parsed = urlsplit(raw)
    if not parsed.scheme or not parsed.netloc:
        return raw
    userinfo, sep, _ = parsed.netloc.rpartition('@')
    new_hostport = format_uri_hostport(clean_host, int(target_port))
    new_netloc = f'{userinfo}@{new_hostport}' if sep else new_hostport
    frag = parsed.fragment
    if fragment_Override is not None:
        from urllib.parse import quote
        frag = quote(fragment_Override, safe='')
    return urlunsplit((parsed.scheme, new_netloc, parsed.path, parsed.query, frag))


def rewrite_client_config_json(
    raw_config: Any,
    target_host: str,
    target_port: int,
) -> Any:
    """Rewrite outbounds[0].server and server_port in an exported sing-box client config."""
    clean_host = target_host.strip().strip('[]')
    was_str = isinstance(raw_config, (str, bytes))
    try:
        if isinstance(raw_config, bytes):
            doc = json.loads(raw_config.decode('utf-8'))
        elif isinstance(raw_config, str):
            doc = json.loads(raw_config)
        elif isinstance(raw_config, dict):
            doc = json.loads(json.dumps(raw_config))
        else:
            return raw_config
    except ValueError:
        return raw_config

    outbounds = doc.get('outbounds') if isinstance(doc, dict) else None
    if isinstance(outbounds, list) and outbounds and isinstance(outbounds[0], dict):
        outbounds[0]['server'] = clean_host
        outbounds[0]['server_port'] = int(target_port)

    if was_str:
        return json.dumps(doc, ensure_ascii=False, indent=2)
    return doc


# ---------------------------------------------------------------------------
# Zero-dependency ISO/IEC 18004 QR Code (Byte Mode, ECC Level L, Version 1..20)
# ---------------------------------------------------------------------------

# (total_data_codewords, ec_codewords_per_block, g1_blocks, g1_data_cw, g2_blocks, g2_data_cw)
_QR_LEVEL_L_SPECS: tuple[tuple[int, int, int, int, int, int], ...] = (
    (19, 7, 1, 19, 0, 0),       # v1
    (34, 10, 1, 34, 0, 0),      # v2
    (55, 15, 1, 55, 0, 0),      # v3
    (80, 20, 1, 80, 0, 0),      # v4
    (108, 26, 1, 108, 0, 0),    # v5
    (136, 18, 2, 68, 0, 0),     # v6
    (156, 20, 2, 78, 0, 0),     # v7
    (194, 24, 2, 97, 0, 0),     # v8
    (232, 30, 2, 116, 0, 0),    # v9
    (274, 18, 2, 68, 2, 69),    # v10
    (324, 20, 4, 81, 0, 0),     # v11
    (370, 24, 2, 92, 2, 93),    # v12
    (428, 26, 4, 107, 0, 0),    # v13
    (461, 30, 3, 115, 1, 116),  # v14
    (523, 22, 5, 87, 1, 88),    # v15
    (589, 24, 5, 98, 1, 99),    # v16
    (647, 28, 1, 107, 5, 108),  # v17
    (721, 30, 5, 120, 1, 121),  # v18
    (795, 28, 3, 113, 4, 114),  # v19
    (861, 28, 3, 107, 5, 108),  # v20
)

_QR_ALIGN_POS: tuple[tuple[int, ...], ...] = (
    (),
    (6, 18),
    (6, 22),
    (6, 26),
    (6, 30),
    (6, 34),
    (6, 22, 38),
    (6, 24, 42),
    (6, 26, 46),
    (6, 28, 50),
    (6, 30, 54),
    (6, 32, 58),
    (6, 34, 62),
    (6, 26, 46, 66),
    (6, 26, 48, 70),
    (6, 26, 50, 74),
    (6, 30, 54, 78),
    (6, 30, 56, 82),
    (6, 30, 58, 86),
    (6, 34, 62, 90),
)

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_encode(data: list[int], ec_len: int) -> list[int]:
    gen = [1]
    for i in range(ec_len):
        nxt = [0] * (len(gen) + 1)
        factor = _GF_EXP[i]
        for j, g in enumerate(gen):
            nxt[j] ^= g
            nxt[j + 1] ^= _gf_mul(g, factor)
        gen = nxt
    rem = [0] * ec_len
    for byte in data:
        lead = byte ^ rem[0]
        rem = rem[1:] + [0]
        if lead:
            for j in range(ec_len):
                rem[j] ^= _gf_mul(gen[j + 1], lead)
    return rem


def generate_qr_svg_data_url(text: str) -> str:
    """Encode a UTF-8 share URI into a crisp SVG QR code data URL without external dependencies."""
    payload = text.encode('utf-8')
    length = len(payload)
    ver = 0
    spec: tuple[int, int, int, int, int, int] | None = None
    for idx, cand in enumerate(_QR_LEVEL_L_SPECS, start=1):
        count_bits = 8 if idx <= 9 else 16
        cap_bytes = cand[0] - (4 + count_bits + 7) // 8
        # Exact bit fit check: 4 mode bits + count_bits + 8*length <= 8 * total_data_cw
        if 4 + count_bits + length * 8 <= cand[0] * 8 and length <= cap_bytes + 1:
            ver = idx
            spec = cand
            break
    if spec is None:
        raise ValueError('链接过长，无法生成二维码')

    total_data_cw, ec_cw, g1_blocks, g1_cw, g2_blocks, g2_cw = spec
    count_bits = 8 if ver <= 9 else 16
    bits: list[int] = [0, 1, 0, 0]  # Byte mode = 0100
    for shift in range(count_bits - 1, -1, -1):
        bits.append((length >> shift) & 1)
    for b in payload:
        for shift in range(7, -1, -1):
            bits.append((b >> shift) & 1)
    max_bits = total_data_cw * 8
    for _ in range(min(4, max_bits - len(bits))):
        bits.append(0)
    while len(bits) % 8 != 0:
        bits.append(0)
    data_cw = [
        int(''.join(str(bit) for bit in bits[i:i + 8]), 2)
        for i in range(0, len(bits), 8)
    ]
    pad_seq = (0xEC, 0x11)
    p_idx = 0
    while len(data_cw) < total_data_cw:
        data_cw.append(pad_seq[p_idx & 1])
        p_idx += 1

    blocks_data: list[list[int]] = []
    blocks_ec: list[list[int]] = []
    pos = 0
    for _ in range(g1_blocks):
        blk = data_cw[pos:pos + g1_cw]
        pos += g1_cw
        blocks_data.append(blk)
        blocks_ec.append(_rs_encode(blk, ec_cw))
    for _ in range(g2_blocks):
        blk = data_cw[pos:pos + g2_cw]
        pos += g2_cw
        blocks_data.append(blk)
        blocks_ec.append(_rs_encode(blk, ec_cw))

    interleaved: list[int] = []
    max_blk_len = max(g1_cw, g2_cw)
    for col in range(max_blk_len):
        for blk in blocks_data:
            if col < len(blk):
                interleaved.append(blk[col])
    for col in range(ec_cw):
        for ec in blocks_ec:
            interleaved.append(ec[col])

    size = 17 + 4 * ver
    grid: list[list[int | None]] = [[None] * size for _ in range(size)]
    reserved: list[list[bool]] = [[False] * size for _ in range(size)]

    def set_fn(r: int, c: int, val: int) -> None:
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = val
            reserved[r][c] = True

    def put_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                on = (
                    0 <= dr <= 6
                    and 0 <= dc <= 6
                    and (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4))
                )
                set_fn(top + dr, left + dc, 1 if on else 0)

    put_finder(0, 0)
    put_finder(0, size - 7)
    put_finder(size - 7, 0)

    for i in range(8, size - 8):
        set_fn(6, i, (i + 1) & 1)
        set_fn(i, 6, (i + 1) & 1)

    align = _QR_ALIGN_POS[ver - 1]
    for ar in align:
        for ac in align:
            if (ar < 9 and ac < 9) or (ar < 9 and ac > size - 10) or (ar > size - 10 and ac < 9):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    on = max(abs(dr), abs(dc)) in (0, 2)
                    set_fn(ar + dr, ac + dc, 1 if on else 0)

    set_fn(size - 8, 8, 1)  # Dark module
    for i in range(9):
        if i != 6:
            if not reserved[8][i]:
                set_fn(8, i, 0)
            if not reserved[i][8]:
                set_fn(i, 8, 0)
    for i in range(8):
        set_fn(8, size - 1 - i, 0)
        set_fn(size - 1 - i, 8, 0)

    if ver >= 7:
        v_rem = ver
        for _ in range(12):
            v_rem = (v_rem << 1) ^ (0x1F25 if (v_rem >> 11) & 1 else 0)
        v_bits = (ver << 12) | v_rem
        for i in range(18):
            bit = (v_bits >> i) & 1
            r_pos, c_pos = i // 3, size - 11 + (i % 3)
            set_fn(r_pos, c_pos, bit)
            set_fn(c_pos, r_pos, bit)

    stream_bits: list[int] = []
    for cw in interleaved:
        for shift in range(7, -1, -1):
            stream_bits.append((cw >> shift) & 1)

    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for dc in (0, -1):
                cc = col + dc
                if not reserved[row][cc]:
                    val = stream_bits[bit_idx] if bit_idx < len(stream_bits) else 0
                    bit_idx += 1
                    if ((row + cc) & 1) == 0:  # Mask 0
                        val ^= 1
                    grid[row][cc] = val
        upward = not upward
        col -= 2

    # Format info for Level L (01) + Mask 0 (000) -> data = 0b01000
    fmt_data = 0b01000
    f_rem = fmt_data
    for _ in range(10):
        f_rem = (f_rem << 1) ^ (0x537 if (f_rem >> 9) & 1 else 0)
    fmt_bits = ((fmt_data << 10) | f_rem) ^ 0x5412

    fmt_coords_a = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    for i, (fr, fc) in enumerate(fmt_coords_a):
        grid[fr][fc] = (fmt_bits >> i) & 1
    for i in range(7):
        grid[size - 1 - i][8] = (fmt_bits >> i) & 1
    for i in range(7, 15):
        grid[8][size - 15 + i] = (fmt_bits >> i) & 1

    margin = 2
    dim = size + margin * 2
    paths: list[str] = []
    for r in range(size):
        c = 0
        while c < size:
            if grid[r][c] == 1:
                start = c
                while c < size and grid[r][c] == 1:
                    c += 1
                paths.append(f'M{start + margin} {r + margin}h{c - start}v1h-{c - start}z')
            else:
                c += 1
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'width="256" height="256" shape-rendering="crispEdges">'
        f'<rect width="{dim}" height="{dim}" fill="#ffffff"/>'
        f'<path fill="#000000" d="{"".join(paths)}"/></svg>'
    )
    return 'data:image/svg+xml;base64,' + base64.b64encode(svg.encode('utf-8')).decode('ascii')


# ---------------------------------------------------------------------------
# Client subscription rewriting (Clash / Base64 / Shadowrocket / Loon / QX)
# ---------------------------------------------------------------------------

def _resolve_forwarder_db(hop_server: Any) -> Path | None:
    """Locate forwarder.db from HOP_FORWARDER_DB or the active HopServer.db path."""
    explicit = os.environ.get('HOP_FORWARDER_DB', '').strip()
    if explicit:
        cand = Path(explicit)
        try:
            if cand.is_file() and not cand.is_symlink():
                return cand
        except OSError:
            return None
    db_raw = (
        getattr(hop_server, 'db', None)
        or getattr(hop_server, 'db_path', None)
        or getattr(getattr(hop_server, 'app', None), 'db', None)
    )
    if not db_raw:
        return None
    return forwarder_db_for(Path(db_raw))


def _load_forwarder_subscription_targets(
    hop_server: Any,
    *,
    sub_id: int = 0,
    sub_token: str = '',
) -> list[dict[str, Any]]:
    """Inspect active members of a forwarder subscription and resolve any IPv6/NAT overrides."""
    if not hasattr(hop_server, 'connection'):
        return []
    fwd_db = _resolve_forwarder_db(hop_server)
    if fwd_db is None:
        return []

    with hop_server.connection() as pconn:
        profiles = load_singbox_profiles(pconn)
        linked_ips = load_linked_monitor_ips(pconn)

    if not profiles and not any(v.get('ipv6') for v in linked_ips.values()):
        return []

    uri = f'file:{fwd_db.as_posix()}?mode=ro'
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=3.0)) as fconn:
            fconn.row_factory = sqlite3.Row
            if sub_token:
                if len(sub_token) != 43:
                    return []
                tok_hash = hashlib.sha256(sub_token.encode('ascii', errors='ignore')).digest()
                srow = fconn.execute(
                    'SELECT id, mode FROM subscriptions WHERE token_hash = ?',
                    (tok_hash,),
                ).fetchone()
            else:
                srow = fconn.execute(
                    'SELECT id, mode FROM subscriptions WHERE id = ?',
                    (int(sub_id),),
                ).fetchone()
            if not srow:
                return []
            actual_sid = int(srow['id'])
            mrows = fconn.execute(
                'SELECT m.user_id, u.name AS user_name, u.protocol, u.port, u.enabled, '
                'u.status, u.quota_paused_at, u.expires_at, '
                'n.id AS node_id, n.name AS node_name, n.host, n.ipv6_address, n.ipv6_entry '
                'FROM subscription_members m '
                'JOIN singbox_users u ON u.id = m.user_id '
                'JOIN nodes n ON n.id = u.node_id '
                'WHERE m.subscription_id = ? '
                'ORDER BY m.user_id',
                (actual_sid,),
            ).fetchall()
    except sqlite3.Error:
        return []

    now_utc = dt.datetime.now(dt.timezone.utc)
    seen_names: dict[str, int] = {}
    plans: list[dict[str, Any]] = []

    for r in mrows:
        if not bool(r['enabled']) or str(r['status'] or '') == 'error' or r['quota_paused_at'] is not None:
            continue
        exp_raw = r['expires_at']
        if isinstance(exp_raw, str) and exp_raw.strip() and not exp_raw.startswith('0001-'):
            exp_dt = _parse_rfc3339_utc(exp_raw)
            if exp_dt is not None and exp_dt <= now_utc:
                continue

        uid = int(r['user_id'])
        nid = int(r['node_id'])
        listen_port = int(r['port'])
        raw_disp = f"{r['user_name']} / {r['node_name']} / {r['protocol']}"
        base_name = ' '.join(raw_disp.split())[:80] or f'节点{len(plans) + 1}'
        if base_name == '订阅节点':
            base_name += ' (节点)'
        rendered_name = base_name
        suffix = 2
        while rendered_name in seen_names:
            rendered_name = f'{base_name} ({suffix})'
            suffix += 1
        seen_names[rendered_name] = 1

        fnode = {
            'id': nid,
            'host': r['host'],
            'ipv6_address': r['ipv6_address'],
            'ipv6_entry': r['ipv6_entry'],
        }
        eps = resolve_node_endpoints(fnode, linked_ips.get(nid))
        prof = profiles.get(uid)
        prof_family = str((prof or {}).get('address_family') or 'ipv4')
        pub_host = str((prof or {}).get('public_host') or '')
        pub_port = int((prof or {}).get('public_port') or 0)
        eff_port = pub_port if 1 <= pub_port <= 65535 else listen_port

        upstream_host = str(r['host'] or '').strip().strip('[]')
        v4_host = pub_host if (pub_host and _clean_host_or_ip(pub_host)[1] != 'ipv6') else (eps['ipv4'] or upstream_host)
        v6_host = pub_host if (pub_host and _clean_host_or_ip(pub_host)[1] in ('ipv6', 'domain')) else eps['ipv6']

        needs_change = False
        if prof_family == 'ipv6' and v6_host:
            needs_change = (v6_host != upstream_host) or (eff_port != listen_port)
        elif prof_family == 'dual' and v6_host:
            needs_change = True
        elif pub_host or eff_port != listen_port:
            needs_change = True

        plans.append({
            'user_id': uid,
            'rendered_name': rendered_name,
            'family': prof_family,
            'v4_host': v4_host,
            'v6_host': v6_host,
            'port': eff_port,
            'listen_port': listen_port,
            'upstream_host': upstream_host,
            'needs_change': needs_change,
        })

    if not any(p['needs_change'] for p in plans):
        return []
    return plans


def rewrite_subscription_payload(
    raw_content: str,
    *,
    format_name: str,
    plans: list[dict[str, Any]],
) -> tuple[str, int]:
    """Rewrite rendered subscription output for ipv6/dual/NAT nodes across all 5 formats.

    Returns ``(new_content, extra_added_nodes_count)``.
    """
    if not plans or not raw_content:
        return raw_content, 0

    fmt = (format_name or 'base64').strip().lower()
    by_name = {p['rendered_name']: p for p in plans}

    if fmt == 'clash':
        try:
            doc = json.loads(raw_content)
        except ValueError:
            return raw_content, 0
        proxies = doc.get('proxies') if isinstance(doc, dict) else None
        if not isinstance(proxies, list):
            return raw_content, 0
        new_proxies: list[dict[str, Any]] = []
        name_replacements: dict[str, list[str]] = {}
        added = 0
        used_names = {str(p.get('name') or '') for p in proxies if isinstance(p, dict)}

        for p in proxies:
            if not isinstance(p, dict):
                continue
            pname = str(p.get('name') or '')
            plan = by_name.get(pname)
            if plan is None or not plan['needs_change']:
                new_proxies.append(p)
                continue
            if plan['family'] == 'dual' and plan['v4_host'] and plan['v6_host'] and plan['v4_host'] != plan['v6_host']:
                p4 = dict(p)
                p4['server'] = plan['v4_host']
                p4['port'] = plan['port']
                p6 = dict(p)
                v6_name = _unique_sub_name(f'{pname} [IPv6]', used_names)
                used_names.add(v6_name)
                p6['name'] = v6_name
                p6['server'] = plan['v6_host']
                p6['port'] = plan['port']
                new_proxies.extend((p4, p6))
                name_replacements[pname] = [pname, v6_name]
                added += 1
            else:
                target_h = plan['v6_host'] if (plan['family'] == 'ipv6' and plan['v6_host']) else plan['v4_host']
                p_copy = dict(p)
                if target_h:
                    p_copy['server'] = target_h
                p_copy['port'] = plan['port']
                new_proxies.append(p_copy)

        doc['proxies'] = new_proxies
        if name_replacements and isinstance(doc.get('proxy-groups'), list):
            for grp in doc['proxy-groups']:
                if isinstance(grp, dict) and isinstance(grp.get('proxies'), list):
                    expanded: list[str] = []
                    for item_name in grp['proxies']:
                        expanded.extend(name_replacements.get(item_name, [item_name]))
                    grp['proxies'] = expanded
        return json.dumps(doc, ensure_ascii=False, indent=2), added

    if fmt in ('base64', 'shadowrocket'):
        padded = raw_content.strip()
        pad = '=' * ((4 - len(padded) % 4) % 4)
        try:
            decoded_lines = base64.b64decode(padded + pad).decode('utf-8').splitlines()
        except (ValueError, UnicodeDecodeError):
            return raw_content, 0

        out_lines: list[str] = []
        real_idx = 0
        added = 0
        for line in decoded_lines:
            s = line.strip()
            if not s:
                continue
            if '@127.0.0.1:1#' in s:
                out_lines.append(s)
                continue
            plan = plans[real_idx] if real_idx < len(plans) else None
            real_idx += 1
            if plan is None or not plan['needs_change']:
                out_lines.append(s)
                continue
            if plan['family'] == 'dual' and plan['v4_host'] and plan['v6_host'] and plan['v4_host'] != plan['v6_host']:
                out_lines.append(rewrite_share_uri(s, plan['v4_host'], plan['port']))
                v6_frag = _extract_uri_display_name(s)
                v6_label = f'{v6_frag} [IPv6]' if v6_frag else None
                out_lines.append(
                    rewrite_share_uri(s, plan['v6_host'], plan['port'], fragment_Override=v6_label)
                )
                added += 1
            else:
                target_h = plan['v6_host'] if (plan['family'] == 'ipv6' and plan['v6_host']) else plan['v4_host']
                out_lines.append(rewrite_share_uri(s, target_h or plan['upstream_host'], plan['port']))

        joined = '\n'.join(out_lines) + '\n'
        return base64.b64encode(joined.encode('utf-8')).decode('ascii'), added

    if fmt == 'loon':
        out_lines = []
        added = 0
        for line in raw_content.splitlines():
            if ' = ' not in line or ',127.0.0.1,1,' in line:
                out_lines.append(line)
                continue
            lhs, rhs = line.split(' = ', 1)
            plan = by_name.get(lhs.strip())
            if plan is None or not plan['needs_change']:
                out_lines.append(line)
                continue
            if plan['family'] == 'dual' and plan['v4_host'] and plan['v6_host'] and plan['v4_host'] != plan['v6_host']:
                out_lines.append(f"{lhs} = {_rewrite_loon_rhs(rhs, plan['v4_host'], plan['port'])}")
                out_lines.append(f"{lhs} [IPv6] = {_rewrite_loon_rhs(rhs, plan['v6_host'], plan['port'])}")
                added += 1
            else:
                target_h = plan['v6_host'] if (plan['family'] == 'ipv6' and plan['v6_host']) else plan['v4_host']
                out_lines.append(f"{lhs} = {_rewrite_loon_rhs(rhs, target_h or plan['upstream_host'], plan['port'])}")
        return '\n'.join(out_lines) + '\n', added

    if fmt == 'qx':
        out_lines = []
        added = 0
        for line in raw_content.splitlines():
            if ', tag=' not in line or '=127.0.0.1:1,' in line:
                out_lines.append(line)
                continue
            _, tag_val = line.rsplit(', tag=', 1)
            plan = by_name.get(tag_val.strip())
            if plan is None or not plan['needs_change']:
                out_lines.append(line)
                continue
            if plan['family'] == 'dual' and plan['v4_host'] and plan['v6_host'] and plan['v4_host'] != plan['v6_host']:
                out_lines.append(_rewrite_qx_line(line, plan['v4_host'], plan['port']))
                out_lines.append(_rewrite_qx_line(line, plan['v6_host'], plan['port'], new_tag=f'{tag_val.strip()} [IPv6]'))
                added += 1
            else:
                target_h = plan['v6_host'] if (plan['family'] == 'ipv6' and plan['v6_host']) else plan['v4_host']
                out_lines.append(_rewrite_qx_line(line, target_h or plan['upstream_host'], plan['port']))
        return '\n'.join(out_lines) + '\n', added

    return raw_content, 0


def _unique_sub_name(cand: str, existing: set[str]) -> str:
    if cand not in existing:
        return cand
    idx = 2
    while f'{cand} ({idx})' in existing:
        idx += 1
    return f'{cand} ({idx})'


def _extract_uri_display_name(uri: str) -> str:
    if uri.lower().startswith('vmess://'):
        b64_part = uri[8:].strip()
        pad = '=' * ((4 - len(b64_part) % 4) % 4)
        try:
            doc = json.loads(base64.b64decode(b64_part + pad).decode('utf-8'))
            return str(doc.get('ps') or '').strip() if isinstance(doc, dict) else ''
        except (ValueError, UnicodeDecodeError):
            return ''
    from urllib.parse import unquote
    return unquote(urlsplit(uri).fragment or '').strip()


def _rewrite_loon_rhs(rhs: str, host: str, port: int) -> str:
    parts = rhs.split(',', 3)
    if len(parts) < 4:
        return rhs
    clean = host.strip().strip('[]')
    fmt_host = f'[{clean}]' if ':' in clean else clean
    return f'{parts[0]},{fmt_host},{int(port)},{parts[3]}'


def _rewrite_qx_line(line: str, host: str, port: int, *, new_tag: str | None = None) -> str:
    first_comma = line.find(',')
    if first_comma < 0 or '=' not in line[:first_comma]:
        return line
    proto, _ = line[:first_comma].split('=', 1)
    rebuilt = f'{proto.strip()}={format_uri_hostport(host, port)}{line[first_comma:]}'
    if new_tag is not None and ', tag=' in rebuilt:
        prefix, _ = rebuilt.rsplit(', tag=', 1)
        rebuilt = f'{prefix}, tag={new_tag}'
    return rebuilt


def infer_subscription_format(query: str, user_agent: str) -> str:
    """Match hop-forwarder FormatForUserAgent selection when ?format= is omitted."""
    if query:
        fmt = (parse_qs(query).get('format') or [''])[0].strip().lower()
        if fmt:
            return fmt
    ua = (user_agent or '').lower()
    if 'shadowrocket' in ua:
        return 'shadowrocket'
    if 'loon' in ua:
        return 'loon'
    if 'quantumult' in ua:
        return 'qx'
    if any(k in ua for k in ('stash', 'clash', 'mihomo')):
        return 'clash'
    return 'base64'


def _parse_rfc3339_utc(raw: Any) -> dt.datetime | None:
    if not isinstance(raw, str) or not raw.strip() or raw.startswith('0001-'):
        return None
    txt = raw.strip()
    if txt.endswith('Z'):
        txt = txt[:-1] + '+00:00'
    try:
        parsed = dt.datetime.fromisoformat(txt)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _format_rfc3339_utc(val: dt.datetime) -> str:
    return val.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


# ---------------------------------------------------------------------------
# Batch sing-box operations (per-node serialized, cross-node bounded parallel)
# ---------------------------------------------------------------------------

def execute_singbox_batch(
    *,
    orchestrator: Any,
    hop_server: Any,
    auth_headers: dict[str, str],
    body: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """Validate and execute a batch sing-box operation across selected user IDs."""
    raw_ids = body.get('user_ids')
    if (
        not isinstance(raw_ids, list)
        or not 1 <= len(raw_ids) <= MAX_BATCH_USERS
        or any(type(x) is not int or x <= 0 for x in raw_ids)
    ):
        return 400, {'error': f'请选择 1–{MAX_BATCH_USERS} 个有效的代理节点'}

    user_ids: list[int] = list(dict.fromkeys(raw_ids))
    action = str(body.get('action') or '').strip().lower()
    if action not in VALID_BATCH_ACTIONS:
        return 400, {'error': '不支持的批量操作类型'}

    days_delta = 0.0
    apply_to_permanent = bool(body.get('apply_to_permanent', False))
    target_expiry_iso = ''
    quota_bytes = 0

    if action == 'extend_expiry':
        raw_days = body.get('days_delta')
        if type(raw_days) not in (int, float) or not (-3650 <= float(raw_days) <= 3650) or float(raw_days) == 0:
            return 400, {'error': '批量增减天数必须在 -3650 到 +3650 之间且不能为 0'}
        days_delta = float(raw_days)
    elif action == 'set_expiry':
        if bool(body.get('permanent', False)):
            target_expiry_iso = '0001-01-01T00:00:00Z'
        else:
            parsed_exp = _parse_rfc3339_utc(body.get('expires_at'))
            if parsed_exp is None or parsed_exp <= dt.datetime.now(dt.timezone.utc):
                return 400, {'error': '请选择未来的到期时间，或选择设为永久有效'}
            target_expiry_iso = _format_rfc3339_utc(parsed_exp)
    elif action in ('top_up', 'reduce_quota'):
        raw_bytes = body.get('bytes')
        if type(raw_bytes) is not int or raw_bytes <= 0:
            return 400, {'error': '批量增减流量额度必须大于 0'}
        quota_bytes = raw_bytes
    elif action == 'set_quota':
        raw_bytes = body.get('bytes')
        if type(raw_bytes) is not int or raw_bytes < 0:
            return 400, {'error': '周期流量上限必须大于或等于 0（0 表示不限流量）'}
        quota_bytes = raw_bytes

    st_list, all_users = orchestrator.loopback_json(
        'GET', '/api/singbox/users', extra_headers=auth_headers, timeout=10.0
    )
    if st_list in (401, 403):
        msg = str(all_users.get('error') or '未登录') if isinstance(all_users, dict) else '未登录'
        return st_list, {'error': msg}
    if st_list != 200 or not isinstance(all_users, list):
        return 502, {'error': '无法读取当前代理节点列表'}

    users_by_id: dict[int, dict[str, Any]] = {
        int(u['id']): u
        for u in all_users
        if isinstance(u, dict) and type(u.get('id')) is int
    }

    buckets: dict[int, list[dict[str, Any]]] = {}
    failed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for uid in user_ids:
        u = users_by_id.get(uid)
        if u is None:
            if action == 'delete':
                skipped.append({'id': uid, 'name': f'#{uid}', 'reason': '节点已不存在'})
            else:
                failed.append({'id': uid, 'name': f'#{uid}', 'error': '节点不存在'})
            continue
        if action != 'delete' and str(u.get('source') or '') != 'managed':
            skipped.append({'id': uid, 'name': str(u.get('name') or f'#{uid}'), 'reason': '外部未接管节点不支持此操作'})
            continue
        nid = int(u.get('node_id') or 0)
        buckets.setdefault(nid, []).append(u)

    succeeded: list[int] = []
    deleted_ids: list[int] = []

    def run_bucket(items: list[dict[str, Any]]) -> tuple[list[int], list[int], list[dict[str, Any]], list[dict[str, Any]]]:
        b_ok: list[int] = []
        b_del: list[int] = []
        b_fail: list[dict[str, Any]] = []
        b_skip: list[dict[str, Any]] = []
        now_utc = dt.datetime.now(dt.timezone.utc)

        for u in items:
            uid = int(u['id'])
            uname = str(u.get('name') or f'#{uid}')
            if action == 'delete':
                code, resp = orchestrator.loopback_json(
                    'DELETE', f'/api/singbox/users/{uid}', extra_headers=auth_headers, timeout=45.0
                )
                if code in (200, 204, 404):
                    b_ok.append(uid)
                    b_del.append(uid)
                else:
                    b_fail.append({'id': uid, 'name': uname, 'error': _err_text(resp, '删除失败')})
            elif action == 'enable':
                code, resp = orchestrator.loopback_json(
                    'POST', f'/api/singbox/users/{uid}/start', extra_headers=auth_headers, timeout=30.0
                )
                if code == 200:
                    b_ok.append(uid)
                else:
                    b_fail.append({'id': uid, 'name': uname, 'error': _err_text(resp, '开启失败')})
            elif action == 'disable':
                code, resp = orchestrator.loopback_json(
                    'POST', f'/api/singbox/users/{uid}/stop', extra_headers=auth_headers, timeout=30.0
                )
                if code == 200:
                    b_ok.append(uid)
                else:
                    b_fail.append({'id': uid, 'name': uname, 'error': _err_text(resp, '关闭失败')})
            elif action == 'reset_usage':
                code, resp = orchestrator.loopback_json(
                    'POST', f'/api/singbox/users/{uid}/reset', extra_headers=auth_headers, timeout=30.0
                )
                if code == 200:
                    b_ok.append(uid)
                else:
                    b_fail.append({'id': uid, 'name': uname, 'error': _err_text(resp, '重置流量失败')})
            elif action == 'top_up':
                total_q = int(u.get('base_quota_bytes') or 0) + int(u.get('top_up_bytes') or 0)
                if total_q == 0:
                    b_skip.append({'id': uid, 'name': uname, 'reason': '不限额度节点无需加量'})
                    continue
                code, resp = orchestrator.loopback_json(
                    'POST',
                    f'/api/singbox/users/{uid}/top-up',
                    {'bytes': quota_bytes},
                    extra_headers=auth_headers,
                    timeout=30.0,
                )
                if code == 200:
                    b_ok.append(uid)
                else:
                    b_fail.append({'id': uid, 'name': uname, 'error': _err_text(resp, '加量失败')})
            elif action == 'reduce_quota':
                total_q = int(u.get('base_quota_bytes') or 0) + int(u.get('top_up_bytes') or 0)
                if total_q == 0:
                    b_skip.append({'id': uid, 'name': uname, 'reason': '不限额度节点无法减量，可使用重设总额度'})
                    continue
                code, resp = orchestrator.loopback_json(
                    'POST',
                    f'/api/singbox/users/{uid}/reduce',
                    {'bytes': quota_bytes},
                    extra_headers=auth_headers,
                    timeout=30.0,
                )
                if code == 200:
                    b_ok.append(uid)
                else:
                    b_fail.append({'id': uid, 'name': uname, 'error': _err_text(resp, '减量失败（可能低于已用流量或超过剩余额度）')})
            elif action == 'set_quota':
                cur_exp = _parse_rfc3339_utc(u.get('expires_at'))
                exp_payload = _format_rfc3339_utc(cur_exp) if (cur_exp and cur_exp > now_utc) else None
                upd_payload = {
                    'name': uname,
                    'quota_bytes': quota_bytes,
                    'period_days': int(u.get('period_days') or 30),
                    'expires_at': exp_payload,
                    'enabled': bool(u.get('enabled', True)),
                    'upload_limit_mbps': round(int(u.get('upload_limit_bps') or 0) / 1_000_000),
                    'download_limit_mbps': round(int(u.get('download_limit_bps') or 0) / 1_000_000),
                }
                code, resp = orchestrator.loopback_json(
                    'PUT',
                    f'/api/singbox/users/{uid}',
                    upd_payload,
                    extra_headers=auth_headers,
                    timeout=30.0,
                )
                if code == 200:
                    b_ok.append(uid)
                else:
                    b_fail.append({'id': uid, 'name': uname, 'error': _err_text(resp, '重设额度失败')})
            elif action == 'set_expiry':
                code, resp = orchestrator.loopback_json(
                    'POST',
                    f'/api/singbox/users/{uid}/expiry',
                    {'expires_at': target_expiry_iso},
                    extra_headers=auth_headers,
                    timeout=30.0,
                )
                if code == 200:
                    b_ok.append(uid)
                else:
                    b_fail.append({'id': uid, 'name': uname, 'error': _err_text(resp, '设置到期时间失败')})
            elif action == 'extend_expiry':
                cur_exp = _parse_rfc3339_utc(u.get('expires_at'))
                if cur_exp is None:
                    if not apply_to_permanent or days_delta <= 0:
                        b_skip.append({'id': uid, 'name': uname, 'reason': '永久节点保持不变'})
                        continue
                    base_dt = now_utc
                elif cur_exp <= now_utc:
                    if days_delta <= 0:
                        b_skip.append({'id': uid, 'name': uname, 'reason': '节点已过期，无需再缩短有效期'})
                        continue
                    base_dt = now_utc
                else:
                    base_dt = cur_exp

                next_dt = base_dt + dt.timedelta(days=days_delta)
                if next_dt <= now_utc:
                    b_skip.append({'id': uid, 'name': uname, 'reason': '扣减后时间早于当前时间，已跳过'})
                    continue
                code, resp = orchestrator.loopback_json(
                    'POST',
                    f'/api/singbox/users/{uid}/expiry',
                    {'expires_at': _format_rfc3339_utc(next_dt)},
                    extra_headers=auth_headers,
                    timeout=30.0,
                )
                if code == 200:
                    b_ok.append(uid)
                else:
                    b_fail.append({'id': uid, 'name': uname, 'error': _err_text(resp, '调整到期时间失败')})

        return b_ok, b_del, b_fail, b_skip

    if buckets:
        max_workers = min(4, len(buckets))
        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix='hop-sb-batch') as pool:
            futures = [pool.submit(run_bucket, bucket_items) for bucket_items in buckets.values()]
            for fut in futures:
                b_ok, b_del, b_fail, b_skip = fut.result()
                succeeded.extend(b_ok)
                deleted_ids.extend(b_del)
                failed.extend(b_fail)
                skipped.extend(b_skip)

    if deleted_ids and hasattr(hop_server, 'connection'):
        with hop_server.connection() as pconn:
            pconn.execute('BEGIN IMMEDIATE')
            ensure_singbox_profile_schema(pconn)
            delete_singbox_profiles(pconn, deleted_ids)

    return 200, {
        'ok': len(failed) == 0,
        'action': action,
        'requested_count': len(user_ids),
        'succeeded_count': len(succeeded),
        'failed_count': len(failed),
        'skipped_count': len(skipped),
        'succeeded': succeeded,
        'failed': failed,
        'skipped': skipped,
    }


def _err_text(resp: Any, fallback: str) -> str:
    if isinstance(resp, dict):
        msg = str(resp.get('error') or '').strip()
        if msg:
            return msg
    return fallback
