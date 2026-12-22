"""The Hop service: one process that answers the pages, the API and the agents."""
from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Event, Lock, RLock, Thread
from urllib.parse import urlsplit

from hop.accounts import digest, ensure_admin_account
from hop.api.handler import Handler
from hop.audit import audit
from hop.catalogs.intl import builtin_intl_targets, sync_intl_targets
from hop.catalogs.zstatic import builtin_zstatic_targets, sync_zstatic_targets
from hop.database import prepare_database
from hop.forwarding.bridge import ForwarderBridgeClient
from hop.forwarding.orchestrator import ForwarderRouteOrchestrator
from hop.forwarding.proxy import ForwarderCompanionServer, ForwarderTunnelTracker
from hop.heartbeats import Heartbeats
from hop.live import SseBroadcaster
from hop.maintenance import Maintenance
from hop.mcp.server import McpRuntime
from hop.monitoring.alerts import AlertDispatcher, TELEGRAM_API_BASE
from hop.monitoring.target_geo import default_geo_country_lookup
from hop.network import NetworkCache
from hop.nodes.agents import read_latest_agent_version
from hop.paths import AGENT_SCRIPT, RESET_PASSWORD_COMMAND, STATIC_FILES


MAX_HTTP_WORKERS = 64
MAX_HTTP_INFLIGHT = 256


def high_memory_host() -> bool:
    if sys.platform.startswith('linux'):
        try:
            with open('/proc/meminfo', encoding='ascii') as info:
                for line in info:
                    if line.startswith('MemTotal:'):
                        return int(line.split()[1]) >= 3584 * 1024
        except (OSError, IndexError, ValueError):
            logging.warning('Unable to determine host RAM, using small SQLite caches')
    return False


