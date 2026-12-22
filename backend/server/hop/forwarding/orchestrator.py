"""Per-node FIFO route orchestrator for instant async deletion and save-auto-apply."""
from __future__ import annotations

import http.client
import json
import logging
import threading
import time
from collections import Counter, deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from hop.accounts import digest
from hop.errors import Problem
from hop.forwarding.bridge import parse_time

RESERVATION_WAIT_TIMEOUT = 45.0
SESSION_CACHE_TTL = 5.0
STALE_SAMPLE_SECONDS = 50.0


def _node_ids(raw: Any) -> frozenset[int]:
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(nid for nid in raw if type(nid) is int and nid > 0)


def _hops(route: Any) -> list[dict[str, Any]]:
    hops = route.get('hops') if isinstance(route, dict) else None
    return [hop for hop in hops if isinstance(hop, dict)] if isinstance(hops, list) else []


def extract_route_nodes(route: dict[str, Any] | None) -> frozenset[int]:
    """Return the unique set of positive node IDs visited by a route object."""
    return _node_ids([hop.get('node_id') for hop in _hops(route)])


def extract_input_nodes(payload: dict[str, Any]) -> frozenset[int]:
    """Return the unique set of positive node IDs requested in a RouteInput body."""
    return _node_ids(payload.get('node_ids'))


def extract_name_key(payload: dict[str, Any]) -> tuple[bool, str] | None:
    """Build the (listen_ipv6, trimmed_name) uniqueness key used by SQLite routes."""
    name = str(payload.get('name') or '').strip()
    return (bool(payload.get('listen_ipv6', False)), name) if name else None


def _deployed_as(route: dict[str, Any]) -> tuple:
    """The parts of a route that its machines have to know."""
    return (
        str(route.get('target') or ''),
        str(route.get('protocol') or ''),
        bool(route.get('listen_ipv6', False)),
        [(hop.get('node_id'), hop.get('relay_port')) for hop in _hops(route)],
    )


def _runs_well(route: dict[str, Any]) -> bool:
    """Whether every hop was seen running a moment ago."""
    now = time.time()
    seen = [
        parse_time(hop.get('checked_at')) if hop.get('running') is True else None
        for hop in _hops(route)
    ]
    return bool(seen) and all(at and now - at.timestamp() <= STALE_SAMPLE_SECONDS for at in seen)


def _has_hop_error(result: dict[str, Any]) -> bool:
    return any(str(hop.get('error') or '').strip() for hop in _hops(result))


def summarize_apply_errors(result: dict[str, Any], fallback: str = '') -> str:
    """Format per-hop errors from an ApplyResult payload into a concise summary."""
    parts: list[str] = []
    for hop in _hops(result):
        err = str(hop.get('error') or '').strip()
        if err and err != 'upstream hop failed':
            node_name = str(hop.get('node_name') or f"跳#{hop.get('hop_order', '?')}").strip()
            parts.append(f'{node_name}: {err}')
    return '；'.join(parts) or str(result.get('error') or '').strip() or fallback or '远端节点下发未成功'


@dataclass(frozen=True)
class TombstoneEntry:
    """In-memory tombstone keeping an asynchronously deleting route invisible."""

    route_id: int
    route_name: str
    name_key: tuple[bool, str] | None
    node_ids: frozenset[int]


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
    gen: int
    session_token: str
    ticket: _ReservationTicket


@dataclass
class _RunningApply:
    """State of an actively executing ApplyRoute call for deduplicating manual apply."""

    gen: int
    done: threading.Event = field(default_factory=threading.Event)
    status: int = 502
    payload: dict[str, Any] = field(default_factory=dict)


