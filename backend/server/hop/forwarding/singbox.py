"""Sing-box IPv6/dual-stack/NAT profile persistence, export/subscription rewriting, and batch ops."""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import ipaddress
import json
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, TypeVar
from urllib.parse import parse_qs, quote, unquote, urlsplit, urlunsplit

from hop.backups import forwarder_db_for
from hop.errors import Problem
from hop.forwarding.bridge import parse_time

Entry = TypeVar('Entry')

PROFILE_FIELDS = ('address_family', 'public_host', 'public_port')
MAX_BATCH_USERS = 200
NEVER = '0001-01-01T00:00:00Z'
_HOSTNAME_RE = re.compile(
    r'^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+'
    r'[A-Za-z]{2,63}\.?$'
)
_ULA = ipaddress.ip_network('fc00::/7')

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


def _bare(host: str) -> str:
    """Take the square brackets off an IPv6 literal."""
    host = host.strip()
    return host[1:-1].strip() if host.startswith('[') and host.endswith(']') else host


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
    if not raw.strip():
        return '', 'empty'
    host = _bare(raw)
    if not host or any(ch in host for ch in '/\\@?#% \t\r\n'):
        raise ValueError('公网入口地址不能包含协议、路径、端口或空白字符')

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None

    if ip is not None:
        if ip.is_unspecified or ip.is_multicast:
            raise ValueError('公网入口地址不能为未指定地址或组播地址')
        if ip.is_link_local:
            raise ValueError('链路本地地址（如 fe80::/10）无法作为客户端公网连接入口')
        if ip.is_loopback and not allow_loopback:
            raise ValueError('回环地址无法作为客户端公网连接入口')
        if ip in _ULA:
            raise ValueError('内部 ULA 地址（fc00::/7，如 fd00::）无法直接作为公网客户端入口，请填写服务商映射公网 IPv6')
        return ip.compressed, f'ipv{ip.version}'

    if ':' in host:
        raise ValueError('公网入口地址不应附带端口，外部端口请在「外部公网端口」中单独填写')
    if allow_loopback and host.lower() == 'localhost':
        return 'localhost', 'domain'
    if not _HOSTNAME_RE.fullmatch(host):
        raise ValueError('公网入口地址必须是有效的公网 IPv4、公网 IPv6 或完整域名')
    return host.rstrip('.'), 'domain'


def _usable_host(raw: Any) -> tuple[str, str]:
    """The same for an address nobody is there to correct: two empty strings when it is no good."""
    try:
        host, kind = normalize_public_host(raw, allow_loopback=True)
    except ValueError:
        return '', ''
    return host, kind


def _usable_ip(raw: Any, version: int) -> str:
    host, kind = _usable_host(raw)
    return host if kind == f'ipv{version}' else ''


def validate_singbox_profile_input(
    payload: dict[str, Any],
    *,
    allow_loopback: bool = False,
) -> dict[str, Any] | None:
    """Extract and validate optional Hop sing-box profile fields from a create/update body.

    Returns ``None`` when no profile fields were supplied, or a normalized profile.
    """
    if not any(field in payload for field in PROFILE_FIELDS):
        return None

    family = str(payload.get('address_family') or 'ipv4').strip().lower()
    if family not in ('ipv4', 'ipv6', 'dual'):
        raise ValueError('入口地址族必须为 ipv4、ipv6 或 dual')

    host, kind = normalize_public_host(payload.get('public_host'), allow_loopback=allow_loopback)
    if kind == 'ipv4' and family == 'ipv6':
        raise ValueError('入口地址族选为 IPv6 时，自定义公网入口不能填写 IPv4 字面量')
    if kind == 'ipv6' and family == 'ipv4':
        raise ValueError('入口地址族选为 IPv4 时，自定义公网入口不能填写 IPv6 字面量')

    port = payload.get('public_port') or 0
    if isinstance(port, str) and port.strip().isdigit():
        port = int(port)
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError('外部公网端口必须在 1–65535 之间（留空或 0 表示与监听端口一致）')

    return {'address_family': family, 'public_host': host, 'public_port': port}


