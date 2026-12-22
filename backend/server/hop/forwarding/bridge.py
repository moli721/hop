"""Private bridge between Hop and its forwarder. No public serializers depend on this module."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from http.client import HTTPException
from typing import Any, Callable


def parse_time(raw: object) -> dt.datetime | None:
    """Read a time as the forwarding engine writes it; Go's zero time stands for "never"."""
    if not isinstance(raw, str) or raw.startswith('0001-'):
        return None
    try:
        at = dt.datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=dt.timezone.utc)


class ForwarderBridgeError(Exception):
    """A transport failure or an explicit rejection by the forwarding engine."""

    def __init__(self, status: int, message: str, code: str = '') -> None:
        """Keep the HTTP status and structured deletion reason for the caller."""
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward signed requests to a redirect target."""

    def redirect_request(self, req: urllib.request.Request, fp: object, code: int,
                         msg: str, headers: object, newurl: str) -> None:
        """Surface redirects as HTTP errors."""
        return None


class ForwarderBridgeClient:
    """Sign the exact request bytes and URI consumed by internal_bridge.go."""

    def __init__(self, base_url: str | None = None, secret: str | None = None,
                 public_url: str | None = None) -> None:
        """Allow explicit overrides, including an intentionally empty secret."""
        self.base_url = (os.environ.get('HOP_FORWARDER_BRIDGE_URL', 'http://127.0.0.1:7800')
                         if base_url is None else base_url).rstrip('/')
        self.secret = os.environ.get('HOP_FORWARDER_BRIDGE_SECRET', '') if secret is None else secret
        self.public_url = (os.environ.get('HOP_FORWARDER_PUBLIC_URL', '')
                           if public_url is None else public_url).rstrip('/')
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        self._lock = threading.Lock()
        self._cache: tuple[float, dict] | None = None
        self.on_session_revoked: Callable[[str], None] = lambda token: None

    @property
    def enabled(self) -> bool:
        """Only a configured shared secret activates integration."""
        return bool(self.secret.strip())

    @property
    def address(self) -> tuple[str, int]:
        """Where the forwarding engine listens."""
        parsed = urllib.parse.urlsplit(self.base_url)
        return parsed.hostname or '127.0.0.1', parsed.port or 7800

    def _send(self, method: str, path: str, payload: dict | None = None, *,
              signed: bool = True, session_token: str = '', timeout: float = 3.0) -> Any:
        """Send one request, translating failures into a stable error type."""
        try:
            body = (None if payload is None else
                    json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
            req = urllib.request.Request(self.base_url + path, data=body, method=method)
            if body is not None:
                req.add_header('Content-Type', 'application/json')
            if session_token:
                req.add_header('Cookie', f'hop_forwarder_session={session_token}')
            if signed:
                ts = str(int(time.time()))
                canonical = f'{ts}\n{method}\n{req.selector}\n{hashlib.sha256(body or b"").hexdigest()}'
                sig = hmac.new(self.secret.encode('utf-8'), canonical.encode('utf-8'), hashlib.sha256)
                req.add_header('X-Hop-Bridge-Ts', ts)
                req.add_header('X-Hop-Bridge-Sig', sig.hexdigest())
            try:
                with self._opener.open(req, timeout=timeout) as response:
                    return json.load(response)
            except urllib.error.HTTPError as exc:
                with exc:
                    try:
                        error = json.load(exc)
                    except ValueError:
                        error = {}
                if not isinstance(error, dict):
                    error = {}
                raise ForwarderBridgeError(exc.code, str(error.get('error') or exc.reason),
                                           str(error.get('code') or '')) from exc
        except (OSError, HTTPException, ValueError, RecursionError) as exc:
            raise ForwarderBridgeError(502, f'转发服务暂不可用：{exc}') from exc

    def _request(self, method: str, path: str, payload: dict | None = None, *,
                 timeout: float = 3.0, answer: type = dict) -> Any:
        """Call one endpoint that only Hop may use."""
        if not self.enabled:
            raise ForwarderBridgeError(400, '转发服务桥接未启用')
        result = self._send(method, '/api/internal' + path, payload, timeout=timeout)
        if not isinstance(result, answer):
            raise ForwarderBridgeError(502, '转发服务响应格式错误')
        return result

    def _setup_needed(self) -> bool:
        return bool(self._send('GET', '/api/setup/status', signed=False, timeout=2.5).get('setup_needed'))

    def ensure_initialized(self, username: str = 'admin', password: str | None = None) -> bool:
        """Provision the initial forwarder operator account when its database is still empty."""
        if not self.enabled:
            return False
        if not self._setup_needed():
            return True
        uname = (username or '').strip()
        if len(uname) < 3:
            uname = 'admin'
        candidates = [secrets.token_urlsafe(18)]
        if password and len(password) >= 12 and password != uname:
            candidates.insert(0, password)
        for candidate in candidates:
            try:
                self._send('POST', '/api/setup', {'username': uname, 'password': candidate},
                           signed=False, timeout=5.0)
            except ForwarderBridgeError as exc:
                if exc.status != 409:
                    continue
            return True
        return False

    def sync_password(self, username: str, current_password: str, next_password: str,
                      *, session_token: str = '') -> bool:
        """Best-effort synchronize Web SSH unlock password when changed in Hop console."""
        if not self.enabled or len(next_password) < 12:
            return False
        try:
            if self._setup_needed():
                return self.ensure_initialized(username, next_password)
            token = session_token or self.issue_sso(
                fallback_username=username, fallback_password=next_password).get('token')
            self._send('POST', '/api/password', {'current': current_password, 'next': next_password},
                       signed=False, session_token=token, timeout=4.0)
            return True
        except ForwarderBridgeError:
            return False

    def issue_sso(self, *, fallback_username: str = 'admin',
                  fallback_password: str | None = None) -> dict:
        """Issue a panel session, auto-initializing a fresh empty forwarder DB if needed."""
        try:
            return self._request('POST', '/sso/issue')
        except ForwarderBridgeError as exc:
            if exc.status == 404 and self.ensure_initialized(fallback_username, fallback_password):
                return self._request('POST', '/sso/issue')
            raise

    def revoke_sso(self, token: str) -> None:
        """Revoke the panel session presented by the browser."""
        self.on_session_revoked(token)
        self._request('POST', '/sso/revoke', {'token': token})

    def list_nodes(self, force_refresh: bool = False) -> dict:
        """Cache valid snapshots for two seconds. Never prune links on a failed fetch."""
        with self._lock:
            if not force_refresh and self._cache and time.monotonic() < self._cache[0]:
                return self._cache[1]
            try:
                data = self._request('GET', '/nodes')
                nodes = data.get('nodes')
                if not isinstance(nodes, list) or any(
                    not isinstance(n, dict) or type(n.get('id')) is not int or n['id'] <= 0
                    or not isinstance(n.get('name'), str) for n in nodes
                ):
                    raise ForwarderBridgeError(502, '转发服务机器列表格式错误')
                result = {'online': True, 'nodes': nodes,
                          'public_url': self.public_url or data.get('public_url', '')}
            except ForwarderBridgeError as exc:
                self._cache = None
                return {'online': False, 'public_url': self.public_url, 'nodes': [], 'error': str(exc)}
            self._cache = (time.monotonic() + 2.0, result)
            return result

    def invalidate_cache(self) -> None:
        """Discard any snapshot taken before a mutation."""
        with self._lock:
            self._cache = None

    def _mutate(self, method: str, path: str, payload: dict | None = None,
                *, timeout: float = 3.0) -> dict:
        """Invalidate the list even when a mutation's acknowledgement is lost."""
        try:
            return self._request(method, path, payload, timeout=timeout)
        finally:
            self.invalidate_cache()

    def _with_origin(self, payload: dict) -> dict:
        return {'base_url': self.public_url, **payload} if self.public_url else payload

    def create_enroll_ticket(self, payload: dict) -> dict:
        """Issue a one-time command with the operator-configured external origin."""
        return self._mutate('POST', '/enroll/ticket', self._with_origin(payload), timeout=5.0)

    def create_auto_enroll_ticket(self, payload: dict) -> dict:
        return self.create_enroll_ticket({'auto_detect': True, **payload})

    def update_enroll_ticket(self, forwarder_token: str, payload: dict) -> dict:
        path = '/enroll/ticket/' + urllib.parse.quote(forwarder_token, safe='')
        return self._mutate('PUT', path, self._with_origin(payload), timeout=5.0)

    def get_enroll_ticket(self, forwarder_token: str) -> dict:
        path = '/enroll/ticket/' + urllib.parse.quote(forwarder_token, safe='')
        return self._request('GET', path)

    def create_node_ssh(self, payload: dict) -> dict:
        return self._mutate('POST', '/nodes', self._with_origin(payload), timeout=110.0)

    def update_node(self, forwarder_node_id: int, payload: dict) -> dict:
        return self._mutate('PUT', f'/nodes/{forwarder_node_id}', payload, timeout=10.0)

    def probe_node(self, forwarder_node_id: int) -> dict:
        return self._mutate('POST', f'/nodes/{forwarder_node_id}/probe', timeout=45.0)

    def install_realm(self, forwarder_node_id: int) -> dict:
        return self._mutate('POST', f'/nodes/{forwarder_node_id}/install-realm', timeout=45.0)

    def get_alerts(self) -> dict:
        return self._request('GET', '/alerts')

    def save_alerts(self, settings: dict) -> dict:
        return self._mutate('PUT', '/alerts', settings)

    def test_alert(self) -> dict:
        return self._mutate('POST', '/alerts/test', timeout=15.0)

    def sync_telegram(self, bot_token: str, chat_id: int) -> dict:
        return self._mutate('POST', '/alerts/sync-telegram',
                            {'bot_token': bot_token, 'chat_id': chat_id}, timeout=15.0)

    def list_audit(self, limit: int = 200) -> list[dict]:
        rows = self._request('GET', f'/audit?limit={limit}', answer=list)
        if any(not isinstance(row, dict) for row in rows):
            raise ForwarderBridgeError(502, '转发服务响应格式错误')
        return rows

    def create_reenroll_ticket(self, forwarder_node_id: int) -> dict:
        """Issue a replacement command for an existing machine."""
        return self._mutate('POST', f'/nodes/{forwarder_node_id}/reenroll', timeout=5.0)

    def install_agent(self, forwarder_node_id: int) -> dict:
        """Request the forwarding audit agent from forwarder."""
        return self._mutate('POST', f'/nodes/{forwarder_node_id}/install-agent', timeout=25.0)

    def rename_node(self, forwarder_node_id: int, name: str) -> dict:
        """Synchronize a linked machine's display name."""
        return self._mutate('POST', f'/nodes/{forwarder_node_id}/rename', {'name': name})

    def reorder_nodes(self, forwarder_ids: list[int]) -> dict:
        """Let forwarder append any unlinked machines in their existing order."""
        return self._mutate('PUT', '/nodes/order', {'ids': forwarder_ids})

    def delete_node(self, forwarder_node_id: int, *, force: bool = False,
                    auto_force_unreachable: bool = True) -> dict:
        """Include both deletion flags in the signed request URI."""
        query = f'force={int(force)}&auto_force_unreachable={int(auto_force_unreachable)}'
        return self._mutate('DELETE', f'/nodes/{forwarder_node_id}?{query}', timeout=25.0)


