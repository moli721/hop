"""Passes requests on to the forwarding engine: from the admin, the machines, the Telegram page and proxy clients."""
from __future__ import annotations

import http.client
import re
import socket
import threading
import time
from typing import Any, Callable

from hop.api.request import Request
from hop.api.routes import route
from hop.errors import Problem
from hop.forwarding.engine import UNAVAILABLE, header_value
from hop.request_body import read_request_body

MAX_BODY_BYTES = 1024 * 1024
MAX_HANDSHAKE_BYTES = 65536
MAX_TUNNELS = 128
TUNNEL_IDLE_SECONDS = 120.0
RECHECK_SECONDS = 15.0
ANSWER_SECONDS = 180.0

_HOP_BY_HOP = frozenset({
    'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'te', 'trailers',
    'transfer-encoding', 'upgrade',
})
# Only Hop itself may tell the engine who is asking and from where.
_OWN_HEADERS = re.compile(r'x-hop-.*|x-real-ip|x-forwarded-.*|forwarded|cookie')
_STRIPPED_ANSWER = _HOP_BY_HOP | {'server', 'date'}
_ANSWER_HEADERS = {
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'no-referrer',
    'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
}

# What the forwarding pages use. Machines, alerts and the audit log have addresses of their own
# in the admin, and running commands is only for the assistants' tool, which has its limits.
_ADMIN_PATHS = re.compile(
    r'(?:nodes|agents|routes|status|traffic|metrics|quotas|events|online-ips|singbox|subscriptions|traffic-audit'
    r'|console)(?:/[a-z0-9-]+)*')
_KEPT_BACK = (
    ('POST', re.compile(r'nodes')),
    ('PUT', re.compile(r'nodes/[^/]+')),
    ('DELETE', re.compile(r'nodes/[^/]+')),
    ('POST', re.compile(r'nodes/[^/]+/exec')),
)
_TERMINAL = re.compile(r'nodes/[^/]+/console')


class Tunnels:
    """The connections that outlive their request: live events and terminals."""

    def __init__(self, server: Any) -> None:
        self._server = server
        self._lock = threading.Lock()
        self._stop = threading.Event()
        # both sockets -> the admin session that opened them, and whether it needs the terminal unlocked
        self._open: dict[tuple[socket.socket, socket.socket], tuple[str | None, bool]] = {}
        self._checker: threading.Thread | None = None

    def add(self, pair: tuple[socket.socket, socket.socket], session: str | None, console: bool) -> bool:
        with self._lock:
            if self._stop.is_set() or len(self._open) >= MAX_TUNNELS:
                return False
            self._open[pair] = session, console
            if session and self._checker is None:
                self._checker = threading.Thread(target=self._check, name='hop-tunnel-check', daemon=True)
                self._checker.start()
            return True

    def close(self, pair: tuple[socket.socket, socket.socket]) -> None:
        with self._lock:
            self._open.pop(pair, None)
        for sock in pair:
            _shut(sock)
            sock.close()

    def _check(self) -> None:
        """Hang up on whoever signed out, or whose session was ended elsewhere."""
        while not self._stop.wait(RECHECK_SECONDS):
            with self._lock:
                watched = [(pair, *who) for pair, who in self._open.items() if who[0]]
            if not watched:
                continue
            with self._server.connection() as c:
                live = dict(c.execute('SELECT hash,console_unlocked FROM admin_sessions WHERE expires>?',
                                      (int(time.time()),)).fetchall())
            for pair, session, console in watched:
                if session not in live or console and not live[session]:
                    self.close(pair)

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            pairs = list(self._open)
        for pair in pairs:
            self.close(pair)


def _shut(sock: socket.socket) -> None:
    """End both directions, which also wakes a thread that is waiting for data."""
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _pump(read: Callable[[int], bytes], write: Callable[[bytes], Any]) -> None:
    """Pass bytes on until either side is done."""
    try:
        while chunk := read(32768):
            write(chunk)
    except (OSError, http.client.HTTPException, ValueError):
        pass