def default_profile(endpoints: dict[str, str]) -> dict[str, Any]:
    """How a node is reached when nobody chose: over IPv4 unless the machine only has IPv6."""
    family = 'ipv6' if endpoints['ipv6'] and not endpoints['ipv4'] else 'ipv4'
    return {'address_family': family, 'public_host': '', 'public_port': 0}


def save_singbox_profile(conn: sqlite3.Connection, user_id: int, profile: dict[str, Any]) -> None:
    """Upsert address family and NAT public endpoint metadata for a managed sing-box user."""
    conn.execute(
        'INSERT OR REPLACE INTO singbox_user_profiles'
        '(forwarder_user_id, address_family, public_host, public_port, updated_at) VALUES(?, ?, ?, ?, ?)',
        (user_id, *(profile[field] for field in PROFILE_FIELDS), int(time.time())),
    )


def delete_singbox_profiles(conn: sqlite3.Connection, user_ids: list[int]) -> None:
    """Remove persisted sing-box profile metadata for deleted user IDs."""
    conn.executemany(
        'DELETE FROM singbox_user_profiles WHERE forwarder_user_id=?', [(uid,) for uid in user_ids]
    )


def load_singbox_profiles(conn: sqlite3.Connection) -> dict[int, dict[str, Any]]:
    """Return a mapping of forwarder_user_id -> profile dict from hop.sqlite3."""
    rows = conn.execute(
        'SELECT forwarder_user_id, address_family, public_host, public_port FROM singbox_user_profiles'
    )
    return {uid: dict(zip(PROFILE_FIELDS, profile)) for uid, *profile in rows}


def load_linked_monitor_ips(conn: sqlite3.Connection) -> dict[int, dict[str, str]]:
    """Map forwarder_node_id -> {'ipv4': ..., 'ipv6': ...} from linked Hop probe nodes."""
    rows = conn.execute(
        'SELECT l.forwarder_node_id, n.public_ipv4, n.public_ipv6 '
        'FROM forwarder_node_links l JOIN nodes n ON n.id = l.monitor_node_id'
    )
    return {fid: {'ipv4': _usable_ip(v4, 4), 'ipv6': _usable_ip(v6, 6)} for fid, v4, v6 in rows}


def resolve_node_endpoints(
    forwarder_node: dict[str, Any] | None,
    monitor_ips: dict[str, str] | None = None,
) -> dict[str, str]:
    """Resolve best available public IPv4 and IPv6 endpoints for one forwarder machine."""
    node = forwarder_node or {}
    seen = monitor_ips or {'ipv4': '', 'ipv6': ''}
    host, kind = _usable_host(node.get('host'))
    return {
        'ipv4': host if kind in ('ipv4', 'domain') else seen['ipv4'],
        'ipv6': (
            _usable_ip(node.get('ipv6_entry'), 6)
            or _usable_ip(node.get('ipv6_address'), 6)
            or (host if kind == 'ipv6' else seen['ipv6'])
        ),
    }


def enrich_nodes_list(
    nodes: list[dict[str, Any]],
    linked_ips: dict[int, dict[str, str]],
) -> list[dict[str, Any]]:
    """Attach resolved dual-stack public addresses to GET /api/nodes items for the UI."""
    out = []
    for node in nodes:
        endpoints = resolve_node_endpoints(node, linked_ips.get(node['id']))
        out.append({**node, 'resolved_ipv4': endpoints['ipv4'], 'resolved_ipv6': endpoints['ipv6']})
    return out


def enrich_singbox_users_list(
    users: list[dict[str, Any]],
    profiles: dict[int, dict[str, Any]],
    nodes_by_id: dict[int, dict[str, Any]],
    linked_ips: dict[int, dict[str, str]],
) -> list[dict[str, Any]]:
    """Attach address_family, public_host, public_port, and resolved endpoints to users list."""
    out = []
    for user in users:
        node_id = user.get('node_id')
        endpoints = resolve_node_endpoints(nodes_by_id.get(node_id), linked_ips.get(node_id))
        profile = profiles.get(user.get('id')) or default_profile(endpoints)
        v4, v6 = endpoints['ipv4'], endpoints['ipv6']
        host = (v6 or v4) if profile['address_family'] == 'ipv6' else (v4 or v6)
        out.append({
            **user,
            **profile,
            'effective_host': profile['public_host'] or host,
            'effective_port': profile['public_port'] or int(user.get('port') or 0),
            'node_ipv4': v4,
            'node_ipv6': v6,
        })
    return out


