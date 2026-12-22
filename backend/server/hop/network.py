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


PROBE_FIELDS = ('status', 'rtt_ms', 'loss_pct', 'method', 'error')
SUMMARY_CACHE_FRESH_SECONDS = 25
SUMMARY_CACHE_STALE_SECONDS = 300


def _is_online(node, now: int) -> bool:
    return bool(node['agent_hash'] and node['last_seen'] and now - node['last_seen'] < ONLINE_SECONDS)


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
                self.latency_cache.clear()
                self.report_summary_cache = None
                self.route_detail_cache.clear()

    def clear_node_peer_state(self, node_id: int) -> None:
        """Remove queued or cached peer probes involving node_id (caller may hold or not hold live_lock)."""
        with self.live_lock:
            self.peer_probe_queue.pop(node_id, None)
            for queue in self.peer_probe_queue.values():
                for pair in [pair for pair in queue if pair[0] == node_id]:
                    del queue[pair]
            for key in [key for key in self.peer_probe_results if node_id in key[:2]]:
                del self.peer_probe_results[key]

    def _build_network_data(self, c, pub_ids: list[int]) -> tuple[dict[int, dict], dict]:
        """Read the summaries and the matrix made from them, and cache both (caller holds _summary_build_lock)."""
        with self.live_lock:
            version = self.obs_version
        summaries = build_network_summaries(c, pub_ids)
        data = summaries, build_network_matrix(c, pub_ids, summaries)
        with self.live_lock:
            self.network_summary_cache = (node_set_key(pub_ids), version, time.monotonic(), data)
        return data

    def _refresh_network_data(self, pub_ids: list[int]) -> None:
        """Rebuild the cached network data in the background, without blocking HTTP readers."""
        try:
            with self._summary_build_lock:
                if not self._closing:
                    with self.connection() as c:
                        self._build_network_data(c, pub_ids)
        except Exception:
            logging.debug('Network data refresh failed', exc_info=True)
        finally:
            with self.live_lock:
                self._net_summary_refreshing = False

    def _cached_network_data(self, pub_ids: list[int]) -> tuple[dict[int, dict], dict] | None:
        """Cached data for these machines. Over HTTPS stale data is served while a thread rebuilds it."""
        with self.live_lock:
            cached = self.network_summary_cache
            if not cached or cached[0] != node_set_key(pub_ids):
                return None
            _, version, built_at, data = cached
            age, current = time.monotonic() - built_at, version == self.obs_version
            if not self.public_url.startswith('https://'):
                return data if current and age < SUMMARY_CACHE_FRESH_SECONDS else None
            fresh = age < (SUMMARY_CACHE_STALE_SECONDS if current else SUMMARY_CACHE_FRESH_SECONDS)
            if not fresh and not self._net_summary_refreshing:
                self._net_summary_refreshing = True
                Thread(target=self._refresh_network_data, args=(list(pub_ids),), name='hop-net-summary', daemon=True).start()
            return data

    def _network_data(self, c, pub_ids: list[int]) -> tuple[dict[int, dict], dict]:
        data = self._cached_network_data(pub_ids)
        if data is None:
            with self._summary_build_lock:
                data = self._cached_network_data(pub_ids) or self._build_network_data(c, pub_ids)
        return data

    def get_network_summaries(self, c, pub_ids: list[int]) -> dict[int, dict]:
        return self._network_data(c, pub_ids)[0] if pub_ids else {}

    def get_network_matrix(self, c, pub_ids: list[int]) -> dict:
        """Return cached origin/mesh matrix merged with fresh on-demand peer probes and safe node_caps."""
        now = int(time.time())
        if not pub_ids:
            return {'origin_to_node': {}, 'node_to_node': {}, 'node_caps': {}, 'generated_at': now}
        base = self._network_data(c, pub_ids)[1]
        node_to_node = {pair: dict(cells) for pair, cells in base['node_to_node'].items()}
        with self.live_lock:
            for (src, dst, family), result in self.peer_probe_results.items():
                expires_in = result['measured_at'] + PEER_PROBE_CACHE_SECONDS - now
                if src in pub_ids and dst in pub_ids and result['status'] == 'ok' and expires_in >= 0:
                    node_to_node.setdefault(f'{src}->{dst}', {})[family] = {
                        'rtt_ms': result['rtt_ms'],
                        'peak_ms': None,
                        'fail_rate': result['loss_pct'],
                        'last_at': result['measured_at'],
                        'method': result['method'] or 'icmp',
                        'live': True,
                        'expires_in': expires_in,
                    }
        node_caps = {
            str(r['id']): {
                'online': _is_online(r, now),
                'ipv4': bool(r['public_ipv4']),
                'ipv6': bool(r['public_ipv6']),
                'peer_probe': parse_semver(r['agent_version']) >= PEER_PROBE_MIN_AGENT,
            }
            for r in c.execute(
                'SELECT id,last_seen,agent_hash,agent_version,public_ipv4,public_ipv6 '
                f"FROM nodes WHERE id IN ({','.join('?' * len(pub_ids))})", pub_ids,
            )
        }
        return {**base, 'node_to_node': node_to_node, 'node_caps': node_caps}

    def _prune_peer_queues_locked(self) -> None:
        """Expire timed-out in-flight peer probe tasks (caller holds live_lock)."""
        for src_id, queue in list(self.peer_probe_queue.items()):
            for (dst_id, family), job in list(queue.items()):
                if time.monotonic() - job['requested_at'] > PEER_PROBE_TIMEOUT_SECONDS:
                    del queue[(dst_id, family)]
                    self.peer_probe_results[(src_id, dst_id, family)] = {
                        'status': 'timeout',
                        'rtt_ms': None,
                        'loss_pct': 100.0,
                        'method': '',
                        'measured_at': int(time.time()),
                        'error': '测量超时，请稍后重试',
                    }
            if not queue:
                del self.peer_probe_queue[src_id]

    def request_peer_probes(
        self,
        c,
        pairs: list[tuple[int, int, str]],
        *,
        force: bool = False,
        enqueue: bool = True,
    ) -> dict[str, dict]:
        """Query or enqueue on-demand ICMP/TCP peer latency probes for published node pairs."""
        nodes = {r['id']: r for r in c.execute('SELECT * FROM nodes WHERE published=1')}
        with self.live_lock:
            self._prune_peer_queues_locked()
            return {
                f'{src}->{dst}:{family}': self._peer_probe(nodes, src, dst, family, force, enqueue)
                for src, dst, family in pairs
            }

    def _peer_probe(self, nodes: dict, src_id: int, dst_id: int, family: str, force: bool, enqueue: bool) -> dict:
        """A recent result, the measurement under way, or why there is neither (caller holds live_lock)."""
        def error(reason: str, **more) -> dict:
            return {'state': 'error', 'reason': reason, **more}

        now = int(time.time())
        if src_id == dst_id or src_id not in nodes or dst_id not in nodes:
            return error('节点未发布或参数无效')
        known = self.peer_probe_results.get((src_id, dst_id, family))
        if known:
            age, ok = now - known['measured_at'], known['status'] == 'ok'
            ttl = PEER_PROBE_CACHE_SECONDS if ok else PEER_PROBE_FAIL_CACHE_SECONDS
            if age < ttl and not (force and age >= PEER_PROBE_FORCE_COOLDOWN):
                if ok:
                    return {
                        'state': 'ready',
                        'rtt_ms': known['rtt_ms'],
                        'loss_pct': known['loss_pct'],
                        'method': known['method'] or 'icmp',
                        'measured_at': known['measured_at'],
                        'expires_in': PEER_PROBE_CACHE_SECONDS - age,
                    }
                if not force:
                    return error(known['error'] or '目标不可达或禁 Ping', measured_at=known['measured_at'])
        queue = self.peer_probe_queue.get(src_id, {})
        if (dst_id, family) in queue:
            return {'state': 'probing', 'probe_id': queue[(dst_id, family)]['probe_id']}
        if not enqueue:
            return {'state': 'idle'}
        source, target = nodes[src_id], nodes[dst_id]
        if not _is_online(source, now):
            return error('源机器离线')
        if parse_semver(source['agent_version']) < PEER_PROBE_MIN_AGENT:
            return error('源机器 Agent 需升级至 2.6.0+')
        target_ip = target[f'public_{family}']
        if not target_ip:
            if parse_semver(target['agent_version']) < PEER_PROBE_MIN_AGENT:
                return error('目标机器 Agent 需升级至 2.6.0+')
            return error('目标无公网 IPv6' if family == 'ipv6' else '等待目标上报公网 IP')
        queued = sum(len(jobs) for jobs in self.peer_probe_queue.values())
        if len(queue) >= PEER_PROBE_MAX_QUEUE_PER_NODE or queued >= PEER_PROBE_MAX_QUEUE_GLOBAL:
            return error('测量队列繁忙，请稍后再试')
        probe_id = secrets.token_urlsafe(9)
        self.peer_probe_queue.setdefault(src_id, {})[(dst_id, family)] = {
            'probe_id': probe_id,
            'dst_id': dst_id,
            'target_ip': target_ip,
            'family': family,
            'requested_at': time.monotonic(),
            'dispatched_at': 0.0,
        }
        return {'state': 'probing', 'probe_id': probe_id}

    def pop_peer_probes_for_agent(self, node_id: int) -> list[dict]:
        """Return queued on-demand peer probe tasks for this agent's heartbeat response."""
        now = time.monotonic()
        tasks = []
        with self.live_lock:
            self._prune_peer_queues_locked()
            for job in self.peer_probe_queue.get(node_id, {}).values():
                if job['dispatched_at'] == 0.0 or now - job['dispatched_at'] >= 10.0:
                    job['dispatched_at'] = now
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
        with self.live_lock:
            queue = self.peer_probe_queue.get(src_id, {})
            for item in items:
                pair = (item['dst_id'], item['family'])
                if pair in queue and item['probe_id'] in ('', queue[pair]['probe_id']):
                    del queue[pair]
                self.peer_probe_results[(src_id, *pair)] = {
                    **{key: item[key] for key in PROBE_FIELDS}, 'measured_at': now_epoch,
                }
            if not queue:
                self.peer_probe_queue.pop(src_id, None)
            if len(self.peer_probe_results) > 512:
                newest_last = sorted(self.peer_probe_results, key=lambda key: self.peer_probe_results[key]['measured_at'])
                for key in newest_last[:-256]:
                    del self.peer_probe_results[key]
        return len(items)
