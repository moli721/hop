"""A stand-in for the forwarding engine, and Hop running next to it, for the tests that need one."""
from __future__ import annotations

import json
import re
import socketserver
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from hop.forwarding.engine import Engine
from hop.nodes.enrollment import insert_node
from hop.server import HopServer

PASSWORD = 'EngineTest#2026'
# The callers behind these are checked by something other than Hop's admin session.
_PUBLIC = re.compile(r'/healthz|/sub/.*|/api/(agent/(ws|binary)|enroll/(key|realm|report)|telegram/.*)')


@dataclass
class Asked:
    """One request as the engine got it."""
    method: str
    path: str
    query: str
    headers: Any
    raw: bytes
    handler: BaseHTTPRequestHandler

    @property
    def body(self) -> Any:
        return json.loads(self.raw) if self.raw else None


class FakeEngine(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    """Answers on a Unix socket what a test put into `answers` and keeps every request in `asked`.

    An answer is found by 'METHOD /path' and is either something for JSON, (status, something for JSON),
    or a function of the request that returns one of these, or None when it has answered by itself.
    """

    daemon_threads = True

    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix='hop-')
        self.answers: dict[str, Any] = {'GET /healthz': {'ok': True}}
        self.asked: list[Asked] = []
        self.closing = threading.Event()
        path = str(Path(self._tmp.name) / 'engine.sock')
        super().__init__(path, _Handler)
        self.engine = Engine(path)
        threading.Thread(target=self.serve_forever, args=(0.01,), daemon=True).start()

    def otherwise(self, asked: Asked) -> Any:
        """The answer to everything that is not in `answers`."""
        return 404, {'error': f'没有准备 {asked.method} {asked.path}'}

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # a caller that hung up

    def calls(self, *methods: str) -> list[str]:
        """What was asked for so far, in order, as 'METHOD /path?query'."""
        return [f'{a.method} {a.path}{"?" + a.query if a.query else ""}' for a in self.asked
                if a.path != '/healthz' and (not methods or a.method in methods)]

    def last(self, call: str) -> Asked:
        return next(a for a in reversed(self.asked) if f'{a.method} {a.path}' == call)

    def close(self) -> None:
        self.closing.set()
        self.shutdown()
        self.server_close()
        self._tmp.cleanup()

    def events(self, asked: Asked) -> None:
        """Send one event and keep the connection open."""
        asked.handler.send_response(200)
        asked.handler.send_header('Content-Type', 'text/event-stream')
        asked.handler.end_headers()
        asked.handler.wfile.write(b'data: first\n\n')
        self.closing.wait(20)

    def echo(self, asked: Asked) -> None:
        """Accept a WebSocket and send back whatever comes."""
        asked.handler.send_response(101)
        asked.handler.send_header('Upgrade', 'websocket')
        asked.handler.send_header('Connection', 'Upgrade')
        asked.handler.end_headers()
        while chunk := asked.handler.connection.recv(4096):
            asked.handler.connection.sendall(chunk)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server: FakeEngine

    def setup(self) -> None:
        self.client_address = ('engine', 0)  # a Unix socket has no address of the other side
        super().setup()

    def log_message(self, *_args: Any) -> None:
        pass

    def answer(self) -> None:
        path, _, query = self.path.partition('?')
        raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        asked = Asked(self.command, path, query, self.headers, raw, self)
        self.server.asked.append(asked)
        self.close_connection = True
        if not _PUBLIC.fullmatch(path) and not self.headers.get('X-Hop-Actor'):
            answer = 401, {'error': '没有登录'}
        else:
            answer = self.server.answers.get(f'{self.command} {path}', self.server.otherwise)
        if callable(answer):
            answer = answer(asked)
        if answer is None:
            return
        status, payload = answer if isinstance(answer, tuple) else (200, answer)
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        if (applied := self.server.answers.get('X-Hop-Auto-Apply')) and self.command != 'GET':
            self.send_header('X-Hop-Auto-Apply', applied)
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = answer


class HopWithEngine(unittest.TestCase):
    """Hop with its own database, a fake engine and a browser that is signed in."""

    def setUp(self) -> None:
        self.fake = FakeEngine()
        self.addCleanup(self.fake.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = HopServer(('127.0.0.1', 0), Path(tmp.name) / 'hop.sqlite3', auto_seed_cn=False,
                             admin_password=PASSWORD, engine=self.fake.engine)
        self.url = self.app.public_url = f'http://127.0.0.1:{self.app.server_port}'
        self.addCleanup(self.app.server_close)
        threading.Thread(target=self.app.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.app.shutdown)
        self.cookies = CookieJar()
        self.browser = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(self.cookies))
        self.login()

    def login(self) -> None:
        self.request('/api/admin/session', {'username': 'admin', 'password': PASSWORD})

    def request(self, path: str, body: Any = None, status: int = 200, *, method: str | None = None,
                headers: dict[str, str] | None = None) -> Any:
        """The decoded answer; its headers stay in self.headers."""
        sent = {'Origin': self.url, 'Content-Type': 'application/json', **(headers or {})}
        data = None if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
        request = urllib.request.Request(self.url + path, data, {k: v for k, v in sent.items() if v}, method=method)
        try:
            response = self.browser.open(request, timeout=8)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            raw = response.read()
            self.headers = response.headers
            self.assertEqual(response.status, status, (path, raw[:300]))
        try:
            return json.loads(raw)
        except ValueError:
            return raw.decode()

    def cookie(self) -> str:
        return '; '.join(f'{cookie.name}={cookie.value}' for cookie in self.cookies)

    def add_machine(self, name: str = '香港', *, forwarding: bool = True, **columns: Any) -> int:
        """A machine of Hop, with forwarding on unless told otherwise."""
        with self.app.connection() as c:
            nid = insert_node(c, {'name': name})
            if columns.get('ip'):
                c.execute('UPDATE nodes SET public_ipv4=? WHERE id=?', (columns.pop('ip'), nid))
            if forwarding:
                add_forwarding(c, nid, **columns)
        return nid


def add_forwarding(c: Any, nid: int, **columns: Any) -> None:
    row = {
        'id': nid, 'host': '203.0.113.10', 'ssh_port': 22, 'ssh_user': 'root', 'auth_type': 'key',
        'auth_secret': b'sealed', 'port_start': 10000, 'port_end': 20000, 'status': 'online',
        'last_seen': '2026-12-20 03:04:05.6 +0000 UTC', 'created_at': '2026-12-01', 'updated_at': '2026-12-01', **columns,
    }
    c.execute(f'INSERT INTO forwarding_nodes({",".join(row)}) VALUES({",".join("?" * len(row))})', tuple(row.values()))