class ReservationTimeoutError(Problem):
    """Raised when waiting for conflicting node operations exceeds the safety budget."""

    def __init__(self, message: str = '同节点前序转发任务仍在执行中，请稍后重试') -> None:
        super().__init__(504, message)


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
        with self._session_lock:
            self._valid_sessions.pop(digest(token), None)

    def verify_forwarder_session(self, token: str) -> bool:
        """Validate a hop_forwarder_session token against a 5s cache or loopback GET /api/me."""
        if not token:
            return False
        key = digest(token)
        with self._session_lock:
            if time.monotonic() < self._valid_sessions.get(key, 0.0):
                return True
        status, _ = self.loopback_json('GET', '/api/me', session_token=token, timeout=3.0)
        if status != 200:
            return False
        with self._session_lock:
            if len(self._valid_sessions) > 256:
                self._valid_sessions.clear()
            self._valid_sessions[key] = time.monotonic() + SESSION_CACHE_TTL
        return True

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
        host, port = self._bridge.address
        raw_body = (
            None
            if payload is None
            else json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        )
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            conn.putrequest(method, path, skip_accept_encoding=True)
            conn.putheader('X-Hop-Embed', '1')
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
            text = resp.read().decode('utf-8', errors='replace')
        except (OSError, http.client.HTTPException, ValueError) as exc:
            return 502, {'error': f'转发服务暂不可用：{exc}'}
        finally:
            conn.close()
        try:
            return resp.status, json.loads(text) if text else {}
        except ValueError:
            return resp.status, {'error': text[:240]}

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
        if status != 401:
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
        taken = self._busy_nodes | prior_reserved
        return not (taken if ticket.all_nodes else taken & ticket.node_ids)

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

    def _enqueue_locked(self, ticket: _ReservationTicket) -> None:
        self._wait_queue.append(ticket)
        self._pump_queue_locked()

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
        ticket = _ReservationTicket(node_ids, all_nodes, name_key)
        with self._sched_lock:
            if self._stopping:
                raise ReservationTimeoutError('服务正在关闭')
            self._enqueue_locked(ticket)
            ok = self._wait_ticket_locked(ticket, timeout)
        if not ok:
            raise ReservationTimeoutError()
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
        with self.reserve(node_ids, timeout=timeout):
            return

    def is_deleting(self, route_id: int) -> bool:
        """Return True if route_id currently has an active async-delete tombstone."""
        with self._sched_lock:
            return route_id in self._deleting_routes

    def deleting_ids(self) -> set[int]:
        """Return a snapshot of route IDs currently being deleted asynchronously."""
        with self._sched_lock:
            return set(self._deleting_routes)

    def has_active_filters(self) -> bool:
        """Return True when read endpoints need tombstone filtering or syncing status masking."""
        with self._sched_lock:
            return bool(self._deleting_routes or self._syncing_routes)

    def filter_snapshots(self) -> tuple[set[int], set[int]]:
        """Return atomic snapshots of (deleting_ids, syncing_ids) for response sanitization."""
        with self._sched_lock:
            return set(self._deleting_routes), set(self._syncing_routes)

    def adjust_node_route_counts(self, forwarder_nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Subtract in-flight async-deleting route counts from admin node projections."""
        with self._sched_lock:
            leaving = Counter(nid for tb in self._deleting_routes.values() for nid in tb.node_ids)
        return [
            {**node, 'route_count': max(0, node['route_count'] - leaving[node['id']])}
            if node['id'] in leaving and type(node.get('route_count')) is int else node
            for node in forwarder_nodes
        ]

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
            deleting = self._deleting_routes
            return {
                'seq': self._event_seq,
                'syncing_ids': sorted(self._syncing_routes - deleting.keys()),
                'deleting_ids': sorted(deleting),
                'route_errors': {
                    str(rid): msg for rid, msg in self._route_errors.items() if rid not in deleting
                },
                'events': [ev for ev in self._events if ev['seq'] > since],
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
        route_id = route['id']
        tombstone = TombstoneEntry(
            route_id=route_id,
            route_name=str(route.get('name') or f'#{route_id}').strip(),
            name_key=extract_name_key(route),
            node_ids=extract_route_nodes(route),
        )
        del_ticket = _ReservationTicket(tombstone.node_ids)
        with self._sched_lock:
            if route_id in self._deleting_routes:
                return
            self._deleting_routes[route_id] = tombstone
            self._route_errors.pop(route_id, None)
            self._drop_pending_locked(route_id)
            self._syncing_routes.discard(route_id)
            self._enqueue_locked(del_ticket)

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
                if status < 500 and status != 408:
                    break
                if attempt < 2:
                    time.sleep(0.4 * (attempt + 1))
        finally:
            answer = data if isinstance(data, dict) else {}
            done = status in (200, 404)
            audit_detail = ''
            if not done:
                audit_detail = f"链路「{route_name}」后台删除异常：{answer.get('error') or f'HTTP {status}'}"
            elif status == 200 and answer.get('leftovers') and isinstance(answer['leftovers'], list):
                summary = '；'.join(
                    f"{item.get('node_name') or item.get('node_id')}（{item.get('reason') or '未响应'}）"
                    for item in answer['leftovers']
                    if isinstance(item, dict)
                ) or '部分离线节点未清理'
                audit_detail = f'链路「{route_name}」已删除，但以下节点未当场清理远端转发：{summary}'
            with self._sched_lock:
                self._deleting_routes.pop(route_id, None)
                self._route_errors.pop(route_id, None)
                if self._stopping:
                    audit_detail = ''
                else:
                    self._emit_event_locked(
                        'delete_leftovers' if audit_detail else 'delete_done',
                        route_id,
                        route_name,
                        ok=done,
                        message=audit_detail or f'链路「{route_name}」远端转发规则已清理完毕',
                    )
                self._release_ticket_locked(ticket)

            if audit_detail and self._audit_cb is not None:
                self._audit_cb('forwarder_route_delete_notice', route_name, audit_detail)
            self._bridge.invalidate_cache()

    def enqueue_auto_apply(
        self,
        route_id: int,
        route_name: str,
        node_ids: frozenset[int],
        *,
        session_token: str,
    ) -> None:
        """Schedule or coalesce an asynchronous ApplyRoute task for route_id."""
        with self._sched_lock:
            if self._stopping or route_id in self._deleting_routes:
                return
            gen = self._desired_gen.get(route_id, 0) + 1
            self._desired_gen[route_id] = gen
            self._syncing_routes.add(route_id)

            existing = self._pending_applies.get(route_id)
            if existing is not None:
                if existing.ticket.node_ids == node_ids and not existing.ticket.cancelled:
                    existing.gen = gen
                    existing.route_name = route_name or existing.route_name
                    existing.session_token = session_token or existing.session_token
                    return
                existing.ticket.cancelled = True

            entry = _PendingApply(
                route_id=route_id,
                route_name=route_name or f'#{route_id}',
                gen=gen,
                session_token=session_token,
                ticket=_ReservationTicket(node_ids),
            )
            self._pending_applies[route_id] = entry
            self._enqueue_locked(entry.ticket)

        self._spawn_worker(
            lambda: self._run_auto_apply(entry),
            name=f'hop-forwarder-apply-{route_id}',
        )

    def route_saved(
        self,
        route: dict[str, Any],
        wanted: dict[str, Any],
        *,
        old: dict[str, Any] | None = None,
        session_token: str = '',
    ) -> bool:
        """Deploy a route that was just saved, unless its machines already run it like this.

        `wanted` is the body it was saved from and `old` what it was before; say whether a
        deployment was queued. Call it inside the reservation the route was saved under.
        """
        if route.get('enabled') is not True:
            self.cancel_pending_apply(route['id'], clear_error=True)
            return False
        if old is not None and _deployed_as(old) == _deployed_as(route) and _runs_well(old):
            return False
        nodes = extract_route_nodes(route) or extract_input_nodes(wanted) or extract_route_nodes(old)
        name = str(route.get('name') or wanted.get('name') or '')
        self.enqueue_auto_apply(route['id'], name, nodes, session_token=session_token)
        return True

    def _run_auto_apply(self, entry: _PendingApply) -> None:
        """Wait for node reservation and execute upstream POST /api/routes/{id}/apply."""
        route_id = entry.route_id
        ticket = entry.ticket
        apply_timeout = min(180.0, max(45.0, 25.0 * max(1, len(ticket.node_ids))))
        wait_budget = max(60.0, apply_timeout + RESERVATION_WAIT_TIMEOUT)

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
            running = _RunningApply(gen=entry.gen)
            self._running_applies[route_id] = running

        status = 502
        data: Any = {}
        try:
            status, data = self._call_with_sso_fallback(
                'POST',
                f'/api/routes/{route_id}/apply',
                session_token=entry.session_token,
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
                    if status == 404:
                        self._route_errors.pop(route_id, None)
                    elif status == 200 and not _has_hop_error(payload):
                        self._route_errors.pop(route_id, None)
                        self._emit_event_locked(
                            'apply_done', route_id, entry.route_name, ok=True,
                            message=f'链路「{entry.route_name}」已自动下发并生效',
                        )
                    else:
                        error = summarize_apply_errors(payload, fallback=f'下发返回 HTTP {status}')
                        self._route_errors[route_id] = error
                        self._emit_event_locked(
                            'apply_error', route_id, entry.route_name, ok=False,
                            message=f'链路「{entry.route_name}」自动下发未完全成功：{error}',
                        )
                self._release_ticket_locked(ticket)

    def _drop_pending_locked(self, route_id: int) -> None:
        """Forget a deployment that has not started yet."""
        pending = self._pending_applies.pop(route_id, None)
        if pending is not None:
            pending.ticket.cancelled = True
            if route_id not in self._running_applies:
                self._syncing_routes.discard(route_id)
            self._pump_queue_locked()

    def cancel_pending_apply(self, route_id: int, *, clear_error: bool = False) -> None:
        """Cancel any unstarted PendingApply before stop/start/delete."""
        with self._sched_lock:
            self._drop_pending_locked(route_id)
            if clear_error:
                self._route_errors.pop(route_id, None)

    def prepare_action(self, route_id: int, action: str) -> _RunningApply | None:
        """Make room for apply, verify, stop or start by hand.

        When the deployment asked for is already running, wait for it and answer with its result.
        """
        if action == 'verify':
            return None
        if action != 'apply':
            self.cancel_pending_apply(route_id, clear_error=action == 'stop')
            return None
        with self._sched_lock:
            running = self._running_applies.get(route_id)
            if (
                running is None
                or running.gen < self._desired_gen.get(route_id, 0)
                or route_id in self._pending_applies
            ):
                self._drop_pending_locked(route_id)
                return None
        if not running.done.wait(timeout=RESERVATION_WAIT_TIMEOUT):
            raise ReservationTimeoutError()
        return running

    def action_done(self, route_id: int, action: str, status: int, payload: Any) -> None:
        """Keep the error shown for a route in step with what was just done by hand."""
        if action == 'stop' and status == 200:
            self.cancel_pending_apply(route_id, clear_error=True)
        if action not in ('apply', 'start') or status not in (200, 207) or not isinstance(payload, dict):
            return
        result = payload['result'] if isinstance(payload.get('result'), dict) else payload
        started = result is not payload and payload.get('started') is True
        with self._sched_lock:
            if route_id in self._deleting_routes:
                return
            if status == 200 and (started or not _has_hop_error(result)):
                self._route_errors.pop(route_id, None)
            else:
                self._route_errors[route_id] = summarize_apply_errors(result)


def sanitize_read_payload(
    target_path: str,
    payload: Any,
    deleting_ids: set[int],
    syncing_ids: set[int],
) -> Any:
    """Filter tombstoned route IDs and mask transient false-down states during auto-apply."""
    gone = {str(rid) for rid in deleting_ids}
    id_field = {'/api/routes': 'id', '/api/status': 'route_id', '/api/quotas': 'route_id'}.get(target_path)

    if id_field and isinstance(payload, list):
        kept = [
            item for item in payload
            if not (isinstance(item, dict) and item.get(id_field) in deleting_ids)
        ]
        if target_path != '/api/status':
            return kept
        return [
            {**item, 'hops': [
                {**hop, 'running': None} if isinstance(hop, dict) and hop.get('running') is False else hop
                for hop in item['hops']
            ]}
            if isinstance(item, dict) and item.get('route_id') in syncing_ids and isinstance(item.get('hops'), list)
            else item
            for item in kept
        ]
    if target_path == '/api/traffic' and isinstance(payload, dict):
        return {rid: used for rid, used in payload.items() if rid not in gone}
    if target_path == '/api/online-ips' and isinstance(payload, dict) and isinstance(payload.get('routes'), dict):
        return {**payload, 'routes': {rid: ips for rid, ips in payload['routes'].items() if rid not in gone}}
    return payload