def _sqlite_setting(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        logging.warning('Invalid %s, using %d', name, default)
        return default


class HopServer(Heartbeats, NetworkCache, Maintenance, ThreadingHTTPServer):
    daemon_threads = True
    bgp_slot = BoundedSemaphore(1)

    @property
    def admin_url(self):
        return self._admin_url or self.public_url

    def __init__(self, address, db, admin=None, public_url='http://127.0.0.1:8080', *, fast_lane: bool | None = None, auto_seed_cn=None, admin_url=None, admin_username='admin', admin_password=None, telegram_api_base=TELEGRAM_API_BASE, forwarder_bridge: ForwarderBridgeClient | None = None, geo_lookup_fn=None, forwarder_proxy_bind: str | None = None, forwarder_proxy_port: int | None = None):
        self.db = str(db)
        self.forwarder_bridge = ForwarderBridgeClient() if forwarder_bridge is None else forwarder_bridge
        self.forwarder_tunnels = ForwarderTunnelTracker(self)
        self.forwarder_orchestrator = ForwarderRouteOrchestrator(
            self.forwarder_bridge,
            audit_callback=self._record_forwarder_async_audit,
        )
        self.forwarder_bridge.on_session_revoked = self.forwarder_orchestrator.invalidate_session
        self.forwarder_companion: ForwarderCompanionServer | None = None
        self._forwarder_companion_thread: Thread | None = None
        self.forwarder_link_lock = Lock()
        self.geo_lookup_fn = default_geo_country_lookup if geo_lookup_fn is None else geo_lookup_fn
        self.target_geo_cache: dict[str, tuple[str, float]] = {}
        high_memory = high_memory_host()
        self._mmap_size = _sqlite_setting('HOP_SQLITE_MMAP_MB', 2048 if high_memory else 0) * 1024**2
        self._cache_kb = _sqlite_setting('HOP_SQLITE_CACHE_KB', 131072 if high_memory else 8000)
        self._journal_limit = (64 if high_memory else 16) * 1024**2
        self.fast_lane = public_url.startswith('https://') if fast_lane is None else fast_lane
        self.settings_version = 1
        self._history_bucket = None
        self.node_runtime: dict[int, dict] = {}
        self._agent_nodes: dict[str, int] = {}
        # Serialize credential changes, ledger commits and the start of reader snapshots.
        # Never wait for a SQLite writer while holding live_lock.
        self._heartbeat_lock = RLock()
        self._flush_thread = None
        self.started_at = time.time()
        self.latest_agent_version = read_latest_agent_version(AGENT_SCRIPT)
        self.admin_digest = digest(admin) if (isinstance(admin, str) and admin) else None
        self.public_url = public_url.rstrip('/')
        self._admin_url = admin_url.rstrip('/') if admin_url else None
        if self.forwarder_bridge.enabled:
            fb_pub = (self.forwarder_bridge.public_url or '').strip().rstrip('/')
            if not fb_pub:
                self.forwarder_bridge.public_url = f'{self.admin_url}/fl'
            else:
                fb_sp = urlsplit(fb_pub)
                fb_origin = f'{fb_sp.scheme.lower()}://{fb_sp.netloc.lower()}'
                known_origins = {
                    f'{urlsplit(u).scheme.lower()}://{urlsplit(u).netloc.lower()}'
                    for u in (self.admin_url, self.public_url) if u
                }
                if fb_origin in known_origins and not fb_sp.path.rstrip('/'):
                    self.forwarder_bridge.public_url = f'{self.admin_url}/fl'
        self.initial_credentials: tuple[str, str] | None = None
        self.login_failures: dict[str, list[float]] = {}
        self.global_login_failures: list[float] = []
        self.last_login_alert_at: float = 0.0
        self.live_telemetry = {}
        self.speed_triggers = {}
        self.ipquality_triggers = {}
        self.benchmark_triggers = {}
        self.bgp_triggers = {}
        self.route_triggers = {}
        self.route_trigger_opts = {}
        self.block_triggers = {}
        self.agent_upgrade_triggers = {}
        self.forward_enroll_tasks: dict[int, dict[str, object]] = {}
        self.last_task_runs: dict[str, dict[int, int]] = {
            'speedtest': {},
            'ipquality': {},
            'benchmark': {},
            'bgp': {},
            'route': {},
            'block': {},
        }
        self.latency_cache = {}
        self.compare_latency_cache = {}
        self.pulses_cache = {}
        self.live_latencies = {}
        self.public_nodes_cache = None
        self.public_live_cache = None
        self.report_summary_cache = None
        self.route_detail_cache = {}
        self.traffic_cache = None
        self.admin_traffic_cache = None
        self.network_summary_cache = None
        self.network_matrix_cache = None
        self._net_summary_refreshing = False
        self._net_matrix_refreshing = False
        self._summary_build_lock = Lock()
        self._matrix_build_lock = Lock()
        self._http_inflight = 0
        self._http_inflight_lock = Lock()
        self._http_pool = ThreadPoolExecutor(max_workers=MAX_HTTP_WORKERS, thread_name_prefix='hop-http')
        self.obs_version = 0
        self.peer_probe_queue = {}
        self.peer_probe_results = {}
        self._closing = False
        self._warmup_thread = None
        self._maint_thread = None
        self._backup_thread = None
        self._purge_thread: Thread | None = None
        self._latency_maint_lock = Lock()
        self._purge_wake = Event()
        self._maint_stop = Event()
        self.target_counts_cache = None
        self.live_lock = RLock()
        self.alert_dispatcher = AlertDispatcher(
            self.connection,
            public_url=self.public_url,
            telegram_api_base=telegram_api_base,
        )
        self.mcp_runtime = McpRuntime(self)
        if auto_seed_cn is None:
            env_seed = os.environ.get('HOP_AUTO_SEED_CN', '').strip().lower()
            if env_seed in ('1', 'true', 'yes', 'on'):
                auto_seed_cn = True
            elif env_seed in ('0', 'false', 'no', 'off'):
                auto_seed_cn = False
            else:
                auto_seed_cn = public_url.startswith('https://')
        self.assets = {url: file.read_bytes() for url, file in STATIC_FILES.items()}
        self.public_bundle_assets: dict[str, tuple[bytes, str]] = {}
        pub_dir_env = os.environ.get('HOP_SERVE_PUBLIC_DIR', '').strip()
        if pub_dir_env:
            pub_dir = Path(pub_dir_env)
            if (pub_dir / 'index.html').is_file():
                self.assets['/'] = (pub_dir / 'index.html').read_bytes()
                assets_sub = pub_dir / 'assets'
                if assets_sub.is_dir():
                    for asset_file in assets_sub.iterdir():
                        if asset_file.is_file() and not asset_file.is_symlink():
                            mime = 'text/css' if asset_file.suffix == '.css' else (
                                'text/javascript' if asset_file.suffix == '.js' else 'application/octet-stream'
                            )
                            self.public_bundle_assets[f'/assets/{asset_file.name}'] = (asset_file.read_bytes(), mime)
        self.latest_agent_sha256 = hashlib.sha256(self.assets['/agent.py']).hexdigest()
        # Fingerprint admin assets so browsers can cache them long-term; the
        # no-store admin HTML always points at the current build's hash.
        self.asset_versions = {url: hashlib.sha256(self.assets[url]).hexdigest()[:12] for url in ('/admin.js', '/admin.css')}
        self.assets['/admin'] = (self.assets['/admin']
            .replace(b'href="/admin.css"', f'href="/admin.css?v={self.asset_versions["/admin.css"]}"'.encode())
            .replace(b'src="/admin.js"', f'src="/admin.js?v={self.asset_versions["/admin.js"]}"'.encode()))
        if self.admin_url != self.public_url:
            front_attr = f'data-public-front href="{self.public_url}/"'.encode('utf-8')
            self.assets['/admin'] = self.assets['/admin'].replace(b'data-public-front href="/"', front_attr)
            # A separate admin address stays private: the public page drops its way into the admin.
            self.assets['/'] = self.assets['/'].replace(b'data-live-admin href="/admin"', b'data-live-admin hidden')
        self.assets['/admin'] = self.assets['/admin'].replace(
            b'__HOP_RESET_CMD__', RESET_PASSWORD_COMMAND.encode('utf-8')
        )
        with self.connection() as c:
            prepare_database(c)
            init_pw = admin_password if admin_password is not None else (admin if (isinstance(admin, str) and admin) else None)
            init_must = False if init_pw else True
            uname, plain_pw = ensure_admin_account(c, admin_username or 'admin', init_pw, must_change=init_must)
            if plain_pw is not None:
                self.initial_credentials = (uname, plain_pw)
                audit(c, 'admin_init')
            has_pending_purge = bool(c.execute('SELECT 1 FROM latency_purge_queue LIMIT 1').fetchone())
            if auto_seed_cn and c.execute("SELECT count(*) FROM observation_targets WHERE category='cn'").fetchone()[0] == 0:
                sync_zstatic_targets(c, builtin_zstatic_targets('dualstack'))
                audit(c, 'target_sync_zstatic')
            if auto_seed_cn and c.execute("SELECT count(*) FROM observation_targets WHERE category='intl'").fetchone()[0] == 0:
                sync_intl_targets(c, builtin_intl_targets())
                audit(c, 'target_sync_intl')
            if auto_seed_cn and not c.execute("SELECT 1 FROM app_settings WHERE key='migrated_auto_builtin_targets_v1'").fetchone():
                c.execute("UPDATE observation_targets SET enabled=1 WHERE category IN ('cn','intl') AND enabled=0")
                c.execute(
                    "INSERT INTO app_settings(key,value) VALUES('migrated_auto_builtin_targets_v1','1') "
                    'ON CONFLICT(key) DO UPDATE SET value=excluded.value'
                )
            for kind_key, sql_q in (
                ('speedtest', 'SELECT node_id, MAX(round_at) FROM speed_samples GROUP BY node_id'),
                ('ipquality', "SELECT node_id, MAX(collected_at) FROM node_reports WHERE kind='ipquality' GROUP BY node_id"),
                ('bgp', "SELECT node_id, MAX(collected_at) FROM node_reports WHERE kind='bgp' GROUP BY node_id"),
                ('benchmark', 'SELECT node_id, MAX(measured_at) FROM benchmark_samples GROUP BY node_id'),
                ('route', 'SELECT node_id, MAX(measured_at) FROM route_traces GROUP BY node_id'),
                ('block', 'SELECT node_id, MAX(checked_at) FROM block_checks GROUP BY node_id'),
            ):
                for nr in c.execute(sql_q).fetchall():
                    if nr[0] is not None and nr[1] is not None:
                        self.last_task_runs[kind_key][int(nr[0])] = int(nr[1])
        super().__init__(address, Handler)
        comp_bind = (
            (os.environ.get('HOP_FORWARDER_PROXY_BIND', '127.0.0.1').strip() or '127.0.0.1')
            if forwarder_proxy_bind is None
            else forwarder_proxy_bind
        )
        if forwarder_proxy_port is None:
            raw_comp_port = os.environ.get('HOP_FORWARDER_PROXY_PORT', '0').strip()
            comp_port = int(raw_comp_port) if raw_comp_port.isdigit() else 0
        else:
            comp_port = int(forwarder_proxy_port)
        if comp_port > 0 and self.forwarder_bridge.enabled:
            try:
                self.start_forwarder_companion(comp_bind, comp_port)
            except Exception:
                super().server_close()
                raise
        self.alert_dispatcher.start()
        self.sse = SseBroadcaster(self)
        if self.fast_lane:
            self._flush_thread = Thread(target=self._flush_loop, name='hop-hb-flush', daemon=True)
            self._flush_thread.start()
        if has_pending_purge:
            self.wake_latency_purge()

    def _record_forwarder_async_audit(self, action: str, target_name: str, detail: str) -> None:
        """Persist non-blocking async route deletion or leftover warnings to audit_events."""
        if self._closing:
            return
        try:
            with self.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                audit(c, action, target_name=target_name[:100], detail=detail[:240])
        except sqlite3.Error:
            pass

    def start_forwarder_companion(self, bind: str = '127.0.0.1', port: int = 0) -> int:
        """Start the optional companion forwarder proxy listener and return its bound port."""
        if self.forwarder_companion is not None:
            return int(self.forwarder_companion.server_port)
        companion = ForwarderCompanionServer((bind, port), self)
        th = Thread(
            target=companion.serve_forever,
            args=(0.05,),
            name='hop-forwarder-companion',
            daemon=True,
        )
        self.forwarder_companion = companion
        self._forwarder_companion_thread = th
        th.start()
        return int(companion.server_port)

    @contextmanager
    def node_mutation(self):
        """Commit pending bytes with the edit, then invalidate only affected credentials."""
        with self._heartbeat_lock:
            affected = set()
            with self.connection() as c:
                c.execute('BEGIN IMMEDIATE')

                def prepare(*node_ids):
                    for nid in node_ids:
                        if nid in affected:
                            continue
                        affected.add(nid)
                        with self.live_lock:
                            rt = self.node_runtime.get(nid)
                        if rt and rt['dirty']:
                            self._write_dirty(c, rt)

                yield c, prepare
            with self.live_lock:
                for nid in affected:
                    self._evict_runtime(nid)
                self.settings_version += 1
                self.traffic_cache = self.admin_traffic_cache = None
                self.public_nodes_cache = self.public_live_cache = None

    def settings_changed(self):
        with self.live_lock:
            self.settings_version += 1

    def targets_changed(self, nid=None):
        self.settings_changed()
        self.bump_obs_version(invalidate=True)
        self.admin_event('targets_changed', nid)
        self.invalidate_event('targets', nid)

    def admin_event(self, kind, nid=None):
        self.sse.emit('admin', 'admin_event', {'kind': kind, 'node_id': nid, 'at': int(time.time())})

    def invalidate_event(self, scope, nid=None):
        self.sse.emit('public', 'invalidate', {'scope': scope, 'node_id': nid, 'at': int(time.time())})

    def node_changed(self, nid=None):
        self.admin_event('node_changed', nid)
        self.invalidate_event('nodes', nid)

    def shutdown(self):
        if getattr(self, 'forwarder_companion', None) is not None:
            try:
                self.forwarder_companion.shutdown()
            except Exception:
                pass
        self.sse.stop()
        self.forwarder_tunnels.stop()
        if hasattr(self, 'forwarder_orchestrator'):
            self.forwarder_orchestrator.stop()
        super().shutdown()

    def server_close(self):
        self._closing = True
        self._maint_stop.set()
        self._purge_wake.set()
        if getattr(self, 'forwarder_companion', None) is not None:
            try:
                self.forwarder_companion.shutdown()
            except Exception:
                pass
            if self._forwarder_companion_thread is not None and self._forwarder_companion_thread.is_alive():
                self._forwarder_companion_thread.join(timeout=1.5)
            try:
                self.forwarder_companion.server_close()
            except Exception:
                pass
            self.forwarder_companion = None
        if hasattr(self, 'sse'):
            self.sse.stop()
        if hasattr(self, 'forwarder_tunnels'):
            self.forwarder_tunnels.stop()
        if hasattr(self, 'forwarder_orchestrator'):
            self.forwarder_orchestrator.stop()
        self._http_pool.shutdown(wait=True)
        if self._flush_thread is not None:
            self._flush_thread.join()
        self.flush_dirty_heartbeats(force=True)
        self.alert_dispatcher.stop()
        if self._warmup_thread is not None and self._warmup_thread.is_alive():
            self._warmup_thread.join(timeout=2.0)
        if self._purge_thread is not None and self._purge_thread.is_alive():
            self._purge_thread.join(timeout=3.0)
        if self._maint_thread is not None and self._maint_thread.is_alive():
            self._maint_thread.join(timeout=2.0)
        if self._backup_thread is not None and self._backup_thread.is_alive():
            self._backup_thread.join(timeout=3.0)
        super().server_close()

    def record_task_run(self, kind: str, node_id: int, at_ts: int) -> None:
        """Record the latest successful completion timestamp of a periodic heavy task for a node."""
        with self.live_lock:
            bucket = self.last_task_runs.get(kind)
            if bucket is not None and at_ts > bucket.get(node_id, 0):
                bucket[node_id] = int(at_ts)
                self.settings_version += 1
        self.admin_event(f'{kind}_done', node_id)
        self.invalidate_event(kind, node_id)

    def forget_node(self, node_id: int) -> None:
        """Drop everything held in memory about a deleted machine."""
        with self.live_lock:
            for held in (
                self.live_telemetry, self.live_latencies, self.speed_triggers, self.ipquality_triggers,
                self.benchmark_triggers, self.bgp_triggers, self.route_triggers, self.route_trigger_opts,
                self.block_triggers, self.agent_upgrade_triggers, self.forward_enroll_tasks,
            ):
                held.pop(node_id, None)
            self.traffic_cache = None
            self.admin_traffic_cache = None
        self.clear_node_peer_state(node_id)
        self.clear_node_task_runs(node_id)

    def clear_node_task_runs(self, node_id: int) -> None:
        """Drop cached periodic task timestamps when a node is re-enrolled or deleted."""
        with self.live_lock:
            for bucket in self.last_task_runs.values():
                bucket.pop(node_id, None)

    def process_request(self, request, client_address):
        with self._http_inflight_lock:
            if self._closing or self._http_inflight >= MAX_HTTP_INFLIGHT:
                self.shutdown_request(request)
                return
            self._http_inflight += 1
        try:
            self._http_pool.submit(self._run_pooled_request, request, client_address)
        except RuntimeError:
            with self._http_inflight_lock:
                self._http_inflight = max(0, self._http_inflight - 1)
            self.shutdown_request(request)

    def _run_pooled_request(self, request, client_address):
        handler = None
        try:
            handler = self.RequestHandlerClass(request, client_address, self)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            if not getattr(handler, '_sse_detached', False):
                self.shutdown_request(request)
            with self._http_inflight_lock:
                self._http_inflight = max(0, self._http_inflight - 1)

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(10)
        return sock, address

    @contextmanager
    def connection(self):
        c = sqlite3.connect(self.db, timeout=25.0)
        c.row_factory = sqlite3.Row
        try:
            c.execute('PRAGMA busy_timeout=25000')
            c.execute('PRAGMA synchronous=NORMAL')
            c.execute(f'PRAGMA journal_size_limit={self._journal_limit}')
            c.execute('PRAGMA temp_store=MEMORY')
            c.execute(f'PRAGMA cache_size=-{self._cache_kb}')
            c.execute(f'PRAGMA mmap_size={self._mmap_size}')
            with c:
                yield c
        finally:
            c.close()
