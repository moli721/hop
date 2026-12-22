"""Single-port HTTP, SSE, and WebSocket reverse proxy for the built-in forwarding engine."""
from __future__ import annotations

import http.client
import json
import re
import socket
import threading
from typing import Any
from urllib.parse import parse_qs, urlsplit

from hop.api.routes import RouteTable, route
from hop.errors import Problem
from hop.forwarding.orchestrator import (
    extract_input_nodes, extract_name_key, extract_route_nodes, sanitize_read_payload,
)
from hop.forwarding.qr import generate_qr_svg_data_url
from hop.forwarding.singbox import (
    PROFILE_FIELDS, default_profile, delete_singbox_profiles, enrich_nodes_list, enrich_singbox_users_list,
    execute_singbox_batch, infer_subscription_format, load_linked_monitor_ips, load_singbox_profiles,
    load_subscription_plans, resolve_export_targets, resolve_node_endpoints, rewrite_client_config_json,
    rewrite_share_uri, rewrite_subscription_payload, save_singbox_profile, validate_singbox_profile_input,
)

MAX_PROXY_BODY_BYTES = 32 * 1024 * 1024
MAX_PROXY_HEADER_BYTES = 65536
MAX_PROXY_TUNNELS = 128
TUNNEL_IDLE_TIMEOUT = 120.0

_HOP_BY_HOP_HEADERS = frozenset({
    'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'te', 'trailers',
    'transfer-encoding', 'upgrade',
})
# Only the proxy itself may say these to the engine.
_OWN_HEADERS = frozenset({
    'x-hop-bridge-ts', 'x-hop-bridge-sig', 'x-hop-embed',
    'x-real-ip', 'x-forwarded-for', 'x-forwarded-proto', 'x-forwarded-host',
})
# Left out when the answer is read or changed on its way: it has to come whole and unpacked.
_CACHING_HEADERS = frozenset({'accept-encoding', 'if-none-match', 'if-modified-since'})
_STRIP_RESPONSE_HEADERS = _HOP_BY_HOP_HEADERS | {'server', 'date'}

# Addresses the engine gave out before it moved under /fl: agents, install commands, subscriptions, the bot.
_ROOT_PATHS = frozenset({
    '/api/agent/ws',
    '/api/agent/binary',
    '/api/enroll/key',
    '/api/enroll/realm',
    '/api/enroll/report',
    '/telegram',
    '/uninstall.sh',
})
_ROOT_PREFIXES = ('/sub/', '/telegram/', '/api/telegram/')

