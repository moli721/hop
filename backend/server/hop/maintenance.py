"""Background work: cache warm-up, clean-up, renewals and backups."""
from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path
from threading import Thread

from hop.backups import maybe_run_scheduled_backup
from hop.forwarding.bridge import ForwarderBridgeError
from hop.monitoring.alerts import evaluate_periodic_alerts
from hop.monitoring.latency_rollup import drain_latency_purge_queue, run_latency_maintenance
from hop.monitoring.observations import build_network_matrix, build_network_summaries
from hop.nodes.agents import ONLINE_SECONDS
from hop.nodes.view import node_set_key


class Maintenance:
    def start_warmup(self) -> None:
        """Start one-shot background cache warmup and forwarder account bootstrap."""
        if self.public_url.startswith('https://') and self._warmup_thread is None:
            th = Thread(target=self._warmup_caches, name='hop-cache-warmup', daemon=True)
            self._warmup_thread = th
            th.start()
        if self.forwarder_bridge.enabled and self.initial_credentials:
            init_u, init_p = self.initial_credentials
            def _bootstrap_forwarder() -> None:
                for _ in range(25):
                    if self._closing:
                        return
                    try:
                        if self.forwarder_bridge.ensure_initialized(init_u, init_p):
                            return
                    except ForwarderBridgeError:
                        pass
                    if self._maint_stop.wait(0.4):
                        return
            Thread(target=_bootstrap_forwarder, name='hop-forwarder-bootstrap', daemon=True).start()

    def wake_latency_purge(self) -> None:
        """Signal the background micro-batch reaper to drain deleted node/target latency samples."""
        if self._closing:
            return
        self._purge_wake.set()
        with self.live_lock:
            if self._purge_thread is None or not self._purge_thread.is_alive():
                th = Thread(target=self._purge_worker_loop, name='hop-latency-purge', daemon=True)
                self._purge_thread = th
                th.start()

    def _purge_worker_loop(self) -> None:
        while not self._closing and not self._maint_stop.is_set():
            if not self._purge_wake.wait(2.0):
                try:
                    with self.connection() as c:
                        still_queued = bool(c.execute('SELECT 1 FROM latency_purge_queue LIMIT 1').fetchone())
                except sqlite3.Error:
                    still_queued = False
                if not still_queued:
                    with self.live_lock:
                        if not self._purge_wake.is_set():
                            return
            self._purge_wake.clear()
            if self._closing or self._maint_stop.is_set():
                return
            try:
                with self._latency_maint_lock:
                    removed = drain_latency_purge_queue(self.connection, stop_event=self._maint_stop)
                if removed > 0:
                    with self.live_lock:
                        self.target_counts_cache = None
                    logging.info('Background latency purge removed %d sample/rollup rows', removed)
            except Exception:
                logging.warning('Background latency purge failed', exc_info=True)

    def wait_for_latency_purge(self, timeout: float = 10.0) -> bool:
        """Block until latency_purge_queue is completely drained (primarily for deterministic tests)."""
        self.wake_latency_purge()
        deadline = time.monotonic() + max(0.1, float(timeout))
        while time.monotonic() < deadline:
            with self.connection() as c:
                if not c.execute('SELECT 1 FROM latency_purge_queue LIMIT 1').fetchone():
                    return True
            time.sleep(0.015)
        with self.connection() as c:
            return not bool(c.execute('SELECT 1 FROM latency_purge_queue LIMIT 1').fetchone())

    def start_maintenance(self, interval: float = 60.0, initial_delay: float = 5.0) -> None:
        """Start the background latency rollup / retention / cache keep-warm loop."""
        if self._maint_thread is not None:
            return
        th = Thread(target=self._maintenance_loop, args=(interval, initial_delay), name='hop-latency-maint', daemon=True)
        self._maint_thread = th
        th.start()

    def _maintenance_loop(self, interval: float, initial_delay: float) -> None:
        if self._maint_stop.wait(initial_delay):
            return
        while not self._closing:
            started = time.monotonic()
            try:
                with self._latency_maint_lock:
                    stats = run_latency_maintenance(self.connection, stop_event=self._maint_stop)
                if stats.get('rolled_5m', 0) > 50000 or stats.get('purged_raw') or stats.get('purged_queued'):
                    logging.info('Latency maintenance: %s (%.1fs)', stats, time.monotonic() - started)
            except Exception:
                logging.warning('Latency maintenance failed', exc_info=True)
            try:
                self._keep_caches_warm()
            except Exception:
                logging.debug('Cache keep-warm failed', exc_info=True)
            try:
                with self.connection() as c:
                    self.target_sample_counts(c, force=True)
            except Exception:
                logging.debug('Target count warm failed', exc_info=True)
            try:
                with self.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    evaluate_periodic_alerts(
                        c,
                        self.alert_dispatcher,
                        online_seconds=ONLINE_SECONDS,
                        server_started_at=self.started_at,
                    )
            except Exception:
                logging.warning('Periodic alert evaluation failed', exc_info=True)
            self._maybe_trigger_backup_async()
            if self._maint_stop.wait(interval):
                return

    def _maybe_trigger_backup_async(self) -> None:
        if self._closing:
            return
        if self._backup_thread is not None and self._backup_thread.is_alive():
            return
        def runner():
            try:
                maybe_run_scheduled_backup(Path(self.db), self.connection)
            except Exception:
                logging.warning('Scheduled SQLite backup failed', exc_info=True)
        th = Thread(target=runner, name='hop-auto-backup', daemon=True)
        self._backup_thread = th
        th.start()

    def _keep_caches_warm(self) -> None:
        """Rebuild public summary / matrix caches before they go stale so readers never block."""
        with self.connection() as c:
            pub_ids = [r['id'] for r in c.execute('SELECT id FROM nodes WHERE published=1 ORDER BY id').fetchall()]
        if not pub_ids or self._closing:
            return
        with self.live_lock:
            refresh_sum = not self._net_summary_refreshing
            refresh_mat = not self._net_matrix_refreshing
            if refresh_sum:
                self._net_summary_refreshing = True
            if refresh_mat:
                self._net_matrix_refreshing = True
        if refresh_sum:
            self._refresh_summary_async(pub_ids)
        if refresh_mat:
            self._refresh_matrix_async(pub_ids)

    def _warmup_caches(self) -> None:
        """Pre-populate public summary & matrix caches right after server boot."""
        if self._closing:
            return
        try:
            with self.connection() as c:
                pub_ids = [r['id'] for r in c.execute('SELECT id FROM nodes WHERE published=1 ORDER BY id').fetchall()]
            if not pub_ids or self._closing:
                return
            t_key = node_set_key(pub_ids)
            with self._summary_build_lock:
                with self.live_lock:
                    need_sum = self.network_summary_cache is None
                    ver = self.obs_version
                if need_sum and not self._closing:
                    with self.connection() as c:
                        summaries = build_network_summaries(c, pub_ids)
                    with self.live_lock:
                        if self.network_summary_cache is None:
                            self.network_summary_cache = (t_key, ver, time.monotonic(), summaries)
            with self._matrix_build_lock:
                with self.live_lock:
                    need_mat = self.network_matrix_cache is None
                    ver = self.obs_version
                if need_mat and not self._closing:
                    with self.connection() as c:
                        matrix = build_network_matrix(c, pub_ids)
                    with self.live_lock:
                        if self.network_matrix_cache is None:
                            self.network_matrix_cache = (t_key, ver, time.monotonic(), matrix)
        except Exception:
            logging.debug('Background cache warmup skipped', exc_info=True)
