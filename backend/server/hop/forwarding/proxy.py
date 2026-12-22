"""Single-port HTTP, SSE, and WebSocket reverse proxy for the built-in forwarding engine."""
from __future__ import annotations

import hashlib
import http.client
import json
import re
import socket
import threading
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from hop.forwarding.orchestrator import (
    RESERVATION_WAIT_TIMEOUT,
    ForwarderRouteOrchestrator,
    ReservationTimeoutError,
    extract_input_nodes,
    extract_name_key,
    extract_route_nodes,
    is_deployable_changed,
    is_old_route_unhealthy,
    sanitize_read_payload,
)
from hop.forwarding.singbox import (
    _load_forwarder_subscription_targets,
    delete_singbox_profiles,
    enrich_nodes_list,
    enrich_singbox_users_list,
    ensure_singbox_profile_schema,
    execute_singbox_batch,
    generate_qr_svg_data_url,
    infer_subscription_format,
    load_linked_monitor_ips,
    load_singbox_profiles,
    resolve_export_targets,
    resolve_node_endpoints,
    rewrite_client_config_json,
    rewrite_share_uri,
    rewrite_subscription_payload,
    save_singbox_profile,
    strip_profile_fields,
    validate_singbox_profile_input,
)

MAX_PROXY_BODY_BYTES = 32 * 1024 * 1024
MAX_PROXY_HEADER_BYTES = 65536
MAX_PROXY_TUNNELS = 128
TUNNEL_IDLE_TIMEOUT = 120.0


_HOP_BY_HOP_HEADERS = frozenset({
    'connection',
    'keep-alive',
    'proxy-authenticate',
    'proxy-authorization',
    'te',
    'trailers',
    'transfer-encoding',
    'upgrade',
})

_STRIP_REQUEST_HEADERS = _HOP_BY_HOP_HEADERS | frozenset({
    'x-hop-bridge-ts',
    'x-hop-bridge-sig',
    'x-hop-embed',
    'x-forwarded-prefix',
})

_STRIP_RESPONSE_HEADERS = _HOP_BY_HOP_HEADERS | frozenset({
    'server',
    'date',
})

_ROUTE_ITEM_RE = re.compile(r'^/api/routes/([1-9][0-9]*)(?:/(apply|verify|stop|start|traffic))?$')
_NODE_ITEM_RE = re.compile(r'^/api/nodes/([1-9][0-9]*)$')
_SINGBOX_ITEM_RE = re.compile(r'^/api/singbox/users/([1-9][0-9]*)(?:/(export))?$')
_SUB_PREVIEW_RE = re.compile(r'^/api/subscriptions/([1-9][0-9]*)/preview$')
_SUB_DOWNLOAD_RE = re.compile(r'^/sub/([A-Za-z0-9_-]{20,128})$')
_ALLOWED_EMBED_TABS = frozenset({'routes', 'singbox', 'subscriptions', 'traffic-audit', 'console'})
_LEGACY_VIEW_REDIRECTS = {
    'nodes': 'nodes',
    'dashboard': 'overview',
    'notifications': 'system',
    'alerts': 'system',
    'audit': 'audit',
    'account': 'account',
}
_STATIC_ASSET_SUFFIXES = (
    '.js', '.css', '.svg', '.ico', '.png', '.jpg', '.jpeg', '.webp',
    '.woff', '.woff2', '.ttf', '.json', '.map', '.sh', '.txt',
)
_FILTERED_READ_PATHS = frozenset({
    '/api/routes',
    '/api/status',
    '/api/quotas',
    '/api/traffic',
    '/api/online-ips',
})


class ForwarderTunnelTracker:
    """Track active long-lived SSE and WebSocket proxy sockets for clean shutdown."""

    def __init__(self, server: Any, max_tunnels: int = MAX_PROXY_TUNNELS) -> None:
        """Bind tunnel lifecycle tracking to the owning HopServer instance."""
        self._server = server
        self._max_tunnels = max_tunnels
        self._lock = threading.Lock()
        self._stopping = False
        self._pairs: set[tuple[socket.socket, Any]] = set()

    def acquire(self, client_sock: socket.socket, upstream_obj: Any) -> bool:
        """Register a detached client/upstream socket pair if capacity permits."""
        with self._lock:
            if self._stopping or len(self._pairs) >= self._max_tunnels:
                return False
            self._pairs.add((client_sock, upstream_obj))
            return True

    def release(self, pair: tuple[socket.socket, Any]) -> None:
        """Unregister and close both sides of a finished tunnel."""
        with self._lock:
            self._pairs.discard(pair)
        client_sock, upstream_obj = pair
        _close_quietly(upstream_obj)
        try:
            self._server.shutdown_request(client_sock)
        except OSError:
            _close_quietly(client_sock)

    def stop(self) -> None:
        """Force-close all active tunnels when the HTTP server shuts down."""
        with self._lock:
            self._stopping = True
            pairs = list(self._pairs)
            self._pairs.clear()
        for client_sock, upstream_obj in pairs:
            _shutdown_socket(client_sock)
            _close_quietly(upstream_obj)
            try:
                self._server.shutdown_request(client_sock)
            except OSError:
                _close_quietly(client_sock)


def _shutdown_socket(sock: Any) -> None:
    if isinstance(sock, socket.socket):
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def _close_quietly(obj: Any) -> None:
    if isinstance(obj, socket.socket):
        _shutdown_socket(obj)
    elif isinstance(obj, http.client.HTTPConnection):
        if obj.sock is not None:
            _shutdown_socket(obj.sock)
    try:
        obj.close()
    except OSError:
        pass


def is_internal_bridge_path(path: str) -> bool:
    """Return True for internal HMAC bridge endpoints that must never be exposed externally."""
    return (
        path in ('/api/internal', '/fl/api/internal')
        or path.startswith('/api/internal/')
        or path.startswith('/fl/api/internal/')
    )


def has_forwarder_embed_headers(headers: Any) -> bool:
    """Return True when upstream gateway stripped /fl and marked X-Forwarded-Prefix or X-Hop-Embed."""
    if headers is None:
        return False
    if (headers.get('X-Hop-Embed') or '').strip() == '1':
        return True
    prefix = (headers.get('X-Forwarded-Prefix') or '').split(',', 1)[0].strip().strip('/').lower()
    return prefix == 'fl'


_FORWARDER_EXACT_COMPAT_PATHS = frozenset({
    '/api/agent/ws',
    '/api/agent/binary',
    '/api/enroll/key',
    '/api/enroll/realm',
    '/api/enroll/report',
    '/telegram',
    '/telegram/',
    '/uninstall.sh',
})


def resolve_forwarder_proxy_route(
    path: str,
    *,
    has_public_asset: bool = False,
    headers: Any = None,
) -> tuple[str, str, bool] | None:
    """Map an incoming request path to a built-in forwarder proxy action.

    Returns a tuple of ``(kind, target_path, embed)`` where ``kind`` is
    ``'redirect'`` or ``'proxy'``, or ``None`` when the path belongs to Hop.
    """
    if path == '/fl':
        return ('redirect', '/fl/', True)
    if path.startswith('/fl/'):
        stripped = path[3:] or '/'
        return ('proxy', stripped, True)
    if has_forwarder_embed_headers(headers):
        return ('proxy', path or '/', True)
    if (
        path in _FORWARDER_EXACT_COMPAT_PATHS
        or path.startswith('/sub/')
        or path.startswith('/telegram/')
        or path.startswith('/api/telegram/')
    ):
        return ('proxy', path, False)
    if path.startswith('/assets/') and not has_public_asset:
        return ('proxy', path, False)
    return None


def _is_public_only_host(handler: Any) -> bool:
    """Return True when dual-domain isolation is active and the Host is the public front-end."""
    server = handler.server
    admin_raw = getattr(server, '_admin_url', None)
    if not admin_raw:
        return False
    pub_host = (urlsplit(server.public_url).netloc or '').lower()
    adm_host = (urlsplit(admin_raw).netloc or '').lower()
    if not pub_host or pub_host == adm_host:
        return False
    req_host = (
        handler.headers.get('X-Forwarded-Host')
        or handler.headers.get('Host')
        or ''
    ).split(',', 1)[0].strip().lower()
    if not req_host:
        return False
    if req_host == pub_host:
        return True
    pub_hostname = pub_host.split(':', 1)[0]
    adm_hostname = adm_host.split(':', 1)[0]
    req_hostname = req_host.split(':', 1)[0]
    return pub_hostname != adm_hostname and req_hostname == pub_hostname


