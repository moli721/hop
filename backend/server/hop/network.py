"""Latency summaries and machine-to-machine probes, cached for the pages."""
from __future__ import annotations

import logging
import secrets
import time
from threading import Thread

from hop.monitoring.latency_rollup import recent_sample_counts
from hop.monitoring.observations import build_network_matrix, build_network_summaries
from hop.monitoring.peer_probes import (
    PEER_PROBE_CACHE_SECONDS, PEER_PROBE_FAIL_CACHE_SECONDS, PEER_PROBE_FORCE_COOLDOWN,
    PEER_PROBE_MAX_QUEUE_GLOBAL, PEER_PROBE_MAX_QUEUE_PER_NODE, PEER_PROBE_MIN_AGENT,
    PEER_PROBE_TCP_PORTS, PEER_PROBE_TIMEOUT_SECONDS,
)
from hop.nodes.agents import ONLINE_SECONDS, parse_semver
from hop.nodes.view import node_set_key


SUMMARY_CACHE_FRESH_SECONDS = 25
SUMMARY_CACHE_STALE_SECONDS = 300


class NetworkCache:
    def target_sample_counts(self, c, force: bool = False) -> dict[int, dict[str, int]]:
        """Return 24h per-target per-family sample counts, cached and pre-warmed by maintenance."""
        now_mono = time.monotonic()
        with self.live_lock:
            cached = self.target_counts_cache
            if not force and cached and now_mono - cached[0] < 180:
                return cached[1]
        counts = recent_sample_counts(c, int(time.time()) - 86400)
        with self.live_lock:
            self.target_counts_cache = (time.monotonic(), counts)
        return counts

    def invalidate_public_nodes(self, *, clear_reports: bool = False, clear_routes: int | None = None) -> None:
        """Drop serialized public /api/nodes and optional report/route caches on state mutation."""
        with self.live_lock:
            self.public_nodes_cache = None
            self.public_live_cache = None
            self.pulses_cache.clear()
            if clear_reports:
                self.report_summary_cache = None
            if clear_routes is not None:
                self.route_detail_cache.pop(clear_routes, None)

    def bump_obs_version(self, *, invalidate: bool = False) -> None:
        """Advance observation cache version; optionally clear cached snapshots immediately."""
        is_prod = self.public_url.startswith('https://')
        with self.live_lock:
            self.obs_version += 1
            self.compare_latency_cache.clear()
            self.public_nodes_cache = None
            self.public_live_cache = None
            if invalidate or not is_prod:
                self.pulses_cache.clear()
            if invalidate:
                self.network_summary_cache = None
                self.network_matrix_cache = None
                self.latency_cache.clear()
                self.report_summary_cache = None
                self.route_detail_cache.clear()

    def clear_node_peer_state(self, node_id: int) -> None:
        """Remove queued or cached peer probes involving node_id (caller may hold or not hold live_lock)."""
        with self.live_lock:
            self.peer_probe_queue.pop(node_id, None)
            for q in self.peer_probe_queue.values():
                for k in [k for k in q if k[0] == node_id]:
                    q.pop(k, None)
            for k in [k for k in self.peer_probe_results if k[0] == node_id or k[1] == node_id]:
                self.peer_probe_results.pop(k, None)

    def _refresh_summary_async(self, pub_ids: list[int]) -> None:
        """Recompute build_network_summaries in background without blocking HTTP readers."""
        t_key = node_set_key(pub_ids)
        try:
            if self._closing:
                return
            with self._summary_build_lock:
                if self._closing:
                    return
                with self.live_lock:
                    ver = self.obs_version
                with self.connection() as c:
                    summaries = build_network_summaries(c, pub_ids)
                with self.live_lock:
                    self.network_summary_cache = (t_key, ver, time.monotonic(), summaries)
        except Exception:
            logging.debug('Async network summary refresh failed', exc_info=True)
        finally:
            with self.live_lock:
                self._net_summary_refreshing = False

    def _refresh_matrix_async(self, pub_ids: list[int]) -> None:
        """Recompute build_network_matrix in background without blocking HTTP readers."""
        t_key = node_set_key(pub_ids)
        try:
            if self._closing:
                return
            with self._matrix_build_lock:
                if self._closing:
                    return
                with self.live_lock:
                    ver = self.obs_version
                with self.connection() as c:
                    matrix = build_network_matrix(c, pub_ids)
                with self.live_lock:
                    self.network_matrix_cache = (t_key, ver, time.monotonic(), matrix)
        except Exception:
            logging.debug('Async network matrix refresh failed', exc_info=True)
        finally:
            with self.live_lock:
                self._net_matrix_refreshing = False

    def get_network_summaries(self, c, pub_ids: list[int]) -> dict[int, dict]:
        """Return cached public network summaries with singleflight & stale-while-revalidate."""
        if not pub_ids:
            return {}
        t_key = node_set_key(pub_ids)
        now_mono = time.monotonic()
        is_prod = self.public_url.startswith('https://')
        with self.live_lock:
            cur_ver = self.obs_version
            cached = self.network_summary_cache
            if cached and cached[0] == t_key:
                age = now_mono - cached[2]
                if not is_prod:
                    if cached[1] == cur_ver and age < SUMMARY_CACHE_FRESH_SECONDS:
                        return cached[3]
                else:
                    if age < SUMMARY_CACHE_FRESH_SECONDS or (cached[1] == cur_ver and age < SUMMARY_CACHE_STALE_SECONDS):
                        return cached[3]
                    if not self._net_summary_refreshing:
                        self._net_summary_refreshing = True
                        Thread(target=self._refresh_summary_async, args=(list(pub_ids),), name='hop-net-summary', daemon=True).start()
                    return cached[3]
        with self._summary_build_lock:
            now_mono = time.monotonic()
            with self.live_lock:
                cur_ver = self.obs_version
                cached = self.network_summary_cache
                if cached and cached[0] == t_key:
                    age = now_mono - cached[2]
                    if is_prod or (cached[1] == cur_ver and age < SUMMARY_CACHE_FRESH_SECONDS):
                        return cached[3]
            summaries = build_network_summaries(c, pub_ids)
            with self.live_lock:
                self.network_summary_cache = (t_key, cur_ver, time.monotonic(), summaries)
            return summaries

    def get_network_matrix(self, c, pub_ids: list[int]) -> dict:
        """Return cached origin/mesh matrix merged with fresh on-demand peer probes and safe node_caps."""
        now_epoch = int(time.time())
        if not pub_ids:
            return {'origin_to_node': {}, 'node_to_node': {}, 'node_caps': {}, 'generated_at': now_epoch}
        t_key = node_set_key(pub_ids)
        now_mono = time.monotonic()
        is_prod = self.public_url.startswith('https://')
        base = None
        with self.live_lock:
            cur_ver = self.obs_version
            cached = self.network_matrix_cache
            if cached and cached[0] == t_key:
                age = now_mono - cached[2]
                if not is_prod:
                    if cached[1] == cur_ver and age < SUMMARY_CACHE_FRESH_SECONDS:
                        base = cached[3]
                else:
                    if age < SUMMARY_CACHE_FRESH_SECONDS or (cached[1] == cur_ver and age < SUMMARY_CACHE_STALE_SECONDS):
                        base = cached[3]
                    else:
                        if not self._net_matrix_refreshing:
                            self._net_matrix_refreshing = True
                            Thread(target=self._refresh_matrix_async, args=(list(pub_ids),), name='hop-net-matrix', daemon=True).start()
                        base = cached[3]
        if base is None:
            with self._matrix_build_lock:
                now_mono = time.monotonic()
                with self.live_lock:
                    cur_ver = self.obs_version
                    cached = self.network_matrix_cache
                    if cached and cached[0] == t_key and (is_prod or (cached[1] == cur_ver and now_mono - cached[2] < SUMMARY_CACHE_FRESH_SECONDS)):
                        base = cached[3]
                if base is None:
                    base = build_network_matrix(c, pub_ids)
                    with self.live_lock:
                        self.network_matrix_cache = (t_key, cur_ver, time.monotonic(), base)
        pub_set = set(pub_ids)
        merged_n2n = {k: dict(v) for k, v in (base.get('node_to_node') or {}).items()}
        with self.live_lock:
            for (src, dst, fam), rec in list(self.peer_probe_results.items()):
                if src not in pub_set or dst not in pub_set:
                    continue
                if rec.get('status') != 'ok' or rec.get('rtt_ms') is None:
                    continue
                if now_epoch - int(rec.get('measured_at') or 0) > PEER_PROBE_CACHE_SECONDS:
                    continue
                merged_n2n.setdefault(f'{src}->{dst}', {})[fam] = {
                    'rtt_ms': rec['rtt_ms'],
                    'peak_ms': None,
                    'fail_rate': rec.get('loss_pct'),
                    'last_at': rec['measured_at'],
                    'method': rec.get('method') or 'icmp',
                    'live': True,
                    'expires_in': max(0, PEER_PROBE_CACHE_SECONDS - (now_epoch - int(rec['measured_at']))),
                }
        placeholders = ','.join('?' for _ in pub_ids)
        cap_rows = c.execute(
            f'SELECT id,last_seen,agent_hash,agent_version,public_ipv4,public_ipv6 FROM nodes WHERE id IN ({placeholders})',
            (*pub_ids,),
        ).fetchall()
        node_caps = {}
        for r in cap_rows:
            online = bool(r['agent_hash'] and r['last_seen'] and now_epoch - r['last_seen'] < ONLINE_SECONDS)
            node_caps[str(r['id'])] = {
                'online': online,
                'ipv4': bool(r['public_ipv4']),
                'ipv6': bool(r['public_ipv6']),
                'peer_probe': parse_semver(r['agent_version']) >= PEER_PROBE_MIN_AGENT,
            }
        return {
            'origin_to_node': base.get('origin_to_node') or {},
            'node_to_node': merged_n2n,
            'node_caps': node_caps,
            'generated_at': base.get('generated_at', now_epoch),
        }

    def _prune_peer_queues_locked(self, now_mono: float, now_epoch: int) -> None:
        """Expire timed-out in-flight peer probe tasks (caller holds live_lock)."""
        for src_id in list(self.peer_probe_queue.keys()):
            q = self.peer_probe_queue[src_id]
            for (dst_id, fam), job in list(q.items()):
                if now_mono - job['requested_at'] > PEER_PROBE_TIMEOUT_SECONDS:
                    q.pop((dst_id, fam), None)
                    self.peer_probe_results[(src_id, dst_id, fam)] = {
                        'status': 'timeout',
                        'rtt_ms': None,
                        'loss_pct': 100.0,
                        'method': '',
                        'measured_at': now_epoch,
                        'error': '测量超时，请稍后重试',
                    }
            if not q:
                self.peer_probe_queue.pop(src_id, None)

    def request_peer_probes(
        self,
        c,
        pairs: list[tuple[int, int, str]],
        *,
        force: bool = False,
        enqueue: bool = True,
    ) -> dict[str, dict]:
        """Query or enqueue on-demand ICMP/TCP peer latency probes for published node pairs."""
        now_epoch = int(time.time())
        now_mono = time.monotonic()
        rows = {
            r['id']: r
            for r in c.execute(
                'SELECT id,last_seen,agent_hash,agent_version,ipv6_configured,public_ipv4,public_ipv6 '
                'FROM nodes WHERE published=1'
            ).fetchall()
        }
        out: dict[str, dict] = {}
        with self.live_lock:
            self._prune_peer_queues_locked(now_mono, now_epoch)
            total_queued = sum(len(q) for q in self.peer_probe_queue.values())
            for src_id, dst_id, fam in pairs:
                key = f'{src_id}->{dst_id}:{fam}'
                if src_id == dst_id or src_id not in rows or dst_id not in rows:
                    out[key] = {'state': 'error', 'reason': '节点未发布或参数无效'}
                    continue
                src_row, dst_row = rows[src_id], rows[dst_id]
                cached = self.peer_probe_results.get((src_id, dst_id, fam))
                if cached is not None:
                    age = now_epoch - int(cached.get('measured_at') or 0)
                    ttl = PEER_PROBE_CACHE_SECONDS if cached.get('status') == 'ok' else PEER_PROBE_FAIL_CACHE_SECONDS
                    can_force_now = force and age >= PEER_PROBE_FORCE_COOLDOWN
                    if age < ttl and not can_force_now:
                        if cached.get('status') == 'ok' and cached.get('rtt_ms') is not None:
                            out[key] = {
                                'state': 'ready',
                                'rtt_ms': cached['rtt_ms'],
                                'loss_pct': cached.get('loss_pct'),
                                'method': cached.get('method') or 'icmp',
                                'measured_at': cached['measured_at'],
                                'expires_in': max(0, PEER_PROBE_CACHE_SECONDS - age),
                            }
                            continue
                        if not force:
                            out[key] = {
                                'state': 'error',
                                'reason': cached.get('error') or '目标不可达或禁 Ping',
                                'measured_at': cached['measured_at'],
                            }
                            continue
                src_q = self.peer_probe_queue.get(src_id)
                existing = src_q.get((dst_id, fam)) if src_q else None
                if existing is not None:
                    out[key] = {'state': 'probing', 'probe_id': existing['probe_id']}
                    continue
                if not enqueue:
                    out[key] = {'state': 'idle'}
                    continue
                src_online = bool(src_row['agent_hash'] and src_row['last_seen'] and now_epoch - src_row['last_seen'] < ONLINE_SECONDS)
                if not src_online:
                    out[key] = {'state': 'error', 'reason': '源机器离线'}
                    continue
                if parse_semver(src_row['agent_version']) < PEER_PROBE_MIN_AGENT:
                    out[key] = {'state': 'error', 'reason': '源机器 Agent 需升级至 2.6.0+'}
                    continue
                target_ip = dst_row['public_ipv4'] if fam == 'ipv4' else dst_row['public_ipv6']
                if not target_ip:
                    if parse_semver(dst_row['agent_version']) < PEER_PROBE_MIN_AGENT:
                        reason = '目标机器 Agent 需升级至 2.6.0+'
                    elif fam == 'ipv6' and dst_row['ipv6_configured'] == 0:
                        reason = '目标无公网 IPv6'
                    else:
                        reason = '目标无公网 IPv6' if fam == 'ipv6' else '等待目标上报公网 IP'
                    out[key] = {'state': 'error', 'reason': reason}
                    continue
                q_for_src = self.peer_probe_queue.setdefault(src_id, {})
                if len(q_for_src) >= PEER_PROBE_MAX_QUEUE_PER_NODE or total_queued >= PEER_PROBE_MAX_QUEUE_GLOBAL:
                    out[key] = {'state': 'error', 'reason': '测量队列繁忙，请稍后再试'}
                    continue
                pid = secrets.token_urlsafe(9)
                q_for_src[(dst_id, fam)] = {
                    'probe_id': pid,
                    'dst_id': dst_id,
                    'target_ip': target_ip,
                    'family': fam,
                    'requested_at': now_mono,
                    'dispatched_at': 0.0,
                }
                total_queued += 1
                out[key] = {'state': 'probing', 'probe_id': pid}
        return out

    def pop_peer_probes_for_agent(self, node_id: int) -> list[dict]:
        """Return queued on-demand peer probe tasks for this agent's heartbeat response."""
        now_mono = time.monotonic()
        now_epoch = int(time.time())
        tasks = []
        with self.live_lock:
            self._prune_peer_queues_locked(now_mono, now_epoch)
            q = self.peer_probe_queue.get(node_id)
            if not q:
                return []
            for job in q.values():
                if job['dispatched_at'] == 0.0 or (now_mono - job['dispatched_at'] >= 10.0):
                    job['dispatched_at'] = now_mono
                    tasks.append({
                        'probe_id': job['probe_id'],
                        'dst_id': job['dst_id'],
                        'ip': job['target_ip'],
                        'family': job['family'],
                        'tcp_ports': list(PEER_PROBE_TCP_PORTS),
                    })
        return tasks

    def record_peer_probe_results(self, src_id: int, items: list[dict], now_epoch: int) -> int:
        """Store agent-reported peer probe measurements and clear completed queue entries."""
        accepted = 0
        with self.live_lock:
            q = self.peer_probe_queue.get(src_id)
            for item in items:
                dst_id = item['dst_id']
                fam = item['family']
                if q is not None:
                    job = q.get((dst_id, fam))
                    if job is not None and (not item.get('probe_id') or job['probe_id'] == item['probe_id']):
                        q.pop((dst_id, fam), None)
                self.peer_probe_results[(src_id, dst_id, fam)] = {
                    'status': item['status'],
                    'rtt_ms': item['rtt_ms'],
                    'loss_pct': item['loss_pct'],
                    'method': item['method'],
                    'measured_at': now_epoch,
                    'error': item['error'],
                }
                accepted += 1
            if q is not None and not q:
                self.peer_probe_queue.pop(src_id, None)
            if len(self.peer_probe_results) > 512:
                oldest = sorted(self.peer_probe_results.items(), key=lambda kv: kv[1].get('measured_at', 0))
                for k, _ in oldest[:-256]:
                    self.peer_probe_results.pop(k, None)
        return accepted