def resolve_export_targets(
    *,
    listen_port: int,
    profile: dict[str, Any] | None,
    endpoints: dict[str, str],
    requested_family: str = '',
) -> tuple[str, int, str, list[str]]:
    """Determine ``(target_host, target_port, chosen_family, available_families)`` for export."""
    profile = profile or {'address_family': '', 'public_host': '', 'public_port': 0}
    family, host = profile['address_family'], profile['public_host']
    dual = family == 'dual'
    v4, v6 = endpoints['ipv4'], endpoints['ipv6']
    if host:
        # A domain name serves whichever family the node was configured for.
        kind = _usable_host(host)[1]
        if kind == 'ipv6' or (kind == 'domain' and family == 'ipv6'):
            v4, v6 = v4 if dual else '', host
        else:
            v4, v6 = host, (v6 or (host if kind == 'domain' else '')) if dual else ''

    hosts = {'ipv4': v4, 'ipv6': v6}
    if requested_family not in ('', *hosts):
        raise ValueError('地址类型必须为 ipv4 或 ipv6')
    if not requested_family and not v4 and not v6:
        raise ValueError('该机器暂无可导出的公网地址')
    chosen = requested_family or ('ipv6' if v6 and (family == 'ipv6' or not v4) else 'ipv4')
    if not hosts[chosen]:
        raise ValueError(f"该节点没有可导出的 {'IPv4' if chosen == 'ipv4' else 'IPv6'} 地址")
    available = [name for name, address in hosts.items() if address]
    return hosts[chosen], profile['public_port'] or listen_port, chosen, available


def _host_port(host: str, port: int) -> str:
    """Format host:port for URIs, wrapping IPv6 literals in square brackets."""
    return f'[{host}]:{port}' if ':' in host else f'{host}:{port}'


def _decode_base64(text: str) -> str:
    """Decode base64 that may have lost its padding."""
    return base64.b64decode(text + '=' * (-len(text) % 4)).decode('utf-8')


def _vmess_document(link: str) -> dict[str, Any] | None:
    """What a vmess:// link holds; None when it cannot be read."""
    try:
        doc = json.loads(_decode_base64(link[len('vmess://'):].strip()))
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