is_public_only_host = _is_public_only_host


def _is_dedicated_admin_host(handler: Any) -> bool:
    """Return True when dual-domain isolation is active and Host matches the dedicated admin domain."""
    server = handler.server
    admin_raw = getattr(server, '_admin_url', None)
    if not admin_raw:
        return False
    pub_host = (urlsplit(server.public_url).netloc or '').lower()
    adm_host = (urlsplit(admin_raw).netloc or '').lower()
    if not adm_host or pub_host == adm_host:
        return False
    req_host = (
        handler.headers.get('X-Forwarded-Host')
        or handler.headers.get('Host')
        or ''
    ).split(',', 1)[0].strip().lower()
    if not req_host:
        return False
    if req_host == adm_host:
        return True
    pub_hostname = pub_host.split(':', 1)[0]
    adm_hostname = adm_host.split(':', 1)[0]
    req_hostname = req_host.split(':', 1)[0]
    return pub_hostname != adm_hostname and req_hostname == adm_hostname


def _resolve_toplevel_embed_redirect(
    handler: Any,
    target_path: str,
    query: str,
) -> str | None:
    """Redirect direct top-level browser navigation on /fl/* back to the unified Hop console."""
    if handler.command not in ('GET', 'HEAD') or _is_websocket_upgrade(handler):
        return None
    sec_dest = (handler.headers.get('Sec-Fetch-Dest') or '').strip().lower()
    if sec_dest != 'document':
        return None
    if (
        target_path.startswith(('/api/', '/assets/', '/sub/', '/telegram'))
        or target_path.lower().endswith(_STATIC_ASSET_SUFFIXES)
    ):
        return None

    view_hash = ''
    if query:
        wanted_tab = (parse_qs(query).get('tab') or [''])[0].strip().lower()
        if wanted_tab in _ALLOWED_EMBED_TABS:
            view_hash = f'fl-{wanted_tab}'
        elif wanted_tab in _LEGACY_VIEW_REDIRECTS:
            view_hash = _LEGACY_VIEW_REDIRECTS[wanted_tab]
    if not view_hash:
        seg = target_path.strip('/').split('/', 1)[0].strip().lower()
        if seg in _ALLOWED_EMBED_TABS:
            view_hash = f'fl-{seg}'
        elif seg in _LEGACY_VIEW_REDIRECTS:
            view_hash = _LEGACY_VIEW_REDIRECTS[seg]
        else:
            view_hash = 'fl-routes'

    base_path = '/' if _is_dedicated_admin_host(handler) else '/admin'
    return f'{base_path}#{view_hash}'


def _upstream_endpoint(base_url: str) -> tuple[str, int]:
    parsed = urlsplit(base_url)
    host = parsed.hostname or '127.0.0.1'
    port = parsed.port or (443 if parsed.scheme == 'https' else 7800)
    return host, port


def _forwarded_meta(handler: Any) -> tuple[str, str, str]:
    client_ip = handler.client_ip() if hasattr(handler, 'client_ip') else (
        handler.client_address[0] if handler.client_address else '127.0.0.1'
    )
    raw_proto = (handler.headers.get('X-Forwarded-Proto') or '').split(',', 1)[0].strip().lower()
    if raw_proto in ('http', 'https'):
        proto = raw_proto
    else:
        admin_url = getattr(handler.server, 'admin_url', '')
        proto = 'https' if str(admin_url).startswith('https://') else 'http'
    raw_host = (
        handler.headers.get('X-Forwarded-Host')
        or handler.headers.get('Host')
        or urlsplit(getattr(handler.server, 'admin_url', 'http://127.0.0.1')).netloc
    ).split(',', 1)[0].strip()
    return client_ip, proto, raw_host


def _extract_forwarder_cookie(handler: Any) -> str:
    """Extract hop_forwarder_session token from request Cookie header."""
    raw_cookie = handler.headers.get('Cookie') or ''
    if not raw_cookie:
        return ''
    jar = SimpleCookie()
    try:
        jar.load(raw_cookie)
    except CookieError:
        return ''
    morsel = jar.get('hop_forwarder_session')
    if morsel and re.fullmatch(r'[A-Za-z0-9_-]{1,256}', morsel.value):
        return morsel.value
    return ''


def _has_valid_admin(handler: Any) -> bool:
    """Check whether the incoming request carries a valid hop_admin session or bearer token."""
    if hasattr(handler, 'session_hash') and hasattr(handler.server, 'connection'):
        try:
            tok_hash = handler.session_hash()
            if tok_hash:
                import time as _time
                with handler.server.connection() as c:
                    row = c.execute(
                        'SELECT 1 FROM admin_sessions WHERE hash=? AND expires>?',
                        (tok_hash, int(_time.time())),
                    ).fetchone()
                    if row:
                        return True
        except Exception:
            pass
    return False


def _is_websocket_upgrade(handler: BaseHTTPRequestHandler) -> bool:
    conn_hdr = (handler.headers.get('Connection') or '').lower()
    upg_hdr = (handler.headers.get('Upgrade') or '').strip().lower()
    return 'upgrade' in conn_hdr and upg_hdr == 'websocket'


def _read_request_body(handler: BaseHTTPRequestHandler) -> bytes:
    te = (handler.headers.get('Transfer-Encoding') or '').strip().lower()
    if te == 'chunked':
        chunks: list[bytes] = []
        total = 0
        while True:
            line = handler.rfile.readline(4096)
            if not line:
                break
            size_str = line.split(b';', 1)[0].strip()
            size = int(size_str, 16)
            if size == 0:
                while True:
                    trailer = handler.rfile.readline(4096)
                    if trailer in (b'', b'\r\n', b'\n'):
                        break
                break
            total += size
            if total > MAX_PROXY_BODY_BYTES:
                raise ValueError('请求体超出代理限额')
            chunks.append(handler.rfile.read(size))
            crlf = handler.rfile.read(2)
            if len(crlf) < 2:
                break
        return b''.join(chunks)

    raw_len = handler.headers.get('Content-Length')
    if not raw_len:
        return b''
    size = int(raw_len.strip())
    if size < 0 or size > MAX_PROXY_BODY_BYTES:
        raise ValueError('请求体超出代理限额')
    return handler.rfile.read(size) if size > 0 else b''


def _send_proxy_error(handler: Any, status: int, message: str) -> None:
    handler.reply(status, {'error': message})


