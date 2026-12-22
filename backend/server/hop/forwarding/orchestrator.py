"""Per-node FIFO route orchestrator for instant async deletion and save-auto-apply."""
from __future__ import annotations

import datetime
import hashlib
import http.client
import json
import logging
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit

RESERVATION_WAIT_TIMEOUT = 45.0
SESSION_CACHE_TTL = 5.0
STALE_SAMPLE_SECONDS = 50.0


def _upstream_host_port(base_url: str) -> tuple[str, int]:
    """Extract loopback host and port from the configured forwarder bridge URL."""
    parsed = urlsplit(base_url)
    host = parsed.hostname or '127.0.0.1'
    port = parsed.port or (443 if parsed.scheme == 'https' else 7800)
    return host, port


def extract_route_nodes(route: dict[str, Any] | None) -> frozenset[int]:
    """Return the unique set of positive node IDs visited by a route object."""
    if not isinstance(route, dict):
        return frozenset()
    hops = route.get('hops')
    if not isinstance(hops, list):
        return frozenset()
    out: set[int] = set()
    for hop in hops:
        if isinstance(hop, dict):
            nid = hop.get('node_id')
            if type(nid) is int and nid > 0:
                out.add(nid)
    return frozenset(out)


def extract_input_nodes(payload: dict[str, Any] | None) -> frozenset[int]:
    """Return the unique set of positive node IDs requested in a RouteInput body."""
    if not isinstance(payload, dict):
        return frozenset()
    raw = payload.get('node_ids')
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(nid for nid in raw if type(nid) is int and nid > 0)


def extract_name_key(payload: dict[str, Any] | None) -> tuple[bool, str] | None:
    """Build the (listen_ipv6, trimmed_name) uniqueness key used by SQLite routes."""
    if not isinstance(payload, dict):
        return None
    name = str(payload.get('name') or '').strip()
    if not name:
        return None
    return (bool(payload.get('listen_ipv6', False)), name)


def is_deployable_changed(old_route: dict[str, Any], new_route: dict[str, Any]) -> bool:
    """Return True when forwarding topology, ports, protocol, or family changed."""
    if str(old_route.get('target') or '') != str(new_route.get('target') or ''):
        return True
    if str(old_route.get('protocol') or '') != str(new_route.get('protocol') or ''):
        return True
    if bool(old_route.get('listen_ipv6', False)) != bool(new_route.get('listen_ipv6', False)):
        return True
    old_hops = [
        (h.get('node_id'), h.get('relay_port'))
        for h in (old_route.get('hops') or ())
        if isinstance(h, dict)
    ]
    new_hops = [
        (h.get('node_id'), h.get('relay_port'))
        for h in (new_route.get('hops') or ())
        if isinstance(h, dict)
    ]
    return old_hops != new_hops


def _parse_iso_age_seconds(raw_ts: Any) -> float | None:
    """Return elapsed seconds since an RFC3339/ISO8601 timestamp, or None if invalid."""
    if not isinstance(raw_ts, str) or not raw_ts.strip():
        return None
    txt = raw_ts.strip()
    if txt.endswith('Z'):
        txt = txt[:-1] + '+00:00'
    try:
        dt = datetime.datetime.fromisoformat(txt)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return max(0.0, time.time() - dt.timestamp())


def is_old_route_unhealthy(old_route: dict[str, Any]) -> bool:
    """Check authoritative pre-update hops (from store.loadHops) for down/unknown/stale state."""
    hops = old_route.get('hops')
    if not isinstance(hops, list) or not hops:
        return True
    for hop in hops:
        if not isinstance(hop, dict):
            return True
        if hop.get('running') is not True:
            return True
        age = _parse_iso_age_seconds(hop.get('checked_at'))
        if age is None or age > STALE_SAMPLE_SECONDS:
            return True
    return False


def summarize_apply_errors(result: dict[str, Any] | None, fallback: str = '') -> str:
    """Format per-hop errors from an ApplyResult payload into a concise summary."""
    if isinstance(result, dict):
        hops = result.get('hops')
        if isinstance(hops, list):
            parts: list[str] = []
            for hop in hops:
                if not isinstance(hop, dict):
                    continue
                err = str(hop.get('error') or '').strip()
                if not err or err == 'upstream hop failed':
                    continue
                node_name = str(hop.get('node_name') or f"跳#{hop.get('hop_order', '?')}").strip()
                parts.append(f'{node_name}: {err}')
            if parts:
                return '；'.join(parts)
        top_err = str(result.get('error') or '').strip()
        if top_err:
            return top_err
    return fallback.strip() or '远端节点下发未成功'