def rewrite_share_uri(link: str, host: str, port: int, name: str | None = None) -> str:
    """Rewrite server address, port, and optional display name in any sing-box share URI."""
    link = link.strip()
    host = _bare(host)
    if link.lower().startswith('vmess://'):
        doc = _vmess_document(link)
        if doc is None:
            return link
        doc.update(add=host, port=str(port))
        if name is not None:
            doc['ps'] = name
        packed = json.dumps(doc, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        return 'vmess://' + base64.b64encode(packed).decode('ascii').rstrip('=')

    parsed = urlsplit(link)
    if not parsed.scheme or not parsed.netloc:
        return link
    userinfo, at, _ = parsed.netloc.rpartition('@')
    fragment = parsed.fragment if name is None else quote(name, safe='')
    return urlunsplit((
        parsed.scheme, f'{userinfo}{at}{_host_port(host, port)}', parsed.path, parsed.query, fragment,
    ))


def _share_uri_name(link: str) -> str:
    if link.lower().startswith('vmess://'):
        return str((_vmess_document(link) or {}).get('ps') or '').strip()
    return unquote(urlsplit(link).fragment).strip()


def rewrite_client_config_json(config: Any, host: str, port: int) -> Any:
    """Rewrite outbounds[0].server and server_port in an exported sing-box client config."""
    outbounds = config.get('outbounds') if isinstance(config, dict) else None
    if not outbounds:
        return config
    first = {**outbounds[0], 'server': _bare(host), 'server_port': port}
    return {**config, 'outbounds': [first, *outbounds[1:]]}


# ---------------------------------------------------------------------------
# Client subscription rewriting (Clash / Base64 / Shadowrocket / Loon / QX)
# ---------------------------------------------------------------------------

def load_subscription_plans(
    server: Any,
    *,
    sub_id: int = 0,
    sub_token: str = '',
) -> list[dict[str, Any]]:
    """Say how each active member of a subscription is reached, in the order they are listed.

    A plan holds the ``name`` the node is listed under, the ``hosts`` it answers on (an IPv4
    and an IPv6 one for a dual-stack node), its ``port``, and whether that is ``changed`` from
    what the forwarding engine wrote. The list is empty when nothing changed.
    """
    forwarder_db = forwarder_db_for(Path(server.db))
    if forwarder_db is None:
        return []
    with server.connection() as conn:
        profiles = load_singbox_profiles(conn)
        linked_ips = load_linked_monitor_ips(conn)
    if not profiles:
        return []

    column, value = ('s.id', sub_id) if sub_id else ('s.token_hash', hashlib.sha256(sub_token.encode()).digest())
    try:
        with closing(sqlite3.connect(f'file:{forwarder_db.as_posix()}?mode=ro', uri=True, timeout=3.0)) as conn:
            conn.row_factory = sqlite3.Row
            members = conn.execute(
                'SELECT m.user_id, u.name AS user_name, u.protocol, u.port, u.expires_at, '
                'n.id AS node_id, n.name AS node_name, n.host, n.ipv6_address, n.ipv6_entry '
                'FROM subscriptions s '
                'JOIN subscription_members m ON m.subscription_id = s.id '
                'JOIN singbox_users u ON u.id = m.user_id '
                'JOIN nodes n ON n.id = u.node_id '
                f"WHERE {column} = ? AND u.enabled AND u.status IS NOT 'error' AND u.quota_paused_at IS NULL "
                'ORDER BY m.user_id',
                (value,),
            ).fetchall()
    except sqlite3.Error:
        return []

    now = dt.datetime.now(dt.timezone.utc)
    plans: list[dict[str, Any]] = []
    for row in members:
        expires_at = parse_time(row['expires_at'])
        if expires_at is not None and expires_at <= now:
            continue
        name = ' '.join(f"{row['user_name']} / {row['node_name']} / {row['protocol']}".split())[:80]
        endpoints = resolve_node_endpoints(dict(row), linked_ips.get(row['node_id']))
        profile = profiles.get(row['user_id'], {'address_family': 'ipv4', 'public_host': '', 'public_port': 0})
        family, host = profile['address_family'], profile['public_host']
        kind = _usable_host(host)[1]
        port = profile['public_port'] or row['port']
        written = _bare(row['host'])

        v4 = host if host and kind != 'ipv6' else endpoints['ipv4'] or written
        v6 = host if kind in ('ipv6', 'domain') else endpoints['ipv6']
        if family == 'ipv6' and v6:
            hosts = [v6]
            changed = v6 != written or port != row['port']
        else:
            hosts = [v4, v6] if family == 'dual' and v6 and v6 != v4 else [v4]
            changed = bool(host) or port != row['port'] or (family == 'dual' and bool(v6))
        plans.append({
            'name': _free_name(name, {plan['name'] for plan in plans}),
            'hosts': hosts,
            'port': port,
            'changed': changed,
        })
    return plans if any(plan['changed'] for plan in plans) else []


def _free_name(wanted: str, taken: set[str]) -> str:
    name, number = wanted, 2
    while name in taken:
        name = f'{wanted} ({number})'
        number += 1
    return name


def _rewrite_entries(
    entries: list[Entry],
    plan_for: Callable[[Entry], dict[str, Any] | None],
    rewrite: Callable[[Entry, str, int, bool], Entry],
) -> tuple[list[Entry], int]:
    """Point every planned entry at its hosts; count the copies added for a second address.

    `rewrite` is told whether it writes the entry itself or such a copy.
    """
    out: list[Entry] = []
    added = 0
    for entry in entries:
        plan = plan_for(entry)
        if plan is None or not plan['changed']:
            out.append(entry)
            continue
        for is_copy, host in enumerate(plan['hosts']):
            out.append(rewrite(entry, host, plan['port'], bool(is_copy)))
            added += is_copy
    return out, added


def rewrite_subscription_payload(
    content: str,
    *,
    format_name: str,
    plans: list[dict[str, Any]],
) -> tuple[str, int]:
    """Rewrite rendered subscription output for ipv6/dual/NAT nodes across all 5 formats.

    Returns ``(new_content, extra_added_nodes_count)``. Lines that only show how much traffic
    is left point at 127.0.0.1:1 and stay as they are.
    """
    by_name = {plan['name']: plan for plan in plans}

    if format_name == 'clash':
        return _rewrite_clash(content, by_name)

    if format_name in ('base64', 'shadowrocket'):
        try:
            links = [line.strip() for line in _decode_base64(content.strip()).splitlines() if line.strip()]
        except ValueError:
            return content, 0
        in_order = iter(plans)

        def rewrite_link(link: str, host: str, port: int, is_copy: bool) -> str:
            name = _share_uri_name(link) if is_copy else ''
            return rewrite_share_uri(link, host, port, f'{name} [IPv6]' if name else None)

        links, added = _rewrite_entries(
            links, lambda link: None if '@127.0.0.1:1#' in link else next(in_order, None), rewrite_link)
        return base64.b64encode(('\n'.join(links) + '\n').encode('utf-8')).decode('ascii'), added

    if format_name == 'loon':
        def loon_plan(line: str) -> dict[str, Any] | None:
            name, equals, _ = line.partition(' = ')
            return by_name.get(name.strip()) if equals and ',127.0.0.1,1,' not in line else None

        def rewrite_loon(line: str, host: str, port: int, is_copy: bool) -> str:
            name, _, settings = line.partition(' = ')
            kind, _, _, rest = settings.split(',', 3)
            address = f'[{host}]' if ':' in host else host
            return f"{name}{' [IPv6]' if is_copy else ''} = {kind},{address},{port},{rest}"

        lines, added = _rewrite_entries(content.splitlines(), loon_plan, rewrite_loon)
        return '\n'.join(lines) + '\n', added

    if format_name == 'qx':
        def qx_plan(line: str) -> dict[str, Any] | None:
            _, tag, name = line.rpartition(', tag=')
            return by_name.get(name.strip()) if tag and '=127.0.0.1:1,' not in line else None

        def rewrite_qx(line: str, host: str, port: int, is_copy: bool) -> str:
            address, _, rest = line.partition(',')
            kind = address.partition('=')[0].strip()
            return f"{kind}={_host_port(host, port)},{rest.rstrip()}{' [IPv6]' if is_copy else ''}"

        lines, added = _rewrite_entries(content.splitlines(), qx_plan, rewrite_qx)
        return '\n'.join(lines) + '\n', added

    return content, 0


def _rewrite_clash(content: str, by_name: dict[str, dict[str, Any]]) -> tuple[str, int]:
    try:
        doc = json.loads(content)
    except ValueError:
        return content, 0
    if not isinstance(doc, dict) or not isinstance(doc.get('proxies'), list):
        return content, 0
    proxies = doc['proxies']
    taken = {proxy['name'] for proxy in proxies}
    copies: dict[str, str] = {}

    def rewrite(proxy: dict[str, Any], host: str, port: int, is_copy: bool) -> dict[str, Any]:
        name = proxy['name']
        if is_copy:
            copies[name] = _free_name(f'{name} [IPv6]', taken)
            name = copies[name]
            taken.add(name)
        return {**proxy, 'name': name, 'server': host, 'port': port}

    doc['proxies'], added = _rewrite_entries(proxies, lambda proxy: by_name.get(proxy['name']), rewrite)
    for group in doc.get('proxy-groups') or ():
        if 'proxies' in group:
            group['proxies'] = [
                name for member in group['proxies']
                for name in (member, copies.get(member)) if name
            ]
    return json.dumps(doc, ensure_ascii=False, indent=2), added


def infer_subscription_format(query: str, user_agent: str) -> str:
    """Match hop-forwarder FormatForUserAgent selection when ?format= is omitted."""
    asked = (parse_qs(query).get('format') or [''])[0].strip().lower()
    if asked:
        return asked
    agent = user_agent.lower()
    for client, name in (
        ('shadowrocket', 'shadowrocket'), ('loon', 'loon'), ('quantumult', 'qx'),
        ('stash', 'clash'), ('clash', 'clash'), ('mihomo', 'clash'),
    ):
        if client in agent:
            return name
    return 'base64'


# ---------------------------------------------------------------------------
# Batch sing-box operations (per-node serialized, cross-node bounded parallel)
# ---------------------------------------------------------------------------

# action: request method, path below /api/singbox/users/{id}, what to say when it fails without a reason
_BATCH_ACTIONS = {
    'delete': ('DELETE', '', '删除失败'),
    'enable': ('POST', '/start', '开启失败'),
    'disable': ('POST', '/stop', '关闭失败'),
    'reset_usage': ('POST', '/reset', '重置流量失败'),
    'top_up': ('POST', '/top-up', '加量失败'),
    'reduce_quota': ('POST', '/reduce', '减量失败（可能低于已用流量或超过剩余额度）'),
    'set_quota': ('PUT', '', '重设额度失败'),
    'set_expiry': ('POST', '/expiry', '设置到期时间失败'),
    'extend_expiry': ('POST', '/expiry', '调整到期时间失败'),
}


class _Skip(Exception):
    """The action makes no sense for this node; the text says why."""


def _utc_text(at: dt.datetime) -> str:
    return at.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def _batch_amount(action: str, body: dict[str, Any]) -> Any:
    """Check the days, time or bytes a batch action needs to know."""
    if action == 'extend_expiry':
        days = body.get('days_delta')
        if type(days) not in (int, float) or not -3650 <= days <= 3650 or days == 0:
            raise Problem(400, '批量增减天数必须在 -3650 到 +3650 之间且不能为 0')
        return days
    if action == 'set_expiry':
        if body.get('permanent'):
            return NEVER
        at = parse_time(body.get('expires_at'))
        if at is None or at <= dt.datetime.now(dt.timezone.utc):
            raise Problem(400, '请选择未来的到期时间，或选择设为永久有效')
        return _utc_text(at)
    if action in ('top_up', 'reduce_quota'):
        if type(body.get('bytes')) is not int or body['bytes'] <= 0:
            raise Problem(400, '批量增减流量额度必须大于 0')
        return body['bytes']
    if action == 'set_quota':
        if type(body.get('bytes')) is not int or body['bytes'] < 0:
            raise Problem(400, '周期流量上限必须大于或等于 0（0 表示不限流量）')
        return body['bytes']
    return None


def _batch_payload(action: str, amount: Any, user: dict[str, Any], permanent_too: bool) -> dict[str, Any] | None:
    """The body of the request that does `action` to one node."""
    now = dt.datetime.now(dt.timezone.utc)
    if action in ('top_up', 'reduce_quota'):
        if not user.get('base_quota_bytes') and not user.get('top_up_bytes'):
            raise _Skip('不限额度节点无需加量' if action == 'top_up' else '不限额度节点无法减量，可使用重设总额度')
        return {'bytes': amount}
    if action == 'set_expiry':
        return {'expires_at': amount}
    expires_at = parse_time(user.get('expires_at'))
    if action == 'set_quota':
        return {
            'name': user['name'],
            'quota_bytes': amount,
            'period_days': user.get('period_days') or 30,
            'expires_at': _utc_text(expires_at) if expires_at and expires_at > now else None,
            'enabled': bool(user.get('enabled', True)),
            'upload_limit_mbps': round((user.get('upload_limit_bps') or 0) / 1_000_000),
            'download_limit_mbps': round((user.get('download_limit_bps') or 0) / 1_000_000),
        }
    if action == 'extend_expiry':
        if expires_at is None and (not permanent_too or amount <= 0):
            raise _Skip('永久节点保持不变')
        if expires_at is not None and expires_at <= now and amount <= 0:
            raise _Skip('节点已过期，无需再缩短有效期')
        moved = max(expires_at or now, now) + dt.timedelta(days=amount)
        if moved <= now:
            raise _Skip('扣减后时间早于当前时间，已跳过')
        return {'expires_at': _utc_text(moved)}
    return None


def execute_singbox_batch(server: Any, auth_headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
    """Validate and execute a batch sing-box operation across selected user IDs."""
    raw_ids = body.get('user_ids')
    if (
        not isinstance(raw_ids, list)
        or not 1 <= len(raw_ids) <= MAX_BATCH_USERS
        or any(type(x) is not int or x <= 0 for x in raw_ids)
    ):
        raise Problem(400, f'请选择 1–{MAX_BATCH_USERS} 个有效的代理节点')
    user_ids = list(dict.fromkeys(raw_ids))
    action = str(body.get('action') or '').strip().lower()
    if action not in _BATCH_ACTIONS:
        raise Problem(400, '不支持的批量操作类型')
    amount = _batch_amount(action, body)
    permanent_too = bool(body.get('apply_to_permanent'))
    method, path, failure = _BATCH_ACTIONS[action]
    done_codes = (200, 204, 404) if action == 'delete' else (200,)

    def call(method: str, path: str, payload: Any = None, timeout: float = 30.0) -> tuple[int, Any]:
        return server.forwarder_orchestrator.loopback_json(
            method, '/api/singbox/users' + path, payload, extra_headers=auth_headers, timeout=timeout)

    status, users = call('GET', '', timeout=10.0)
    if status in (401, 403):
        raise Problem(status, str(users.get('error') or '未登录'))
    if status != 200 or not isinstance(users, list):
        raise Problem(502, '无法读取当前代理节点列表')
    users_by_id = {user['id']: user for user in users}

    result: dict[str, list] = {'succeeded': [], 'failed': [], 'skipped': []}
    by_machine: dict[int, list[dict[str, Any]]] = {}
    for uid in user_ids:
        user = users_by_id.get(uid)
        if user is None:
            if action == 'delete':
                result['skipped'].append({'id': uid, 'name': f'#{uid}', 'reason': '节点已不存在'})
            else:
                result['failed'].append({'id': uid, 'name': f'#{uid}', 'error': '节点不存在'})
        elif action != 'delete' and user.get('source') != 'managed':
            result['skipped'].append({'id': uid, 'name': user['name'], 'reason': '外部未接管节点不支持此操作'})
        else:
            by_machine.setdefault(user['node_id'], []).append(user)

    def run(user: dict[str, Any]) -> tuple[str, Any]:
        uid = user['id']
        try:
            payload = _batch_payload(action, amount, user, permanent_too)
        except _Skip as skip:
            return 'skipped', {'id': uid, 'name': user['name'], 'reason': str(skip)}
        code, answer = call(method, f'/{uid}{path}', payload, timeout=45.0 if action == 'delete' else 30.0)
        if code in done_codes:
            return 'succeeded', uid
        error = str(answer.get('error') or '').strip() if isinstance(answer, dict) else ''
        return 'failed', {'id': uid, 'name': user['name'], 'error': error or failure}

    with ThreadPoolExecutor(max_workers=4, thread_name_prefix='hop-sb-batch') as pool:
        for outcomes in pool.map(lambda members: [run(user) for user in members], by_machine.values()):
            for outcome, entry in outcomes:
                result[outcome].append(entry)

    if action == 'delete' and result['succeeded']:
        with server.connection() as conn:
            delete_singbox_profiles(conn, result['succeeded'])

    return {
        'ok': not result['failed'],
        'action': action,
        'requested_count': len(user_ids),
        **{f'{outcome}_count': len(entries) for outcome, entries in result.items()},
        **result,
    }