FORWARDER_LINK_SCHEMA = """
CREATE TABLE IF NOT EXISTS forwarder_node_links (
    monitor_node_id INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
    forwarder_node_id INTEGER NOT NULL UNIQUE,
    sync_name INTEGER NOT NULL DEFAULT 1,
    linked_at INTEGER NOT NULL
)
"""


def ensure_forwarder_bridge_schema(conn: sqlite3.Connection) -> None:
    """Keep manual unlinks from being undone by the next automatic refresh."""
    conn.execute(FORWARDER_LINK_SCHEMA)
    conn.execute('''CREATE TABLE IF NOT EXISTS forwarder_manual_unlinks (
        monitor_node_id INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
        forwarder_node_id INTEGER NOT NULL
    )''')
    conn.execute('''CREATE TABLE IF NOT EXISTS forwarder_pending_tickets (
        ticket_key TEXT PRIMARY KEY,
        forwarder_token TEXT NOT NULL,
        monitor_node_id INTEGER REFERENCES nodes(id) ON DELETE CASCADE,
        created_at INTEGER NOT NULL
    )''')
    # The SSH response and the probe callback may arrive in either order.
    conn.execute('''CREATE TABLE IF NOT EXISTS forwarder_ssh_deployments (
        ticket_key TEXT PRIMARY KEY,
        monitor_node_id INTEGER UNIQUE REFERENCES nodes(id) ON DELETE CASCADE,
        forwarder_node_id INTEGER UNIQUE,
        created_at INTEGER NOT NULL
    )''')