# Where the console shows what a page of the engine is about.
_CONSOLE_VIEWS = {
    'routes': 'fl-routes',
    'singbox': 'fl-singbox',
    'subscriptions': 'fl-subscriptions',
    'traffic-audit': 'fl-traffic-audit',
    'console': 'fl-console',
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

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stopping = False
        self._pairs: set[tuple[socket.socket, socket.socket]] = set()

    def acquire(self, pair: tuple[socket.socket, socket.socket]) -> bool:
        """Register a detached client/upstream socket pair if capacity permits."""
        with self._lock:
            if self._stopping or len(self._pairs) >= MAX_PROXY_TUNNELS:
                return False
            self._pairs.add(pair)
            return True

    def release(self, pair: tuple[socket.socket, socket.socket]) -> None:
        """Unregister and close both sides of a finished tunnel."""
        with self._lock:
            self._pairs.discard(pair)
        for sock in pair:
            _shutdown_socket(sock)
            sock.close()

    def stop(self) -> None:
        """Force-close all active tunnels when the HTTP server shuts down."""
        with self._lock:
            self._stopping = True
            pairs = list(self._pairs)
        for pair in pairs:
            self.release(pair)


def _shutdown_socket(sock: socket.socket) -> None:
    """End both directions, which also wakes a thread that is waiting for data."""
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _pump(read: Any, write: Any, size: int) -> None:
    """Pass bytes on until either side is done."""
    try:
        while chunk := read(size):
            write(chunk)
    except (OSError, http.client.HTTPException, ValueError):
        pass


def resolve_forwarder_path(path: str, *, has_public_asset: bool = False) -> tuple[str, bool] | None:
    """Say which path of the forwarding engine a request is for, and whether it came through /fl.

    None means that the path belongs to Hop itself.
    """
    if path == '/fl' or path.startswith('/fl/'):
        return path[len('/fl'):], True
    if (
        path in _ROOT_PATHS
        or path.startswith(_ROOT_PREFIXES)
        or (path.startswith('/assets/') and not has_public_asset)
    ):
        return path, False
    return None


def _first(header: str | None) -> str:
    return (header or '').split(',', 1)[0].strip()


def _asked_for(handler: Any, wanted: str, other: str) -> bool:
    """Whether the request was made to the host of `wanted`, when `other` lives on a different one."""
    asked = _first(handler.headers.get('X-Forwarded-Host') or handler.headers.get('Host')).lower()
    wanted, other = urlsplit(wanted).netloc.lower(), urlsplit(other).netloc.lower()
    if wanted == other:
        return False
    if asked == wanted:
        return True
    asked, wanted, other = (host.split(':', 1)[0] for host in (asked, wanted, other))
    return wanted != other and asked == wanted


def refuse_public_host(handler: Any) -> None:
    """Hide the console from the public address when it has an address of its own."""
    if _asked_for(handler, handler.server.public_url, handler.server.admin_url):
        raise Problem(404, '页面或接口不存在')


def _compact(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def _parse(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode('utf-8')) if raw else None
    except ValueError:
        return None


class Answer:
    """An answer of the engine that was read completely and may be changed before it is passed on."""

    def __init__(self, resp: http.client.HTTPResponse) -> None:
        self.status = resp.status
        self.headers = resp.getheaders()
        self.raw = resp.read()

    def json(self, *statuses: int) -> Any:
        """The decoded body, or None when the status is not one of `statuses`."""
        return _parse(self.raw) if self.status in statuses else None


class ForwarderRequest:
    """One request on its way to the forwarding engine."""

    def __init__(self, handler: Any, path: str, embed: bool) -> None:
        self.handler = handler
        self.server = handler.server
        self.orchestrator = handler.server.forwarder_orchestrator
        self.method = handler.command
        self.reading = handler.command in ('GET', 'HEAD')
        self.path = path
        self.query = urlsplit(handler.path).query
        self.target = f'{path}?{self.query}' if self.query else path
        self.embed = embed

    def dispatch(self) -> None:
        """Answer the request here where Hop has something to add, and pass on the rest."""
        if self.embed:
            if self.path == '/api/internal' or self.path.startswith('/api/internal/'):
                raise Problem(404, '页面或接口不存在')
            refuse_public_host(self.handler)
            if console := self.console_address():
                return self.redirect(302, console)
            if not self.path:
                return self.redirect(308, f'/fl/?{self.query}' if self.query else '/fl/')
        if self.is_websocket():
            return self.tunnel_websocket()
        found = ROUTES.find(self.method, f'/fl{self.path}' if self.embed else self.path)
        if found:
            return found.answer(self, *found.args)
        return self.stream()

    def redirect(self, status: int, location: str) -> None:
        self.handler.send_response(status)
        self.handler.send_header('Location', location)
        self.handler.send_header('Content-Length', '0')
        self.handler.send_header('Cache-Control', 'no-store')
        self.handler.send_header('Vary', 'Sec-Fetch-Dest')
        self.handler.end_headers()

    def console_address(self) -> str:
        """Where to send a browser that opened a page of the engine directly instead of in the console."""
        if (
            not self.reading
            or self.handler.headers.get('Sec-Fetch-Dest', '').strip().lower() != 'document'
            or self.path.startswith(('/api/', '/assets/', '/sub/', '/telegram'))
            or self.path.lower().endswith(_STATIC_ASSET_SUFFIXES)
        ):
            return ''
        asked = (parse_qs(self.query).get('tab') or [''])[0].strip().lower()
        page = self.path.strip('/').split('/', 1)[0].strip().lower()
        view = _CONSOLE_VIEWS.get(asked) or _CONSOLE_VIEWS.get(page, 'fl-routes')
        on_admin_host = _asked_for(self.handler, self.server.admin_url, self.server.public_url)
        return f"{'/' if on_admin_host else '/admin'}#{view}"

    def is_websocket(self) -> bool:
        headers = self.handler.headers
        return (
            'upgrade' in headers.get('Connection', '').lower()
            and headers.get('Upgrade', '').strip().lower() == 'websocket'
        )

    # Talking to the engine

    def read_body(self) -> bytes:
        try:
            return self._read_body()
        except ValueError as exc:
            raise Problem(413, str(exc)) from exc

    def _read_body(self) -> bytes:
        headers, source = self.handler.headers, self.handler.rfile
        if headers.get('Transfer-Encoding', '').strip().lower() != 'chunked':
            size = int(headers.get('Content-Length') or 0)
            if not 0 <= size <= MAX_PROXY_BODY_BYTES:
                raise ValueError('请求体超出代理限额')
            return source.read(size)
        body = bytearray()
        while size := int(source.readline(4096).split(b';', 1)[0].strip() or b'0', 16):
            if size < 0 or len(body) + size > MAX_PROXY_BODY_BYTES:
                raise ValueError('请求体超出代理限额')
            body += source.read(size)
            source.read(2)
        while source.readline(4096) not in (b'', b'\r\n', b'\n'):
            pass
        return bytes(body)

    def upstream_headers(self, left_out: frozenset[str]) -> list[tuple[str, str]]:
        """What the browser sent, plus where the request came from."""
        handler, admin_url = self.handler, self.server.admin_url
        client_ip = handler.client_ip()
        headers = [
            (name, value) for name, value in handler.headers.items()
            if name.lower() not in _OWN_HEADERS | left_out
        ]
        proto = _first(handler.headers.get('X-Forwarded-Proto')).lower()
        if proto not in ('http', 'https'):
            proto = 'https' if admin_url.startswith('https://') else 'http'
        host = _first(
            handler.headers.get('X-Forwarded-Host') or handler.headers.get('Host') or urlsplit(admin_url).netloc)
        if 'Host' not in handler.headers:
            headers.append(('Host', host))
        headers += [
            ('X-Real-IP', client_ip),
            ('X-Forwarded-For', client_ip),
            ('X-Forwarded-Proto', proto),
            ('X-Forwarded-Host', host),
        ]
        if self.embed:
            headers.append(('X-Hop-Embed', '1'))
        return headers

    def open(
        self, target: str, body: bytes, *, timeout: float, left_out: frozenset[str] = frozenset(),
    ) -> tuple[socket.socket, http.client.HTTPResponse]:
        """Send the request to the engine and wait until it starts to answer."""
        conn = http.client.HTTPConnection(*self.server.forwarder_bridge.address, timeout=timeout)
        try:
            conn.putrequest(self.method, target, skip_host=True, skip_accept_encoding=True)
            for name, value in self.upstream_headers(_HOP_BY_HOP_HEADERS | {'content-length'} | left_out):
                conn.putheader(name, value)
            if body or self.method in ('POST', 'PUT', 'PATCH'):
                conn.putheader('Content-Length', str(len(body)))
            conn.endheaders(body or None)
            return conn.sock, conn.getresponse()
        except OSError as exc:
            conn.close()
            raise Problem(502, '转发服务暂不可用') from exc

    def fetch(self, body: bytes = b'', target: str = '') -> Answer:
        """Ask the engine and read its whole answer."""
        sock, resp = self.open(target or self.target, body, timeout=180.0, left_out=_CACHING_HEADERS)
        with sock, resp:
            try:
                return Answer(resp)
            except OSError as exc:
                raise Problem(502, '转发服务暂不可用') from exc

    def ask(self, path: str, timeout: float = 5.0) -> tuple[int, Any]:
        """Look something up on behalf of whoever sent this request."""
        return self.orchestrator.loopback_json('GET', path, extra_headers=self.credentials(), timeout=timeout)

    def credentials(self) -> dict[str, str]:
        headers = self.handler.headers
        return {name: headers[name] for name in ('Cookie', 'Authorization') if headers.get(name)}

    def send(self, answer: Answer, *, no_store: bool = False, extra: dict[str, str] | None = None) -> None:
        """Pass an answer on to the browser."""
        dropped = _STRIP_RESPONSE_HEADERS | {'content-length'}
        if no_store:
            dropped |= {'cache-control', 'etag', 'last-modified'}
        headers = [(name, value) for name, value in answer.headers if name.lower() not in dropped]
        if no_store:
            headers.append(('Cache-Control', 'no-store'))
        headers += (extra or {}).items()
        headers.append(('Content-Length', str(len(answer.raw))))
        self.handler.send_response(answer.status)
        for name, value in headers:
            self.handler.send_header(name, value)
        self.handler.end_headers()
        if self.method != 'HEAD':
            self.handler.wfile.write(answer.raw)

    def stream(self) -> None:
        """Pass the request on and the answer back as it comes."""
        body = self.read_body()
        reading_embed = self.embed and self.reading
        is_page = reading_embed and not self.path.startswith(('/api/', '/assets/'))
        is_filtered = (
            reading_embed and self.path in _FILTERED_READ_PATHS and self.orchestrator.has_active_filters()
        )
        sock, resp = self.open(
            self.target, body, timeout=120.0,
            left_out=_CACHING_HEADERS if is_page or is_filtered else frozenset(),
        )
        kind = resp.getheader('Content-Type', '').lower() if resp.status == 200 else ''
        if kind.startswith('text/event-stream') and self.method != 'HEAD':
            return self.detach_events(sock, resp)
        with sock, resp:
            if is_page and kind.startswith('text/html'):
                return self.send(Answer(resp), no_store=True, extra={'Vary': 'Sec-Fetch-Dest'})
            if is_filtered and kind.startswith('application/json'):
                answer = Answer(resp)
                data = answer.json(200)
                if data is not None:
                    answer.raw = _compact(
                        sanitize_read_payload(self.path, data, *self.orchestrator.filter_snapshots()))
                return self.send(answer, no_store=True)

            self.handler.send_response(resp.status)
            for name, value in resp.getheaders():
                if name.lower() not in _STRIP_RESPONSE_HEADERS:
                    self.handler.send_header(name, value)
            if resp.getheader('Content-Length') is None:
                self.handler.send_header('Connection', 'close')
            self.handler.end_headers()
            while chunk := resp.read(65536):
                self.handler.wfile.write(chunk)

    # Connections that outlive the request

    def detach(self, upstream: socket.socket) -> tuple[socket.socket, socket.socket] | None:
        """Take both connections away from the request handler; None when there are too many already."""
        pair = (self.handler.connection, upstream)
        if not self.server.forwarder_tunnels.acquire(pair):
            return None
        for sock in pair:
            sock.settimeout(TUNNEL_IDLE_TIMEOUT)
        self.handler._sse_detached = True
        return pair

    def detach_events(self, sock: socket.socket, resp: http.client.HTTPResponse) -> None:
        """Pass live events on from a thread of their own, so that they do not hold a worker."""
        pair = self.detach(sock)
        if pair is None:
            sock.close()
            raise Problem(503, '实时事件流连接已满')

        def run() -> None:
            _pump(resp.read1, self.handler.connection.sendall, 16384)
            self.server.forwarder_tunnels.release(pair)

        try:
            self.handler.send_response(resp.status)
            for name, value in resp.getheaders():
                if name.lower() not in _STRIP_RESPONSE_HEADERS | {'content-length'}:
                    self.handler.send_header(name, value)
            self.handler.send_header('Cache-Control', 'no-cache')
            self.handler.send_header('X-Accel-Buffering', 'no')
            self.handler.send_header('Connection', 'close')
            self.handler.end_headers()
        except OSError:
            self.server.forwarder_tunnels.release(pair)
            return
        threading.Thread(target=run, name='hop-forwarder-sse', daemon=True).start()

    def tunnel_websocket(self) -> None:
        """Repeat the handshake to the engine word for word, then connect both sockets."""
        try:
            upstream = socket.create_connection(self.server.forwarder_bridge.address, timeout=15.0)
        except OSError as exc:
            raise Problem(502, '转发服务暂不可用') from exc
        try:
            upstream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            lines = [f'{self.method} {self.target} HTTP/1.1']
            lines += [
                f'{name}: {value}' for name, value in self.upstream_headers(frozenset())
                if not re.search(r'[\r\n]', name + value)
            ]
            upstream.sendall(('\r\n'.join(lines) + '\r\n\r\n').encode('latin-1', errors='replace'))
            reply = b''
            while b'\r\n\r\n' not in reply:
                piece = upstream.recv(4096)
                if not piece or len(reply) > MAX_PROXY_HEADER_BYTES:
                    raise ConnectionError
                reply += piece
        except OSError as exc:
            upstream.close()
            raise Problem(502, '转发服务握手失败') from exc

        client = self.handler.connection
        if not reply.startswith(b'HTTP/1.1 101 '):
            with upstream:
                upstream.settimeout(2.0)
                client.sendall(reply)
                _pump(upstream.recv, client.sendall, 16384)
            return
        pair = self.detach(upstream)
        if pair is None:
            upstream.close()
            return
        try:
            client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            client.sendall(reply)
        except OSError:
            self.server.forwarder_tunnels.release(pair)
            return

        def one_way(source: socket.socket, sink: socket.socket) -> None:
            _pump(source.recv, sink.sendall, 32768)
            _shutdown_socket(source)
            _shutdown_socket(sink)

        def run() -> None:
            back = threading.Thread(target=one_way, args=(upstream, client), name='hop-forwarder-ws-rx', daemon=True)
            back.start()
            one_way(client, upstream)
            back.join(timeout=2.0)
            self.server.forwarder_tunnels.release(pair)

        threading.Thread(target=run, name='hop-forwarder-ws-tx', daemon=True).start()

    # Port forwarding: saved routes are deployed on their own, deleted ones disappear at once

    @property
    def session_token(self) -> str:
        return self.handler.forwarder_cookie_token()

    def require_session(self) -> None:
        if not self.orchestrator.verify_forwarder_session(self.session_token):
            raise Problem(401, '未登录或会话已过期')

    @route('*', '/fl/api/hop-orchestrator-state')
    def orchestrator_state(self) -> None:
        if not self.reading:
            raise Problem(405, '不支持的请求方法')
        self.require_session()
        since = (parse_qs(self.query).get('since') or ['0'])[0].strip()
        if not re.fullmatch(r'[0-9]{1,12}', since):
            raise Problem(400, 'since 参数无效')
        self.handler.reply(200, self.orchestrator.get_state(since=int(since)))

    def current_route(self, route_id: int) -> dict[str, Any]:
        """The route as it is stored now, which also proves that the caller may see it."""
        status, data = self.ask(f'/api/routes/{route_id}')
        if status in (401, 403, 404):
            raise Problem(status, str(data.get('error') or '请求失败'))
        return data

    def refuse_deleted(self, route_id: int) -> None:
        if self.orchestrator.is_deleting(route_id):
            raise Problem(404, '链路已删除')

    @route('POST', '/fl/api/routes')
    def create_route(self) -> None:
        body = self.read_body()
        wanted = _parse(body)
        if not isinstance(wanted, dict):
            return self.send(self.fetch(body))
        with self.orchestrator.reserve(extract_input_nodes(wanted), name_key=extract_name_key(wanted)):
            answer = self.fetch(body)
            created = answer.json(201)
            queued = bool(created) and self.orchestrator.route_saved(
                created, wanted, session_token=self.session_token)
        return self.send(answer, extra={'X-Hop-Auto-Apply': 'queued' if queued else 'skipped'})

    @route('PUT', '/fl/api/routes/order')
    def reorder_routes(self) -> None:
        """Mention routes that are still being deleted, or the engine would call the list outdated."""
        body = self.read_body()
        payload = _parse(body)
        deleting = self.orchestrator.deleting_ids()
        if not deleting or not isinstance(payload, dict) or not isinstance(payload.get('ids'), list):
            return self.send(self.fetch(body))
        kept = [rid for rid in payload['ids'] if type(rid) is int and rid not in deleting]
        answer = self.fetch(_compact({'ids': [*kept, *sorted(deleting)]}))
        if answer.status == 409:  # one of them may have gone in between
            answer = self.fetch(_compact({'ids': [*kept, *sorted(self.orchestrator.deleting_ids())]}))
        return self.send(answer)

    @route('DELETE', '/fl/api/routes/{id}')
    def delete_route(self, route_id: str) -> None:
        self.read_body()
        status, data = self.ask(f'/api/routes/{route_id}')
        if status == 200:
            self.orchestrator.schedule_async_delete(data, session_token=self.session_token)
        elif status in (401, 403) or not self.orchestrator.is_deleting(int(route_id)):
            raise Problem(status, str(data.get('error') or '链路不存在'))
        self.handler.reply(200, {'ok': True, 'leftovers': []})

    @route('PUT', '/fl/api/routes/{id}')
    def update_route(self, route_id: str) -> None:
        self.refuse_deleted(int(route_id))
        body = self.read_body()
        wanted = _parse(body)
        if not isinstance(wanted, dict):
            return self.send(self.fetch(body))
        old = self.current_route(int(route_id))
        nodes = extract_route_nodes(old) | extract_input_nodes(wanted)
        with self.orchestrator.reserve(nodes, name_key=extract_name_key(wanted)):
            self.refuse_deleted(int(route_id))
            answer = self.fetch(body)
            updated = answer.json(200)
            queued = bool(updated) and self.orchestrator.route_saved(
                updated, wanted, old=old, session_token=self.session_token)
        return self.send(answer, extra={'X-Hop-Auto-Apply': 'queued' if queued else 'skipped'})

    @route('POST', '/fl/api/routes/{id}/(apply|verify|stop|start)')
    def act_on_route(self, route_id: str, action: str) -> None:
        rid = int(route_id)
        self.refuse_deleted(rid)
        body = self.read_body()
        nodes = extract_route_nodes(self.current_route(rid))
        running = self.orchestrator.prepare_action(rid, action)
        if running is not None:
            return self.handler.reply(running.status, running.payload)
        with self.orchestrator.reserve(nodes, all_nodes=not nodes):
            self.refuse_deleted(rid)
            answer = self.fetch(body)
            self.orchestrator.action_done(rid, action, answer.status, _parse(answer.raw))
        return self.send(answer)

    @route(('GET', 'HEAD'), '/fl/api/routes/{id}(?:/traffic)?')
    def read_route(self, route_id: str) -> None:
        self.refuse_deleted(int(route_id))
        self.stream()

    @route('DELETE', '/fl/api/nodes/{id}')
    def delete_node(self, node_id: str) -> None:
        self.orchestrator.wait_for_nodes(frozenset({int(node_id)}))
        self.stream()

    # Machines and proxy nodes: Hop knows more public addresses than the engine does

    def singbox_context(self) -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, str]]]:
        with self.server.connection() as conn:
            return load_singbox_profiles(conn), load_linked_monitor_ips(conn)

    def nodes_by_id(self) -> dict[int, dict[str, Any]]:
        return {node['id']: node for node in self.server.forwarder_bridge.list_nodes()['nodes']}

    def singbox_users(self) -> dict[int, dict[str, Any]] | None:
        """All proxy nodes, or None when whoever asks may not see them."""
        status, users = self.ask('/api/singbox/users', timeout=6.0)
        return {user['id']: user for user in users} if status == 200 else None

    @route(('GET', 'HEAD'), '/fl/api/nodes')
    def list_nodes(self) -> None:
        answer = self.fetch()
        nodes = answer.json(200)
        if isinstance(nodes, list):
            answer.raw = _compact(enrich_nodes_list(nodes, self.singbox_context()[1]))
        self.send(answer, no_store=True)

    @route(('GET', 'HEAD'), '/fl/api/singbox/users')
    def list_singbox_users(self) -> None:
        answer = self.fetch()
        users = answer.json(200)
        if isinstance(users, list):
            profiles, linked_ips = self.singbox_context()
            answer.raw = _compact(enrich_singbox_users_list(users, profiles, self.nodes_by_id(), linked_ips))
        self.send(answer, no_store=True)

    def wanted_profile(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        try:
            return validate_singbox_profile_input(payload, allow_loopback=self.server.public_url.lower().startswith(
                ('http://127.0.0.1', 'http://localhost', 'http://[::1]')))
        except ValueError as exc:
            raise Problem(400, str(exc)) from exc

    def endpoints(self, node_id: int) -> dict[str, str]:
        return resolve_node_endpoints(self.nodes_by_id().get(node_id), self.singbox_context()[1].get(node_id))

    def check_reachable(self, node_id: int, profile: dict[str, Any]) -> None:
        """Refuse an address family the machine is not known to have."""
        if profile['public_host'] or node_id not in self.nodes_by_id():
            return
        endpoints = self.endpoints(node_id)
        family = profile['address_family']
        if family == 'ipv6' and not endpoints['ipv6']:
            raise Problem(400, '所选机器暂无公网 IPv6 地址，请换用带 IPv6 的机器或在高级选项填写自定义公网入口地址')
        if family == 'ipv4' and not endpoints['ipv4'] and endpoints['ipv6']:
            raise Problem(400, '所选机器为纯 IPv6 机器，请将入口地址族切换为 IPv6')
        if family == 'dual' and not (endpoints['ipv4'] and endpoints['ipv6']):
            missing = 'IPv4' if endpoints['ipv6'] else 'IPv6'
            raise Problem(400, f'所选机器缺少公网 {missing} 地址，暂不支持双栈模式，请改选单栈或填写自定义域名入口')

    def fetch_without_profile(self, payload: dict[str, Any]) -> Answer:
        """The engine refuses fields it does not know."""
        return self.fetch(_compact({key: value for key, value in payload.items() if key not in PROFILE_FIELDS}))

    @route('POST', '/fl/api/singbox/users')
    def create_singbox_user(self) -> None:
        body = self.read_body()
        payload = _parse(body)
        if not isinstance(payload, dict):
            return self.send(self.fetch(body))
        profile = self.wanted_profile(payload)
        if profile is not None and type(payload.get('node_id')) is int:
            self.check_reachable(payload['node_id'], profile)
        answer = self.fetch_without_profile(payload)
        created = answer.json(201)
        if created:
            if profile is None:
                profile = default_profile(self.endpoints(created['node_id']))
            with self.server.connection() as conn:
                save_singbox_profile(conn, created['id'], profile)
            answer.raw = _compact({**created, **profile})
        return self.send(answer, no_store=True)

    @route('PUT', '/fl/api/singbox/users/{id}')
    def update_singbox_user(self, user_id: str) -> None:
        body = self.read_body()
        payload = _parse(body)
        if not isinstance(payload, dict):
            return self.send(self.fetch(body))
        profile = self.wanted_profile(payload)
        if profile is not None and (user := (self.singbox_users() or {}).get(int(user_id))):
            self.check_reachable(user['node_id'], profile)
        answer = self.fetch_without_profile(payload)
        if answer.status == 200 and profile is not None:
            with self.server.connection() as conn:
                save_singbox_profile(conn, int(user_id), profile)
        return self.send(answer, no_store=True)

    @route('DELETE', '/fl/api/singbox/users/{id}')
    def delete_singbox_user(self, user_id: str) -> None:
        answer = self.fetch(self.read_body())
        if answer.status in (200, 204, 404):
            with self.server.connection() as conn:
                delete_singbox_profiles(conn, [int(user_id)])
        self.send(answer, no_store=True)

    @route('POST', '/fl/api/hop-singbox/batch')
    def batch_singbox_users(self) -> None:
        self.require_session()
        body = _parse(self.read_body())
        if not isinstance(body, dict):
            raise Problem(400, '请求体必须是有效的 JSON 对象')
        self.handler.reply(200, execute_singbox_batch(self.server, self.credentials(), body))

    @route(('GET', 'HEAD'), '/fl/api/singbox/users/{id}/export')
    def export_singbox_user(self, user_id: str) -> None:
        users = self.singbox_users()
        if users is None:
            return self.send(self.fetch())
        user = users.get(int(user_id))
        if user is None:
            raise Problem(404, '节点不存在')
        profiles, _ = self.singbox_context()
        try:
            host, port, family, available = resolve_export_targets(
                listen_port=user['port'],
                profile=profiles.get(user['id']),
                endpoints=self.endpoints(user['node_id']),
                requested_family=(parse_qs(self.query).get('address_family') or [''])[0].strip().lower(),
            )
        except ValueError as exc:
            raise Problem(400, str(exc)) from exc

        # Asked without ?address_family, or the engine would refuse an IPv6 address that only
        # Hop knows from its probe or from a custom entry.
        answer = self.fetch(target=self.path)
        exported = answer.json(200)
        if exported:
            outbound = exported['config']['outbounds'][0]
            if (outbound['server'].strip('[]'), outbound['server_port']) != (host, port):
                link = rewrite_share_uri(exported.get('link') or '', host, port)
                exported.update(link=link, config=rewrite_client_config_json(exported['config'], host, port), port=port)
                if link:
                    try:
                        exported['qr_data_url'] = generate_qr_svg_data_url(link)
                        exported.pop('qr_error', None)
                    except ValueError:
                        exported.pop('qr_data_url', None)
                        exported['qr_error'] = '二维码生成失败，请复制节点链接或客户端配置导入'
            exported['address_family'] = family
            exported['available_families'] = available
            answer.raw = _compact(exported)
        return self.send(answer, no_store=True)

    # Subscriptions

    def subscription_format(self) -> str:
        return infer_subscription_format(self.query, self.handler.headers.get('User-Agent', ''))

    @route(('GET', 'HEAD'), '/fl/api/subscriptions/{id}/preview')
    def preview_subscription(self, sub_id: str) -> None:
        answer = self.fetch()
        preview = answer.json(200)
        if preview and (plans := load_subscription_plans(self.server, sub_id=int(sub_id))):
            preview['content'], added = rewrite_subscription_payload(
                preview['content'], format_name=self.subscription_format(), plans=plans)
            preview['included_count'] += added
            answer.raw = _compact(preview)
        self.send(answer, no_store=True)

    @route(('GET', 'HEAD'), '/sub/([A-Za-z0-9_-]{20,128})')
    def download_subscription(self, token: str) -> None:
        plans = load_subscription_plans(self.server, sub_token=token)
        if not plans:
            return self.stream()
        answer = self.fetch()
        if answer.status == 200:
            content, _ = rewrite_subscription_payload(
                answer.raw.decode('utf-8'), format_name=self.subscription_format(), plans=plans)
            answer.raw = content.encode('utf-8')
        return self.send(answer, no_store=True)


ROUTES = RouteTable(ForwarderRequest)