@dataclass(frozen=True)
class TombstoneEntry:
    """In-memory tombstone keeping an asynchronously deleting route invisible."""

    route_id: int
    route_name: str
    name_key: tuple[bool, str] | None
    node_ids: frozenset[int]
    created_at: float


@dataclass
class _ReservationTicket:
    """A FIFO scheduling reservation over a set of forwarder node IDs."""

    node_ids: frozenset[int]
    all_nodes: bool = False
    name_key: tuple[bool, str] | None = None
    acquired: bool = False
    cancelled: bool = False


@dataclass
class _PendingApply:
    """Coalesced pending auto-apply slot for a single route."""

    route_id: int
    route_name: str
    node_ids: frozenset[int]
    gen: int
    session_token: str
    ticket: _ReservationTicket


@dataclass
class _RunningApply:
    """State of an actively executing ApplyRoute call for deduplicating manual apply."""

    route_id: int
    gen: int
    done: threading.Event = field(default_factory=threading.Event)
    status: int = 502
    payload: dict[str, Any] = field(default_factory=dict)


class ReservationTimeoutError(TimeoutError):
    """Raised when waiting for conflicting node operations exceeds the safety budget."""


class ForwarderRouteOrchestrator:
    """Coordinate non-blocking route deletion, save-auto-apply, and per-node serialization."""

    def __init__(
        self,
        forwarder_bridge: Any,
        *,
        audit_callback: Callable[[str, str, str], None] | None = None,
    ) -> None:
        """Bind orchestrator state to a ForwarderBridgeClient instance."""
        self._bridge = forwarder_bridge
        self._audit_cb = audit_callback
        self._sched_lock = threading.Lock()
        self._cond = threading.Condition(self._sched_lock)
        self._stopping = False

        self._busy_nodes: set[int] = set()
        self._global_busy = False
        self._wait_queue: deque[_ReservationTicket] = deque()

        self._deleting_routes: dict[int, TombstoneEntry] = {}
        self._syncing_routes: set[int] = set()
        self._desired_gen: dict[int, int] = {}
        self._pending_applies: dict[int, _PendingApply] = {}
        self._running_applies: dict[int, _RunningApply] = {}
        self._route_errors: dict[int, str] = {}

        self._event_seq = 0
        self._events: deque[dict[str, Any]] = deque(maxlen=256)

        self._workers_lock = threading.Lock()
        self._workers: set[threading.Thread] = set()

        self._session_lock = threading.Lock()
        self._valid_sessions: dict[str, float] = {}

    def stop(self) -> None:
        """Wake all waiting reservations and join background workers cleanly."""
        with self._sched_lock:
            self._stopping = True
            for ticket in self._wait_queue:
                ticket.cancelled = True
            self._wait_queue.clear()
            self._pending_applies.clear()
            self._syncing_routes.clear()
            self._cond.notify_all()
        with self._workers_lock:
            workers = list(self._workers)
        for worker in workers:
            worker.join(timeout=1.5)

    def invalidate_session(self, token: str) -> None:
        """Immediately evict a revoked hop_forwarder_session token from the short auth cache."""
        if not token:
            return
        digest = hashlib.sha256(token.encode('utf-8')).hexdigest()
        with self._session_lock:
            self._valid_sessions.pop(digest, None)

    def verify_forwarder_session(self, token: str) -> bool:
        """Validate a hop_forwarder_session token against a 5s cache or loopback GET /api/me."""
        if not token or len(token) > 256:
            return False
        digest = hashlib.sha256(token.encode('utf-8')).hexdigest()
        now = time.monotonic()
        with self._session_lock:
            exp = self._valid_sessions.get(digest)
            if exp is not None:
                if now < exp:
                    return True
                self._valid_sessions.pop(digest, None)

        status, _ = self.loopback_json('GET', '/api/me', session_token=token, timeout=3.0)
        if status == 200:
            with self._session_lock:
                if len(self._valid_sessions) > 256:
                    self._valid_sessions.clear()
                self._valid_sessions[digest] = time.monotonic() + SESSION_CACHE_TTL
            return True
        return False

    def loopback_json(
        self,
        method: str,
        path: str,
        payload: Any = None,
        *,
        session_token: str = '',
        extra_headers: dict[str, str] | None = None,
        timeout: float = 10.0,
    ) -> tuple[int, Any]:
        """Perform one HTTP JSON call directly against the loopback forwarder."""
        host, port = _upstream_host_port(self._bridge.base_url)
        raw_body = (
            None
            if payload is None
            else json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        )
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            conn.connect()
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader('Host', f'{host}:{port}')
            conn.putheader('X-Hop-Embed', '1')
            conn.putheader('X-Forwarded-Prefix', '/fl')
            if session_token:
                conn.putheader('Cookie', f'hop_forwarder_session={session_token}')
            for hk, hv in (extra_headers or {}).items():
                conn.putheader(hk, hv)
            if raw_body is not None:
                conn.putheader('Content-Type', 'application/json')
                conn.putheader('Content-Length', str(len(raw_body)))
            elif method in ('POST', 'PUT', 'PATCH'):
                conn.putheader('Content-Length', '0')
            conn.endheaders(raw_body)
            resp = conn.getresponse()
            data = resp.read()
            status = resp.status
        except (OSError, http.client.HTTPException, ValueError) as exc:
            return 502, {'error': f'转发服务暂不可用：{exc}'}
        finally:
            try:
                conn.close()
            except OSError:
                pass

        if not data:
            return status, {}
        try:
            return status, json.loads(data.decode('utf-8', errors='replace'))
        except ValueError:
            return status, {'error': data.decode('utf-8', errors='replace')[:240]}

    def _call_with_sso_fallback(
        self,
        method: str,
        path: str,
        *,
        session_token: str,
        timeout: float,
    ) -> tuple[int, Any]:
        """Call loopback endpoint, falling back to a temporary bridge SSO token on 401."""
        status, data = self.loopback_json(
            method, path, session_token=session_token, timeout=timeout
        )
        if status != 401 or not getattr(self._bridge, 'enabled', False):
            return status, data

        temp_tok = ''
        try:
            sso = self._bridge.issue_sso()
            temp_tok = str(sso.get('token') or '')
            if not temp_tok:
                return status, data
            return self.loopback_json(method, path, session_token=temp_tok, timeout=timeout)
        except Exception:
            return status, data
        finally:
            if temp_tok:
                try:
                    self._bridge.revoke_sso(temp_tok)
                except Exception:
                    pass

    def _can_grant_locked(
        self,
        ticket: _ReservationTicket,
        prior_reserved: set[int],
        prior_all: bool,
    ) -> bool:
        """Check whether a queued ticket can atomically claim its node set right now."""
        if self._global_busy or prior_all:
            return False
        if ticket.name_key is not None:
            if any(tb.name_key == ticket.name_key for tb in self._deleting_routes.values()):
                return False
        if ticket.all_nodes:
            return not self._busy_nodes and not prior_reserved
        if ticket.node_ids & self._busy_nodes:
            return False
        if ticket.node_ids & prior_reserved:
            return False
        return True

    def _pump_queue_locked(self) -> None:
        """Grant reservations in strict per-node FIFO order and notify waiters."""
        prior_reserved: set[int] = set()
        prior_all = False
        remaining: deque[_ReservationTicket] = deque()
        while self._wait_queue:
            ticket = self._wait_queue.popleft()
            if ticket.cancelled:
                continue
            if self._can_grant_locked(ticket, prior_reserved, prior_all):
                ticket.acquired = True
                if ticket.all_nodes:
                    self._global_busy = True
                else:
                    self._busy_nodes |= ticket.node_ids
            else:
                remaining.append(ticket)
                if ticket.all_nodes:
                    prior_all = True
                else:
                    prior_reserved |= ticket.node_ids
        self._wait_queue = remaining
        self._cond.notify_all()

    def _release_ticket_locked(self, ticket: _ReservationTicket) -> None:
        """Release a previously granted ticket and advance the queue."""
        if ticket.acquired:
            if ticket.all_nodes:
                self._global_busy = False
            else:
                self._busy_nodes -= ticket.node_ids
            ticket.acquired = False
        ticket.cancelled = True
        self._pump_queue_locked()

    def _wait_ticket_locked(self, ticket: _ReservationTicket, timeout: float) -> bool:
        """Wait under _sched_lock until ticket is granted, cancelled, or timed out."""
        deadline = time.monotonic() + max(0.05, timeout)
        while not ticket.acquired and not ticket.cancelled and not self._stopping:
            rem = deadline - time.monotonic()
            if rem <= 0:
                ticket.cancelled = True
                try:
                    self._wait_queue.remove(ticket)
                except ValueError:
                    pass
                self._pump_queue_locked()
                return False
            self._cond.wait(timeout=rem)
        if not ticket.acquired:
            return False
        if self._stopping:
            self._release_ticket_locked(ticket)
            return False
        return True

    @contextmanager
    def reserve(
        self,
        node_ids: frozenset[int],
        *,
        name_key: tuple[bool, str] | None = None,
        all_nodes: bool = False,
        timeout: float = RESERVATION_WAIT_TIMEOUT,
    ) -> Iterator[None]:
        """Acquire an all-or-nothing FIFO lease over node_ids (and optional route name_key)."""
        ticket = _ReservationTicket(
            node_ids=frozenset(node_ids),
            all_nodes=all_nodes,
            name_key=name_key,
        )
        with self._sched_lock:
            if self._stopping:
                raise ReservationTimeoutError('服务正在关闭')
            self._wait_queue.append(ticket)
            self._pump_queue_locked()
            ok = self._wait_ticket_locked(ticket, timeout)
        if not ok:
            raise ReservationTimeoutError('同节点前序转发任务仍在执行中，请稍后重试')
        try:
            yield
        finally:
            with self._sched_lock:
                self._release_ticket_locked(ticket)

    def wait_for_nodes(
        self,
        node_ids: frozenset[int],
        *,
        timeout: float = RESERVATION_WAIT_TIMEOUT,
    ) -> None:
        """Drain all queued and active route operations touching node_ids."""
        if not node_ids:
            return
        with self.reserve(frozenset(node_ids), timeout=timeout):
            return

    def is_deleting(self, route_id: int) -> bool:
        """Return True if route_id currently has an active async-delete tombstone."""
        with self._sched_lock:
            return route_id in self._deleting_routes

    def deleting_ids(self) -> set[int]:
        """Return a snapshot of route IDs currently being deleted asynchronously."""
        with self._sched_lock:
            return set(self._deleting_routes.keys())

    def has_active_filters(self) -> bool:
        """Return True when read endpoints need tombstone filtering or syncing status masking."""
        with self._sched_lock:
            return bool(self._deleting_routes or self._syncing_routes)

    def filter_snapshots(self) -> tuple[set[int], set[int]]:
        """Return atomic snapshots of (deleting_ids, syncing_ids) for response sanitization."""
        with self._sched_lock:
            return set(self._deleting_routes.keys()), set(self._syncing_routes)

    def adjust_node_route_counts(self, forwarder_nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Subtract in-flight async-deleting route counts from admin node projections."""
        with self._sched_lock:
            if not self._deleting_routes:
                return forwarder_nodes
            tombstones = list(self._deleting_routes.values())
        deltas: dict[int, int] = {}
        for tb in tombstones:
            for nid in tb.node_ids:
                deltas[nid] = deltas.get(nid, 0) + 1
        if not deltas:
            return forwarder_nodes
        adjusted: list[dict[str, Any]] = []
        for node in forwarder_nodes:
            if not isinstance(node, dict):
                adjusted.append(node)
                continue
            fid = node.get('id')
            rc = node.get('route_count')
            if type(fid) is int and fid in deltas and type(rc) is int:
                adjusted.append({**node, 'route_count': max(0, rc - deltas[fid])})
            else:
                adjusted.append(node)
        return adjusted

    def _emit_event_locked(
        self,
        kind: str,
        route_id: int,
        route_name: str,
        *,
        ok: bool,
        message: str,
    ) -> None:
        """Append one structured event under _sched_lock."""
        self._event_seq += 1
        self._events.append({
            'seq': self._event_seq,
            'kind': kind,
            'route_id': route_id,
            'route_name': route_name,
            'ok': ok,
            'message': message,
        })

    def get_state(self, *, since: int = 0) -> dict[str, Any]:
        """Return current orchestrator snapshot and events newer than since."""
        with self._sched_lock:
            deleting = sorted(self._deleting_routes.keys())
            deleting_set = set(deleting)
            syncing = sorted(rid for rid in self._syncing_routes if rid not in deleting_set)
            errors = {
                str(rid): msg
                for rid, msg in self._route_errors.items()
                if rid not in deleting_set and msg
            }
            events = [ev for ev in self._events if ev['seq'] > since]
            seq = self._event_seq
        return {
            'seq': seq,
            'syncing_ids': syncing,
            'deleting_ids': deleting,
            'route_errors': errors,
            'events': events,
        }

    def _spawn_worker(self, target: Callable[[], None], name: str) -> None:
        """Start a tracked daemon worker thread."""
        def _runner() -> None:
            try:
                target()
            except Exception:
                logging.warning('Forwarder orchestrator worker %s failed', name, exc_info=True)
            finally:
                with self._workers_lock:
                    self._workers.discard(th)

        th = threading.Thread(target=_runner, name=name, daemon=True)
        with self._workers_lock:
            self._workers.add(th)
        th.start()

    def schedule_async_delete(
        self,
        route: dict[str, Any],
        *,
        session_token: str,
    ) -> None:
        """Atomically register tombstone + node reservation ticket before returning HTTP 200."""
        route_id = int(route['id'])
        route_name = str(route.get('name') or f'#{route_id}').strip()
        name_key = extract_name_key(route)
        node_ids = extract_route_nodes(route)

        with self._sched_lock:
            if route_id in self._deleting_routes:
                return
            tombstone = TombstoneEntry(
                route_id=route_id,
                route_name=route_name,
                name_key=name_key,
                node_ids=node_ids,
                created_at=time.monotonic(),
            )
            self._deleting_routes[route_id] = tombstone
            self._route_errors.pop(route_id, None)

            pending = self._pending_applies.pop(route_id, None)
            if pending is not None:
                pending.ticket.cancelled = True
            self._syncing_routes.discard(route_id)

            del_ticket = _ReservationTicket(node_ids=node_ids)
            self._wait_queue.append(del_ticket)
            self._pump_queue_locked()

        self._spawn_worker(
            lambda: self._run_async_delete(tombstone, del_ticket, session_token),
            name=f'hop-forwarder-del-{route_id}',
        )

    def _run_async_delete(
        self,
        tombstone: TombstoneEntry,
        ticket: _ReservationTicket,
        session_token: str,
    ) -> None:
        """Execute upstream DELETE /api/routes/{id} once the node reservation is granted."""
        route_id = tombstone.route_id
        route_name = tombstone.route_name
        delete_timeout = max(35.0, 15.0 * max(1, len(tombstone.node_ids)))
        wait_budget = max(60.0, delete_timeout + RESERVATION_WAIT_TIMEOUT)

        with self._sched_lock:
            granted = self._wait_ticket_locked(ticket, wait_budget)

        status = 502
        data: Any = {}
        try:
            if not granted:
                return
            for attempt in range(3):
                if self._stopping:
                    return
                status, data = self._call_with_sso_fallback(
                    'DELETE',
                    f'/api/routes/{route_id}',
                    session_token=session_token,
                    timeout=delete_timeout,
                )
                if status in (200, 404):
                    break
                if status < 500 and status != 408:
                    break
                if attempt < 2:
                    time.sleep(0.4 * (attempt + 1))
        finally:
            leftovers = (
                data.get('leftovers')
                if status == 200 and isinstance(data, dict) and isinstance(data.get('leftovers'), list)
                else []
            )
            audit_detail = ''
            with self._sched_lock:
                self._deleting_routes.pop(route_id, None)
                self._route_errors.pop(route_id, None)
                if not self._stopping:
                    if status in (200, 404):
                        if leftovers:
                            parts = [
                                f"{item.get('node_name') or item.get('node_id')}（{item.get('reason') or '未响应'}）"
                                for item in leftovers
                                if isinstance(item, dict)
                            ]
                            summary = '；'.join(parts) or '部分离线节点未清理'
                            msg = f'链路「{route_name}」已删除，但以下节点未当场清理远端转发：{summary}'
                            self._emit_event_locked(
                                'delete_leftovers', route_id, route_name, ok=True, message=msg,
                            )
                            audit_detail = msg
                        else:
                            self._emit_event_locked(
                                'delete_done',
                                route_id,
                                route_name,
                                ok=True,
                                message=f'链路「{route_name}」远端转发规则已清理完毕',
                            )
                    else:
                        err_txt = (
                            str(data.get('error') or '')
                            if isinstance(data, dict)
                            else ''
                        ) or f'HTTP {status}'
                        msg = f'链路「{route_name}」后台删除异常：{err_txt}'
                        self._emit_event_locked(
                            'delete_leftovers', route_id, route_name, ok=False, message=msg,
                        )
                        audit_detail = msg
                self._release_ticket_locked(ticket)

            if audit_detail and self._audit_cb is not None:
                try:
                    self._audit_cb('forwarder_route_delete_notice', route_name, audit_detail)
                except Exception:
                    pass
            try:
                self._bridge.invalidate_cache()
            except Exception:
                pass

    def enqueue_auto_apply(
        self,
        route_id: int,
        route_name: str,
        node_ids: frozenset[int],
        *,
        session_token: str,
    ) -> None:
        """Schedule or coalesce an asynchronous ApplyRoute task for route_id."""
        spawn_entry: _PendingApply | None = None
        with self._sched_lock:
            if self._stopping or route_id in self._deleting_routes:
                return
            gen = self._desired_gen.get(route_id, 0) + 1
            self._desired_gen[route_id] = gen
            self._syncing_routes.add(route_id)

            existing = self._pending_applies.get(route_id)
            if existing is not None:
                if existing.node_ids == node_ids and not existing.ticket.cancelled:
                    existing.gen = gen
                    existing.route_name = route_name or existing.route_name
                    existing.session_token = session_token or existing.session_token
                    return
                existing.ticket.cancelled = True

            ticket = _ReservationTicket(node_ids=frozenset(node_ids))
            entry = _PendingApply(
                route_id=route_id,
                route_name=route_name or f'#{route_id}',
                node_ids=frozenset(node_ids),
                gen=gen,
                session_token=session_token,
                ticket=ticket,
            )
            self._pending_applies[route_id] = entry
            self._wait_queue.append(ticket)
            self._pump_queue_locked()
            spawn_entry = entry

        if spawn_entry is not None:
            self._spawn_worker(
                lambda: self._run_auto_apply(spawn_entry),
                name=f'hop-forwarder-apply-{route_id}',
            )

    def _run_auto_apply(self, entry: _PendingApply) -> None:
        """Wait for node reservation and execute upstream POST /api/routes/{id}/apply."""
        route_id = entry.route_id
        ticket = entry.ticket
        apply_timeout = min(180.0, max(45.0, 25.0 * max(1, len(entry.node_ids))))
        wait_budget = max(60.0, apply_timeout + RESERVATION_WAIT_TIMEOUT)

        running: _RunningApply | None = None
        with self._sched_lock:
            granted = self._wait_ticket_locked(ticket, wait_budget)
            if not granted:
                if self._pending_applies.get(route_id) is entry:
                    self._pending_applies.pop(route_id, None)
                    if route_id not in self._running_applies:
                        self._syncing_routes.discard(route_id)
                return
            if route_id in self._deleting_routes or self._pending_applies.get(route_id) is not entry:
                self._release_ticket_locked(ticket)
                return
            self._pending_applies.pop(route_id, None)
            run_gen = entry.gen
            run_name = entry.route_name
            run_tok = entry.session_token
            running = _RunningApply(route_id=route_id, gen=run_gen)
            self._running_applies[route_id] = running

        status = 502
        data: Any = {}
        try:
            status, data = self._call_with_sso_fallback(
                'POST',
                f'/api/routes/{route_id}/apply',
                session_token=run_tok,
                timeout=apply_timeout,
            )
        finally:
            payload = data if isinstance(data, dict) else {'error': str(data)}
            running.status = status
            running.payload = payload
            running.done.set()

            with self._sched_lock:
                if self._running_applies.get(route_id) is running:
                    self._running_applies.pop(route_id, None)
                superseded = route_id in self._pending_applies
                tombstoned = route_id in self._deleting_routes
                if not superseded:
                    self._syncing_routes.discard(route_id)
                if not tombstoned and not superseded and not self._stopping:
                    hops = payload.get('hops') if isinstance(payload, dict) else None
                    has_hop_err = isinstance(hops, list) and any(
                        isinstance(h, dict) and bool(str(h.get('error') or '').strip())
                        for h in hops
                    )
                    if status == 200 and not has_hop_err:
                        self._route_errors.pop(route_id, None)
                        self._emit_event_locked(
                            'apply_done',
                            route_id,
                            run_name,
                            ok=True,
                            message=f'链路「{run_name}」已自动下发并生效',
                        )
                    elif status == 404:
                        self._route_errors.pop(route_id, None)
                    else:
                        err_summary = summarize_apply_errors(
                            payload, fallback=f'下发返回 HTTP {status}'
                        )
                        self._route_errors[route_id] = err_summary
                        self._emit_event_locked(
                            'apply_error',
                            route_id,
                            run_name,
                            ok=False,
                            message=f'链路「{run_name}」自动下发未完全成功：{err_summary}',
                        )
                self._release_ticket_locked(ticket)

    def join_or_prepare_manual_apply(self, route_id: int) -> _RunningApply | None:
        """Return an in-flight RunningApply of the latest generation to piggyback on, or cancel pending."""
        with self._sched_lock:
            running = self._running_applies.get(route_id)
            desired = self._desired_gen.get(route_id, 0)
            if running is not None and running.gen >= desired and route_id not in self._pending_applies:
                return running
            pending = self._pending_applies.pop(route_id, None)
            if pending is not None:
                pending.ticket.cancelled = True
                if running is None:
                    self._syncing_routes.discard(route_id)
                self._pump_queue_locked()
            return None

    def cancel_pending_apply(self, route_id: int, *, clear_error: bool = False) -> None:
        """Cancel any unstarted PendingApply before stop/start/delete."""
        with self._sched_lock:
            pending = self._pending_applies.pop(route_id, None)
            if pending is not None:
                pending.ticket.cancelled = True
                if route_id not in self._running_applies:
                    self._syncing_routes.discard(route_id)
                self._pump_queue_locked()
            if clear_error:
                self._route_errors.pop(route_id, None)

    def record_manual_apply_outcome(
        self,
        route_id: int,
        status: int,
        payload: Any,
    ) -> None:
        """Synchronize stored route_errors after an explicit manual apply/start finishes."""
        with self._sched_lock:
            if route_id in self._deleting_routes:
                return
            if status == 200 and isinstance(payload, dict):
                hops = payload.get('hops')
                if isinstance(payload.get('result'), dict):
                    hops = payload['result'].get('hops')
                    started = payload.get('started')
                    if started is True:
                        self._route_errors.pop(route_id, None)
                        return
                has_err = isinstance(hops, list) and any(
                    isinstance(h, dict) and bool(str(h.get('error') or '').strip())
                    for h in hops
                )
                if not has_err:
                    self._route_errors.pop(route_id, None)
                    return
            if status in (200, 207) and isinstance(payload, dict):
                inner = payload.get('result') if isinstance(payload.get('result'), dict) else payload
                self._route_errors[route_id] = summarize_apply_errors(inner)


def sanitize_read_payload(
    target_path: str,
    payload: Any,
    deleting_ids: set[int],
    syncing_ids: set[int],
) -> Any:
    """Filter tombstoned route IDs and mask transient false-down states during auto-apply."""
    if target_path == '/api/routes' and isinstance(payload, list):
        if not deleting_ids:
            return payload
        return [
            item for item in payload
            if not (isinstance(item, dict) and item.get('id') in deleting_ids)
        ]

    if target_path == '/api/status' and isinstance(payload, list):
        out: list[Any] = []
        for entry in payload:
            if not isinstance(entry, dict):
                out.append(entry)
                continue
            rid = entry.get('route_id')
            if rid in deleting_ids:
                continue
            if rid in syncing_ids and isinstance(entry.get('hops'), list):
                masked_hops = []
                for hop in entry['hops']:
                    if isinstance(hop, dict) and hop.get('running') is False:
                        masked_hops.append({**hop, 'running': None})
                    else:
                        masked_hops.append(hop)
                out.append({**entry, 'hops': masked_hops})
            else:
                out.append(entry)
        return out

    if target_path == '/api/quotas' and isinstance(payload, list):
        if not deleting_ids:
            return payload
        return [
            item for item in payload
            if not (isinstance(item, dict) and item.get('route_id') in deleting_ids)
        ]

    if target_path == '/api/traffic' and isinstance(payload, dict):
        if not deleting_ids:
            return payload
        del_keys = {str(rid) for rid in deleting_ids}
        return {k: v for k, v in payload.items() if k not in del_keys}

    if target_path == '/api/online-ips' and isinstance(payload, dict):
        if not deleting_ids or not isinstance(payload.get('routes'), dict):
            return payload
        del_keys = {str(rid) for rid in deleting_ids}
        filtered_routes = {k: v for k, v in payload['routes'].items() if k not in del_keys}
        return {**payload, 'routes': filtered_routes}

    return payload