class GatewayApi(Request):
    def admin_name(self) -> str:
        with self.server.connection() as c:
            return c.execute('SELECT username FROM admin_accounts WHERE id=1').fetchone()[0]

    @route('*', '/api/admin/forwarding/(.+)')
    def forwarding_request(self, path: str) -> None:
        self.refuse_public_host()
        if not _ADMIN_PATHS.fullmatch(path) or any(
                method == self.command and kept.fullmatch(path) for method, kept in _KEPT_BACK):
            raise Problem(404, '页面或接口不存在')
        terminal = bool(_TERMINAL.fullmatch(path))
        if terminal or self._is_websocket():
            # Browsers let any page open a WebSocket with the visitor's cookies, and the engine
            # does not look at the origin: this is what keeps other sites out of the machines.
            self.check_origin()
        console = terminal or path.split('/')[0] == 'console'
        if console and not self.console_unlocked():
            raise Problem(403, '请先输入后台密码解锁终端')
        self._pass_on('/api/' + path, dropped=('authorization', 'origin'), actor=self.admin_name(), console=console)

    @route('*', '/(api/agent/(?:ws|binary)|api/enroll/(?:key|realm|report)|sub/[A-Za-z0-9_-]+'
                '|api/telegram/[a-z0-9-]+(?:/[a-z0-9-]+)*)')
    def forwarding_public_request(self, path: str) -> None:
        """The engine checks these callers itself: by ticket, by the machine's token, by Telegram's or by the link."""
        status = self._pass_on('/' + path)
        if path == 'api/enroll/report' and status == 200:
            self.server.node_changed()

    # The terminal

    def console_unlocked(self) -> bool:
        with self.server.connection() as c:
            return bool(c.execute('SELECT 1 FROM admin_sessions WHERE hash=? AND expires>? AND console_unlocked=1',
                                  (self.session_hash(), int(time.time()))).fetchone())

    @route('GET', '/api/admin/forwarding/console/status')
    def console_status(self) -> None:
        self.reply(200, {'unlocked': self.console_unlocked()})

    @route('POST', '/api/admin/forwarding/console/unlock')
    def unlock_console(self) -> None:
        session = self.session_hash()
        if self.headers.get('Authorization') or not session:
            raise Problem(403, '请用账号密码登录后台后再打开终端')
        self.check_password(self.body().get('password'))
        with self.transaction() as c:
            c.execute('UPDATE admin_sessions SET console_unlocked=1 WHERE hash=?', (session,))
        self.reply(200, {'unlocked': True})

    # Passing on

    def _is_websocket(self) -> bool:
        return self.headers.get('Upgrade', '').strip().lower() == 'websocket'

    def _headers_for_engine(self, dropped: tuple[str, ...], actor: str) -> list[tuple[str, bytes]]:
        headers = [
            (name, value.encode('latin-1', 'replace')) for name, value in self.headers.items()
            if not _OWN_HEADERS.fullmatch(name.lower()) and name.lower() not in dropped
        ]
        headers.append(('X-Real-IP', header_value(self.client_ip())))
        if actor:
            headers.append(('X-Hop-Actor', header_value(actor)))
        return headers

    def _pass_on(self, path: str, *, dropped: tuple[str, ...] = (), actor: str = '', console: bool = False) -> int:
        """Send the request to the engine and its answer back as it comes; returns the status."""
        engine = self.app.engine
        if not engine.enabled:
            raise Problem(404, '没有开启转发功能')
        query = self.path.partition('?')[2]
        target = f'{path}?{query}' if query else path
        if self._is_websocket():
            return self._connect_websocket(target, self._headers_for_engine(dropped, actor), console)
        try:
            body = read_request_body(self, MAX_BODY_BYTES)
        except OverflowError:
            raise Problem(413, '请求内容太大') from None
        except ValueError:
            raise Problem(400, '请求长度无效') from None
        headers = self._headers_for_engine((*dropped, *_HOP_BY_HOP, 'content-length'), actor)
        sock, response = engine.open(self.command, target, headers, body, timeout=ANSWER_SECONDS)
        if response.getheader('Content-Type', '').startswith('text/event-stream') and self.command != 'HEAD':
            self._detach_events(sock, response, admin=bool(actor))
            return response.status
        with sock, response:
            self._send_head(response)
            while chunk := response.read(65536):
                self.wfile.write(chunk)
        return response.status

    def _send_head(self, response: http.client.HTTPResponse, **extra: str) -> None:
        headers = {name.title(): value for name, value in response.getheaders() if name.lower() not in _STRIPPED_ANSWER}
        headers = {**_ANSWER_HEADERS, **headers, **{name.replace('_', '-'): value for name, value in extra.items()}}
        if 'Content-Length' not in headers:
            headers['Connection'] = 'close'
        self.send_response(response.status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()

    def _detach(self, upstream: socket.socket, *, admin: bool, console: bool = False,
                ) -> tuple[socket.socket, socket.socket] | None:
        """Take both connections away from the request handler; None when there are too many already."""
        pair = self.connection, upstream
        session = self.session_hash() if admin and not self.headers.get('Authorization') else None
        if not self.app.tunnels.add(pair, session, console):
            return None
        for sock in pair:
            sock.settimeout(TUNNEL_IDLE_SECONDS)
        self._sse_detached = True
        return pair

    def _detach_events(self, sock: socket.socket, response: http.client.HTTPResponse, *, admin: bool) -> None:
        """Pass live events on from a thread of their own, so that they do not hold a worker."""
        pair = self._detach(sock, admin=admin)
        if pair is None:
            sock.close()
            raise Problem(503, '实时连接数已达上限')

        def run() -> None:
            _pump(response.read1, self.connection.sendall)
            self.app.tunnels.close(pair)

        try:
            self._send_head(response, Cache_Control='no-cache', X_Accel_Buffering='no')
        except OSError:
            self.app.tunnels.close(pair)
            return
        threading.Thread(target=run, name='hop-events', daemon=True).start()

    def _connect_websocket(self, target: str, headers: list[tuple[str, bytes]], console: bool) -> int:
        """Repeat the handshake to the engine word for word, then connect both sockets."""
        try:
            upstream = self.app.engine.connect(15.0)
        except OSError as exc:
            raise Problem(502, UNAVAILABLE) from exc
        try:
            lines = [f'GET {target} HTTP/1.1'.encode('latin-1', 'replace')]
            lines += [name.encode('latin-1', 'replace') + b': ' + value for name, value in headers]
            upstream.sendall(b'\r\n'.join(lines) + b'\r\n\r\n')
            reply = b''
            while b'\r\n\r\n' not in reply:
                piece = upstream.recv(4096)
                if not piece or len(reply) > MAX_HANDSHAKE_BYTES:
                    raise ConnectionError
                reply += piece
        except OSError as exc:
            upstream.close()
            raise Problem(502, UNAVAILABLE) from exc

        client = self.connection
        status = int(reply[9:12])
        self.close_connection = True
        if status != 101:
            with upstream:
                upstream.settimeout(2.0)
                client.sendall(reply)
                _pump(upstream.recv, client.sendall)
            return status
        pair = self._detach(upstream, admin=console, console=console)
        if pair is None:
            upstream.close()
            raise Problem(503, '实时连接数已达上限')
        try:
            client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            client.sendall(reply)
        except OSError:
            self.app.tunnels.close(pair)
            return status

        def one_way(source: socket.socket, sink: socket.socket) -> None:
            _pump(source.recv, sink.sendall)
            _shut(source)
            _shut(sink)

        def run() -> None:
            back = threading.Thread(target=one_way, args=(upstream, client), name='hop-ws-rx', daemon=True)
            back.start()
            one_way(client, upstream)
            back.join(timeout=2.0)
            self.app.tunnels.close(pair)

        threading.Thread(target=run, name='hop-ws-tx', daemon=True).start()
        return status