def _send_json_direct(
    handler: Any,
    status: int,
    payload: Any,
    *,
    extra_headers: dict[str, str] | None = None,
) -> None:
    """Write a direct JSON response from the proxy/orchestrator layer with no-store caching."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    handler.send_response(status)
    handler.send_header('Content-Type', 'application/json; charset=utf-8')
    handler.send_header('Content-Length', str(len(raw)))
    handler.send_header('Cache-Control', 'no-store')
    handler.send_header('X-Content-Type-Options', 'nosniff')
    for hk, hv in (extra_headers or {}).items():
        handler.send_header(hk, hv)
    handler.end_headers()
    if handler.command != 'HEAD':
        handler.wfile.write(raw)


def _serve_orchestrator_state(
    handler: Any,
    orchestrator: ForwarderRouteOrchestrator,
    query: str,
) -> None:
    """Authenticate and serve GET /fl/api/hop-orchestrator-state?since=<seq>."""
    if handler.command not in ('GET', 'HEAD'):
        _send_proxy_error(handler, 405, '不支持的请求方法')
        return
    forwarder_tok = _extract_forwarder_cookie(handler)
    if not (orchestrator.verify_forwarder_session(forwarder_tok) or _has_valid_admin(handler)):
        _send_proxy_error(handler, 401, '未登录或会话已过期')
        return
    since = 0
    if query:
        raw_since = (parse_qs(query).get('since') or ['0'])[0].strip()
        if not re.fullmatch(r'[0-9]{1,12}', raw_since):
            _send_proxy_error(handler, 400, 'since 参数无效')
            return
        since = int(raw_since)
    _send_json_direct(handler, 200, orchestrator.get_state(since=since))


def handle_forwarder_proxy(handler: Any, route: tuple[str, str, bool]) -> None:
    """Proxy an incoming request to the built-in forwarding engine over loopback."""
    kind, target_path, embed = route
    if is_internal_bridge_path(target_path):
        _send_proxy_error(handler, 404, '页面或接口不存在')
        return
    if embed and _is_public_only_host(handler):
        _send_proxy_error(handler, 404, '页面或接口不存在')
        return

    query = urlsplit(handler.path).query
    if embed:
        top_redirect = _resolve_toplevel_embed_redirect(handler, target_path, query)
        if top_redirect is not None:
            handler.send_response(302)
            handler.send_header('Location', top_redirect)
            handler.send_header('Content-Length', '0')
            handler.send_header('Cache-Control', 'no-store')
            handler.send_header('Vary', 'Sec-Fetch-Dest')
            handler.end_headers()
            return

    if kind == 'redirect':
        loc = f'{target_path}?{query}' if query else target_path
        handler.send_response(308)
        handler.send_header('Location', loc)
        handler.send_header('Content-Length', '0')
        handler.send_header('Cache-Control', 'no-store')
        handler.send_header('Vary', 'Sec-Fetch-Dest')
        handler.end_headers()
        return

    orchestrator: ForwarderRouteOrchestrator | None = getattr(
        handler.server, 'forwarder_orchestrator', None
    )
    if embed and target_path == '/api/hop-orchestrator-state' and orchestrator is not None:
        _serve_orchestrator_state(handler, orchestrator, query)
        return

    upstream_target = f'{target_path}?{query}' if query else target_path
    if _is_websocket_upgrade(handler):
        _proxy_websocket(handler, upstream_target, embed=embed)
        return

    if embed and orchestrator is not None and _maybe_orchestrate_http(
        handler, orchestrator, target_path, upstream_target
    ):
        return

    if not embed and handler.command in ('GET', 'HEAD'):
        m_sub_dl = _SUB_DOWNLOAD_RE.fullmatch(target_path)
        if m_sub_dl is not None and _maybe_handle_subscription_download(
            handler, m_sub_dl.group(1), query, upstream_target
        ):
            return

    _proxy_http(handler, target_path, upstream_target, embed=embed, orchestrator=orchestrator)


def _forward_auth_headers(handler: Any) -> dict[str, str]:
    """Copy Cookie and Authorization headers from client request for loopback preflight checks."""
    hdrs: dict[str, str] = {}
    cookie = handler.headers.get('Cookie')
    if cookie:
        hdrs['Cookie'] = cookie
    auth = handler.headers.get('Authorization')
    if auth:
        hdrs['Authorization'] = auth
    return hdrs


def _allow_loopback_endpoints(handler: Any) -> bool:
    pub = str(getattr(handler.server, 'public_url', '') or '').lower()
    return pub.startswith(('http://127.0.0.1', 'http://localhost', 'http://[::1]'))


def _cached_forwarder_nodes_by_id(
    handler: Any,
    orchestrator: ForwarderRouteOrchestrator | None = None,
) -> dict[int, dict[str, Any]]:
    bridge = getattr(handler.server, 'forwarder_bridge', None)
    if bridge is not None and getattr(bridge, 'enabled', False):
        snap = bridge.list_nodes()
        raw_nodes = snap.get('nodes') if isinstance(snap, dict) else None
        if isinstance(raw_nodes, list) and raw_nodes:
            return {
                int(n['id']): n
                for n in raw_nodes
                if isinstance(n, dict) and type(n.get('id')) is int
            }
    if orchestrator is not None:
        code, data = orchestrator.loopback_json(
            'GET', '/api/nodes', extra_headers=_forward_auth_headers(handler), timeout=5.0
        )
        if code == 200 and isinstance(data, list):
            return {
                int(n['id']): n
                for n in data
                if isinstance(n, dict) and type(n.get('id')) is int
            }
    return {}


def _load_singbox_context(
    handler: Any,
) -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, str]]]:
    if not hasattr(handler.server, 'connection'):
        return {}, {}
    with handler.server.connection() as pconn:
        return load_singbox_profiles(pconn), load_linked_monitor_ips(pconn)


def _handle_enriched_nodes_list(handler: Any, upstream_target: str) -> None:
    status, resp_headers, raw_resp = _call_upstream_raw(handler, upstream_target, b'', embed=True)
    if status == 200 and raw_resp and hasattr(handler.server, 'connection'):
        try:
            parsed = json.loads(raw_resp.decode('utf-8'))
            with handler.server.connection() as pconn:
                linked_ips = load_linked_monitor_ips(pconn)
            enriched = enrich_nodes_list(parsed, linked_ips)
            raw_resp = json.dumps(enriched, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        except (ValueError, OSError):
            pass
    _write_buffered_response(handler, status, resp_headers, raw_resp, force_no_store=True)


def _handle_enriched_singbox_list(
    handler: Any,
    orchestrator: ForwarderRouteOrchestrator,
    upstream_target: str,
) -> None:
    status, resp_headers, raw_resp = _call_upstream_raw(handler, upstream_target, b'', embed=True)
    if status == 200 and raw_resp:
        try:
            parsed = json.loads(raw_resp.decode('utf-8'))
            profiles, linked_ips = _load_singbox_context(handler)
            nodes_by_id = _cached_forwarder_nodes_by_id(handler, orchestrator)
            enriched = enrich_singbox_users_list(parsed, profiles, nodes_by_id, linked_ips)
            raw_resp = json.dumps(enriched, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        except (ValueError, OSError):
            pass
    _write_buffered_response(handler, status, resp_headers, raw_resp, force_no_store=True)


def _validate_node_family_reachability(
    handler: Any,
    orchestrator: ForwarderRouteOrchestrator,
    node_id: int,
    prof: dict[str, Any],
) -> None:
    if prof['public_host'] or node_id <= 0:
        return
    nodes_by_id = _cached_forwarder_nodes_by_id(handler, orchestrator)
    _, linked_ips = _load_singbox_context(handler)
    fnode = nodes_by_id.get(node_id)
    if fnode is None and node_id not in linked_ips:
        return
    eps = resolve_node_endpoints(fnode, linked_ips.get(node_id))
    fam = prof['address_family']
    if fam == 'ipv6' and not eps['ipv6']:
        raise ValueError('所选机器暂无公网 IPv6 地址，请换用带 IPv6 的机器或在高级选项填写自定义公网入口地址')
    if fam == 'ipv4' and not eps['ipv4'] and eps['ipv6']:
        raise ValueError('所选机器为纯 IPv6 机器，请将入口地址族切换为 IPv6')
    if fam == 'dual' and not (eps['ipv4'] and eps['ipv6']):
        missing = 'IPv6' if not eps['ipv6'] else 'IPv4'
        raise ValueError(f'所选机器缺少公网 {missing} 地址，暂不支持双栈模式，请改选单栈或填写自定义域名入口')


def _handle_create_singbox_user(
    handler: Any,
    orchestrator: ForwarderRouteOrchestrator,
    upstream_target: str,
) -> None:
    try:
        body = _read_request_body(handler)
    except ValueError as exc:
        _send_proxy_error(handler, 413, str(exc))
        return

    try:
        decoded = json.loads(body.decode('utf-8')) if body else None
    except ValueError:
        decoded = None

    if not isinstance(decoded, dict):
        _proxy_buffered_upstream(handler, upstream_target, body, embed=True)
        return

    try:
        prof = validate_singbox_profile_input(
            decoded, allow_loopback=_allow_loopback_endpoints(handler)
        )
        if prof is not None:
            nid = decoded.get('node_id')
            if type(nid) is int and nid > 0:
                _validate_node_family_reachability(handler, orchestrator, nid, prof)
    except ValueError as exc:
        _send_proxy_error(handler, 400, str(exc))
        return

    clean_payload = strip_profile_fields(decoded)
    clean_body = json.dumps(clean_payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    status, resp_headers, raw_resp = _call_upstream_raw(
        handler, upstream_target, clean_body, embed=True
    )
    if status == 201 and raw_resp:
        try:
            created = json.loads(raw_resp.decode('utf-8'))
        except ValueError:
            created = None
        if isinstance(created, dict) and type(created.get('id')) is int and created['id'] > 0:
            uid = int(created['id'])
            eff_prof = prof
            if eff_prof is None:
                nid = int(created.get('node_id') or 0)
                nodes_by_id = _cached_forwarder_nodes_by_id(handler, orchestrator)
                _, linked_ips = _load_singbox_context(handler)
                eps = resolve_node_endpoints(nodes_by_id.get(nid), linked_ips.get(nid))
                default_fam = 'ipv6' if (eps['ipv6'] and not eps['ipv4']) else 'ipv4'
                eff_prof = {'address_family': default_fam, 'public_host': '', 'public_port': 0}
            if hasattr(handler.server, 'connection'):
                with handler.server.connection() as pconn:
                    pconn.execute('BEGIN IMMEDIATE')
                    ensure_singbox_profile_schema(pconn)
                    save_singbox_profile(
                        pconn,
                        uid,
                        address_family=eff_prof['address_family'],
                        public_host=eff_prof['public_host'],
                        public_port=eff_prof['public_port'],
                    )
            created['address_family'] = eff_prof['address_family']
            created['public_host'] = eff_prof['public_host']
            created['public_port'] = eff_prof['public_port']
            raw_resp = json.dumps(created, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    _write_buffered_response(handler, status, resp_headers, raw_resp, force_no_store=True)


def _handle_update_singbox_user(
    handler: Any,
    orchestrator: ForwarderRouteOrchestrator,
    user_id: int,
    upstream_target: str,
) -> None:
    try:
        body = _read_request_body(handler)
    except ValueError as exc:
        _send_proxy_error(handler, 413, str(exc))
        return

    try:
        decoded = json.loads(body.decode('utf-8')) if body else None
    except ValueError:
        decoded = None

    if not isinstance(decoded, dict):
        _proxy_buffered_upstream(handler, upstream_target, body, embed=True)
        return

    try:
        prof = validate_singbox_profile_input(
            decoded, allow_loopback=_allow_loopback_endpoints(handler)
        )
        if prof is not None:
            st_u, users_data = orchestrator.loopback_json(
                'GET', '/api/singbox/users', extra_headers=_forward_auth_headers(handler), timeout=5.0
            )
            if st_u == 200 and isinstance(users_data, list):
                matched = next(
                    (u for u in users_data if isinstance(u, dict) and u.get('id') == user_id),
                    None,
                )
                if matched and type(matched.get('node_id')) is int:
                    _validate_node_family_reachability(
                        handler, orchestrator, int(matched['node_id']), prof
                    )
    except ValueError as exc:
        _send_proxy_error(handler, 400, str(exc))
        return

    clean_payload = strip_profile_fields(decoded)
    clean_body = json.dumps(clean_payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    status, resp_headers, raw_resp = _call_upstream_raw(
        handler, upstream_target, clean_body, embed=True
    )
    if status == 200 and prof is not None and hasattr(handler.server, 'connection'):
        with handler.server.connection() as pconn:
            pconn.execute('BEGIN IMMEDIATE')
            ensure_singbox_profile_schema(pconn)
            save_singbox_profile(
                pconn,
                user_id,
                address_family=prof['address_family'],
                public_host=prof['public_host'],
                public_port=prof['public_port'],
            )
    _write_buffered_response(handler, status, resp_headers, raw_resp, force_no_store=True)


def _handle_delete_singbox_user(handler: Any, user_id: int, upstream_target: str) -> None:
    try:
        body = _read_request_body(handler)
    except ValueError as exc:
        _send_proxy_error(handler, 413, str(exc))
        return
    status, resp_headers, raw_resp = _call_upstream_raw(handler, upstream_target, body, embed=True)
    if status in (200, 204, 404) and hasattr(handler.server, 'connection'):
        with handler.server.connection() as pconn:
            pconn.execute('BEGIN IMMEDIATE')
            ensure_singbox_profile_schema(pconn)
            delete_singbox_profiles(pconn, [user_id])
    _write_buffered_response(handler, status, resp_headers, raw_resp, force_no_store=True)


def _handle_export_singbox_user(
    handler: Any,
    orchestrator: ForwarderRouteOrchestrator,
    user_id: int,
    upstream_target: str,
) -> None:
    query = urlsplit(handler.path).query
    req_family = (parse_qs(query).get('address_family') or [''])[0].strip().lower() if query else ''

    auth_hdrs = _forward_auth_headers(handler)
    st_u, users_data = orchestrator.loopback_json(
        'GET', '/api/singbox/users', extra_headers=auth_hdrs, timeout=6.0
    )
    if st_u != 200 or not isinstance(users_data, list):
        _proxy_buffered_upstream(handler, upstream_target, b'', embed=True)
        return

    user_obj = next(
        (u for u in users_data if isinstance(u, dict) and u.get('id') == user_id),
        None,
    )
    if user_obj is None:
        _send_proxy_error(handler, 404, '节点不存在')
        return

    nid = int(user_obj.get('node_id') or 0)
    listen_port = int(user_obj.get('port') or 0)
    profiles, linked_ips = _load_singbox_context(handler)
    nodes_by_id = _cached_forwarder_nodes_by_id(handler, orchestrator)
    eps = resolve_node_endpoints(nodes_by_id.get(nid), linked_ips.get(nid))
    prof = profiles.get(user_id)

    try:
        target_host, target_port, chosen_family, available = resolve_export_targets(
            listen_port=listen_port,
            profile=prof,
            endpoints=eps,
            requested_family=req_family,
        )
    except ValueError as exc:
        _send_proxy_error(handler, 400, str(exc))
        return

    # Fetch base decrypted bundle from upstream without ?address_family so upstream
    # never fails when IPv6 comes from Hop telemetry or a custom NAT entry.
    status, resp_headers, raw_resp = _call_upstream_raw(
        handler, f'/api/singbox/users/{user_id}/export', b'', embed=True
    )
    if status != 200 or not raw_resp:
        _write_buffered_response(handler, status, resp_headers, raw_resp, force_no_store=True)
        return

    try:
        exported = json.loads(raw_resp.decode('utf-8'))
    except ValueError:
        _write_buffered_response(handler, status, resp_headers, raw_resp, force_no_store=True)
        return

    if isinstance(exported, dict):
        cur_server = ''
        cur_port = listen_port
        cfg_obj = exported.get('config')
        if isinstance(cfg_obj, dict) and isinstance(cfg_obj.get('outbounds'), list) and cfg_obj['outbounds']:
            first_ob = cfg_obj['outbounds'][0]
            if isinstance(first_ob, dict):
                cur_server = str(first_ob.get('server') or '').strip().strip('[]')
                cur_port = int(first_ob.get('server_port') or listen_port)

        clean_target = target_host.strip().strip('[]')
        if clean_target != cur_server or target_port != cur_port:
            old_link = str(exported.get('link') or '')
            new_link = rewrite_share_uri(old_link, clean_target, target_port)
            exported['link'] = new_link
            exported['config'] = rewrite_client_config_json(cfg_obj, clean_target, target_port)
            exported['port'] = target_port
            if new_link:
                try:
                    exported['qr_data_url'] = generate_qr_svg_data_url(new_link)
                    exported.pop('qr_error', None)
                except ValueError:
                    exported.pop('qr_data_url', None)
                    exported['qr_error'] = '二维码生成失败，请复制节点链接或客户端配置导入'

        exported['address_family'] = chosen_family
        exported['available_families'] = available
        raw_resp = json.dumps(exported, ensure_ascii=False, separators=(',', ':')).encode('utf-8')

    _write_buffered_response(handler, status, resp_headers, raw_resp, force_no_store=True)


def _handle_singbox_batch_http(handler: Any, orchestrator: ForwarderRouteOrchestrator) -> None:
    forwarder_tok = _extract_forwarder_cookie(handler)
    if not (orchestrator.verify_forwarder_session(forwarder_tok) or _has_valid_admin(handler)):
        _send_proxy_error(handler, 401, '未登录或会话已过期')
        return
    try:
        raw_body = _read_request_body(handler)
    except ValueError as exc:
        _send_proxy_error(handler, 413, str(exc))
        return
    try:
        body = json.loads(raw_body.decode('utf-8')) if raw_body else None
    except ValueError:
        body = None
    if not isinstance(body, dict):
        _send_proxy_error(handler, 400, '请求体必须是有效的 JSON 对象')
        return

    code, payload = execute_singbox_batch(
        orchestrator=orchestrator,
        hop_server=handler.server,
        auth_headers=_forward_auth_headers(handler),
        body=body,
    )
    _send_json_direct(handler, code, payload)


def _handle_subscription_preview(handler: Any, sub_id: int, upstream_target: str) -> None:
    status, resp_headers, raw_resp = _call_upstream_raw(handler, upstream_target, b'', embed=True)
    if status == 200 and raw_resp:
        plans = _load_forwarder_subscription_targets(handler.server, sub_id=sub_id)
        if plans:
            try:
                parsed = json.loads(raw_resp.decode('utf-8'))
                if isinstance(parsed, dict) and isinstance(parsed.get('content'), str):
                    query = urlsplit(handler.path).query
                    fmt = infer_subscription_format(query, handler.headers.get('User-Agent') or '')
                    rewritten, added = rewrite_subscription_payload(
                        parsed['content'], format_name=fmt, plans=plans
                    )
                    parsed['content'] = rewritten
                    if type(parsed.get('included_count')) is int:
                        parsed['included_count'] = int(parsed['included_count']) + added
                    raw_resp = json.dumps(parsed, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            except ValueError:
                pass
    _write_buffered_response(handler, status, resp_headers, raw_resp, force_no_store=True)


def _maybe_handle_subscription_download(
    handler: Any,
    sub_token: str,
    query: str,
    upstream_target: str,
) -> bool:
    plans = _load_forwarder_subscription_targets(handler.server, sub_token=sub_token)
    if not plans:
        return False
    status, resp_headers, raw_resp = _call_upstream_raw(handler, upstream_target, b'', embed=False)
    if status == 200 and raw_resp:
        fmt = infer_subscription_format(query, handler.headers.get('User-Agent') or '')
        try:
            text_content = raw_resp.decode('utf-8')
            rewritten, _ = rewrite_subscription_payload(
                text_content, format_name=fmt, plans=plans
            )
            raw_resp = rewritten.encode('utf-8')
        except UnicodeDecodeError:
            pass
    _write_buffered_response(handler, status, resp_headers, raw_resp, force_no_store=True)
    return True


def _maybe_orchestrate_http(
    handler: Any,
    orchestrator: ForwarderRouteOrchestrator,
    target_path: str,
    upstream_target: str,
) -> bool:
    """Intercept route/node mutations when special orchestration is required.

    Returns True when the request has been completely handled and responded to.
    """
    method = handler.command

    if target_path == '/api/routes' and method == 'POST':
        _handle_orchestrated_create_route(handler, orchestrator, upstream_target)
        return True

    if target_path == '/api/routes/order' and method == 'PUT':
        _handle_orchestrated_reorder_routes(handler, orchestrator, upstream_target)
        return True

    m_route = _ROUTE_ITEM_RE.fullmatch(target_path)
    if m_route is not None:
        route_id = int(m_route.group(1))
        sub_action = m_route.group(2)

        if method == 'DELETE' and sub_action is None:
            _handle_orchestrated_delete_route(handler, orchestrator, route_id)
            return True

        if orchestrator.is_deleting(route_id):
            _send_proxy_error(handler, 404, '链路已删除')
            return True

        if method == 'PUT' and sub_action is None:
            _handle_orchestrated_update_route(handler, orchestrator, route_id, upstream_target)
            return True

        if method == 'POST' and sub_action in ('apply', 'verify', 'stop', 'start'):
            _handle_orchestrated_route_action(
                handler, orchestrator, route_id, sub_action, upstream_target
            )
            return True

    m_node = _NODE_ITEM_RE.fullmatch(target_path)
    if m_node is not None and method == 'DELETE':
        fid = int(m_node.group(1))
        try:
            orchestrator.wait_for_nodes(frozenset({fid}))
        except ReservationTimeoutError as exc:
            _send_proxy_error(handler, 504, str(exc))
            return True
        return False

    if target_path == '/api/hop-singbox/batch' and method == 'POST':
        _handle_singbox_batch_http(handler, orchestrator)
        return True

    if target_path == '/api/nodes' and method in ('GET', 'HEAD'):
        _handle_enriched_nodes_list(handler, upstream_target)
        return True

    if target_path == '/api/singbox/users':
        if method in ('GET', 'HEAD'):
            _handle_enriched_singbox_list(handler, orchestrator, upstream_target)
            return True
        if method == 'POST':
            _handle_create_singbox_user(handler, orchestrator, upstream_target)
            return True

    m_sb = _SINGBOX_ITEM_RE.fullmatch(target_path)
    if m_sb is not None:
        sb_id = int(m_sb.group(1))
        sb_sub = m_sb.group(2)
        if sb_sub == 'export' and method in ('GET', 'HEAD'):
            _handle_export_singbox_user(handler, orchestrator, sb_id, upstream_target)
            return True
        if sb_sub is None and method == 'PUT':
            _handle_update_singbox_user(handler, orchestrator, sb_id, upstream_target)
            return True
        if sb_sub is None and method == 'DELETE':
            _handle_delete_singbox_user(handler, sb_id, upstream_target)
            return True

    m_preview = _SUB_PREVIEW_RE.fullmatch(target_path)
    if m_preview is not None and method in ('GET', 'HEAD'):
        _handle_subscription_preview(handler, int(m_preview.group(1)), upstream_target)
        return True

    return False


def _handle_orchestrated_delete_route(
    handler: Any,
    orchestrator: ForwarderRouteOrchestrator,
    route_id: int,
) -> None:
    """Validate auth via loopback GET, atomically register tombstone + reservation, return <0.1s."""
    try:
        _read_request_body(handler)
    except ValueError as exc:
        _send_proxy_error(handler, 413, str(exc))
        return

    auth_hdrs = _forward_auth_headers(handler)
    status, data = orchestrator.loopback_json(
        'GET', f'/api/routes/{route_id}', extra_headers=auth_hdrs, timeout=5.0
    )
    if status in (401, 403):
        msg = str(data.get('error') or '未登录') if isinstance(data, dict) else '未登录'
        _send_proxy_error(handler, status, msg)
        return
    if orchestrator.is_deleting(route_id):
        _send_json_direct(handler, 200, {'ok': True, 'leftovers': []})
        return
    if status != 200 or not isinstance(data, dict) or type(data.get('id')) is not int:
        msg = str(data.get('error') or '链路不存在') if isinstance(data, dict) else '链路不存在'
        _send_proxy_error(handler, status if status >= 400 else 502, msg)
        return

    session_token = _extract_forwarder_cookie(handler)
    orchestrator.schedule_async_delete(data, session_token=session_token)
    _send_json_direct(handler, 200, {'ok': True, 'leftovers': []})


def _handle_orchestrated_create_route(
    handler: Any,
    orchestrator: ForwarderRouteOrchestrator,
    upstream_target: str,
) -> None:
    """Serialize route creation with conflicting node/name tombstones and queue auto-apply."""
    try:
        body = _read_request_body(handler)
    except ValueError as exc:
        _send_proxy_error(handler, 413, str(exc))
        return

    parsed_in: dict[str, Any] | None = None
    try:
        decoded = json.loads(body.decode('utf-8')) if body else None
        if isinstance(decoded, dict):
            parsed_in = decoded
    except ValueError:
        parsed_in = None

    if parsed_in is None:
        _proxy_buffered_upstream(handler, upstream_target, body, embed=True)
        return

    req_nodes = extract_input_nodes(parsed_in)
    req_name_key = extract_name_key(parsed_in)
    session_token = _extract_forwarder_cookie(handler)

    try:
        with orchestrator.reserve(req_nodes, name_key=req_name_key):
            status, resp_headers, raw_resp = _call_upstream_raw(
                handler, upstream_target, body, embed=True
            )
            auto_hdr = 'skipped'
            if status == 201:
                try:
                    created = json.loads(raw_resp.decode('utf-8'))
                except ValueError:
                    created = None
                if (
                    isinstance(created, dict)
                    and type(created.get('id')) is int
                    and created['id'] > 0
                    and created.get('enabled') is True
                ):
                    actual_nodes = extract_route_nodes(created) or req_nodes
                    orchestrator.enqueue_auto_apply(
                        created['id'],
                        str(created.get('name') or ''),
                        actual_nodes,
                        session_token=session_token,
                    )
                    auto_hdr = 'queued'
            _write_buffered_response(
                handler,
                status,
                resp_headers,
                raw_resp,
                extra_headers={'X-Hop-Auto-Apply': auto_hdr},
            )
    except ReservationTimeoutError as exc:
        _send_proxy_error(handler, 504, str(exc))


def _handle_orchestrated_update_route(
    handler: Any,
    orchestrator: ForwarderRouteOrchestrator,
    route_id: int,
    upstream_target: str,
) -> None:
    """Inspect authoritative old_route hops, serialize update, and queue coalesced auto-apply."""
    try:
        body = _read_request_body(handler)
    except ValueError as exc:
        _send_proxy_error(handler, 413, str(exc))
        return

    parsed_in: dict[str, Any] | None = None
    try:
        decoded = json.loads(body.decode('utf-8')) if body else None
        if isinstance(decoded, dict):
            parsed_in = decoded
    except ValueError:
        parsed_in = None

    if parsed_in is None:
        _proxy_buffered_upstream(handler, upstream_target, body, embed=True)
        return

    auth_hdrs = _forward_auth_headers(handler)
    pre_status, old_route = orchestrator.loopback_json(
        'GET', f'/api/routes/{route_id}', extra_headers=auth_hdrs, timeout=5.0
    )
    if pre_status in (401, 403, 404):
        msg = str(old_route.get('error') or '请求失败') if isinstance(old_route, dict) else '请求失败'
        _send_proxy_error(handler, pre_status, msg)
        return
    if not isinstance(old_route, dict):
        old_route = {}

    old_nodes = extract_route_nodes(old_route)
    new_req_nodes = extract_input_nodes(parsed_in)
    lock_nodes = old_nodes | new_req_nodes
    req_name_key = extract_name_key(parsed_in)
    session_token = _extract_forwarder_cookie(handler)

    try:
        with orchestrator.reserve(lock_nodes, name_key=req_name_key):
            if orchestrator.is_deleting(route_id):
                _send_proxy_error(handler, 404, '链路已删除')
                return
            status, resp_headers, raw_resp = _call_upstream_raw(
                handler, upstream_target, body, embed=True
            )
            auto_hdr = 'skipped'
            if status == 200:
                try:
                    updated = json.loads(raw_resp.decode('utf-8'))
                except ValueError:
                    updated = None
                if isinstance(updated, dict):
                    if updated.get('enabled') is True:
                        if is_deployable_changed(old_route, updated) or is_old_route_unhealthy(old_route):
                            actual_nodes = extract_route_nodes(updated) or new_req_nodes or old_nodes
                            orchestrator.enqueue_auto_apply(
                                route_id,
                                str(updated.get('name') or ''),
                                actual_nodes,
                                session_token=session_token,
                            )
                            auto_hdr = 'queued'
                    else:
                        orchestrator.cancel_pending_apply(route_id, clear_error=True)
            _write_buffered_response(
                handler,
                status,
                resp_headers,
                raw_resp,
                extra_headers={'X-Hop-Auto-Apply': auto_hdr},
            )
    except ReservationTimeoutError as exc:
        _send_proxy_error(handler, 504, str(exc))


def _handle_orchestrated_route_action(
    handler: Any,
    orchestrator: ForwarderRouteOrchestrator,
    route_id: int,
    action: str,
    upstream_target: str,
) -> None:
    """Coordinate manual apply/verify/stop/start with queued or running auto-apply tasks."""
    try:
        body = _read_request_body(handler)
    except ValueError as exc:
        _send_proxy_error(handler, 413, str(exc))
        return

    auth_hdrs = _forward_auth_headers(handler)
    pre_status, route_obj = orchestrator.loopback_json(
        'GET', f'/api/routes/{route_id}', extra_headers=auth_hdrs, timeout=5.0
    )
    if pre_status in (401, 403, 404):
        msg = str(route_obj.get('error') or '请求失败') if isinstance(route_obj, dict) else '请求失败'
        _send_proxy_error(handler, pre_status, msg)
        return

    if action == 'apply':
        piggyback = orchestrator.join_or_prepare_manual_apply(route_id)
        if piggyback is not None:
            if not piggyback.done.wait(timeout=RESERVATION_WAIT_TIMEOUT):
                _send_proxy_error(handler, 504, '同节点前序转发任务仍在执行中，请稍后重试')
                return
            _send_json_direct(handler, piggyback.status, piggyback.payload)
            return
    elif action in ('stop', 'start'):
        orchestrator.cancel_pending_apply(route_id, clear_error=(action == 'stop'))

    node_ids = extract_route_nodes(route_obj if isinstance(route_obj, dict) else None)
    try:
        with orchestrator.reserve(node_ids, all_nodes=not bool(node_ids)):
            if orchestrator.is_deleting(route_id):
                _send_proxy_error(handler, 404, '链路已删除')
                return
            status, resp_headers, raw_resp = _call_upstream_raw(
                handler, upstream_target, body, embed=True
            )
            if action in ('apply', 'start') and status in (200, 207):
                try:
                    parsed_resp = json.loads(raw_resp.decode('utf-8'))
                except ValueError:
                    parsed_resp = None
                orchestrator.record_manual_apply_outcome(route_id, status, parsed_resp)
            elif action == 'stop' and status == 200:
                orchestrator.cancel_pending_apply(route_id, clear_error=True)
            _write_buffered_response(handler, status, resp_headers, raw_resp)
    except ReservationTimeoutError as exc:
        _send_proxy_error(handler, 504, str(exc))


def _handle_orchestrated_reorder_routes(
    handler: Any,
    orchestrator: ForwarderRouteOrchestrator,
    upstream_target: str,
) -> None:
    """Append in-flight tombstoned route IDs to PUT /api/routes/order so SQLite count checks pass."""
    try:
        body = _read_request_body(handler)
    except ValueError as exc:
        _send_proxy_error(handler, 413, str(exc))
        return

    deleting = orchestrator.deleting_ids()
    if not deleting:
        _proxy_buffered_upstream(handler, upstream_target, body, embed=True)
        return

    try:
        payload = json.loads(body.decode('utf-8')) if body else None
    except ValueError:
        payload = None

    if not isinstance(payload, dict) or not isinstance(payload.get('ids'), list):
        _proxy_buffered_upstream(handler, upstream_target, body, embed=True)
        return

    base_ids = [rid for rid in payload['ids'] if type(rid) is int and rid not in deleting]
    for attempt in range(2):
        cur_deleting = sorted(orchestrator.deleting_ids())
        seen = set(base_ids)
        merged_ids = base_ids + [rid for rid in cur_deleting if rid not in seen]
        patched_body = json.dumps({'ids': merged_ids}, separators=(',', ':')).encode('utf-8')
        status, resp_headers, raw_resp = _call_upstream_raw(
            handler, upstream_target, patched_body, embed=True
        )
        if status != 409 or attempt == 1:
            _write_buffered_response(handler, status, resp_headers, raw_resp)
            return


def _call_upstream_raw(
    handler: Any,
    upstream_target: str,
    body: bytes,
    *,
    embed: bool,
) -> tuple[int, list[tuple[str, str]], bytes]:
    """Send one buffered HTTP request to the upstream forwarder and read full response bytes."""
    up_host, up_port = _upstream_endpoint(handler.server.forwarder_bridge.base_url)
    client_ip, proto, fwd_host = _forwarded_meta(handler)
    conn = http.client.HTTPConnection(up_host, up_port, timeout=180.0)
    try:
        conn.connect()
        conn.putrequest(handler.command, upstream_target, skip_host=True, skip_accept_encoding=True)
        sent_host = False
        for k, v in handler.headers.items():
            lk = k.lower()
            if lk in _STRIP_REQUEST_HEADERS or lk in (
                'content-length', 'accept-encoding', 'x-real-ip',
                'x-forwarded-for', 'x-forwarded-proto', 'x-forwarded-host',
            ):
                continue
            if lk == 'host':
                sent_host = True
            conn.putheader(k, v)
        if not sent_host:
            conn.putheader('Host', fwd_host or f'{up_host}:{up_port}')
        conn.putheader('X-Real-IP', client_ip)
        conn.putheader('X-Forwarded-For', client_ip)
        conn.putheader('X-Forwarded-Proto', proto)
        if fwd_host:
            conn.putheader('X-Forwarded-Host', fwd_host)
        if embed:
            conn.putheader('X-Hop-Embed', '1')
            conn.putheader('X-Forwarded-Prefix', '/fl')
        if body or handler.command in ('POST', 'PUT', 'PATCH'):
            conn.putheader('Content-Length', str(len(body)))
        conn.endheaders(body if body else None)
        resp = conn.getresponse()
        raw_resp = resp.read()
        return resp.status, list(resp.msg.items()), raw_resp
    except OSError:
        return 502, [('Content-Type', 'application/json')], json.dumps(
            {'error': '转发服务暂不可用'}, ensure_ascii=False
        ).encode('utf-8')
    finally:
        _close_quietly(conn)


def _write_buffered_response(
    handler: Any,
    status: int,
    headers: list[tuple[str, str]],
    raw_resp: bytes,
    *,
    extra_headers: dict[str, str] | None = None,
    force_no_store: bool = False,
) -> None:
    """Send a buffered upstream HTTP response back to the client with updated Content-Length."""
    handler.send_response(status)
    skip_keys = set(_STRIP_RESPONSE_HEADERS) | {'content-length'}
    if force_no_store:
        skip_keys |= {'cache-control', 'etag', 'last-modified'}
    for k, v in headers:
        if k.lower() in skip_keys:
            continue
        handler.send_header(k, v)
    if force_no_store:
        handler.send_header('Cache-Control', 'no-store')
    for hk, hv in (extra_headers or {}).items():
        handler.send_header(hk, hv)
    handler.send_header('Content-Length', str(len(raw_resp)))
    handler.end_headers()
    if handler.command != 'HEAD' and raw_resp:
        handler.wfile.write(raw_resp)


def _proxy_buffered_upstream(
    handler: Any,
    upstream_target: str,
    body: bytes,
    *,
    embed: bool,
) -> None:
    status, resp_headers, raw_resp = _call_upstream_raw(
        handler, upstream_target, body, embed=embed
    )
    _write_buffered_response(handler, status, resp_headers, raw_resp)


def _proxy_http(
    handler: Any,
    target_path: str,
    upstream_target: str,
    *,
    embed: bool,
    orchestrator: ForwarderRouteOrchestrator | None = None,
) -> None:
    try:
        body = _read_request_body(handler)
    except ValueError as exc:
        _send_proxy_error(handler, 413, str(exc))
        return

    is_html_candidate = (
        embed
        and handler.command in ('GET', 'HEAD')
        and not target_path.startswith(('/api/', '/assets/'))
    )
    needs_json_filter = (
        embed
        and orchestrator is not None
        and handler.command in ('GET', 'HEAD')
        and target_path in _FILTERED_READ_PATHS
        and orchestrator.has_active_filters()
    )

    up_host, up_port = _upstream_endpoint(handler.server.forwarder_bridge.base_url)
    client_ip, proto, fwd_host = _forwarded_meta(handler)

    strip_extra = {
        'content-length', 'x-real-ip', 'x-forwarded-for',
        'x-forwarded-proto', 'x-forwarded-host',
    }
    if is_html_candidate or needs_json_filter:
        strip_extra |= {'accept-encoding', 'if-none-match', 'if-modified-since'}

    conn = http.client.HTTPConnection(up_host, up_port, timeout=120.0)
    try:
        conn.connect()
        conn.putrequest(handler.command, upstream_target, skip_host=True, skip_accept_encoding=True)
        sent_host = False
        for k, v in handler.headers.items():
            lk = k.lower()
            if lk in _STRIP_REQUEST_HEADERS or lk in strip_extra:
                continue
            if lk == 'host':
                sent_host = True
            conn.putheader(k, v)
        if not sent_host:
            conn.putheader('Host', fwd_host or f'{up_host}:{up_port}')
        conn.putheader('X-Real-IP', client_ip)
        conn.putheader('X-Forwarded-For', client_ip)
        conn.putheader('X-Forwarded-Proto', proto)
        if fwd_host:
            conn.putheader('X-Forwarded-Host', fwd_host)
        if embed:
            conn.putheader('X-Hop-Embed', '1')
            conn.putheader('X-Forwarded-Prefix', '/fl')
        if body or handler.command in ('POST', 'PUT', 'PATCH'):
            conn.putheader('Content-Length', str(len(body)))
        conn.endheaders(body if body else None)
        resp = conn.getresponse()
    except OSError:
        _close_quietly(conn)
        _send_proxy_error(handler, 502, '转发服务暂不可用')
        return

    ctype = (resp.getheader('Content-Type') or '').lower()
    cenc = (resp.getheader('Content-Encoding') or '').strip().lower()
    is_sse = resp.status == 200 and ctype.startswith('text/event-stream') and handler.command != 'HEAD'
    if is_sse:
        _detach_sse_stream(handler, conn, resp)
        return

    try:
        if is_html_candidate and resp.status == 200 and ctype.startswith('text/html') and not cenc:
            raw_html = resp.read() if handler.command != 'HEAD' else b''
            _write_buffered_response(
                handler,
                resp.status,
                list(resp.msg.items()),
                raw_html,
                extra_headers={'Vary': 'Sec-Fetch-Dest'},
                force_no_store=True,
            )
            return

        if needs_json_filter and resp.status == 200 and ctype.startswith('application/json') and not cenc and orchestrator is not None:
            raw_json = resp.read()
            try:
                parsed = json.loads(raw_json.decode('utf-8'))
                deleting_ids, syncing_ids = orchestrator.filter_snapshots()
                sanitized = sanitize_read_payload(target_path, parsed, deleting_ids, syncing_ids)
                out_bytes = json.dumps(sanitized, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            except ValueError:
                out_bytes = raw_json
            _write_buffered_response(
                handler,
                resp.status,
                list(resp.msg.items()),
                out_bytes,
                force_no_store=True,
            )
            return

        has_len = resp.getheader('Content-Length') is not None
        handler.send_response(resp.status)
        for k, v in resp.msg.items():
            if k.lower() in _STRIP_RESPONSE_HEADERS:
                continue
            handler.send_header(k, v)
        if not has_len:
            handler.send_header('Connection', 'close')
            handler.close_connection = True
        handler.end_headers()
        if handler.command != 'HEAD':
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                handler.wfile.write(chunk)
    finally:
        _close_quietly(conn)


def _detach_sse_stream(
    handler: Any,
    conn: http.client.HTTPConnection,
    resp: http.client.HTTPResponse,
) -> None:
    tracker: ForwarderTunnelTracker = handler.server.forwarder_tunnels
    client_sock: socket.socket = handler.connection
    if not tracker.acquire(client_sock, conn):
        _close_quietly(conn)
        _send_proxy_error(handler, 503, '实时事件流连接已满')
        return

    pair = (client_sock, conn)
    try:
        handler.send_response(resp.status)
        for k, v in resp.msg.items():
            lk = k.lower()
            if lk in _STRIP_RESPONSE_HEADERS or lk == 'content-length':
                continue
            handler.send_header(k, v)
        handler.send_header('Cache-Control', 'no-cache')
        handler.send_header('X-Accel-Buffering', 'no')
        handler.send_header('Connection', 'close')
        handler.end_headers()
        handler.wfile.flush()
    except OSError:
        tracker.release(pair)
        return

    handler._sse_detached = True
    handler.close_connection = True
    try:
        client_sock.settimeout(TUNNEL_IDLE_TIMEOUT)
        if conn.sock is not None:
            conn.sock.settimeout(TUNNEL_IDLE_TIMEOUT)
    except OSError:
        tracker.release(pair)
        return

    def pump_sse() -> None:
        try:
            while True:
                chunk = resp.read1(16384)
                if not chunk:
                    break
                client_sock.sendall(chunk)
        except (OSError, http.client.HTTPException, ValueError):
            pass
        finally:
            tracker.release(pair)

    threading.Thread(target=pump_sse, name='hop-forwarder-sse', daemon=True).start()


def _proxy_websocket(handler: Any, upstream_target: str, *, embed: bool) -> None:
    up_host, up_port = _upstream_endpoint(handler.server.forwarder_bridge.base_url)
    client_ip, proto, fwd_host = _forwarded_meta(handler)
    try:
        up_sock = socket.create_connection((up_host, up_port), timeout=15.0)
        up_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        _send_proxy_error(handler, 502, '转发服务暂不可用')
        return

    lines = [f'{handler.command} {upstream_target} HTTP/1.1']
    sent_host = False
    for k, v in handler.headers.items():
        lk = k.lower()
        if lk in (
            'x-hop-bridge-ts', 'x-hop-bridge-sig', 'x-hop-embed',
            'x-forwarded-prefix', 'x-real-ip', 'x-forwarded-for',
            'x-forwarded-proto', 'x-forwarded-host',
        ) or '\r' in k or '\n' in k or '\r' in v or '\n' in v:
            continue
        if lk == 'host':
            sent_host = True
        lines.append(f'{k}: {v}')
    if not sent_host:
        lines.append(f'Host: {fwd_host or f"{up_host}:{up_port}"}')
    lines.append(f'X-Real-IP: {client_ip}')
    lines.append(f'X-Forwarded-For: {client_ip}')
    lines.append(f'X-Forwarded-Proto: {proto}')
    if fwd_host:
        lines.append(f'X-Forwarded-Host: {fwd_host}')
    if embed:
        lines.append('X-Hop-Embed: 1')
        lines.append('X-Forwarded-Prefix: /fl')
    raw_req = ('\r\n'.join(lines) + '\r\n\r\n').encode('latin-1', errors='replace')

    try:
        up_sock.sendall(raw_req)
        buf = bytearray()
        while b'\r\n\r\n' not in buf:
            piece = up_sock.recv(4096)
            if not piece:
                raise ConnectionError('Upstream closed before handshake')
            buf.extend(piece)
            if len(buf) > MAX_PROXY_HEADER_BYTES:
                raise ValueError('Upstream handshake header too large')
    except (OSError, ValueError):
        _close_quietly(up_sock)
        _send_proxy_error(handler, 502, '转发服务握手失败')
        return

    hdr_end = buf.index(b'\r\n\r\n') + 4
    raw_hdr = bytes(buf[:hdr_end])
    leftover = bytes(buf[hdr_end:])
    status_line = raw_hdr.split(b'\r\n', 1)[0].decode('latin-1', errors='replace')
    parts = status_line.split(' ', 2)
    status_code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 502

    client_sock: socket.socket = handler.connection
    handler.close_connection = True

    if status_code != 101:
        try:
            client_sock.sendall(raw_hdr)
            if leftover:
                client_sock.sendall(leftover)
            up_sock.settimeout(2.0)
            while True:
                more = up_sock.recv(16384)
                if not more:
                    break
                client_sock.sendall(more)
        except OSError:
            pass
        finally:
            _close_quietly(up_sock)
        return

    tracker: ForwarderTunnelTracker = handler.server.forwarder_tunnels
    if not tracker.acquire(client_sock, up_sock):
        _close_quietly(up_sock)
        return

    pair = (client_sock, up_sock)
    try:
        client_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        client_sock.settimeout(TUNNEL_IDLE_TIMEOUT)
        up_sock.settimeout(TUNNEL_IDLE_TIMEOUT)
        client_sock.sendall(raw_hdr)
        if leftover:
            client_sock.sendall(leftover)
    except OSError:
        tracker.release(pair)
        return

    handler._sse_detached = True

    def run_tunnel() -> None:
        def upstream_to_client() -> None:
            try:
                while True:
                    data = up_sock.recv(32768)
                    if not data:
                        break
                    client_sock.sendall(data)
            except OSError:
                pass
            finally:
                _shutdown_socket(client_sock)
                _shutdown_socket(up_sock)

        reader = threading.Thread(target=upstream_to_client, name='hop-forwarder-ws-rx', daemon=True)
        reader.start()
        try:
            while True:
                data = client_sock.recv(32768)
                if not data:
                    break
                up_sock.sendall(data)
        except OSError:
            pass
        finally:
            _shutdown_socket(up_sock)
            _shutdown_socket(client_sock)
            reader.join(timeout=2.0)
            tracker.release(pair)

    threading.Thread(target=run_tunnel, name='hop-forwarder-ws-tx', daemon=True).start()


class ForwarderCompanionHandler(BaseHTTPRequestHandler):
    """Dedicated HTTP/SSE/WebSocket handler for the zero-reload Caddy companion listener."""

    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt: str, *args: object) -> None:
        """Suppress URLs, headers, and tokens from standard error logs."""

    def client_ip(self) -> str:
        """Trust X-Real-IP / X-Forwarded-For only when connected over loopback."""
        import ipaddress
        peer = self.client_address[0] if self.client_address else ''
        try:
            is_loop = ipaddress.ip_address(peer).is_loopback
        except ValueError:
            is_loop = peer in ('127.0.0.1', '::1')
        if is_loop:
            for hdr in ('X-Real-IP', 'X-Forwarded-For'):
                raw = (self.headers.get(hdr) or '').split(',', 1)[0].strip()
                if raw:
                    try:
                        ipaddress.ip_address(raw)
                        return raw
                    except ValueError:
                        pass
        return peer or '127.0.0.1'

    def session_hash(self) -> str | None:
        """Extract SHA-256 digest of hop_admin cookie when present."""
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get('Cookie') or '')
        except CookieError:
            return None
        morsel = jar.get('hop_admin')
        if morsel and re.fullmatch(r'[A-Za-z0-9_-]{20,256}', morsel.value):
            return hashlib.sha256(morsel.value.encode('utf-8')).hexdigest()
        return None

    def reply(self, code: int, payload: dict[str, Any]) -> None:
        """Send a JSON response with strict security headers."""
        raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header(
            'Content-Security-Policy',
            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(raw)

    def dispatch(self) -> None:
        """Route only forwarder-bound traffic; reject unrelated paths with 404."""
        path = self.path.split('?', 1)[0]
        if is_internal_bridge_path(path):
            self.reply(404, {'error': '页面或接口不存在'})
            return
        if not getattr(self.server.forwarder_bridge, 'enabled', False):
            self.reply(404, {'error': '页面或接口不存在'})
            return
        if has_forwarder_embed_headers(self.headers) or path == '/fl' or path.startswith('/fl/'):
            route = resolve_forwarder_proxy_route(
                path, has_public_asset=False, headers=self.headers
            )
            if route is not None:
                handle_forwarder_proxy(self, route)
                return
        route = resolve_forwarder_proxy_route(path, has_public_asset=False, headers=None)
        if route is not None:
            handle_forwarder_proxy(self, route)
            return
        self.reply(404, {'error': '页面或接口不存在'})

    def _handle_all(self) -> None:
        try:
            self.dispatch()
        except (TimeoutError, ConnectionError):
            return
        except Exception:
            try:
                self.reply(500, {'error': '服务暂时异常'})
            except (OSError, ValueError):
                pass

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _handle_all


class ForwarderCompanionServer(ThreadingHTTPServer):
    """Companion loopback listener allowing existing Caddy handle_path /fl/* to pass without reload."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], hop_server: Any) -> None:
        """Delegate all bridge, tunnel, orchestrator, and host-isolation state to hop_server."""
        self.app = hop_server
        super().__init__(address, ForwarderCompanionHandler)

    @property
    def forwarder_bridge(self) -> Any:
        return self.app.forwarder_bridge

    @property
    def forwarder_tunnels(self) -> ForwarderTunnelTracker:
        return self.app.forwarder_tunnels

    @property
    def forwarder_orchestrator(self) -> ForwarderRouteOrchestrator:
        return self.app.forwarder_orchestrator

    @property
    def public_url(self) -> str:
        return self.app.public_url

    @property
    def _admin_url(self) -> str | None:
        return self.app._admin_url

    @property
    def admin_url(self) -> str:
        return self.app.admin_url

    @property
    def db(self) -> Any:
        return getattr(self.app, 'db', None)

    def connection(self) -> Any:
        return self.app.connection()

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        """Keep detached SSE and WebSocket sockets open after the handler returns."""
        handler = None
        try:
            handler = self.RequestHandlerClass(request, client_address, self)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            if not getattr(handler, '_sse_detached', False):
                self.shutdown_request(request)