def _addresses(node: dict) -> set[str]:
    """Normalize literal addresses only, without DNS or fuzzy host matching."""
    values = [node.get(k) for k in ('public_ipv4', 'public_ipv6', 'host', 'ipv6_address', 'ipv6_entry')]
    if node.get('geo_json'):
        try:
            geo = json.loads(node['geo_json'])
        except (ValueError, TypeError):
            geo = None
        if isinstance(geo, dict):
            values.append(geo.get('ip'))
    ips = set()
    for value in values:
        if isinstance(value, str) and value:
            try:
                ips.add(str(ipaddress.ip_address(value.strip())))
            except ValueError:
                continue
    return ips


def _unique_keys(nodes: dict[int, dict], by_ip: bool) -> dict[str, int]:
    """Index values that identify exactly one currently unlinked node."""
    owners: dict[str, list[int]] = defaultdict(list)
    for node_id, node in nodes.items():
        keys = _addresses(node) if by_ip else {node['name'].strip().lower()}
        for key in keys:
            if key:
                owners[key].append(node_id)
    return {key: ids[0] for key, ids in owners.items() if len(ids) == 1}


def reconcile_forwarder_links(conn: sqlite3.Connection, forwarder_nodes: list[dict], *,
                         explicit_pairs: list[tuple[int, int]] | None = None,
                         online: bool = True) -> dict[int, int]:
    """Reconcile one authoritative snapshot inside the caller's transaction."""
    links = dict(conn.execute('SELECT monitor_node_id, forwarder_node_id FROM forwarder_node_links'))
    if not online:
        return links
    fields = ('id', 'name', 'public_ipv4', 'public_ipv6', 'geo_json')
    monitors = {row[0]: dict(zip(fields, row)) for row in conn.execute(
        'SELECT id, name, public_ipv4, public_ipv6, geo_json FROM nodes')}
    forwarders = {node['id']: node for node in forwarder_nodes}
    pairs = explicit_pairs or []
    if any(pid not in monitors or fid not in forwarders for pid, fid in pairs):
        raise ValueError('指定的探针或转发机器不存在')
    if len(dict(pairs)) != len(pairs) or len({fid for _, fid in pairs}) != len(pairs):
        raise ValueError('每台机器只能绑定一次')
    for pid, fid in links.items():
        if pid not in monitors or fid not in forwarders:
            conn.execute('DELETE FROM forwarder_node_links WHERE monitor_node_id=?', (pid,))
    now = int(time.time())
    for pid, fid in pairs:
        conn.execute('DELETE FROM forwarder_pending_tickets WHERE monitor_node_id=?', (pid,))
        conn.execute('DELETE FROM forwarder_manual_unlinks WHERE monitor_node_id=?', (pid,))
        conn.execute('INSERT OR REPLACE INTO forwarder_node_links(monitor_node_id,forwarder_node_id,linked_at) '
                     'VALUES (?,?,?)', (pid, fid, now))
    links = dict(conn.execute('SELECT monitor_node_id, forwarder_node_id FROM forwarder_node_links'))
    for pid, fid in links.items():
        monitors.pop(pid)
        forwarders.pop(fid)
    # Do not bind a waiting machine to an unrelated peer behind the same NAT.
    for (pid,) in conn.execute('SELECT monitor_node_id FROM forwarder_pending_tickets '
                               'UNION ALL SELECT monitor_node_id FROM forwarder_ssh_deployments'):
        monitors.pop(pid, None)
    for (fid,) in conn.execute('SELECT forwarder_node_id FROM forwarder_ssh_deployments'):
        forwarders.pop(fid, None)
    excluded = dict(conn.execute('SELECT monitor_node_id,forwarder_node_id FROM forwarder_manual_unlinks'))
    for by_ip in (True, False):
        left, right = _unique_keys(monitors, by_ip), _unique_keys(forwarders, by_ip)
        # Two different unique IPs can still point to conflicting dual-stack machines.
        candidates: dict[int, set[int]] = defaultdict(set)
        reverse: dict[int, set[int]] = defaultdict(set)
        for key in left.keys() & right.keys():
            pid, fid = left[key], right[key]
            candidates[pid].add(fid)
            reverse[fid].add(pid)
        for pid, ids in candidates.items():
            if len(ids) != 1:
                continue
            fid = next(iter(ids))
            if len(reverse[fid]) != 1 or excluded.get(pid) == fid:
                continue
            conn.execute('INSERT INTO forwarder_node_links(monitor_node_id,forwarder_node_id,linked_at) '
                         'VALUES (?,?,?)', (pid, fid, now))
            links[pid] = fid
            monitors.pop(pid)
            forwarders.pop(fid)
    return links


