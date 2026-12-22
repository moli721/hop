"""Live updates pushed to open pages."""
from __future__ import annotations

import json
import logging
import select
import time
from collections import deque
from threading import Event, Lock, Thread

from hop.errors import Problem


MAX_SSE_CLIENTS = 64


def _sse_frame(event: str, payload: dict) -> bytes:
    data = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    return f'event: {event}\ndata: {data}\n\n'.encode()


class SseBroadcaster:
    """One socket owner for both channels. HTTP workers only send the initial snapshot."""

    def __init__(self, server):
        self.server = server
        self._clients = {}
        self._lock = Lock()
        self._wake = Event()
        self._stopping = False
        self._dirty = set()
        self._events = deque()
        self._thread = Thread(target=self._run, name='hop-sse', daemon=True)
        self._thread.start()

    def attach(self, handler, channel):
        sock = handler.connection
        session = handler.session_hash() if channel == 'admin' and not handler.headers.get('Authorization') else None
        with self._lock:
            if self._stopping or len(self._clients) >= MAX_SSE_CLIENTS:
                raise Problem(503, '实时连接数已达上限')
            # Reserve capacity before writing headers. Queue updates during the snapshot.
            client = {'channel': channel, 'session': session, 'ready': False, 'queue': deque()}
            self._clients[sock] = client
        try:
            sock.settimeout(3.0)
            event = 'live' if channel == 'public' else 'admin_live'
            initial = _sse_frame(event, self.server.live_payload(channel))
            handler.close_connection = True
            handler.send_response(200)
            handler.send_header('Content-Type', 'text/event-stream; charset=utf-8')
            handler.send_header('Cache-Control', 'no-cache, no-transform')
            handler.send_header('X-Accel-Buffering', 'no')
            handler.send_header('Connection', 'close')
            handler.end_headers()
            handler.wfile.write(b'retry: 2000\n' + initial)
            handler.wfile.flush()
            handler._sse_detached = True
            with self._lock:
                client['ready'] = True
            self._wake.set()
        finally:
            if not getattr(handler, '_sse_detached', False):
                with self._lock:
                    self._clients.pop(sock, None)

    def notify(self, published):
        with self._lock:
            if not self._clients or ('admin' in self._dirty and (not published or 'public' in self._dirty)):
                return
            self._dirty.add('admin')
            if published:
                self._dirty.add('public')
        self._wake.set()

    def emit(self, channel, event, payload):
        with self._lock:
            if not self._clients:
                return
            self._events.append((channel, _sse_frame(event, payload)))
        self._wake.set()

    def _drop(self, sock):
        with self._lock:
            client = self._clients.pop(sock, None)
        if client is not None:
            self.server.shutdown_request(sock)

    def stop(self):
        with self._lock:
            self._stopping = True
            sockets = list(self._clients)
        self._wake.set()
        for sock in sockets:
            self._drop(sock)
        self._thread.join(timeout=4)

    def _dispatch(self, clients, frames):
        valid = set()
        if frames and any(cl['session'] for cl in clients.values()):
            with self.server.connection() as c:
                valid = {r[0] for r in c.execute('SELECT hash FROM admin_sessions WHERE expires>?', (int(time.time()),))}
        for sock, client in clients.items():
            if frames and client['session'] and client['session'] not in valid:
                self._drop(sock)
                continue
            queue = client['queue']
            queue.extend(data for channel, data in frames if channel in (None, client['channel']))
            if not client['ready']:
                continue
            try:
                while queue:
                    # A full send buffer should delay only this client, never the next one.
                    if not select.select([], [sock], [], 0)[1]:
                        if time.monotonic() - client.setdefault('blocked_at', time.monotonic()) >= 3:
                            raise TimeoutError('SSE client backlog')
                        break
                    client.pop('blocked_at', None)
                    data = memoryview(queue[0])
                    if len(data) <= 4096:
                        sock.sendall(data)
                        queue.popleft()
                    else:
                        sent = sock.send(data[:16384])
                        if not sent:
                            raise ConnectionError('SSE client disconnected')
                        if sent == len(data):
                            queue.popleft()
                        else:
                            queue[0] = data[sent:]
            except (OSError, ValueError):
                self._drop(sock)

    def _run(self):
        next_live = 0.0
        next_ping = time.monotonic() + 15
        while True:
            self._wake.clear()
            now = time.monotonic()
            with self._lock:
                if self._stopping:
                    return
                clients = dict(self._clients)
                frames, self._events = self._events, deque()
                due = set()
                if self._dirty and now >= next_live:
                    due, self._dirty = self._dirty, set()
                    next_live = now + 1
            try:
                if now >= next_ping:
                    frames.append((None, b': ping\n\n'))
                    next_ping = now + 15
                if frames or any(cl['queue'] for cl in clients.values()):
                    self._dispatch(clients, frames)
                for channel in due:
                    if any(cl['channel'] == channel for cl in clients.values()):
                        event = 'live' if channel == 'public' else 'admin_live'
                        frame = _sse_frame(event, self.server.live_payload(channel))
                        self._dispatch(clients, [(channel, frame)])
            except Exception:
                logging.exception('SSE broadcast failed')
            with self._lock:
                deadline = min(next_ping, next_live) if self._dirty else next_ping
            if any(cl['ready'] and cl['queue'] for cl in clients.values()):
                deadline = min(deadline, time.monotonic() + 0.02)
            self._wake.wait(max(0.0, deadline - time.monotonic()))
