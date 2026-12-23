"""The forwarding engine (backend/forwarder): keeps it running next to Hop and talks to it over a Unix socket."""
from __future__ import annotations

import http.client
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any

MAX_SOCKET_PATH = 100  # macOS allows 104 bytes, Linux 108
LONGEST_RESTART_WAIT = 60.0
UNAVAILABLE = '转发服务暂时连不上，请稍后再试'


class EngineError(Exception):
    """The engine refused a request (its own status) or could not be reached (502)."""

    def __init__(self, status: int, message: str, code: str = '') -> None:
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float) -> None:
        super().__init__('localhost', timeout=timeout)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


class Engine:
    """Without a socket path, forwarding is switched off; without a command, somebody else runs the engine."""

    def __init__(self, socket_path: str = '', command: tuple[str, ...] = (),
                 scratch: tempfile.TemporaryDirectory | None = None) -> None:
        self.socket_path = socket_path
        self.command = command
        self._scratch = scratch  # goes away together with this object
        self._stop = Event()
        self._lock = Lock()
        self._process: subprocess.Popen | None = None
        self._thread: Thread | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.socket_path)

    # The process

    def start(self) -> None:
        if self.command and self._thread is None:
            self._thread = Thread(target=self._keep_running, name='hop-engine', daemon=True)
            self._thread.start()

    def _keep_running(self) -> None:
        wait = 1.0
        while True:
            started = time.monotonic()
            with self._lock:
                if self._stop.is_set():
                    return
                try:
                    # The engine ends when this pipe closes, so it never outlives Hop.
                    self._process = subprocess.Popen(self.command, stdin=subprocess.PIPE, start_new_session=True)
                except OSError as exc:
                    self._process, status = None, exc
            if self._process:
                with self._process as process:
                    status = process.wait()
            if self._stop.is_set():
                return
            wait = 1.0 if time.monotonic() - started > LONGEST_RESTART_WAIT else wait
            logging.error('The forwarding engine ended (%s), starting it again in %d s', status, wait)
            if self._stop.wait(wait):
                return
            wait = min(wait * 2, LONGEST_RESTART_WAIT)

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            process = self._process
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
        if self._thread:
            self._thread.join(timeout=2)

    def online(self) -> bool:
        if not self.enabled:
            return False
        try:
            self._ask('GET', '/healthz', None, {}, 1.0)
        except EngineError:
            return False
        return True

    # Requests

    def connect(self, timeout: float) -> socket.socket:
        """A bare connection, for requests that are passed on word for word."""
        connection = _UnixConnection(self.socket_path, timeout)
        connection.connect()
        return connection.sock

    def open(self, method: str, target: str, headers: list[tuple[str, bytes]], body: bytes = b'', *,
             timeout: float) -> tuple[socket.socket, http.client.HTTPResponse]:
        """Send a request and wait until the engine starts to answer. The caller closes both."""
        connection = _UnixConnection(self.socket_path, timeout)
        try:
            connection.putrequest(method, target, skip_host=True, skip_accept_encoding=True)
            for name, value in headers:
                connection.putheader(name, value)
            if body or method in ('POST', 'PUT', 'PATCH'):
                connection.putheader('Content-Length', str(len(body)))
            connection.endheaders(body or None)
            return connection.sock, connection.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            connection.close()
            raise EngineError(502, UNAVAILABLE) from exc

    def call(self, method: str, path: str, payload: dict | None = None, *, actor: str,
             ip: str = '', timeout: float = 10.0) -> Any:
        """Ask one of the engine's admin addresses on behalf of `actor`; returns the decoded answer."""
        return self.ask(method, path, payload, actor=actor, ip=ip, timeout=timeout)[0]

    def ask(self, method: str, path: str, payload: dict | None = None, *, actor: str,
            ip: str = '', timeout: float = 10.0) -> tuple[Any, http.client.HTTPResponse]:
        """The same, with the response for its status and headers."""
        return self._ask(method, '/api' + path, payload, {'X-Hop-Actor': actor, 'X-Real-IP': ip}, timeout)

    def _ask(self, method: str, target: str, payload: dict | None, headers: dict[str, str],
             timeout: float) -> tuple[Any, http.client.HTTPResponse]:
        sent = [('Host', b'localhost'), *((name, header_value(value)) for name, value in headers.items() if value)]
        body = b''
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()
            sent.append(('Content-Type', b'application/json'))
        sock, response = self.open(method, target, sent, body, timeout=timeout)
        with sock, response:
            try:
                raw = response.read()
            except (OSError, http.client.HTTPException) as exc:
                raise EngineError(502, UNAVAILABLE) from exc
        try:
            answer = json.loads(raw) if raw else None
        except ValueError:
            answer = None
        if response.status >= 400:
            error = answer if isinstance(answer, dict) else {}
            raise EngineError(response.status, hide_bot_tokens(str(error.get('error') or response.reason)),
                              str(error.get('code') or ''))
        return answer, response


def header_value(text: str) -> bytes:
    return re.sub(r'[\x00-\x1f\x7f]', ' ', text).encode()


def hide_bot_tokens(text: str) -> str:
    """Telegram's address carries the bot's token, and errors quote the address."""
    return re.sub(r'[0-9]{5,16}:[A-Za-z0-9_-]{20,80}', '[已隐藏]', text)


def engine_from_environment(db: Path, public_url: str) -> Engine:
    """The engine as the environment describes it; switched off when it is not wanted or not installed."""
    if os.environ.get('HOP_ENABLE_FORWARDER', '').strip().lower() in ('0', 'false', 'no', 'off'):
        return Engine()
    program = shutil.which(os.environ.get('HOP_FORWARDER_BIN', '').strip() or 'hop-forwarder')
    if not program:
        logging.warning('hop-forwarder is not installed: port forwarding and proxy nodes are switched off')
        return Engine()
    db = db.resolve()
    data = forwarding_data_dir(db)
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    socket_path, scratch = str(data / 'engine.sock'), None
    if len(os.fsencode(socket_path)) > MAX_SOCKET_PATH:
        scratch = tempfile.TemporaryDirectory(prefix='hop-')
        socket_path = os.path.join(scratch.name, 'engine.sock')
    return Engine(socket_path, (
        program, '--socket', socket_path, '--db', str(db), '--data', str(data), '--public-url', public_url), scratch)


def forwarding_data_dir(db: Path) -> Path:
    override = os.environ.get('HOP_FORWARDER_DATA_DIR', '').strip()
    return Path(override).resolve() if override else db.parent / 'forwarder'