def build_unified_install_command(forwarder_cmd: str, monitor_cmd: str) -> str:
    """Start Hop only after the forwarding installer reports success."""
    return f'{forwarder_cmd.strip()} && {monitor_cmd.strip()}'


def delete_linked_forwarder_node(server: Any, nid: int, *, force: bool) -> None:
    """Take a machine off the forwarding service before Hop forgets it.

    Hold the link lock meanwhile, never the heartbeat or SQLite writer lock.
    """
    with server.connection() as c:
        link = c.execute('SELECT forwarder_node_id FROM forwarder_node_links JOIN nodes ON id=monitor_node_id '
                         'WHERE monitor_node_id=?', (nid,)).fetchone()
    if link is None:
        return
    server.forwarder_orchestrator.wait_for_nodes(frozenset({link[0]}), timeout=35.0)
    try:
        result = server.forwarder_bridge.delete_node(link[0], force=force, auto_force_unreachable=True)
    except ForwarderBridgeError as exc:
        if exc.status == 404 and exc.code == 'node_not_found':
            return
        if exc.status == 409:
            raise ForwarderBridgeError(
                409, f'该机器在转发服务中仍挂载着链路或订阅，请先解除后再删除：{exc.message}', 'node_in_use') from exc
        raise
    if result.get('ok') is not True:
        raise ForwarderBridgeError(502, '转发服务未确认删除，已保留本地机器', 'forwarder_delete_failed')
