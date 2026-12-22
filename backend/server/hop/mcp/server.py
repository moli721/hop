"""Native Model Context Protocol (MCP) Streamable HTTP server, multi-token security, and 18 ops tools."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import math
import re
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import quote as url_quote, urlsplit

from hop import __version__
from hop.monitoring.alerts import query_alert_logs
from hop.checks.benchmark import query_node_benchmarks
from hop.checks.block import query_block_summaries
from hop.forwarding.bridge import ForwarderBridgeError
from hop.forwarding.orchestrator import (
    RESERVATION_WAIT_TIMEOUT,
    ReservationTimeoutError,
    extract_input_nodes,
    extract_name_key,
    extract_route_nodes,
    is_deployable_changed,
    is_old_route_unhealthy,
    sanitize_read_payload,
)
from hop.forwarding.proxy import is_public_only_host
from hop.monitoring.latency_rollup import enqueue_latency_purge
from hop.monitoring.observations import (
    CN_CARRIERS,
    MAX_TARGETS,
    RANGE_WINDOWS,
    build_compare_latency,
    build_node_latency_detail,
    build_node_route_changes,
    build_node_routes,
    infer_custom_target_family,
    validate_target,
)
from hop.catalogs.speed import build_node_speedtests, load_speed_config
from hop.monitoring.traffic_ledger import (
    BEIJING_TZ,
    CN_PROVINCE_SET,
    apply_cycle_reset_offset,
    apply_cycle_used_target,
    evaluate_quotas_batch,
    format_bytes_human,
    parse_tests_config,
    parse_traffic_config,
    query_daily_traffic_ledger,
    serialize_tests_config,
    serialize_traffic_config,
    validate_tests_config,
    validate_traffic_config,
)

SUPPORTED_MCP_VERSIONS: tuple[str, ...] = ('2025-06-18', '2025-03-26', '2024-11-05')
DEFAULT_MCP_VERSION = '2025-06-18'
MCP_SERVER_NAME = 'hop'
MCP_SERVER_VERSION = __version__
MCP_INSTRUCTIONS = (
    'Hop 原生运维与网络观测 MCP 服务。'
    '提供集群与单机实时遥测、国内三网分时/晚高峰延迟、单线程测速、去回程路由追踪、'
    '流媒体/AI 解锁与封锁检测、流量账本与智能选机推荐，以及转发链路/代理节点/订阅编排与受控节点 SSH 诊断。'
)

MCP_TOKEN_RE = re.compile(r'pmcp_[A-Za-z0-9_-]{43}\Z')
DUMMY_MCP_TOKEN_HASH = hashlib.sha256(b'pmcp_dummy_timing_guard_constant_compare').hexdigest()

MAX_MCP_TOKENS = 32
MAX_MCP_BODY_BYTES = 262144
MAX_MCP_BATCH_SIZE = 32
MAX_MCP_SESSIONS = 512
MCP_SESSION_TTL_SEC = 86400.0

MCP_RATE_WINDOW_SEC = 300.0
MCP_RATE_IP_MAX = 15
MCP_RATE_GLOBAL_MAX = 60
MCP_ALERT_IP_ATTEMPTS = 8
MCP_ALERT_GLOBAL_ATTEMPTS = 25
MCP_ALERT_COOLDOWN_SEC = 900.0

MCP_NON_NODE_AUDIT_ACTIONS: frozenset[str] = frozenset({
    'mcp_token_create',
    'mcp_token_update',
    'mcp_token_revoke',
    'mcp_auth_failed',
})

MCP_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS mcp_tokens(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  token_prefix TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  scope TEXT NOT NULL DEFAULT 'read' CHECK(scope IN ('read','write')),
  allow_ssh INTEGER NOT NULL DEFAULT 0 CHECK(allow_ssh IN (0,1)),
  enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  last_used_at INTEGER,
  last_used_ip TEXT NOT NULL DEFAULT '',
  last_tool TEXT NOT NULL DEFAULT '',
  call_count INTEGER NOT NULL DEFAULT 0
)
"""
MCP_INDEX_SQL = 'CREATE INDEX IF NOT EXISTS mcp_tokens_enabled_idx ON mcp_tokens(enabled)'


def ensure_mcp_schema(c: sqlite3.Connection) -> None:
    """Create mcp_tokens table and supporting index inside caller's transaction."""
    c.execute(MCP_TABLE_SQL)
    c.execute(MCP_INDEX_SQL)


class _ToolError(Exception):
    """Structured MCP tool execution error rendered with isError=True."""

    def __init__(self, message: str, *, code: str = 'tool_error', extra: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.extra = extra or {}


class McpAuthRateLimiter:
    """Independent sliding-window brute-force limiter for MCP Bearer token checks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ip_failures: dict[str, list[float]] = {}
        self._global_failures: list[float] = []
        self._last_alert_at: float = 0.0

    def check(self, ip: str) -> tuple[bool, int, str]:
        """Return (allowed, retry_after_sec, reason) before verifying a token."""
        now_m = time.monotonic()
        with self._lock:
            hist = [ts for ts in self._ip_failures.get(ip, ()) if now_m - ts < MCP_RATE_WINDOW_SEC]
            if hist:
                self._ip_failures[ip] = hist
            else:
                self._ip_failures.pop(ip, None)
            if len(hist) >= MCP_RATE_IP_MAX:
                wait_sec = max(1, int(math.ceil(MCP_RATE_WINDOW_SEC - (now_m - hist[0]))))
                return False, wait_sec, f'MCP 鉴权失败次数过多，请 {wait_sec} 秒后再试'

            g_hist = [ts for ts in self._global_failures if now_m - ts < MCP_RATE_WINDOW_SEC]
            self._global_failures = g_hist
            if len(g_hist) >= MCP_RATE_GLOBAL_MAX:
                wait_sec = max(1, int(min(60.0, math.ceil(MCP_RATE_WINDOW_SEC - (now_m - g_hist[0])))))
                return False, wait_sec, f'MCP 全局防爆破保护已触发，请 {wait_sec} 秒后再试'
        return True, 0, ''

    def record_failure(self, ip: str) -> tuple[int, int, bool]:
        """Record one failed Bearer authentication and return (ip_cnt, global_cnt, should_alert)."""
        now_m = time.monotonic()
        should_alert = False
        with self._lock:
            hist = [ts for ts in self._ip_failures.get(ip, ()) if now_m - ts < MCP_RATE_WINDOW_SEC]
            hist.append(now_m)
            self._ip_failures[ip] = hist
            ip_cnt = len(hist)
            if len(self._ip_failures) > 512:
                stale = [
                    k for k, v in self._ip_failures.items()
                    if not v or (now_m - v[-1]) >= MCP_RATE_WINDOW_SEC
                ]
                for k in stale:
                    self._ip_failures.pop(k, None)

            g_hist = [ts for ts in self._global_failures if now_m - ts < MCP_RATE_WINDOW_SEC]
            g_hist.append(now_m)
            self._global_failures = g_hist
            g_cnt = len(g_hist)

            if (ip_cnt >= MCP_ALERT_IP_ATTEMPTS or g_cnt >= MCP_ALERT_GLOBAL_ATTEMPTS) and (
                self._last_alert_at == 0.0 or (now_m - self._last_alert_at) >= MCP_ALERT_COOLDOWN_SEC
            ):
                self._last_alert_at = now_m
                should_alert = True
        return ip_cnt, g_cnt, should_alert

    def clear_ip(self, ip: str) -> None:
        """Reset failure history for ip after a valid active token authentication."""
        with self._lock:
            self._ip_failures.pop(ip, None)


class McpSessionStore:
    """Bounded LRU session registry binding Mcp-Session-Id to mcp_tokens.id."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def create(self, token_id: int, protocol_version: str) -> str:
        """Issue a fresh session ID bound to token_id."""
        sid = secrets.token_urlsafe(24)
        now_m = time.monotonic()
        with self._lock:
            self._prune_locked(now_m)
            while len(self._sessions) >= MAX_MCP_SESSIONS:
                self._sessions.popitem(last=False)
            self._sessions[sid] = {
                'token_id': int(token_id),
                'protocol_version': protocol_version,
                'created_mono': now_m,
                'seen_mono': now_m,
            }
        return sid

    def get(self, sid: str) -> dict[str, Any] | None:
        """Lookup an active session and refresh its LRU recency."""
        if not sid or len(sid) > 128:
            return None
        now_m = time.monotonic()
        with self._lock:
            entry = self._sessions.get(sid)
            if entry is None:
                return None
            if (now_m - float(entry['seen_mono'])) >= MCP_SESSION_TTL_SEC:
                self._sessions.pop(sid, None)
                return None
            entry['seen_mono'] = now_m
            self._sessions.move_to_end(sid)
            return dict(entry)

    def delete(self, sid: str) -> None:
        """Remove a specific session ID."""
        if not sid:
            return
        with self._lock:
            self._sessions.pop(sid, None)

    def evict_for_token(self, token_id: int) -> int:
        """Evict all active sessions belonging to token_id upon disable/revoke."""
        tid = int(token_id)
        with self._lock:
            victims = [sid for sid, meta in self._sessions.items() if meta.get('token_id') == tid]
            for sid in victims:
                self._sessions.pop(sid, None)
            return len(victims)

    def _prune_locked(self, now_m: float) -> None:
        stale = [
            sid for sid, meta in self._sessions.items()
            if (now_m - float(meta['seen_mono'])) >= MCP_SESSION_TTL_SEC
        ]
        for sid in stale:
            self._sessions.pop(sid, None)


def _clean_token_name(raw: object) -> str:
    if not isinstance(raw, str):
        raise ValueError('密钥名称格式错误')
    cleaned = ''.join(ch for ch in raw.strip() if ord(ch) >= 32)
    if not (1 <= len(cleaned) <= 64):
        raise ValueError('密钥名称长度须为 1–64 个字符')
    return cleaned


def _index_block_list(entries: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    """Index query_block_summaries per-node list by 'ipv4' / 'ipv6'."""
    out: dict[str, dict[str, Any]] = {}
    for item in entries or ():
        if not isinstance(item, dict):
            continue
        fam_num = item.get('family')
        if fam_num == 4:
            out['ipv4'] = item
        elif fam_num == 6:
            out['ipv6'] = item
    return out


def _serialize_token_row(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    return {
        'id': int(r['id']),
        'name': str(r['name']),
        'token_prefix': str(r['token_prefix']),
        'scope': str(r['scope']),
        'allow_ssh': bool(r['allow_ssh']),
        'enabled': bool(r['enabled']),
        'created_at': int(r['created_at']),
        'updated_at': int(r['updated_at']),
        'last_used_at': int(r['last_used_at']) if r['last_used_at'] is not None else None,
        'last_used_ip': str(r['last_used_ip'] or ''),
        'last_tool': str(r['last_tool'] or ''),
        'call_count': int(r['call_count'] or 0),
    }


def _validate_schema_value(prop_name: str, val: Any, spec: dict[str, Any]) -> None:
    """Validate a single argument value against its JSON Schema property definition."""
    expected_type = spec.get('type')
    if expected_type == 'string':
        if not isinstance(val, str):
            raise _ToolError(f'参数 {prop_name} 须为字符串', code='invalid_params')
        if 'enum' in spec and val not in spec['enum']:
            allowed = ' / '.join(str(x) for x in spec['enum'])
            raise _ToolError(f'参数 {prop_name} 仅支持：{allowed}', code='invalid_params')
        max_len = spec.get('maxLength')
        if isinstance(max_len, int) and len(val) > max_len:
            raise _ToolError(f'参数 {prop_name} 长度不能超过 {max_len} 字符', code='invalid_params')
    elif expected_type == 'integer':
        if type(val) is not int:
            raise _ToolError(f'参数 {prop_name} 须为整数', code='invalid_params')
        if 'minimum' in spec and val < spec['minimum']:
            raise _ToolError(f'参数 {prop_name} 不能小于 {spec["minimum"]}', code='invalid_params')
        if 'maximum' in spec and val > spec['maximum']:
            raise _ToolError(f'参数 {prop_name} 不能大于 {spec["maximum"]}', code='invalid_params')
    elif expected_type == 'number':
        if type(val) not in (int, float) or not math.isfinite(float(val)):
            raise _ToolError(f'参数 {prop_name} 须为有效数字', code='invalid_params')
        if 'minimum' in spec and float(val) < float(spec['minimum']):
            raise _ToolError(f'参数 {prop_name} 不能小于 {spec["minimum"]}', code='invalid_params')
        if 'maximum' in spec and float(val) > float(spec['maximum']):
            raise _ToolError(f'参数 {prop_name} 不能大于 {spec["maximum"]}', code='invalid_params')
    elif expected_type == 'boolean':
        if type(val) is not bool:
            raise _ToolError(f'参数 {prop_name} 须为布尔值', code='invalid_params')
    elif expected_type == 'array':
        if not isinstance(val, list):
            raise _ToolError(f'参数 {prop_name} 须为数组', code='invalid_params')
        max_items = spec.get('maxItems')
        if isinstance(max_items, int) and len(val) > max_items:
            raise _ToolError(f'参数 {prop_name} 最多包含 {max_items} 项', code='invalid_params')
        item_spec = spec.get('items')
        if isinstance(item_spec, dict):
            for idx, elem in enumerate(val):
                _validate_schema_value(f'{prop_name}[{idx}]', elem, item_spec)
    elif expected_type == 'object':
        if not isinstance(val, dict):
            raise _ToolError(f'参数 {prop_name} 须为对象', code='invalid_params')


def _validate_tool_arguments(schema: dict[str, Any], args: dict[str, Any]) -> None:
    """Enforce required fields, property types, and additionalProperties=False."""
    props = schema.get('properties') or {}
    required = schema.get('required') or ()
    for req_key in required:
        if req_key not in args or args[req_key] is None:
            raise _ToolError(f'缺少必填参数：{req_key}', code='invalid_params')
    if schema.get('additionalProperties') is False:
        unknown = [k for k in args if k not in props]
        if unknown:
            raise _ToolError(f'不支持的未知参数：{unknown[0]}', code='invalid_params')
    for k, v in args.items():
        if v is None:
            continue
        spec = props.get(k)
        if isinstance(spec, dict):
            _validate_schema_value(k, v, spec)


def _read_bounded_http_body(handler: Any, max_bytes: int = MAX_MCP_BODY_BYTES) -> bytes:
    """Read POST JSON body supporting both Content-Length and chunked transfer up to max_bytes."""
    te = (handler.headers.get('Transfer-Encoding') or '').strip().lower()
    if te:
        if te != 'chunked':
            raise ValueError('bad_length')
        chunks: list[bytes] = []
        total = 0
        while True:
            line = handler.rfile.readline(128)
            if not line:
                raise ValueError('bad_chunk')
            head = line.strip().split(b';', 1)[0]
            try:
                csize = int(head, 16)
            except ValueError as exc:
                raise ValueError('bad_chunk') from exc
            if csize < 0:
                raise ValueError('bad_chunk')
            if csize == 0:
                # Consume trailing CRLF / headers
                while True:
                    tail = handler.rfile.readline(256)
                    if not tail or tail in (b'\r\n', b'\n'):
                        break
                break
            if total + csize > max_bytes:
                raise OverflowError('too_large')
            data = handler.rfile.read(csize)
            if len(data) != csize:
                raise ValueError('bad_chunk')
            end_crlf = handler.rfile.read(2)
            if end_crlf not in (b'\r\n', b'\n'):
                if not end_crlf.startswith(b'\n'):
                    raise ValueError('bad_chunk')
            chunks.append(data)
            total += csize
        if total == 0:
            raise ValueError('empty_body')
        return b''.join(chunks)

    lengths = handler.headers.get_all('Content-Length', [])
    if len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,8}', lengths[0].strip()):
        raise ValueError('bad_length')
    size = int(lengths[0].strip())
    if size < 1:
        raise ValueError('empty_body')
    if size > max_bytes:
        raise OverflowError('too_large')
    raw = handler.rfile.read(size)
    if len(raw) != size:
        raise ValueError('bad_length')
    return raw


class McpRuntime:
    """Stateful/stateless Streamable HTTP MCP endpoint + multi-key manager + 18 tools."""

    def __init__(self, hop_server: Any) -> None:
        self.server = hop_server
        self.rate_limiter = McpAuthRateLimiter()
        self.session_store = McpSessionStore()
        self._tools: tuple[dict[str, Any], ...] = self._build_tool_registry()
        self._tool_map: dict[str, dict[str, Any]] = {t['name']: t for t in self._tools}

    # ------------------------------------------------------------------
    # Low-level HTTP response helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _send_empty(handler: Any, code: int, extra_headers: dict[str, str] | None = None) -> None:
        """Send 202/204 empty response with Content-Length: 0 and NO Content-Type header."""
        handler.send_response(code)
        handler.send_header('Content-Length', '0')
        handler.send_header('Cache-Control', 'no-store')
        handler.send_header('X-Content-Type-Options', 'nosniff')
        handler.send_header('Referrer-Policy', 'no-referrer')
        for hk, hv in (extra_headers or {}).items():
            handler.send_header(hk, hv)
        handler.end_headers()

    @staticmethod
    def _send_json(
        handler: Any,
        code: int,
        payload: Any,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        """Send compact UTF-8 JSON response without gzip overhead on small RPC envelopes."""
        raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        handler.send_response(code)
        handler.send_header('Content-Type', 'application/json; charset=utf-8')
        handler.send_header('Content-Length', str(len(raw)))
        handler.send_header('Cache-Control', 'no-store')
        handler.send_header('X-Content-Type-Options', 'nosniff')
        handler.send_header('Referrer-Policy', 'no-referrer')
        for hk, hv in (extra_headers or {}).items():
            handler.send_header(hk, hv)
        handler.end_headers()
        if handler.command != 'HEAD':
            handler.wfile.write(raw)

    def _is_allowed_origin(self, origin: str) -> bool:
        """Allow same-origin admin/public URLs and localhost loopback origins; block external web origins."""
        cleaned = origin.strip().rstrip('/')
        if not cleaned:
            return False
        allowed_exact = {self.server.admin_url.rstrip('/')}
        if not getattr(self.server, '_admin_url', None):
            allowed_exact.add(self.server.public_url.rstrip('/'))
        if cleaned in allowed_exact:
            return True
        parsed = urlsplit(cleaned)
        if parsed.scheme in ('http', 'https') and parsed.hostname in ('127.0.0.1', 'localhost', '::1'):
            return True
        return False

    # ------------------------------------------------------------------
    # Authentication & Rate Limiting
    # ------------------------------------------------------------------

    def authenticate_mcp_bearer(
        self, handler: Any
    ) -> tuple[dict[str, Any] | None, int, dict[str, str], str]:
        """Constant-time Bearer token authenticator with independent anti-bruteforce bucket."""
        ip = handler.client_ip()
        allowed, wait_sec, limit_msg = self.rate_limiter.check(ip)
        if not allowed:
            return None, 429, {'Retry-After': str(wait_sec)}, limit_msg

        auth_headers = handler.headers.get_all('Authorization', [])
        www_hdr = {'WWW-Authenticate': 'Bearer realm="hop-mcp"'}
        if not auth_headers:
            return None, 401, www_hdr, '缺少 Authorization: Bearer pmcp_... 凭据'

        raw_hdr = auth_headers[0] if len(auth_headers) == 1 else ''
        fmt_ok = raw_hdr.startswith('Bearer ')
        raw_tok = raw_hdr[7:].strip() if fmt_ok else ''
        tok_syntax_ok = bool(fmt_ok and MCP_TOKEN_RE.fullmatch(raw_tok))
        cand_hash = hashlib.sha256(raw_tok.encode('utf-8')).hexdigest()

        with self.server.connection() as c:
            rows = c.execute('SELECT * FROM mcp_tokens').fetchall()

        matched: dict[str, Any] | None = None
        if not rows:
            hmac.compare_digest(DUMMY_MCP_TOKEN_HASH, cand_hash)
        else:
            for r in rows:
                eq = hmac.compare_digest(str(r['token_hash']), cand_hash)
                if eq and tok_syntax_ok:
                    matched = dict(r)

        if matched is None or int(matched.get('enabled') or 0) != 1:
            ip_cnt, g_cnt, should_alert = self.rate_limiter.record_failure(ip)
            self._record_auth_failure_side_effects(ip, ip_cnt, g_cnt, should_alert)
            return None, 401, www_hdr, 'MCP 密钥无效或已停用'

        self.rate_limiter.clear_ip(ip)
        return matched, 200, {}, ''

    def _record_auth_failure_side_effects(
        self, ip: str, ip_cnt: int, g_cnt: int, should_alert: bool
    ) -> None:
        from hop import server as srv

        if ip_cnt in (1, 5, MCP_RATE_IP_MAX):
            try:
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    srv.audit(
                        c,
                        'mcp_auth_failed',
                        None,
                        target_name='MCP 接口',
                        detail=f'来源 IP {ip} · 近 5 分钟鉴权失败 {ip_cnt} 次',
                    )
            except sqlite3.Error:
                pass
        if should_alert:
            self.server.alert_dispatcher.enqueue(
                event_type='mcp_auth_bruteforce',
                rule_key='',
                node_id=None,
                node_name='',
                title='⚠️ MCP 接口连续鉴权失败告警',
                lines=[
                    f'来源地址：{ip}',
                    f'失败统计：该 IP 近 5 分钟连续失败 {ip_cnt} 次（全局累计 {g_cnt} 次）',
                    '系统已自动启用 MCP 独立防爆破限流保护。若非本人配置调试，请检查管理台「个人中心 → MCP 接入」密钥状态。',
                ],
                extra={'ip': ip, 'ip_failures': ip_cnt, 'global_failures': g_cnt},
            )

    # ------------------------------------------------------------------
    # HTTP Entrypoints (Streamable HTTP, stdio.py download, Admin CRUD)
    # ------------------------------------------------------------------

    def handle_http(self, handler: Any) -> None:
        """Handle /api/admin/mcp and /api/mcp according to MCP Streamable HTTP specification."""
        from hop import server as srv

        if is_public_only_host(handler):
            raise srv.Problem(404, '页面或接口不存在')

        origins = handler.headers.get_all('Origin', [])
        if origins:
            if len(origins) != 1 or not self._is_allowed_origin(origins[0]):
                self._send_json(
                    handler,
                    403,
                    {
                        'jsonrpc': '2.0',
                        'id': None,
                        'error': {'code': -32001, 'message': 'Origin 未授权访问 MCP 接口'},
                    },
                )
                return

        token_row, status_code, extra_hdrs, err_msg = self.authenticate_mcp_bearer(handler)
        if token_row is None:
            self._send_json(
                handler,
                status_code,
                {
                    'jsonrpc': '2.0',
                    'id': None,
                    'error': {'code': -32000, 'message': err_msg},
                },
                extra_headers=extra_hdrs,
            )
            return

        method = handler.command
        if method == 'GET':
            self._send_json(
                handler,
                405,
                {'error': 'Method Not Allowed: standalone GET SSE stream is not enabled'},
                extra_headers={'Allow': 'POST, DELETE'},
            )
            return

        req_sid = (handler.headers.get('Mcp-Session-Id') or '').strip()
        if method == 'DELETE':
            if req_sid:
                sess = self.session_store.get(req_sid)
                if sess is not None and int(sess['token_id']) != int(token_row['id']):
                    self._send_json(
                        handler,
                        403,
                        {
                            'jsonrpc': '2.0',
                            'id': None,
                            'error': {'code': -32001, 'message': 'Mcp-Session-Id 与当前密钥不匹配'},
                        },
                    )
                    return
                self.session_store.delete(req_sid)
            self._send_empty(handler, 204)
            return

        if method != 'POST':
            self._send_json(
                handler,
                405,
                {'error': 'Method Not Allowed'},
                extra_headers={'Allow': 'POST, DELETE'},
            )
            return

        if req_sid:
            sess = self.session_store.get(req_sid)
            if sess is not None and int(sess['token_id']) != int(token_row['id']):
                self._send_json(
                    handler,
                    403,
                    {
                        'jsonrpc': '2.0',
                        'id': None,
                        'error': {'code': -32001, 'message': 'Mcp-Session-Id 与当前密钥不匹配'},
                    },
                )
                return

        if handler.headers.get_content_type() != 'application/json':
            self._send_json(
                handler,
                415,
                {
                    'jsonrpc': '2.0',
                    'id': None,
                    'error': {'code': -32700, 'message': 'Content-Type 须为 application/json'},
                },
            )
            return

        try:
            raw_body = _read_bounded_http_body(handler, MAX_MCP_BODY_BYTES)
        except OverflowError:
            self._send_json(
                handler,
                413,
                {
                    'jsonrpc': '2.0',
                    'id': None,
                    'error': {'code': -32600, 'message': '请求体超出 256 KiB 限制'},
                },
            )
            return
        except ValueError:
            self._send_json(
                handler,
                400,
                {
                    'jsonrpc': '2.0',
                    'id': None,
                    'error': {'code': -32700, 'message': '请求体长度无效或为空'},
                },
            )
            return

        try:
            payload = json.loads(raw_body.decode('utf-8'))
        except (UnicodeDecodeError, ValueError, RecursionError):
            self._send_json(
                handler,
                400,
                {
                    'jsonrpc': '2.0',
                    'id': None,
                    'error': {'code': -32700, 'message': 'Parse error: 无效的 JSON 请求'},
                },
            )
            return

        client_ip = handler.client_ip()
        issued_sid_box: list[str] = []

        if isinstance(payload, list):
            if not payload:
                self._send_json(
                    handler,
                    400,
                    {
                        'jsonrpc': '2.0',
                        'id': None,
                        'error': {'code': -32600, 'message': 'Invalid Request: 批量请求不能为空数组'},
                    },
                )
                return
            if len(payload) > MAX_MCP_BATCH_SIZE:
                self._send_json(
                    handler,
                    400,
                    {
                        'jsonrpc': '2.0',
                        'id': None,
                        'error': {'code': -32600, 'message': f'批量请求最多支持 {MAX_MCP_BATCH_SIZE} 条'},
                    },
                )
                return
            responses: list[dict[str, Any]] = []
            for item in payload:
                resp = self._dispatch_jsonrpc_message(
                    item, token_row=token_row, client_ip=client_ip, issued_sid_box=issued_sid_box
                )
                if resp is not None:
                    responses.append(resp)
            resp_hdrs = {'Mcp-Session-Id': issued_sid_box[-1]} if issued_sid_box else None
            if not responses:
                self._send_empty(handler, 202, extra_headers=resp_hdrs)
                return
            self._send_json(handler, 200, responses, extra_headers=resp_hdrs)
            return

        if isinstance(payload, dict):
            resp = self._dispatch_jsonrpc_message(
                payload, token_row=token_row, client_ip=client_ip, issued_sid_box=issued_sid_box
            )
            resp_hdrs = {'Mcp-Session-Id': issued_sid_box[-1]} if issued_sid_box else None
            if resp is None:
                self._send_empty(handler, 202, extra_headers=resp_hdrs)
                return
            self._send_json(handler, 200, resp, extra_headers=resp_hdrs)
            return

        self._send_json(
            handler,
            400,
            {
                'jsonrpc': '2.0',
                'id': None,
                'error': {'code': -32600, 'message': 'Invalid Request: 顶层须为 JSON 对象或数组'},
            },
        )

    def handle_stdio_download(self, handler: Any) -> None:
        """Serve hop_mcp_stdio.py via either admin session cookie or rate-limited MCP Bearer token."""
        from hop import server as srv

        if is_public_only_host(handler):
            raise srv.Problem(404, '页面或接口不存在')
        if handler.command not in ('GET', 'HEAD'):
            self._send_json(
                handler,
                405,
                {'error': 'Method Not Allowed'},
                extra_headers={'Allow': 'GET, HEAD'},
            )
            return

        if handler.headers.get('Authorization'):
            # Allow admin_digest if configured, otherwise enforce MCP Bearer rate limiter
            raw_auth = handler.headers.get('Authorization') or ''
            is_admin_digest = False
            if self.server.admin_digest and raw_auth.startswith('Bearer '):
                cand = raw_auth[7:].strip()
                if srv.TOKEN_RE.fullmatch(cand) and hmac.compare_digest(
                    srv.digest(cand), self.server.admin_digest
                ):
                    is_admin_digest = True
            if not is_admin_digest:
                token_row, status_code, extra_hdrs, err_msg = self.authenticate_mcp_bearer(handler)
                if token_row is None:
                    self._send_json(handler, status_code, {'error': err_msg}, extra_headers=extra_hdrs)
                    return
        else:
            tok_hash = handler.session_hash()
            now = int(time.time())
            with self.server.connection() as c:
                valid = bool(
                    tok_hash
                    and c.execute(
                        'SELECT 1 FROM admin_sessions WHERE hash=? AND expires>?',
                        (tok_hash, now),
                    ).fetchone()
                )
            if not valid:
                self._send_json(
                    handler,
                    401,
                    {'error': '请先登录管理台或提供有效的 Bearer pmcp_... 密钥'},
                    extra_headers={'WWW-Authenticate': 'Bearer realm="hop-mcp"'},
                )
                return

        blob = Path(__file__).with_name('stdio.py').read_bytes()
        handler.send_response(200)
        for hk, hv in {
            'Content-Type': 'text/x-python; charset=utf-8',
            'Content-Length': str(len(blob)),
            'Content-Disposition': 'attachment; filename="hop_mcp_stdio.py"',
            'Cache-Control': 'no-store',
            'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'no-referrer',
            'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        }.items():
            handler.send_header(hk, hv)
        handler.end_headers()
        if handler.command != 'HEAD':
            handler.wfile.write(blob)

    def handle_admin_tokens(self, handler: Any, path: str, method: str) -> None:
        """Handle /api/admin/mcp/tokens* CRUD endpoints inside authenticated admin scope."""
        from hop import server as srv

        if is_public_only_host(handler):
            raise srv.Problem(404, '页面或接口不存在')

        if path == '/api/admin/mcp/tokens' and method == 'GET':
            with self.server.connection() as c:
                rows = c.execute('SELECT * FROM mcp_tokens ORDER BY id DESC').fetchall()
            items = [_serialize_token_row(r) for r in rows]
            used_ts = [x['last_used_at'] for x in items if x['last_used_at'] is not None]
            base = self.server.admin_url.rstrip('/')
            return handler.reply(
                200,
                {
                    'endpoints': {
                        'http_url': f'{base}/api/admin/mcp',
                        'alias_http_url': f'{base}/api/mcp',
                        'stdio_download_url': f'{base}/api/admin/mcp/stdio.py',
                    },
                    'stats': {
                        'total': len(items),
                        'enabled': sum(1 for x in items if x['enabled']),
                        'ssh_enabled': sum(1 for x in items if x['enabled'] and x['allow_ssh']),
                        'total_calls': sum(int(x['call_count']) for x in items),
                        'last_used_at': max(used_ts) if used_ts else None,
                    },
                    'ssh_available': bool(self.server.forwarder_bridge.enabled),
                    'tokens': items,
                },
            )

        if path == '/api/admin/mcp/tokens' and method == 'POST':
            body = handler.body()
            try:
                name = _clean_token_name(body.get('name'))
            except ValueError as exc:
                raise srv.Problem(400, str(exc)) from None
            scope = body.get('scope', 'read')
            if scope not in ('read', 'write'):
                raise srv.Problem(400, '权限范围仅支持 read（只读监控）或 write（读写编排）')
            allow_ssh = body.get('allow_ssh', False)
            if type(allow_ssh) is not bool:
                raise srv.Problem(400, 'allow_ssh 须为布尔值')

            plain_token = f'pmcp_{secrets.token_urlsafe(32)}'
            token_prefix = f'{plain_token[:9]}…{plain_token[-4:]}'
            token_hash = hashlib.sha256(plain_token.encode('utf-8')).hexdigest()
            now = int(time.time())

            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                cnt = int(c.execute('SELECT count(*) FROM mcp_tokens').fetchone()[0])
                if cnt >= MAX_MCP_TOKENS:
                    raise srv.Problem(400, f'MCP 密钥数量已达上限（{MAX_MCP_TOKENS} 个），请先吊销旧密钥')
                cur = c.execute(
                    'INSERT INTO mcp_tokens('
                    'name,token_prefix,token_hash,scope,allow_ssh,enabled,created_at,updated_at'
                    ') VALUES(?,?,?,?,?,1,?,?)',
                    (name, token_prefix, token_hash, scope, 1 if allow_ssh else 0, now, now),
                )
                tid = int(cur.lastrowid)
                row = c.execute('SELECT * FROM mcp_tokens WHERE id=?', (tid,)).fetchone()
                scope_lbl = '读写编排' if scope == 'write' else '只读监控'
                ssh_lbl = '允许 SSH' if allow_ssh else '禁止 SSH'
                srv.audit(
                    c,
                    'mcp_token_create',
                    None,
                    target_name=name,
                    detail=f'{scope_lbl} · {ssh_lbl} · {token_prefix}',
                )
            return handler.reply(
                201,
                {
                    'ok': True,
                    'token': plain_token,
                    'item': _serialize_token_row(row),
                },
            )

        m_act = re.fullmatch(r'/api/admin/mcp/tokens/([1-9]\d{0,14})/(update|delete)', path)
        if m_act and method == 'POST':
            tid = int(m_act.group(1))
            act = m_act.group(2)
            raw_cl = (handler.headers.get('Content-Length') or '').strip()
            if act == 'delete' and raw_cl in ('', '0') and not handler.headers.get('Transfer-Encoding'):
                body = {}
            else:
                body = handler.body()

            if act == 'delete':
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    row = c.execute('SELECT * FROM mcp_tokens WHERE id=?', (tid,)).fetchone()
                    if row is None:
                        raise srv.Problem(404, 'MCP 密钥不存在')
                    c.execute('DELETE FROM mcp_tokens WHERE id=?', (tid,))
                    srv.audit(
                        c,
                        'mcp_token_revoke',
                        None,
                        target_name=str(row['name']),
                        detail=f"已吊销 {row['token_prefix']}",
                    )
                self.session_store.evict_for_token(tid)
                return handler.reply(200, {'ok': True, 'deleted_id': tid})

            now = int(time.time())
            evict_sessions = False
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                row = c.execute('SELECT * FROM mcp_tokens WHERE id=?', (tid,)).fetchone()
                if row is None:
                    raise srv.Problem(404, 'MCP 密钥不存在')
                next_name = str(row['name'])
                if 'name' in body:
                    try:
                        next_name = _clean_token_name(body.get('name'))
                    except ValueError as exc:
                        raise srv.Problem(400, str(exc)) from None
                next_scope = str(row['scope'])
                if 'scope' in body:
                    sc = body.get('scope')
                    if sc not in ('read', 'write'):
                        raise srv.Problem(400, '权限范围仅支持 read 或 write')
                    next_scope = sc
                next_ssh = bool(row['allow_ssh'])
                if 'allow_ssh' in body:
                    ash = body.get('allow_ssh')
                    if type(ash) is not bool:
                        raise srv.Problem(400, 'allow_ssh 须为布尔值')
                    next_ssh = ash
                next_enabled = bool(row['enabled'])
                if 'enabled' in body:
                    enb = body.get('enabled')
                    if type(enb) is not bool:
                        raise srv.Problem(400, 'enabled 须为布尔值')
                    next_enabled = enb

                if (
                    not next_enabled
                    or (row['scope'] == 'write' and next_scope == 'read')
                    or (bool(row['allow_ssh']) and not next_ssh)
                ):
                    evict_sessions = True

                c.execute(
                    'UPDATE mcp_tokens SET name=?, scope=?, allow_ssh=?, enabled=?, updated_at=? WHERE id=?',
                    (next_name, next_scope, 1 if next_ssh else 0, 1 if next_enabled else 0, now, tid),
                )
                updated_row = c.execute('SELECT * FROM mcp_tokens WHERE id=?', (tid,)).fetchone()
                scope_lbl = '读写编排' if next_scope == 'write' else '只读监控'
                ssh_lbl = '允许 SSH' if next_ssh else '禁止 SSH'
                st_lbl = '已启用' if next_enabled else '已停用'
                srv.audit(
                    c,
                    'mcp_token_update',
                    None,
                    target_name=next_name,
                    detail=f'{st_lbl} · {scope_lbl} · {ssh_lbl}',
                )
            if evict_sessions:
                self.session_store.evict_for_token(tid)
            return handler.reply(200, {'ok': True, 'item': _serialize_token_row(updated_row)})

        raise srv.Problem(404, '页面或接口不存在')

    # ------------------------------------------------------------------
    # JSON-RPC 2.0 Method Dispatcher
    # ------------------------------------------------------------------

    @staticmethod
    def _rpc_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
        err: dict[str, Any] = {'code': code, 'message': message}
        if data is not None:
            err['data'] = data
        return {'jsonrpc': '2.0', 'id': req_id, 'error': err}

    @staticmethod
    def _rpc_result(req_id: Any, result: Any) -> dict[str, Any]:
        return {'jsonrpc': '2.0', 'id': req_id, 'result': result}

    def _dispatch_jsonrpc_message(
        self,
        msg: Any,
        *,
        token_row: dict[str, Any],
        client_ip: str,
        issued_sid_box: list[str],
    ) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 message; return None strictly for valid notifications ('id' not in msg)."""
        if not isinstance(msg, dict):
            return self._rpc_error(None, -32600, 'Invalid Request: 消息须为 JSON 对象')

        is_notification = 'id' not in msg
        req_id = msg.get('id')
        if not is_notification and req_id is not None and type(req_id) not in (str, int, float):
            return self._rpc_error(None, -32600, 'Invalid Request: id 类型无效')

        if msg.get('jsonrpc') != '2.0' or not isinstance(msg.get('method'), str) or not msg['method']:
            if is_notification:
                return self._rpc_error(None, -32600, 'Invalid Request: 缺少 jsonrpc="2.0" 或 method')
            return self._rpc_error(req_id, -32600, 'Invalid Request: 缺少 jsonrpc="2.0" 或 method')

        method: str = msg['method']
        raw_params = msg.get('params')
        if raw_params is not None and not isinstance(raw_params, (dict, list)):
            if is_notification:
                return None
            return self._rpc_error(req_id, -32602, 'Invalid params: params 须为对象或数组')

        if is_notification:
            # Standard MCP notifications (notifications/initialized, notifications/cancelled, etc.)
            return None

        params = raw_params if isinstance(raw_params, dict) else {}

        if method == 'initialize':
            if raw_params is not None and not isinstance(raw_params, dict):
                return self._rpc_error(req_id, -32602, 'Invalid params: initialize 参数须为对象')
            req_ver = params.get('protocolVersion')
            neg_ver = (
                req_ver
                if isinstance(req_ver, str) and req_ver in SUPPORTED_MCP_VERSIONS
                else DEFAULT_MCP_VERSION
            )
            sid = self.session_store.create(int(token_row['id']), neg_ver)
            issued_sid_box.append(sid)
            return self._rpc_result(
                req_id,
                {
                    'protocolVersion': neg_ver,
                    'capabilities': {
                        'tools': {'listChanged': False},
                    },
                    'serverInfo': {
                        'name': MCP_SERVER_NAME,
                        'version': MCP_SERVER_VERSION,
                    },
                    'instructions': MCP_INSTRUCTIONS,
                },
            )

        if method == 'ping':
            return self._rpc_result(req_id, {})

        if method == 'resources/list':
            return self._rpc_result(req_id, {'resources': []})

        if method == 'resources/templates/list':
            return self._rpc_result(req_id, {'resourceTemplates': []})

        if method == 'prompts/list':
            return self._rpc_result(req_id, {'prompts': []})

        if method == 'logging/setLevel':
            return self._rpc_result(req_id, {})

        if method == 'completion/complete':
            return self._rpc_result(req_id, {'completion': {'values': [], 'hasMore': False}})

        if method == 'tools/list':
            visible_tools = self._visible_tools_for_token(token_row)
            return self._rpc_result(req_id, {'tools': visible_tools})

        if method == 'tools/call':
            if not isinstance(raw_params, dict):
                return self._rpc_error(req_id, -32602, 'Invalid params: tools/call 参数须为对象')
            tool_name = params.get('name')
            if not isinstance(tool_name, str) or not tool_name.strip():
                return self._rpc_error(req_id, -32602, 'Invalid params: 缺少工具名称 name')
            tool_args = params.get('arguments')
            if tool_args is None:
                tool_args = {}
            if not isinstance(tool_args, dict):
                return self._rpc_error(req_id, -32602, 'Invalid params: arguments 须为 JSON 对象')

            tool_def = self._tool_map.get(tool_name)
            if tool_def is None:
                return self._rpc_error(req_id, -32602, f'未知的 MCP 工具：{tool_name}')

            call_res = self._execute_tool_call(tool_def, tool_args, token_row=token_row, client_ip=client_ip)
            return self._rpc_result(req_id, call_res)

        return self._rpc_error(req_id, -32601, f'Method not found: {method}')

    def _visible_tools_for_token(self, token_row: dict[str, Any]) -> list[dict[str, Any]]:
        is_write = token_row.get('scope') == 'write'
        can_ssh = bool(token_row.get('allow_ssh'))
        out: list[dict[str, Any]] = []
        for t in self._tools:
            tier = t['tier']
            if tier == 'write' and not is_write:
                continue
            if tier == 'ssh' and not can_ssh:
                continue
            out.append({
                'name': t['name'],
                'description': t['description'],
                'inputSchema': t['inputSchema'],
                'annotations': t['annotations'],
            })
        return out

    @staticmethod
    def _wrap_tool_output(payload: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
        return {
            'content': [
                {
                    'type': 'text',
                    'text': json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
                }
            ],
            'structuredContent': payload,
            'isError': is_error,
        }

    def _record_token_usage(self, token_id: int, tool_name: str, client_ip: str) -> None:
        now = int(time.time())
        try:
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                c.execute(
                    'UPDATE mcp_tokens SET call_count=call_count+1, last_used_at=?, last_used_ip=?, last_tool=? '
                    'WHERE id=?',
                    (now, (client_ip or '')[:64], tool_name[:80], int(token_id)),
                )
        except sqlite3.Error:
            pass

    def _execute_tool_call(
        self,
        tool_def: dict[str, Any],
        args: dict[str, Any],
        *,
        token_row: dict[str, Any],
        client_ip: str,
    ) -> dict[str, Any]:
        from hop import server as srv

        tool_name = tool_def['name']
        tier = tool_def['tier']

        # Re-read authoritative token permissions from SQLite to enforce instant revocation/downgrade
        with self.server.connection() as c:
            fresh_row = c.execute(
                'SELECT id, name, scope, allow_ssh, enabled FROM mcp_tokens WHERE id=?',
                (int(token_row['id']),),
            ).fetchone()
        if fresh_row is None or int(fresh_row['enabled'] or 0) != 1:
            return self._wrap_tool_output(
                {'ok': False, 'code': 'token_revoked', 'error': '当前 MCP 密钥已被停用或吊销'},
                is_error=True,
            )
        active_token = dict(fresh_row)

        # Hard secondary permission enforcement
        if tier == 'write' and active_token.get('scope') != 'write':
            return self._wrap_tool_output(
                {
                    'ok': False,
                    'code': 'permission_denied',
                    'error': f'当前密钥「{active_token["name"]}」为只读权限（scope=read），禁止调用写编排工具 {tool_name}',
                },
                is_error=True,
            )
        if tier == 'ssh' and not bool(active_token.get('allow_ssh')):
            return self._wrap_tool_output(
                {
                    'ok': False,
                    'code': 'ssh_permission_denied',
                    'error': f'当前密钥「{active_token["name"]}」未开启「允许节点 SSH」开关（allow_ssh=false），禁止执行远程节点命令',
                },
                is_error=True,
            )

        self._record_token_usage(int(active_token['id']), tool_name, client_ip)

        try:
            _validate_tool_arguments(tool_def['inputSchema'], args)
            handler_fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] = tool_def['handler']
            result_payload = handler_fn(args, active_token)
            is_err = bool(result_payload.pop('_mcp_is_error', False))
            return self._wrap_tool_output(result_payload, is_error=is_err)
        except _ToolError as exc:
            return self._wrap_tool_output(
                {'ok': False, 'code': exc.code, 'error': exc.message, **exc.extra},
                is_error=True,
            )
        except srv.Problem as exc:
            return self._wrap_tool_output(
                {'ok': False, 'code': f'http_{exc.code}', 'error': exc.message},
                is_error=True,
            )
        except ForwarderBridgeError as exc:
            return self._wrap_tool_output(
                {
                    'ok': False,
                    'code': exc.code or f'forwarder_{exc.status}',
                    'error': srv.redact_forwarder_text(str(exc)),
                },
                is_error=True,
            )
        except ReservationTimeoutError as exc:
            return self._wrap_tool_output(
                {'ok': False, 'code': 'reservation_timeout', 'error': str(exc)},
                is_error=True,
            )
        except ValueError as exc:
            return self._wrap_tool_output(
                {'ok': False, 'code': 'validation_error', 'error': str(exc)},
                is_error=True,
            )

    # ------------------------------------------------------------------
    # Shared Internal Helpers for the 18 Golden Tools
    # ------------------------------------------------------------------

    def _resolve_monitor_node(
        self,
        c: sqlite3.Connection,
        *,
        node_id: int | None = None,
        name: str | None = None,
        required: bool = True,
    ) -> sqlite3.Row | None:
        if node_id is not None:
            row = c.execute('SELECT * FROM nodes WHERE id=?', (int(node_id),)).fetchone()
            if row is None and required:
                raise _ToolError(f'探针机器不存在（node_id={node_id}）', code='node_not_found')
            return row
        if isinstance(name, str) and name.strip():
            q = name.strip().lower()
            rows = c.execute('SELECT * FROM nodes ORDER BY id').fetchall()
            exact = [r for r in rows if str(r['name'] or '').strip().lower() == q]
            if len(exact) == 1:
                return exact[0]
            if len(exact) > 1:
                cands = '、'.join(f"#{r['id']} {r['name']}" for r in exact[:6])
                raise _ToolError(f'存在多台同名机器（{cands}），请指定精确 node_id', code='ambiguous_node')
            partial = [r for r in rows if q in str(r['name'] or '').strip().lower()]
            if len(partial) == 1:
                return partial[0]
            if len(partial) > 1:
                cands = '、'.join(f"#{r['id']} {r['name']}" for r in partial[:6])
                raise _ToolError(f'名称「{name}」匹配到多台机器（{cands}），请指定精确 node_id', code='ambiguous_node')
            if required:
                raise _ToolError(f'未找到名称匹配「{name}」的探针机器', code='node_not_found')
            return None
        if required:
            raise _ToolError('请提供 node_id 或 name 以指定目标机器', code='invalid_params')
        return None

    def _forwarder_inventory_maps(
        self, c: sqlite3.Connection
    ) -> tuple[dict[str, Any], dict[int, int], dict[int, int], dict[int, dict[str, Any]]]:
        """Return (forwarder_snapshot, monitor_to_forwarder, forwarder_to_monitor, sanitized_forwarder_by_id)."""
        from hop import server as srv

        bridge = self.server.forwarder_bridge
        if not bridge.enabled:
            return {'online': False, 'nodes': [], 'public_url': ''}, {}, {}, {}
        snap = bridge.list_nodes()
        adj_nodes = self.server.forwarder_orchestrator.adjust_node_route_counts(snap.get('nodes') or [])
        by_fid = {
            int(n['id']): srv.forwarder_admin_data(n)
            for n in adj_nodes
            if isinstance(n, dict) and type(n.get('id')) is int
        }
        p2f: dict[int, int] = {
            int(r['monitor_node_id']): int(r['forwarder_node_id'])
            for r in c.execute('SELECT monitor_node_id, forwarder_node_id FROM forwarder_node_links').fetchall()
        }
        f2p: dict[int, int] = {fid: pid for pid, fid in p2f.items()}
        return {**snap, 'nodes': adj_nodes}, p2f, f2p, by_fid

    @contextmanager
    def _forwarder_session(self) -> Iterator[str]:
        """Issue one temporary forwarder SSO token reused across all loopback calls in a single tool run."""
        bridge = self.server.forwarder_bridge
        if not bridge.enabled:
            raise _ToolError('内置转发服务桥接未启用（HOP_FORWARDER_BRIDGE_SECRET 未配置）', code='forwarder_disabled')
        sso = bridge.issue_sso()
        tok = str(sso.get('token') or '')
        if not tok:
            raise _ToolError('转发服务未能签发内部会话令牌', code='forwarder_sso_failed')
        try:
            yield tok
        finally:
            try:
                bridge.revoke_sso(tok)
            except Exception:
                pass

    def _forwarder_loopback(
        self,
        method: str,
        path: str,
        payload: Any = None,
        *,
        session_token: str,
        timeout: float = 15.0,
    ) -> tuple[int, Any]:
        return self.server.forwarder_orchestrator.loopback_json(
            method, path, payload, session_token=session_token, timeout=timeout
        )

    def _forwarder_expect_ok(
        self,
        status: int,
        data: Any,
        *,
        ok_codes: tuple[int, ...] = (200, 201),
        action_label: str = '转发服务请求',
    ) -> Any:
        from hop import server as srv

        if status in ok_codes:
            return data
        err_msg = ''
        if isinstance(data, dict):
            err_msg = str(data.get('error') or data.get('message') or '')
        err_msg = srv.redact_forwarder_text(err_msg.strip()) or f'HTTP {status}'
        raise _ToolError(f'{action_label}失败：{err_msg}', code=f'forwarder_http_{status}')

    def _subscription_base_url(self) -> str:
        pub_forwarder = (self.server.forwarder_bridge.public_url or '').strip().rstrip('/')
        if pub_forwarder.endswith('/fl'):
            pub_forwarder = pub_forwarder[:-3].rstrip('/')
        if pub_forwarder:
            return pub_forwarder
        return self.server.public_url.rstrip('/')

    def _record_write_audit(
        self,
        c: sqlite3.Connection,
        *,
        token_row: dict[str, Any],
        tool_name: str,
        node_id: int | None,
        target_name: str,
        detail: str,
    ) -> None:
        from hop import server as srv

        prefix = f"[{token_row.get('name', 'MCP')}] {tool_name}"
        full_detail = f'{prefix} · {detail}' if detail else prefix
        srv.audit(c, 'mcp_tool_write', node_id, target_name=target_name, detail=full_detail)

    # ------------------------------------------------------------------
    # Tool Implementations (1..11 Read-Only)
    # ------------------------------------------------------------------

    def _tool_cluster_overview(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        from hop import server as srv

        grp_filter = (args.get('group') or '').strip().lower()
        status_filter = args.get('status') or 'all'
        published_only = bool(args.get('published_only', False))
        keyword = (args.get('keyword') or '').strip().lower()
        include_forwarder = bool(args.get('include_forwarder', True))

        with self.server.connection() as c:
            rows, sort_cfg, traffic, quotas, _ = self.server._node_snapshot(c, admin=True, ordered=True)
            all_ids = [int(r['id']) for r in rows]
            blocks = query_block_summaries(c, all_ids, public=False) if all_ids else {}
            rep_summaries = (
                srv.summarize_reports(
                    c.execute('SELECT node_id, kind, family, collected_at, payload FROM node_reports').fetchall()
                )
                if all_ids
                else {}
            )
            net_summaries = self.server.get_network_summaries(c, all_ids) if all_ids else {}
            fb_snap, p2f, _f2p, forwarder_by_id = (
                self._forwarder_inventory_maps(c)
                if (include_forwarder and self.server.forwarder_bridge.enabled)
                else ({'online': False, 'nodes': []}, {}, {}, {})
            )

        forwarder_enabled = bool(self.server.forwarder_bridge.enabled)
        kpi = {
            'total_nodes': len(rows),
            'online_nodes': 0,
            'offline_nodes': 0,
            'pending_nodes': 0,
            'published_nodes': 0,
            'quota_exhausted_nodes': 0,
            'quota_warning_nodes': 0,
            'today_rx_bytes': 0,
            'today_tx_bytes': 0,
            'total_rx_bytes': 0,
            'total_tx_bytes': 0,
            'estimated_monthly_cost_cny': 0.0,
        }
        nodes_out: list[dict[str, Any]] = []
        linked_fids = set(p2f.values())

        for row in rows:
            nid = int(row['id'])
            fid = p2f.get(nid)
            f_info = (
                {**forwarder_by_id.get(fid, {}), 'linked': True, 'forwarder_node_id': fid}
                if fid is not None
                else {'linked': False}
            )
            item = srv.node_json(
                row,
                admin=True,
                traffic_summary=traffic.get(nid),
                block_summary=blocks.get(nid),
                latest_agent_version=self.server.latest_agent_version,
                traffic_quota=quotas.get(nid),
                forwarder_info=f_info if (include_forwarder and forwarder_enabled) else None,
            )
            if nid in rep_summaries:
                item['reports_summary'] = rep_summaries[nid]
            if nid in net_summaries:
                item['network_summary'] = net_summaries[nid]

            st = item.get('status')
            if st == 'online':
                kpi['online_nodes'] += 1
            elif st == 'offline':
                kpi['offline_nodes'] += 1
            else:
                kpi['pending_nodes'] += 1
            if item.get('published'):
                kpi['published_nodes'] += 1

            q = quotas.get(nid) or {}
            if q.get('exhausted'):
                kpi['quota_exhausted_nodes'] += 1
            elif q.get('warn_reached'):
                kpi['quota_warning_nodes'] += 1

            ts = traffic.get(nid) or {}
            kpi['today_rx_bytes'] += int(ts.get('today_rx_bytes') or 0)
            kpi['today_tx_bytes'] += int(ts.get('today_tx_bytes') or 0)
            kpi['total_rx_bytes'] += int(ts.get('total_rx_bytes') or 0)
            kpi['total_tx_bytes'] += int(ts.get('total_tx_bytes') or 0)

            mc = srv.parse_price_monthly_cny(str(row['price'] or ''))
            if mc is not None:
                kpi['estimated_monthly_cost_cny'] = round(kpi['estimated_monthly_cost_cny'] + mc, 2)

            if published_only and not item.get('published'):
                continue
            if status_filter != 'all' and st != status_filter:
                continue
            if grp_filter and str(item.get('group_name') or '').strip().lower() != grp_filter:
                continue
            if keyword:
                hay = ' '.join([
                    str(item.get('name') or ''),
                    str(item.get('provider') or ''),
                    str(item.get('location') or ''),
                    str(item.get('group_name') or ''),
                    str(item.get('hostname') or ''),
                    str(item.get('public_ipv4') or ''),
                    str(item.get('public_ipv6') or ''),
                ]).lower()
                if keyword not in hay:
                    continue
            nodes_out.append(item)

        out: dict[str, Any] = {
            'ok': True,
            'generated_at': int(time.time()),
            'latest_agent_version': self.server.latest_agent_version,
            'node_sort': sort_cfg,
            'kpi': kpi,
            'matched_count': len(nodes_out),
            'nodes': nodes_out,
        }
        if include_forwarder:
            out['forwarder'] = {
                'enabled': forwarder_enabled,
                'online': bool(fb_snap.get('online')),
                'linked_count': len(p2f),
                'unlinked_forwarder_nodes': [n for fid, n in forwarder_by_id.items() if fid not in linked_fids],
            }
        return out

    def _tool_node_detail(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        from hop import server as srv

        history_hours = int(args.get('history_hours', 6))
        now = int(time.time())
        cutoff = now - history_hours * 3600

        with self.server.connection() as c:
            row = self._resolve_monitor_node(c, node_id=args.get('node_id'), name=args.get('name'))
            assert row is not None
            nid = int(row['id'])
            with self.server.live_lock:
                live_snap = {nid: list(self.server.live_telemetry.get(nid, ()))}
                pending = {
                    nid: {d: dict(v) for d, v in rt['pending_daily'].items()}
                    for rt in (self.server.node_runtime.get(nid),)
                    if rt and rt.get('pending_daily')
                }
            traffic = srv.build_traffic_summaries(c, [nid], live_snap, pending_traffic=pending, now_ts=now)
            quotas = evaluate_quotas_batch(c, [row], now_ts=now, pending_traffic=pending)
            blocks = query_block_summaries(c, [nid], public=False)
            net_sum = self.server.get_network_summaries(c, [nid])
            _fb, p2f, _f2p, forwarder_by_id = self._forwarder_inventory_maps(c)

            rep_rows = c.execute(
                'SELECT kind, family, collected_at, payload FROM node_reports WHERE node_id=? ORDER BY kind, family',
                (nid,),
            ).fetchall()
            reports: dict[str, dict[str, Any]] = {}
            for rr in rep_rows:
                try:
                    reports.setdefault(str(rr['kind']), {})[str(rr['family'])] = {
                        'collected_at': int(rr['collected_at']),
                        'data': json.loads(rr['payload']),
                    }
                except ValueError:
                    continue

            bench = query_node_benchmarks(c, nid, days=30)
            custom_targets = [
                dict(tr, enabled=bool(tr['enabled']))
                for tr in c.execute(
                    'SELECT t.id, t.name, t.host, t.port, t.protocol, t.interval_sec, t.enabled '
                    'FROM observation_targets t JOIN target_nodes tn ON tn.target_id=t.id '
                    "WHERE tn.node_id=? AND t.category='custom' ORDER BY t.sort_order, t.id",
                    (nid,),
                ).fetchall()
            ]
            hist_rows = c.execute(
                'SELECT bucket, metrics_at, metrics_json, management_probe_json '
                'FROM telemetry_history WHERE node_id=? AND bucket>=? ORDER BY bucket DESC LIMIT 72',
                (nid, cutoff),
            ).fetchall()

        fid = p2f.get(nid)
        forwarder_info = (
            {**forwarder_by_id.get(fid, {}), 'linked': True, 'forwarder_node_id': fid}
            if fid is not None
            else {'linked': False}
        )
        node_obj = srv.node_json(
            row,
            admin=True,
            traffic_summary=traffic.get(nid),
            block_summary=blocks.get(nid),
            latest_agent_version=self.server.latest_agent_version,
            traffic_quota=quotas.get(nid),
            forwarder_info=forwarder_info if self.server.forwarder_bridge.enabled else None,
        )
        node_obj['network_summary'] = net_sum.get(nid)

        history_samples = []
        for hr in reversed(hist_rows):
            td = srv.telemetry_data(hr)
            history_samples.append({
                'at': int(hr['metrics_at'] or hr['bucket']),
                'metrics': td.get('metrics'),
                'management_probe': td.get('management_probe'),
            })

        return {
            'ok': True,
            'node': node_obj,
            'reports': reports,
            'benchmarks': bench,
            'custom_targets': custom_targets,
            'telemetry_history': {
                'hours': history_hours,
                'sample_count': len(history_samples),
                'samples': history_samples,
            },
        }

    def _tool_latency_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        mode = args.get('mode') or 'single'
        range_name = args.get('range') or '24h'
        family = args.get('family') or 'ipv4'
        scope = args.get('scope') or 'cn'
        region = (args.get('region') or '').strip()
        carrier = (args.get('carrier') or '').strip()
        include_points = bool(args.get('include_points', False))

        if range_name not in RANGE_WINDOWS:
            raise _ToolError('观测范围无效', code='invalid_params')
        if region and mode == 'compare' and region not in CN_PROVINCE_SET:
            raise _ToolError(f'不支持的国内观测省份：{region}', code='invalid_params')
        if carrier and carrier not in CN_CARRIERS:
            raise _ToolError(f'运营商仅支持：{" / ".join(sorted(CN_CARRIERS))}', code='invalid_params')

        with self.server.connection() as c:
            if mode == 'matrix':
                req_ids = args.get('node_ids')
                if isinstance(req_ids, list) and req_ids:
                    nids = list(dict.fromkeys(int(x) for x in req_ids if int(x) > 0))
                else:
                    nids = [int(r['id']) for r in c.execute('SELECT id FROM nodes ORDER BY id').fetchall()]
                matrix = self.server.get_network_matrix(c, nids)
                if region:
                    orig = matrix.get('origin_to_node') or {}
                    matrix = {**matrix, 'origin_to_node': {region: orig.get(region, {})} if region in orig else {}}
                return {'ok': True, 'mode': 'matrix', **matrix}

            if mode == 'compare':
                raw_ids = args.get('node_ids') or []
                if not raw_ids:
                    raise _ToolError('compare 模式需提供 node_ids（1–8 台机器 ID）', code='invalid_params')
                nids = list(dict.fromkeys(int(x) for x in raw_ids))
                if not region:
                    region = '上海'
                if region not in CN_PROVINCE_SET:
                    raise _ToolError(f'不支持的国内观测省份：{region}', code='invalid_params')
                detail = build_compare_latency(c, nids, region, range_name, family)
                if carrier or not include_points:
                    filtered_nodes: dict[str, list[dict[str, Any]]] = {}
                    for nk, tlist in (detail.get('nodes') or {}).items():
                        items = []
                        for t in tlist:
                            if carrier and t.get('carrier') != carrier:
                                continue
                            entry = dict(t)
                            if not include_points:
                                entry.pop('points', None)
                            items.append(entry)
                        filtered_nodes[nk] = items
                    detail['nodes'] = filtered_nodes
                return {'ok': True, 'mode': 'compare', **detail}

            row = self._resolve_monitor_node(c, node_id=args.get('node_id'), name=args.get('name'))
            assert row is not None
            nid = int(row['id'])
            detail = build_node_latency_detail(
                c,
                nid,
                range_name,
                family,
                scope=scope,
                compact=True,
                include_points=include_points,
            )

        if region:
            detail['cn_targets'] = [t for t in detail.get('cn_targets', ()) if t.get('region') == region]
            pmap = detail.get('province_map') or {}
            detail['province_map'] = {region: pmap[region]} if region in pmap else {}
        if carrier:
            detail['cn_targets'] = [t for t in detail.get('cn_targets', ()) if t.get('carrier') == carrier]
            pmap = detail.get('province_map') or {}
            detail['province_map'] = {
                prov: {k: v for k, v in cmap.items() if k in ('综合', carrier)}
                for prov, cmap in pmap.items()
            }
        if not include_points:
            for t in detail.get('cn_targets', ()):
                t.pop('points', None)
            for t in detail.get('custom_targets', ()):
                t.pop('points', None)
            for items in (detail.get('intl_groups') or {}).values():
                for it in items:
                    it.pop('points', None)
                    it.pop('recent', None)

        return {
            'ok': True,
            'mode': 'single',
            'node_id': nid,
            'node_name': str(row['name']),
            **detail,
        }

    def _tool_speed_route_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        family = args.get('family') or 'all'
        include_speed = bool(args.get('include_speed', True))
        include_routes = bool(args.get('include_routes', True))
        include_hops = bool(args.get('include_hops', False))
        region = (args.get('region') or '').strip()
        carrier = (args.get('carrier') or '').strip()
        direction = args.get('direction') or 'all'
        changes_limit = int(args.get('changes_limit', 20))

        families = ('ipv4', 'ipv6') if family == 'all' else (family,)

        with self.server.connection() as c:
            row = self._resolve_monitor_node(c, node_id=args.get('node_id'), name=args.get('name'))
            assert row is not None
            nid = int(row['id'])

            out: dict[str, Any] = {
                'ok': True,
                'node_id': nid,
                'node_name': str(row['name']),
            }
            if include_speed:
                scfg = load_speed_config(c)
                speed_box: dict[str, Any] = {}
                for fam in families:
                    sp = build_node_speedtests(c, nid, fam, configured_targets=scfg['targets'])
                    rounds = sp.get('rounds') or []
                    latest_round = rounds[-1] if rounds else None
                    ret_items: list[dict[str, Any]] = []
                    out_items: list[dict[str, Any]] = []
                    if isinstance(latest_round, dict):
                        for d_key, dst_box in (('return', ret_items), ('outbound', out_items)):
                            if direction not in ('all', d_key):
                                continue
                            for x in (latest_round.get(d_key) or ()):
                                if not isinstance(x, dict):
                                    continue
                                if region and x.get('region') != region:
                                    continue
                                if carrier and x.get('carrier') != carrier:
                                    continue
                                dst_box.append({k: v for k, v in x.items() if k != 'per_sec'})
                    speed_box[fam] = {
                        'updated_at': sp.get('updated_at'),
                        'round_count': len(rounds),
                        'latest_round_at': latest_round.get('round_at') if isinstance(latest_round, dict) else None,
                        'return': ret_items,
                        'outbound': out_items,
                    }
                out['speedtests'] = speed_box

            if include_routes:
                routes = build_node_routes(c, nid)
                filtered_routes = []
                for rt in routes:
                    if family != 'all' and rt.get('family') != family:
                        continue
                    if direction != 'all' and rt.get('direction') != direction:
                        continue
                    if region and rt.get('region') != region:
                        continue
                    if carrier and rt.get('carrier') != carrier:
                        continue
                    hops = rt.get('hops') or []
                    entry = {k: v for k, v in rt.items() if k != 'hops'}
                    entry['hop_count'] = len(hops)
                    if include_hops:
                        entry['hops'] = hops
                    filtered_routes.append(entry)
                changes = build_node_route_changes(c, nid, limit=changes_limit) if changes_limit > 0 else []
                if region:
                    changes = [ch for ch in changes if ch.get('region') == region]
                if carrier:
                    changes = [ch for ch in changes if ch.get('carrier') == carrier]
                out['routes'] = filtered_routes
                out['route_changes'] = changes
        return out

    def _tool_ip_health_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        family_filter = args.get('family') or 'all'
        only_abnormal = bool(args.get('only_abnormal', False))
        has_single = args.get('node_id') is not None or bool((args.get('name') or '').strip())

        with self.server.connection() as c:
            if has_single:
                row = self._resolve_monitor_node(c, node_id=args.get('node_id'), name=args.get('name'))
                assert row is not None
                nid = int(row['id'])
                rep_rows = c.execute(
                    'SELECT kind, family, collected_at, payload FROM node_reports WHERE node_id=? ORDER BY kind, family',
                    (nid,),
                ).fetchall()
                ipq: dict[str, Any] = {}
                bgp: dict[str, Any] = {}
                for rr in rep_rows:
                    fam = str(rr['family'])
                    if family_filter != 'all' and fam != family_filter:
                        continue
                    try:
                        data = json.loads(rr['payload'])
                    except ValueError:
                        continue
                    if rr['kind'] == 'ipquality':
                        ipq[fam] = {'collected_at': int(rr['collected_at']), **data}
                    elif rr['kind'] == 'bgp':
                        bgp[fam] = {'collected_at': int(rr['collected_at']), **data}

                blk_rows = c.execute(
                    'SELECT family, kind, label, note, targets_json, checked_at FROM block_checks WHERE node_id=? ORDER BY family',
                    (nid,),
                ).fetchall()
                blocks_detail: dict[str, Any] = {}
                for br in blk_rows:
                    fam_key = 'ipv4' if int(br['family']) == 4 else 'ipv6'
                    if family_filter != 'all' and fam_key != family_filter:
                        continue
                    try:
                        targets = json.loads(br['targets_json'])
                    except ValueError:
                        targets = []
                    blocks_detail[fam_key] = {
                        'kind': str(br['kind']),
                        'label': str(br['label']),
                        'note': str(br['note'] or ''),
                        'checked_at': int(br['checked_at']),
                        'targets': targets,
                    }
                return {
                    'ok': True,
                    'mode': 'single',
                    'node_id': nid,
                    'node_name': str(row['name']),
                    'public_ipv4': row['public_ipv4'],
                    'public_ipv6': row['public_ipv6'],
                    'block_checks': blocks_detail,
                    'ipquality': ipq,
                    'bgp': bgp,
                }

            # Cluster-wide health sweep
            nodes = c.execute('SELECT id, name, location, group_name, public_ipv4, public_ipv6 FROM nodes ORDER BY id').fetchall()
            nids = [int(r['id']) for r in nodes]
            blocks_map = query_block_summaries(c, nids, public=False) if nids else {}
            rep_rows = c.execute('SELECT node_id, kind, family, collected_at, payload FROM node_reports').fetchall()

        rep_by_node: dict[int, dict[str, dict[str, Any]]] = {}
        for rr in rep_rows:
            fam = str(rr['family'])
            if family_filter != 'all' and fam != family_filter:
                continue
            try:
                data = json.loads(rr['payload'])
            except ValueError:
                continue
            rep_by_node.setdefault(int(rr['node_id']), {}).setdefault(str(rr['kind']), {})[fam] = data

        items: list[dict[str, Any]] = []
        abnormal_count = 0
        for nr in nodes:
            nid = int(nr['id'])
            blk = _index_block_list(blocks_map.get(nid))
            n_reps = rep_by_node.get(nid) or {}
            issues: list[str] = []

            for fk in ('ipv4', 'ipv6'):
                if family_filter != 'all' and fk != family_filter:
                    continue
                b_entry = blk.get(fk)
                if isinstance(b_entry, dict) and b_entry.get('kind') not in (None, 'normal', 'idle'):
                    issues.append(f"{fk.upper()} 封锁异常: {b_entry.get('label') or b_entry.get('kind')}")

            ipq_summary: dict[str, Any] = {}
            for fk, d in (n_reps.get('ipquality') or {}).items():
                scores = d.get('scores') or {}
                numeric_scores = [float(v) for v in scores.values() if isinstance(v, (int, float))]
                max_risk = max(numeric_scores) if numeric_scores else None
                media = d.get('media') or []
                unlocked = [
                    str(m.get('name'))
                    for m in media
                    if isinstance(m, dict) and m.get('status') in ('yes', 'native', 'unlocked', 'ok')
                ]
                if max_risk is not None and max_risk >= 75:
                    issues.append(f'{fk.upper()} 风险分偏高({max_risk:.0f})')
                ipq_summary[fk] = {
                    'ip_type': (d.get('info') or {}).get('ip_type'),
                    'asn': (d.get('info') or {}).get('asn'),
                    'scores': scores,
                    'unlocked_services': unlocked,
                    'unlocked_count': len(unlocked),
                    'total_media_checked': len(media),
                }

            bgp_summary: dict[str, Any] = {}
            for fk, d in (n_reps.get('bgp') or {}).items():
                rpki = d.get('rpki') or {}
                st = str(rpki.get('state') or rpki.get('status') or '')
                if st.lower() == 'invalid':
                    issues.append(f'{fk.upper()} RPKI Invalid')
                bgp_summary[fk] = {
                    'prefix': d.get('prefix'),
                    'origins': d.get('origins') or [],
                    'rpki': rpki,
                }

            if issues:
                abnormal_count += 1
            if only_abnormal and not issues:
                continue
            items.append({
                'node_id': nid,
                'name': str(nr['name']),
                'location': str(nr['location'] or ''),
                'group_name': str(nr['group_name'] or ''),
                'issues': issues,
                'block_summary': blk,
                'ipquality': ipq_summary,
                'bgp': bgp_summary,
            })

        return {
            'ok': True,
            'mode': 'cluster',
            'total_checked': len(nodes),
            'abnormal_nodes': abnormal_count,
            'items': items,
        }

    def _tool_traffic_quota_report(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        from hop import server as srv

        days = int(args.get('days', 30))
        single_nid = args.get('node_id')
        expiring_days = int(args.get('expiring_within_days', 30))
        now = int(time.time())
        today_bj = dt.datetime.fromtimestamp(now, tz=BEIJING_TZ).date()

        with self.server.connection() as c:
            if single_nid is not None:
                self._resolve_monitor_node(c, node_id=int(single_nid))
            ledger = query_daily_traffic_ledger(c, days=days, node_id=single_nid, now_ts=now)
            rows = c.execute(
                'SELECT id, name, provider, location, group_name, price, expires_at, auto_renew, renew_cycle, traffic_config_json '
                'FROM nodes ORDER BY id'
            ).fetchall()
            quotas = evaluate_quotas_batch(c, rows, now_ts=now)

        quota_ranking: list[dict[str, Any]] = []
        billing_items: list[dict[str, Any]] = []
        expiring_soon: list[dict[str, Any]] = []
        total_monthly_cny = 0.0

        for r in rows:
            nid = int(r['id'])
            if single_nid is not None and nid != int(single_nid):
                continue
            q = quotas.get(nid)
            if q:
                quota_ranking.append({
                    'node_id': nid,
                    'name': str(r['name']),
                    'used_bytes': int(q['used_bytes']),
                    'limit_bytes': int(q['limit_bytes']),
                    'remaining_bytes': int(q['remaining_bytes']),
                    'used_human': format_bytes_human(int(q['used_bytes'])),
                    'limit_human': format_bytes_human(int(q['limit_bytes'])),
                    'usage_pct': float(q['usage_pct']),
                    'mode': q['mode'],
                    'next_reset': q['next_reset'],
                    'warn_reached': bool(q['warn_reached']),
                    'exhausted': bool(q['exhausted']),
                })

            exp = str(r['expires_at'] or '').strip()
            days_left: int | None = None
            if exp and exp != 'permanent':
                try:
                    days_left = (dt.date.fromisoformat(exp) - today_bj).days
                except ValueError:
                    days_left = None
            mc = srv.parse_price_monthly_cny(str(r['price'] or ''))
            if mc is not None:
                total_monthly_cny = round(total_monthly_cny + mc, 2)
            b_entry = {
                'node_id': nid,
                'name': str(r['name']),
                'provider': str(r['provider'] or ''),
                'price': str(r['price'] or ''),
                'monthly_cny': mc,
                'expires_at': exp,
                'days_left': days_left,
                'auto_renew': bool(r['auto_renew']),
                'renew_cycle': str(r['renew_cycle'] or ''),
            }
            billing_items.append(b_entry)
            if days_left is not None and days_left <= expiring_days:
                expiring_soon.append(b_entry)

        quota_ranking.sort(key=lambda x: float(x['usage_pct']), reverse=True)
        expiring_soon.sort(key=lambda x: int(x['days_left'] or 0))

        return {
            'ok': True,
            'today': ledger['today'],
            'days': ledger['days'],
            'cluster_today_rx_bytes': ledger['today_rx_bytes'],
            'cluster_today_tx_bytes': ledger['today_tx_bytes'],
            'cluster_total_rx_bytes': ledger['total_rx_bytes'],
            'cluster_total_tx_bytes': ledger['total_tx_bytes'],
            'estimated_monthly_cost_cny': total_monthly_cny,
            'quota_ranking': quota_ranking,
            'expiring_soon': expiring_soon,
            'billing': billing_items,
            'daily_totals': ledger['daily_totals'][: min(60, len(ledger['daily_totals']))],
            'node_daily': ledger['node_daily'] if single_nid is not None else {},
        }

    def _tool_recommend_nodes(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        from hop import server as srv

        scenario = args.get('scenario') or 'cn_relay'
        target_prov = (args.get('target_province') or '').strip()
        carrier = (args.get('carrier') or '').strip()
        family = args.get('family') or 'ipv4'
        req_unlock = [str(u).strip().lower() for u in (args.get('require_unlock') or ()) if str(u).strip()]
        min_rem_gb = float(args.get('min_remaining_gb', 0.0))
        require_forwarder = bool(args.get('require_forwarder_ready', False))
        top_k = int(args.get('top_k', 5))

        if target_prov and target_prov not in CN_PROVINCE_SET:
            raise _ToolError(f'不支持的目标省份：{target_prov}', code='invalid_params')
        if carrier and carrier not in CN_CARRIERS:
            raise _ToolError(f'不支持的运营商：{carrier}', code='invalid_params')

        now = int(time.time())
        min_rem_bytes = int(min_rem_gb * (1024**3))

        with self.server.connection() as c:
            rows = c.execute('SELECT * FROM nodes ORDER BY id').fetchall()
            all_ids = [int(r['id']) for r in rows]
            quotas = evaluate_quotas_batch(c, rows, now_ts=now)
            blocks = query_block_summaries(c, all_ids, public=False) if all_ids else {}
            _fb, p2f, _f2p, forwarder_by_id = self._forwarder_inventory_maps(c)

            rep_rows = c.execute(
                'SELECT node_id, kind, family, payload FROM node_reports WHERE family=?',
                (family,),
            ).fetchall()
            ipq_by_nid: dict[int, dict[str, Any]] = {}
            for rr in rep_rows:
                if rr['kind'] == 'ipquality':
                    try:
                        ipq_by_nid[int(rr['node_id'])] = json.loads(rr['payload'])
                    except ValueError:
                        pass

            route_rows = c.execute(
                'SELECT r.node_id, r.route_label, t.region, t.carrier '
                'FROM route_traces r JOIN observation_targets t ON t.id=r.target_id '
                'WHERE r.family=?',
                (family,),
            ).fetchall()
            routes_by_nid: dict[int, list[sqlite3.Row]] = {}
            for rtr in route_rows:
                routes_by_nid.setdefault(int(rtr['node_id']), []).append(rtr)

            speed_rows = c.execute(
                'SELECT node_id, MAX(avg_mbps) AS best_avg, MAX(max_mbps) AS best_max '
                "FROM speed_samples WHERE family=? AND status='ok' AND measured_at>=? GROUP BY node_id",
                (family, now - 7 * 86400),
            ).fetchall()
            speed_by_nid = {
                int(sr['node_id']): (float(sr['best_avg'] or 0.0), float(sr['best_max'] or 0.0))
                for sr in speed_rows
            }

            lat_by_nid: dict[int, dict[str, Any]] = {}
            for r in rows:
                nid = int(r['id'])
                lat_by_nid[nid] = build_node_latency_detail(
                    c, nid, '24h', family, scope='cn', compact=True, include_points=False
                )

        candidates: list[dict[str, Any]] = []
        disqualified: list[dict[str, Any]] = []

        for r in rows:
            nid = int(r['id'])
            name = str(r['name'])
            probe_online = bool(r['agent_hash'] and r['last_seen'] and (now - int(r['last_seen'])) < srv.ONLINE_SECONDS)
            fid = p2f.get(nid)
            fnode = forwarder_by_id.get(fid) if fid is not None else None
            forwarder_online = bool(
                fnode and (fnode.get('online') is True or fnode.get('status') in ('online', 'ready', 'ok'))
            )

            if not probe_online and not forwarder_online:
                disqualified.append({'node_id': nid, 'name': name, 'reason': '机器当前离线'})
                continue
            if require_forwarder and (fid is None or not forwarder_online):
                disqualified.append({'node_id': nid, 'name': name, 'reason': '未绑定在线的转发服务节点'})
                continue
            if family == 'ipv6' and not r['public_ipv6'] and not (fnode and fnode.get('ipv6_capable')):
                disqualified.append({'node_id': nid, 'name': name, 'reason': '无可用 IPv6 地址'})
                continue

            blk_fam = _index_block_list(blocks.get(nid)).get(family)
            if isinstance(blk_fam, dict) and blk_fam.get('kind') not in (None, 'normal', 'idle'):
                disqualified.append({
                    'node_id': nid,
                    'name': name,
                    'reason': f"{family.upper()} 处于封锁异常（{blk_fam.get('label') or blk_fam.get('kind')}）",
                })
                continue

            q = quotas.get(nid)
            if q:
                if q.get('exhausted'):
                    disqualified.append({'node_id': nid, 'name': name, 'reason': '流量配额已耗尽'})
                    continue
                if min_rem_bytes > 0 and int(q.get('remaining_bytes') or 0) < min_rem_bytes:
                    disqualified.append({'node_id': nid, 'name': name, 'reason': '剩余流量不足'})
                    continue

            ipq = ipq_by_nid.get(nid) or {}
            media_items = [m for m in (ipq.get('media') or ()) if isinstance(m, dict)]
            unlocked_names = [
                str(m.get('name') or '')
                for m in media_items
                if m.get('status') in ('yes', 'native', 'unlocked', 'ok')
            ]
            if req_unlock:
                low_unlocked = [u.lower() for u in unlocked_names]
                missing_u = [
                    req_u for req_u in req_unlock
                    if not any(req_u in lu for lu in low_unlocked)
                ]
                if missing_u:
                    disqualified.append({
                        'node_id': nid,
                        'name': name,
                        'reason': f'未满足指定服务解锁要求：{", ".join(missing_u)}',
                    })
                    continue

            # Compute latency & peak metrics
            pmap = (lat_by_nid.get(nid) or {}).get('province_map') or {}
            med_list: list[float] = []
            peak_list: list[float] = []
            fail_list: list[float] = []
            target_provs = [target_prov] if (target_prov and target_prov in pmap) else list(pmap.keys())
            for pv in target_provs:
                cmap = pmap.get(pv) or {}
                if carrier:
                    cent = cmap.get(carrier)
                    if isinstance(cent, dict):
                        if cent.get('median_ms') is not None:
                            med_list.append(float(cent['median_ms']))
                        if cent.get('peak_median_ms') is not None:
                            peak_list.append(float(cent['peak_median_ms']))
                        if cent.get('fail_rate') is not None:
                            fail_list.append(float(cent['fail_rate']))
                else:
                    ov = cmap.get('综合') or {}
                    if ov.get('median_ms') is not None:
                        med_list.append(float(ov['median_ms']))
                    if ov.get('peak_median_ms') is not None:
                        peak_list.append(float(ov['peak_median_ms']))
                    for ck, cv in cmap.items():
                        if ck != '综合' and isinstance(cv, dict) and cv.get('fail_rate') is not None:
                            fail_list.append(float(cv['fail_rate']))

            avg_rtt = round(sum(med_list) / len(med_list), 2) if med_list else None
            avg_peak = round(sum(peak_list) / len(peak_list), 2) if peak_list else avg_rtt
            avg_loss = round(sum(fail_list) / len(fail_list) * 100.0, 2) if fail_list else 0.0

            # Scoring components (0..100)
            reasons: list[str] = []
            lat_score = 55.0
            if avg_rtt is not None:
                eff_ms = avg_peak if avg_peak is not None else avg_rtt
                lat_score = max(5.0, min(100.0, 105.0 - eff_ms * 0.35 - avg_loss * 2.5))
                if avg_peak is not None and avg_rtt > 0 and avg_peak <= avg_rtt * 1.15:
                    lat_score = min(100.0, lat_score + 6.0)
                    reasons.append(f'晚高峰稳定（平峰 {avg_rtt:.1f}ms / 晚高峰 {avg_peak:.1f}ms）')
                else:
                    reasons.append(f'延迟中位数 {avg_rtt:.1f}ms（丢包率 {avg_loss:.1f}%）')

            # Route premium labels
            premium_labels: set[str] = set()
            for rtr in routes_by_nid.get(nid, ()):
                if target_prov and rtr['region'] != target_prov:
                    continue
                if carrier and rtr['carrier'] != carrier:
                    continue
                lbl = str(rtr['route_label'] or '')
                for tag in ('CN2 GIA', 'CTGNet', 'AS9929', 'CMIN2', 'CUG'):
                    if tag in lbl:
                        premium_labels.add(tag)
            route_bonus = 15.0 if premium_labels else 0.0
            if premium_labels:
                reasons.append(f'精品回程线路（{"/".join(sorted(premium_labels))}）')

            best_avg_mbps, best_max_mbps = speed_by_nid.get(nid, (0.0, 0.0))
            speed_score = min(100.0, 40.0 + best_max_mbps * 0.12) if best_max_mbps > 0 else 50.0
            if best_max_mbps >= 200:
                reasons.append(f'单线程峰值测速 {best_max_mbps:.0f} Mbps')

            scores_dict = ipq.get('scores') or {}
            num_risks = [float(v) for v in scores_dict.values() if isinstance(v, (int, float))]
            avg_risk = (sum(num_risks) / len(num_risks)) if num_risks else 35.0
            unlock_score = min(100.0, 35.0 + len(unlocked_names) * 10.0 + max(0.0, (60.0 - avg_risk) * 0.35))
            if unlocked_names:
                reasons.append(f'已解锁 {len(unlocked_names)} 项流媒体/AI（{", ".join(unlocked_names[:4])}）')

            monthly_cny = srv.parse_price_monthly_cny(str(r['price'] or ''))
            cost_score = (
                max(15.0, min(100.0, 100.0 - monthly_cny * 0.6))
                if monthly_cny is not None
                else 55.0
            )
            if monthly_cny is not None:
                reasons.append(f'折算月成本约 ¥{monthly_cny:.1f}/月')

            # Resource headroom penalty if overloaded
            load_penalty = 0.0
            td = srv.telemetry_data(r).get('metrics')
            if isinstance(td, dict):
                cpu_p = td.get('cpu_percent')
                if isinstance(cpu_p, (int, float)) and cpu_p > 85:
                    load_penalty += 12.0

            if scenario == 'streaming_ai':
                raw_total = unlock_score * 0.50 + lat_score * 0.25 + speed_score * 0.15 + cost_score * 0.10 + route_bonus * 0.3
            elif scenario == 'transit_entry':
                forwarder_bonus = 12.0 if (fid is not None and forwarder_online) else 0.0
                raw_total = lat_score * 0.50 + speed_score * 0.25 + cost_score * 0.15 + route_bonus * 0.6 + forwarder_bonus
            elif scenario == 'cost_effective':
                raw_total = cost_score * 0.45 + lat_score * 0.30 + speed_score * 0.15 + unlock_score * 0.10 + route_bonus * 0.3
            else:  # cn_relay
                raw_total = lat_score * 0.50 + speed_score * 0.20 + unlock_score * 0.15 + cost_score * 0.15 + route_bonus * 0.7

            final_score = round(max(1.0, min(100.0, raw_total - load_penalty)), 1)
            if fid is not None and forwarder_online:
                reasons.append(f'转发服务已就绪（forwarder_node_id={fid}）')

            candidates.append({
                'node_id': nid,
                'forwarder_node_id': fid,
                'name': name,
                'location': str(r['location'] or ''),
                'group_name': str(r['group_name'] or ''),
                'score': final_score,
                'metrics': {
                    'median_rtt_ms': avg_rtt,
                    'peak_rtt_ms': avg_peak,
                    'loss_pct': avg_loss,
                    'peak_speed_mbps': round(best_max_mbps, 1) if best_max_mbps > 0 else None,
                    'premium_routes': sorted(premium_labels),
                    'unlocked_services': unlocked_names,
                    'monthly_cny': monthly_cny,
                    'remaining_bytes': int(q['remaining_bytes']) if q else None,
                },
                'reasons': reasons,
            })

        candidates.sort(key=lambda x: (-float(x['score']), int(x['node_id'])))
        return {
            'ok': True,
            'scenario': scenario,
            'target_province': target_prov or '全国综合',
            'carrier': carrier or '三网综合',
            'family': family,
            'recommended': candidates[:top_k],
            'total_qualified': len(candidates),
            'disqualified': disqualified[:20],
        }

    def _tool_forwarder_routes_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        route_id = args.get('route_id')
        keyword = (args.get('keyword') or '').strip().lower()
        enabled_only = bool(args.get('enabled_only', False))
        include_traffic = bool(args.get('include_traffic', True))
        include_online_ips = bool(args.get('include_online_ips', False))

        orch = self.server.forwarder_orchestrator
        with self.server.connection() as c:
            _fb, _p2f, f2p, forwarder_by_id = self._forwarder_inventory_maps(c)

        # Snapshot tombstones BEFORE and AFTER loopback reads to close the TOCTOU window
        # where an async delete finishes between GET /api/routes and post-read sanitization.
        pre_del_ids, pre_sync_ids = orch.filter_snapshots()
        with self._forwarder_session() as tok:
            st_r, raw_routes = self._forwarder_loopback('GET', '/api/routes', session_token=tok)
            self._forwarder_expect_ok(st_r, raw_routes, ok_codes=(200,), action_label='查询转发链路')
            st_s, raw_status = self._forwarder_loopback('GET', '/api/status', session_token=tok)
            st_q, raw_quotas = self._forwarder_loopback('GET', '/api/quotas', session_token=tok)
            raw_traffic = {}
            if include_traffic:
                st_t, td = self._forwarder_loopback('GET', '/api/traffic', session_token=tok)
                if st_t == 200 and isinstance(td, dict):
                    raw_traffic = td
            raw_ips = {}
            if include_online_ips:
                st_ip, ipd = self._forwarder_loopback('GET', '/api/online-ips', session_token=tok)
                if st_ip == 200 and isinstance(ipd, dict):
                    raw_ips = ipd

        post_del_ids, post_sync_ids = orch.filter_snapshots()
        del_ids = pre_del_ids | post_del_ids
        sync_ids = (pre_sync_ids & post_sync_ids) | post_sync_ids
        routes_list = sanitize_read_payload(
            '/api/routes', raw_routes if isinstance(raw_routes, list) else [], del_ids, sync_ids
        )
        status_list = sanitize_read_payload(
            '/api/status', raw_status if (st_s == 200 and isinstance(raw_status, list)) else [], del_ids, sync_ids
        )
        quotas_list = sanitize_read_payload(
            '/api/quotas', raw_quotas if (st_q == 200 and isinstance(raw_quotas, list)) else [], del_ids, sync_ids
        )
        traffic_map = sanitize_read_payload('/api/traffic', raw_traffic, del_ids, sync_ids)
        ips_payload = sanitize_read_payload('/api/online-ips', raw_ips, del_ids, sync_ids) if include_online_ips else {}

        status_by_rid = {int(s['route_id']): s for s in status_list if isinstance(s, dict) and type(s.get('route_id')) is int}
        quota_by_rid = {int(q['route_id']): q for q in quotas_list if isinstance(q, dict) and type(q.get('route_id')) is int}
        orch_state = orch.get_state()
        route_errors = orch_state.get('route_errors') or {}
        route_ips_map = (ips_payload.get('routes') or {}) if isinstance(ips_payload, dict) else {}

        items: list[dict[str, Any]] = []
        for rt in routes_list:
            if not isinstance(rt, dict) or type(rt.get('id')) is not int:
                continue
            rid = int(rt['id'])
            if route_id is not None and rid != int(route_id):
                continue
            if enabled_only and not rt.get('enabled'):
                continue
            hops_enriched = []
            hop_names: list[str] = []
            for h in (rt.get('hops') or ()):
                if not isinstance(h, dict):
                    continue
                fnid = h.get('node_id')
                fn_meta = forwarder_by_id.get(int(fnid)) if type(fnid) is int else None
                nname = str((fn_meta or {}).get('name') or h.get('node_name') or f'#{fnid}')
                hop_names.append(nname)
                hops_enriched.append({
                    **h,
                    'node_name': nname,
                    'monitor_node_id': f2p.get(int(fnid)) if type(fnid) is int else None,
                })
            if keyword:
                hay = ' '.join([str(rt.get('name') or ''), str(rt.get('target') or ''), *hop_names]).lower()
                if keyword not in hay:
                    continue
            entry: dict[str, Any] = {
                **rt,
                'hops': hops_enriched,
                'syncing': rid in sync_ids,
                'apply_error': route_errors.get(str(rid), ''),
                'live_status': status_by_rid.get(rid),
                'quota_usage': quota_by_rid.get(rid),
            }
            if include_traffic:
                entry['traffic'] = traffic_map.get(str(rid))
            if include_online_ips:
                entry['online_ips'] = route_ips_map.get(str(rid))
            items.append(entry)

        if route_id is not None and not items:
            raise _ToolError(f'转发链路不存在或正在删除中（route_id={route_id}）', code='route_not_found')

        return {
            'ok': True,
            'count': len(items),
            'orchestrator': {
                'syncing_ids': orch_state['syncing_ids'],
                'deleting_ids': orch_state['deleting_ids'],
                'route_errors': route_errors,
            },
            'routes': items,
        }

    def _tool_forwarder_singbox_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        user_id = args.get('user_id')
        monitor_nid = args.get('node_id')
        forwarder_nid = args.get('forwarder_node_id')
        include_export = bool(args.get('include_export', False))
        export_family = args.get('address_family') or 'ipv4'
        scan_unmanaged = bool(args.get('scan_unmanaged', False))

        with self.server.connection() as c:
            _fb, p2f, f2p, _by_id = self._forwarder_inventory_maps(c)
            if monitor_nid is not None and forwarder_nid is None:
                forwarder_nid = p2f.get(int(monitor_nid))
                if forwarder_nid is None:
                    raise _ToolError(f'探针机器 #{monitor_nid} 尚未绑定转发服务节点', code='forwarder_unlinked')

        with self._forwarder_session() as tok:
            st, raw_users = self._forwarder_loopback('GET', '/api/singbox/users', session_token=tok)
            self._forwarder_expect_ok(st, raw_users, ok_codes=(200,), action_label='查询 sing-box 代理节点')
            users_list = raw_users if isinstance(raw_users, list) else []

            matched: list[dict[str, Any]] = []
            for u in users_list:
                if not isinstance(u, dict) or type(u.get('id')) is not int:
                    continue
                uid = int(u['id'])
                if user_id is not None and uid != int(user_id):
                    continue
                fnid = u.get('node_id')
                if forwarder_nid is not None and fnid != int(forwarder_nid):
                    continue
                item = {
                    **u,
                    'monitor_node_id': f2p.get(int(fnid)) if type(fnid) is int else None,
                }
                if include_export or user_id is not None:
                    est, exp_data = self._forwarder_loopback(
                        'GET',
                        f'/api/singbox/users/{uid}/export?address_family={url_quote(export_family)}',
                        session_token=tok,
                    )
                    if est == 200 and isinstance(exp_data, dict):
                        cleaned_exp = {
                            k: v for k, v in exp_data.items() if k not in ('qr_data_url', 'qrcode')
                        }
                        item['export'] = cleaned_exp
                matched.append(item)

            if user_id is not None and not matched:
                raise _ToolError(f'代理节点不存在（user_id={user_id}）', code='user_not_found')

            scanned = None
            if scan_unmanaged:
                if forwarder_nid is None:
                    raise _ToolError('扫描外部未纳管 sing-box 实例需指定 node_id 或 forwarder_node_id', code='invalid_params')
                sst, sdata = self._forwarder_loopback(
                    'GET', f'/api/nodes/{int(forwarder_nid)}/singbox/scan', session_token=tok, timeout=30.0
                )
                self._forwarder_expect_ok(sst, sdata, ok_codes=(200,), action_label='扫描节点 sing-box 实例')
                scanned = sdata if isinstance(sdata, list) else []

        out: dict[str, Any] = {'ok': True, 'count': len(matched), 'users': matched}
        if scanned is not None:
            out['scanned_external'] = scanned
        return out

    def _tool_forwarder_subscriptions_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        sub_id = args.get('subscription_id')
        include_candidates = bool(args.get('include_candidates', False))
        include_links = bool(args.get('include_links', True))
        preview_fmt = args.get('preview_format') or 'none'

        sub_origin = self._subscription_base_url()

        with self._forwarder_session() as tok:
            st, raw_subs = self._forwarder_loopback('GET', '/api/subscriptions', session_token=tok)
            self._forwarder_expect_ok(st, raw_subs, ok_codes=(200,), action_label='查询客户端订阅')
            subs_list = (raw_subs.get('subscriptions') if isinstance(raw_subs, dict) else None) or []

            items: list[dict[str, Any]] = []
            for s in subs_list:
                if not isinstance(s, dict) or type(s.get('id')) is not int:
                    continue
                sid = int(s['id'])
                if sub_id is not None and sid != int(sub_id):
                    continue
                entry = dict(s)
                if include_links and s.get('link_available'):
                    lst, ldata = self._forwarder_loopback('GET', f'/api/subscriptions/{sid}/link', session_token=tok)
                    if lst == 200 and isinstance(ldata, dict) and ldata.get('token'):
                        stok = str(ldata['token'])
                        entry['subscription_url'] = f'{sub_origin}/sub/{stok}'
                if preview_fmt != 'none' and (sub_id is not None or len(subs_list) <= 3):
                    pst, pdata = self._forwarder_loopback(
                        'GET',
                        f'/api/subscriptions/{sid}/preview?format={url_quote(preview_fmt)}',
                        session_token=tok,
                    )
                    if pst == 200 and isinstance(pdata, dict):
                        content_str = str(pdata.get('content') or '')
                        if len(content_str) > 32768:
                            pdata = {**pdata, 'content': content_str[:32768], 'truncated': True}
                        entry['preview'] = pdata
                items.append(entry)

            if sub_id is not None and not items:
                raise _ToolError(f'订阅不存在（subscription_id={sub_id}）', code='subscription_not_found')

            candidates = None
            if include_candidates:
                cst, cdata = self._forwarder_loopback('GET', '/api/subscriptions/candidates', session_token=tok)
                if cst == 200 and isinstance(cdata, dict):
                    candidates = cdata.get('nodes') or []

        out: dict[str, Any] = {'ok': True, 'count': len(items), 'subscriptions': items}
        if candidates is not None:
            out['candidates'] = candidates
        return out

    def _tool_audit_alerts_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        from hop import server as srv

        include_audit = bool(args.get('include_audit', True))
        include_alerts = bool(args.get('include_alerts', True))
        include_sched = bool(args.get('include_scheduled_tasks', True))
        include_forwarder_audit = bool(args.get('include_forwarder_audit', False))
        include_traffic_audit = bool(args.get('include_traffic_audit', False))
        action_filter = (args.get('action_filter') or '').strip()
        node_id = args.get('node_id')
        limit = int(args.get('limit', 50))
        now = int(time.time())

        out: dict[str, Any] = {'ok': True}
        with self.server.connection() as c:
            if include_audit:
                clauses: list[str] = []
                q_args: list[Any] = []
                if action_filter:
                    clauses.append('(action=? OR action LIKE ?)')
                    q_args.extend([action_filter, f'{action_filter}%'])
                if node_id is not None:
                    clauses.append('node_id=?')
                    q_args.append(int(node_id))
                where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ''
                q_args.append(limit)
                events = [
                    dict(r)
                    for r in c.execute(
                        f'SELECT id, at, action, node_id, target_name, detail FROM audit_events '
                        f'{where_sql} ORDER BY id DESC LIMIT ?',
                        tuple(q_args),
                    ).fetchall()
                ]
                out['audit_events'] = events

            if include_alerts:
                logs = query_alert_logs(c, limit=limit)
                if node_id is not None:
                    logs = [lg for lg in logs if lg.get('node_id') == int(node_id)]
                out['alert_logs'] = logs

            if include_sched:
                base_sql = (
                    'SELECT s.id,s.kind,s.node_id,s.run_at,s.status,s.created_at,s.dispatched_at,s.options_json,'
                    'n.name AS node_name,n.location AS node_location,n.group_name AS node_group,'
                    'n.geo_json,n.last_seen,n.agent_hash '
                    'FROM scheduled_tasks s LEFT JOIN nodes n ON n.id=s.node_id '
                )
                if node_id is not None:
                    srows = c.execute(
                        base_sql + 'WHERE s.node_id=? ORDER BY s.id DESC LIMIT ?',
                        (int(node_id), limit),
                    ).fetchall()
                else:
                    srows = c.execute(
                        base_sql + 'ORDER BY (s.status=\'pending\') DESC, s.run_at ASC, s.id DESC LIMIT ?',
                        (limit,),
                    ).fetchall()
                out['scheduled_tasks'] = [srv.serialize_scheduled_task(r, now) for r in srows]

        if include_forwarder_audit and self.server.forwarder_bridge.enabled:
            raw_fa = self.server.forwarder_bridge.list_audit(limit=limit)
            out['forwarder_audit'] = [srv.forwarder_admin_data(row) for row in raw_fa[:limit]]

        if include_traffic_audit and self.server.forwarder_bridge.enabled:
            with self._forwarder_session() as tok:
                tst, tdata = self._forwarder_loopback('GET', '/api/traffic-audit?page=1', session_token=tok)
                if tst == 200 and isinstance(tdata, dict):
                    items = (tdata.get('items') or [])[:limit]
                    out['traffic_audit'] = {**tdata, 'items': items}

        return out

    # ------------------------------------------------------------------
    # Tool Implementations (12..17 Read-Write Orchestration)
    # ------------------------------------------------------------------

    def _tool_node_manage(self, args: dict[str, Any], token_row: dict[str, Any]) -> dict[str, Any]:
        from hop import server as srv

        action = args['action']

        if action == 'create':
            name_val = (args.get('name') or '').strip()
            if not name_val:
                raise _ToolError('创建机器需要填写 name', code='invalid_params')
            cbody = {
                'name': name_val,
                'provider': args.get('provider', ''),
                'location': args.get('location', ''),
                'specs': args.get('specs', ''),
                'price': args.get('price', ''),
                'group_name': args.get('group_name', ''),
            }
            fields = srv.node_fields(cbody)
            exp_val = srv.validate_expires_at(args.get('expires_at', ''))
            ar_val = srv.validate_auto_renew(args.get('auto_renew', False))
            rc_val = srv.validate_renew_cycle(args.get('renew_cycle', ''))
            if not exp_val or exp_val == 'permanent':
                ar_val = False
                rc_val = ''
            elif not ar_val:
                rc_val = ''
            c_ts_cfg = validate_tests_config(args.get('tests_config'))
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                nid = srv.next_node_id(c)
                next_ord = srv.next_node_sort_order(c)
                c.execute(
                    'INSERT INTO nodes(id,name,provider,location,specs,price,expires_at,auto_renew,renew_cycle,'
                    'group_name,group_manual,sort_order,traffic_config_json,tests_config_json) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (
                        nid, *fields[:5], exp_val, 1 if ar_val else 0, rc_val,
                        fields[5], 1 if fields[5] else 0, next_ord,
                        serialize_traffic_config(None), serialize_tests_config(c_ts_cfg),
                    ),
                )
                det = ' · '.join(x for x in (fields[1], fields[2], fields[4]) if x)
                srv.audit(c, 'create', nid, target_name=fields[0], detail=det)
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_node_manage',
                    node_id=nid, target_name=fields[0], detail='创建机器档案',
                )
            self.server.admin_event('node_changed', nid)
            return {'ok': True, 'action': 'create', 'node_id': nid, 'name': fields[0]}

        if action == 'update':
            nid_arg = args.get('node_id')
            if type(nid_arg) is not int:
                raise _ToolError('update 操作需提供整数 node_id', code='invalid_params')
            nid = int(nid_arg)
            bridge = self.server.forwarder_bridge
            link = None
            with self.server.node_mutation() as (c, prepare):
                prepare(nid)
                row = c.execute('SELECT * FROM nodes WHERE id=?', (nid,)).fetchone()
                if row is None:
                    raise _ToolError(f'机器不存在（node_id={nid}）', code='node_not_found')
                merged_body = {
                    'name': args.get('name', row['name']),
                    'provider': args.get('provider', row['provider']),
                    'location': args.get('location', row['location']),
                    'specs': args.get('specs', row['specs']),
                    'price': args.get('price', row['price']),
                    'group_name': args.get('group_name', row['group_name']),
                }
                manual_flag = (
                    (1 if srv.text(merged_body, 'group_name', 80) else 0)
                    if 'group_name' in args
                    else int(row['group_manual'] or 0)
                )
                nf = srv.node_fields(merged_body)
                if bridge.enabled:
                    link = c.execute(
                        'SELECT forwarder_node_id, sync_name FROM forwarder_node_links WHERE monitor_node_id=?', (nid,)
                    ).fetchone()
                exp_val = srv.validate_expires_at(args['expires_at']) if 'expires_at' in args else row['expires_at']
                ar_val = srv.validate_auto_renew(args['auto_renew']) if 'auto_renew' in args else bool(row['auto_renew'])
                rc_val = srv.validate_renew_cycle(args['renew_cycle']) if 'renew_cycle' in args else (row['renew_cycle'] or '')
                if not exp_val or exp_val == 'permanent':
                    ar_val = False
                    rc_val = ''
                elif not ar_val:
                    rc_val = ''
                if not nf[5] and not manual_flag and row['geo_json']:
                    try:
                        auto_grp = srv.auto_group_from_geo(json.loads(row['geo_json']), nf[2])
                    except Exception:
                        auto_grp = ''
                    if auto_grp:
                        nf[5] = auto_grp
                cur_ts_cfg = parse_tests_config(row['tests_config_json'])
                next_ts_cfg = (
                    validate_tests_config(args.get('tests_config'), cur_ts_cfg)
                    if 'tests_config' in args
                    else cur_ts_cfg
                )
                c.execute(
                    'UPDATE nodes SET name=?,provider=?,location=?,specs=?,price=?,expires_at=?,auto_renew=?,'
                    'renew_cycle=?,group_name=?,group_manual=?,tests_config_json=? WHERE id=?',
                    (
                        *nf[:5], exp_val, 1 if ar_val else 0, rc_val,
                        nf[5], manual_flag, serialize_tests_config(next_ts_cfg), nid,
                    ),
                )
                snap_det = ' · '.join(x for x in (nf[1], nf[2], nf[4], exp_val) if x)
                srv.audit(c, 'edit', nid, target_name=nf[0], detail=snap_det)
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_node_manage',
                    node_id=nid, target_name=nf[0], detail=f'更新机器配置（{snap_det or "常规字段"}）',
                )
            self.server.invalidate_public_nodes()
            forwarder_warning = ''
            if link and link['sync_name'] and nf[0] != row['name']:
                try:
                    bridge.rename_node(int(link['forwarder_node_id']), nf[0])
                except ForwarderBridgeError as exc:
                    forwarder_warning = srv.redact_forwarder_text(str(exc))
            self.server.node_changed(nid)
            res: dict[str, Any] = {'ok': True, 'action': 'update', 'node_id': nid, 'name': nf[0]}
            if forwarder_warning:
                res['forwarder_warning'] = forwarder_warning
            return res

        if action == 'set_published':
            pub = args.get('published')
            if type(pub) is not bool:
                raise _ToolError('set_published 需提供布尔值 published', code='invalid_params')
            nids = list(dict.fromkeys(args.get('node_ids') or ([args['node_id']] if type(args.get('node_id')) is int else [])))
            if not nids:
                raise _ToolError('set_published 需提供 node_id 或 node_ids', code='invalid_params')
            ph = ','.join('?' for _ in nids)
            updated = 0
            skipped = 0
            with self.server.node_mutation() as (c, prepare):
                prepare(*nids)
                found = {
                    int(r['id']): r
                    for r in c.execute(f'SELECT id, name, agent_hash, last_seen FROM nodes WHERE id IN ({ph})', (*nids,)).fetchall()
                }
                if not found:
                    raise _ToolError('目标机器不存在', code='node_not_found')
                for nid in nids:
                    row = found.get(nid)
                    if not row:
                        continue
                    if pub and not (row['agent_hash'] and row['last_seen']):
                        skipped += 1
                        continue
                    c.execute('UPDATE nodes SET published=?, auto_publish=0 WHERE id=?', (1 if pub else 0, nid))
                    updated += 1
                if pub and updated == 0 and skipped > 0:
                    raise _ToolError('所选机器尚未收到 Agent 首次心跳，无法公开展示', code='conflict')
                act_lbl = '上架公开展示' if pub else '隐藏下架'
                single_id = nids[0] if len(nids) == 1 else None
                tname = str(found[single_id]['name']) if single_id in found else f'{updated} 台机器'
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_node_manage',
                    node_id=single_id, target_name=tname, detail=f'{act_lbl}（成功 {updated} 台，跳过 {skipped} 台）',
                )
            self.server.bump_obs_version(invalidate=True)
            self.server.node_changed()
            return {'ok': True, 'action': 'set_published', 'published': pub, 'updated': updated, 'skipped': skipped}

        if action == 'batch_group':
            nids = list(dict.fromkeys(args.get('node_ids') or ([args['node_id']] if type(args.get('node_id')) is int else [])))
            if not nids:
                raise _ToolError('batch_group 需提供 node_ids 或 node_id', code='invalid_params')
            grp = srv.text({'group_name': args.get('group_name', '')}, 'group_name', 80)
            manual = 1 if grp else 0
            ph = ','.join('?' for _ in nids)
            updated = 0
            with self.server.node_mutation() as (c, prepare):
                prepare(*nids)
                found = {
                    int(r['id']): r
                    for r in c.execute(f'SELECT id, geo_json, location FROM nodes WHERE id IN ({ph})', (*nids,)).fetchall()
                }
                if not found:
                    raise _ToolError('选中的机器均不存在', code='node_not_found')
                for nid in nids:
                    row = found.get(nid)
                    if not row:
                        continue
                    next_grp = grp
                    if not next_grp and row['geo_json']:
                        try:
                            next_grp = srv.auto_group_from_geo(json.loads(row['geo_json']), row['location'] or '')
                        except Exception:
                            next_grp = ''
                    c.execute('UPDATE nodes SET group_name=?, group_manual=? WHERE id=?', (next_grp, manual, nid))
                    updated += 1
                g_lbl = f'归入分组「{grp}」' if grp else '恢复按地区自动归组'
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_node_manage',
                    node_id=None, target_name=f'{updated} 台机器', detail=g_lbl,
                )
            self.server.bump_obs_version(invalidate=True)
            self.server.node_changed()
            return {'ok': True, 'action': 'batch_group', 'group_name': grp, 'updated': updated}

        if action == 'upgrade_agent':
            req_ids = list(dict.fromkeys(args.get('node_ids') or ([args['node_id']] if type(args.get('node_id')) is int else [])))
            now_ts = int(time.time())
            latest_ver = self.server.latest_agent_version or ''
            latest_tup = srv._parse_semver(latest_ver) if latest_ver else (0, 0, 0)
            with self.server.connection() as c:
                if req_ids:
                    ph = ','.join('?' for _ in req_ids)
                    rows = c.execute(
                        f'SELECT id, name, agent_hash, agent_version FROM nodes WHERE id IN ({ph}) ORDER BY id',
                        (*req_ids,),
                    ).fetchall()
                else:
                    rows = c.execute(
                        'SELECT id, name, agent_hash, agent_version FROM nodes WHERE agent_hash IS NOT NULL ORDER BY id'
                    ).fetchall()
                queued_ids: list[int] = []
                already_latest: list[int] = []
                for r in rows:
                    if not r['agent_hash']:
                        continue
                    av_tup = srv._parse_semver(r['agent_version'] or '')
                    if latest_tup > (0, 0, 0) and av_tup >= latest_tup:
                        already_latest.append(int(r['id']))
                        continue
                    queued_ids.append(int(r['id']))
                if queued_ids:
                    c.execute('BEGIN IMMEDIATE')
                    if not req_ids:
                        c.execute(
                            "INSERT INTO app_settings(key,value) VALUES('agent.ota_global_trigger',?) "
                            'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                            (str(now_ts),),
                        )
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_node_manage',
                        node_id=(queued_ids[0] if len(queued_ids) == 1 else None),
                        target_name=f'{len(queued_ids)} 台机器',
                        detail=f'触发远程 OTA 升级 → v{latest_ver}',
                    )
            if queued_ids:
                with self.server.live_lock:
                    for nid in queued_ids:
                        srv.bump_node_trigger(self.server.agent_upgrade_triggers, nid, now_ts)
                    self.server.settings_version += 1
            return {
                'ok': True,
                'action': 'upgrade_agent',
                'latest_agent_version': latest_ver,
                'queued_ids': queued_ids,
                'already_latest_ids': already_latest,
            }

        if action == 'delete':
            if args.get('confirm') is not True:
                raise _ToolError('删除机器属于不可逆高危操作，必须显式传入 confirm=true', code='confirm_required')
            nid_arg = args.get('node_id')
            if type(nid_arg) is not int:
                raise _ToolError('delete 操作需提供整数 node_id', code='invalid_params')
            nid = int(nid_arg)
            also_del_forwarder = bool(args.get('also_delete_forwarder', True))
            force_forwarder = bool(args.get('force_forwarder', False))
            bridge = self.server.forwarder_bridge

            with self.server.forwarder_link_lock:
                if bridge.enabled and also_del_forwarder:
                    with self.server.connection() as c:
                        link = c.execute(
                            'SELECT forwarder_node_id FROM forwarder_node_links JOIN nodes ON id=monitor_node_id WHERE monitor_node_id=?',
                            (nid,),
                        ).fetchone()
                    if link is not None:
                        fid = int(link[0])
                        self.server.forwarder_orchestrator.wait_for_nodes(frozenset({fid}), timeout=35.0)
                        try:
                            del_res = bridge.delete_node(fid, force=force_forwarder, auto_force_unreachable=True)
                            if del_res.get('ok') is not True:
                                raise _ToolError('转发服务未确认删除，已保留本地机器', code='forwarder_delete_failed')
                        except ForwarderBridgeError as exc:
                            if not (exc.status == 404 and exc.code == 'node_not_found'):
                                if exc.status == 409 or exc.code in ('node_in_use', 'subscription_policy'):
                                    raise _ToolError(
                                        f'该机器在转发服务中仍挂载着链路或订阅，请先解除后再删除：{exc.message}',
                                        code='node_in_use',
                                    ) from exc
                                raise

                with self.server.node_mutation() as (c, prepare):
                    prepare(nid)
                    row = c.execute('SELECT * FROM nodes WHERE id=?', (nid,)).fetchone()
                    if row is None:
                        raise _ToolError(f'机器不存在（node_id={nid}）', code='node_not_found')
                    snap_name = str(row['name'])
                    for tbl in (
                        'heartbeats', 'telemetry_history', 'node_traffic_daily', 'node_reports',
                        'route_traces', 'route_changes', 'speed_samples', 'benchmark_samples',
                        'scheduled_tasks', 'block_checks', 'target_nodes',
                    ):
                        c.execute(f'DELETE FROM {tbl} WHERE node_id=?', (nid,))
                    enqueue_latency_purge(c, 'node', nid)
                    c.execute(
                        'DELETE FROM alert_states WHERE state_key IN (?,?,?,?) OR state_key LIKE ?',
                        (f'node_online:{nid}', f'expiry:{nid}', f'route:{nid}', f'traffic:{nid}', f'block:{nid}:%'),
                    )
                    peer_tids = [
                        int(r['id'])
                        for r in c.execute('SELECT id FROM observation_targets WHERE peer_node_id=?', (nid,)).fetchall()
                    ]
                    if peer_tids:
                        peer_ph = ','.join('?' for _ in peer_tids)
                        for ptid in peer_tids:
                            enqueue_latency_purge(c, 'target', ptid)
                        c.execute(f'DELETE FROM route_traces WHERE target_id IN ({peer_ph})', (*peer_tids,))
                        c.execute(f'DELETE FROM route_changes WHERE target_id IN ({peer_ph})', (*peer_tids,))
                        c.execute(f'DELETE FROM observation_targets WHERE id IN ({peer_ph})', (*peer_tids,))
                        for ptid in peer_tids:
                            srv.prune_overview_latency_for_target(c, ptid, keep_node_ids=set())
                    c.execute('DELETE FROM forwarder_node_links WHERE monitor_node_id=?', (nid,))
                    c.execute('DELETE FROM forwarder_manual_unlinks WHERE monitor_node_id=?', (nid,))
                    c.execute('DELETE FROM forwarder_pending_tickets WHERE monitor_node_id=?', (nid,))
                    c.execute('DELETE FROM forwarder_ssh_deployments WHERE monitor_node_id=?', (nid,))
                    c.execute('DELETE FROM nodes WHERE id=?', (nid,))
                    with self.server.live_lock:
                        for attr in (
                            'live_telemetry', 'live_latencies', 'speed_triggers', 'ipquality_triggers',
                            'benchmark_triggers', 'bgp_triggers', 'route_triggers', 'route_trigger_opts',
                            'block_triggers', 'agent_upgrade_triggers',
                        ):
                            getattr(self.server, attr).pop(nid, None)
                        self.server.traffic_cache = None
                        self.server.admin_traffic_cache = None
                    self.server.clear_node_peer_state(nid)
                    self.server.clear_node_task_runs(nid)
                    srv.audit(c, 'delete', nid, target_name=snap_name)
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_node_manage',
                        node_id=nid, target_name=snap_name, detail='永久删除机器档案',
                    )
            self.server.wake_latency_purge()
            self.server.bump_obs_version(invalidate=True)
            self.server.node_changed(nid)
            return {'ok': True, 'action': 'delete', 'deleted_node_id': nid, 'name': snap_name}

        raise _ToolError(f'不支持的操作：{action}', code='invalid_params')

    def _tool_traffic_calibrate(self, args: dict[str, Any], token_row: dict[str, Any]) -> dict[str, Any]:
        now = int(time.time())
        with self.server.connection() as c:
            pre_row = self._resolve_monitor_node(c, node_id=args.get('node_id'), name=args.get('name'))
            assert pre_row is not None
            nid = int(pre_row['id'])

        with self.server.node_mutation() as (c, prepare):
            prepare(nid)
            row = c.execute('SELECT * FROM nodes WHERE id=?', (nid,)).fetchone()
            if row is None:
                raise _ToolError(f'机器不存在（node_id={nid}）', code='node_not_found')
            cur_cfg = parse_traffic_config(row['traffic_config_json'])
            patch: dict[str, Any] = {}
            if 'limit_gb' in args and args['limit_gb'] is not None:
                patch['limit_bytes'] = int(round(float(args['limit_gb']) * (1024**3)))
            elif 'limit_bytes' in args and args['limit_bytes'] is not None:
                patch['limit_bytes'] = int(args['limit_bytes'])
            for k in ('mode', 'reset_mode', 'reset_day', 'warn_pct'):
                if k in args and args[k] is not None:
                    patch[k] = args[k]

            next_cfg, target_used = validate_traffic_config(patch, cur_cfg)
            if args.get('reset_cycle_now') is True:
                next_cfg = apply_cycle_reset_offset(c, nid, next_cfg, row['expires_at'], now_ts=now)
            elif 'set_used_gb' in args and args['set_used_gb'] is not None:
                used_bytes = int(round(float(args['set_used_gb']) * (1024**3)))
                next_cfg = apply_cycle_used_target(c, nid, next_cfg, row['expires_at'], used_bytes, now_ts=now)
            elif target_used is not None:
                next_cfg = apply_cycle_used_target(c, nid, next_cfg, row['expires_at'], target_used, now_ts=now)

            c.execute("DELETE FROM alert_states WHERE state_key=?", (f'traffic:{nid}',))
            c.execute(
                'UPDATE nodes SET traffic_config_json=? WHERE id=?',
                (serialize_traffic_config(next_cfg), nid),
            )
            updated_row = c.execute('SELECT * FROM nodes WHERE id=?', (nid,)).fetchone()
            quota_after = evaluate_quotas_batch(c, [updated_row], now_ts=now).get(nid)
            lim_txt = format_bytes_human(int(next_cfg['limit_bytes'])) if int(next_cfg['limit_bytes']) > 0 else '不限额'
            self._record_write_audit(
                c, token_row=token_row, tool_name='hop_traffic_calibrate',
                node_id=nid, target_name=str(row['name']),
                detail=f'配额 {lim_txt} · 模式 {next_cfg["mode"]}',
            )

        self.server.invalidate_public_nodes()
        self.server.node_changed(nid)
        return {
            'ok': True,
            'node_id': nid,
            'node_name': str(row['name']),
            'traffic_config': next_cfg,
            'traffic_quota': quota_after,
        }

    def _tool_probe_trigger(self, args: dict[str, Any], token_row: dict[str, Any]) -> dict[str, Any]:
        from hop import server as srv

        action = args['action']
        now = int(time.time())

        if action == 'trigger_now':
            kind = args.get('kind')
            if kind not in ('speedtest', 'route', 'ipquality', 'bgp', 'block', 'benchmark'):
                raise _ToolError('trigger_now 需指定有效 kind（speedtest/route/ipquality/bgp/block/benchmark）', code='invalid_params')
            req_ids = srv.parse_target_node_ids(args.get('node_ids'))
            route_opts = srv.parse_route_options(args.get('route_options')) if kind == 'route' else {}
            inc_gb = bool(args.get('include_geekbench', False))

            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                valid_ids = srv.resolve_connected_node_ids(c, req_ids, now_ts=now, enforce_quota=True)
                for nid in valid_ids:
                    srv.audit(c, f'{kind}_trigger', nid)
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_probe_trigger',
                    node_id=(valid_ids[0] if len(valid_ids) == 1 else None),
                    target_name=f'{len(valid_ids)} 台机器',
                    detail=f'即时触发 {kind} 检测',
                )

            trig_ts = now
            with self.server.live_lock:
                if kind == 'benchmark':
                    for nid in valid_ids:
                        last = self.server.benchmark_triggers.get(nid, {}).get('trigger_at', 0)
                        trig_ts = max(now, int(last) + 1)
                        self.server.benchmark_triggers[nid] = {'trigger_at': trig_ts, 'include_geekbench': inc_gb}
                elif kind == 'bgp':
                    for nid in valid_ids:
                        trig_ts = srv.bump_node_trigger(self.server.bgp_triggers, nid, now)
                else:
                    tmap = srv.trigger_map_for_kind(self.server, kind)
                    for nid in valid_ids:
                        trig_ts = srv.bump_node_trigger(tmap, nid, now)
                        if kind == 'route':
                            self.server.route_trigger_opts[nid] = route_opts
            self.server.settings_changed()
            return {'ok': True, 'action': 'trigger_now', 'kind': kind, 'node_ids': valid_ids, 'trigger_at': trig_ts}

        if action == 'peer_probe':
            pairs, force = srv._parse_probe_pairs_post({
                'pairs': args.get('pairs'),
                'force': bool(args.get('force', False)),
            })
            with self.server.connection() as c:
                res = self.server.request_peer_probes(c, pairs, force=force, enqueue=True)
            return {'ok': True, 'action': 'peer_probe', 'results': res}

        if action == 'schedule':
            kind = srv.parse_task_kind(args.get('kind'))
            req_ids = srv.parse_target_node_ids(args.get('node_ids'), limit=100)
            run_at = args.get('run_at')
            if type(run_at) is not int or run_at < now - 60 or run_at > now + srv.MAX_SCHEDULE_AHEAD_SECONDS:
                raise _ToolError('run_at 须为未来 30 天内的 Unix 时间戳', code='invalid_params')
            sched_opts = srv.parse_route_options(args.get('route_options')) if kind == 'route' else {}
            sched_opts_json = json.dumps(sched_opts, ensure_ascii=False, separators=(',', ':')) if sched_opts else None
            task_ids: list[int] = []
            with self.server.node_mutation() as (c, prepare):
                prepare(*req_ids)
                srv.expire_and_prune_scheduled_tasks(c, now)
                valid_ids = srv.resolve_connected_node_ids(c, req_ids, now_ts=now, enforce_quota=True)
                pending_total = int(c.execute("SELECT count(*) FROM scheduled_tasks WHERE status='pending'").fetchone()[0])
                if pending_total + len(valid_ids) > srv.MAX_PENDING_SCHEDULED_TASKS:
                    raise _ToolError('待执行预约任务已达上限', code='rate_limited')
                for nid in valid_ids:
                    tid = int(c.execute(
                        "INSERT INTO scheduled_tasks(kind,node_id,run_at,status,created_at,options_json) VALUES(?,?,?,'pending',?,?)",
                        (kind, nid, run_at, now, sched_opts_json),
                    ).lastrowid)
                    task_ids.append(tid)
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_probe_trigger',
                    node_id=(valid_ids[0] if len(valid_ids) == 1 else None),
                    target_name=f'{len(valid_ids)} 台机器',
                    detail=f'预约 {kind} 检测 @ {run_at}',
                )
            return {'ok': True, 'action': 'schedule', 'kind': kind, 'run_at': run_at, 'task_ids': task_ids}

        if action == 'cancel_schedule':
            tid = args.get('task_id')
            if type(tid) is not int:
                raise _ToolError('cancel_schedule 需提供整数 task_id', code='invalid_params')
            with self.server.node_mutation() as (c, prepare):
                row = c.execute('SELECT id, node_id, status FROM scheduled_tasks WHERE id=?', (tid,)).fetchone()
                if row is None:
                    raise _ToolError(f'预约任务不存在（task_id={tid}）', code='not_found')
                prepare(int(row['node_id']))
                if row['status'] != 'pending':
                    raise _ToolError('该预约任务已执行或已取消', code='conflict')
                c.execute("UPDATE scheduled_tasks SET status='cancelled' WHERE id=?", (tid,))
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_probe_trigger',
                    node_id=int(row['node_id']), target_name=f'预约任务 #{tid}', detail='取消定时预约',
                )
            return {'ok': True, 'action': 'cancel_schedule', 'task_id': tid}

        if action == 'create_custom_target':
            tcfg_raw = args.get('target_config')
            if not isinstance(tcfg_raw, dict):
                raise _ToolError('create_custom_target 需提供 target_config 对象', code='invalid_params')
            allow_lb = self.server.public_url.startswith('http://')
            cfg = validate_target({**tcfg_raw, 'category': 'custom'}, allow_loopback=allow_lb)
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                if int(c.execute('SELECT count(*) FROM observation_targets').fetchone()[0]) >= MAX_TARGETS:
                    raise _ToolError(f'观测端点最多支持 {MAX_TARGETS} 个', code='limit_exceeded')
                bind_ids = cfg['node_ids'] or []
                if bind_ids:
                    ph = ','.join('?' for _ in bind_ids)
                    found = {r[0] for r in c.execute(f'SELECT id FROM nodes WHERE id IN ({ph})', (*bind_ids,)).fetchall()}
                    if len(found) != len(bind_ids):
                        raise _ToolError('关联机器列表中包含不存在的机器', code='node_not_found')
                tid = srv.next_target_id(c)
                c.execute(
                    'INSERT INTO observation_targets(id,name,category,region,carrier,host,port,peer_node_id,'
                    'trace_enabled,enabled,protocol,interval_sec,sort_order,created_at) '
                    'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (
                        tid, cfg['name'], 'custom', '', '', cfg['host'], cfg['port'], None,
                        0, cfg['enabled'], cfg['protocol'], cfg['interval_sec'], cfg['sort_order'], now,
                    ),
                )
                if bind_ids:
                    c.executemany(
                        'INSERT OR IGNORE INTO target_nodes(target_id,node_id) VALUES(?,?)',
                        [(tid, nid) for nid in bind_ids],
                    )
                    if tcfg_raw.get('set_as_overview') is True:
                        srv.apply_target_to_nodes_overview(c, tid, bind_ids)
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_probe_trigger',
                    node_id=None, target_name=f"端点「{cfg['name']}」",
                    detail=f"创建自定义探测 {cfg['protocol'].upper()} {cfg['host']}:{cfg['port']}",
                )
            self.server.targets_changed()
            return {'ok': True, 'action': 'create_custom_target', 'target_id': tid, 'name': cfg['name']}

        if action == 'update_custom_target':
            tid = args.get('target_id')
            tcfg_raw = args.get('target_config')
            if type(tid) is not int or not isinstance(tcfg_raw, dict):
                raise _ToolError('update_custom_target 需提供整数 target_id 与 target_config', code='invalid_params')
            allow_lb = self.server.public_url.startswith('http://')
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                existing = c.execute(
                    "SELECT * FROM observation_targets WHERE id=? AND category='custom'", (tid,)
                ).fetchone()
                if existing is None:
                    raise _ToolError(f'自定义探测任务不存在（target_id={tid}）', code='not_found')
                merged = {
                    k: tcfg_raw.get(k, existing[k])
                    for k in ('name', 'host', 'port', 'enabled', 'protocol', 'interval_sec', 'sort_order')
                }
                merged['category'] = 'custom'
                if 'target' in tcfg_raw:
                    merged['target'] = tcfg_raw['target']
                if 'node_ids' in tcfg_raw:
                    merged['node_ids'] = tcfg_raw['node_ids']
                cfg = validate_target(merged, allow_loopback=allow_lb)
                if cfg['node_ids'] is not None:
                    bind_ids = cfg['node_ids']
                    if bind_ids:
                        ph = ','.join('?' for _ in bind_ids)
                        found = {r[0] for r in c.execute(f'SELECT id FROM nodes WHERE id IN ({ph})', (*bind_ids,)).fetchall()}
                        if len(found) != len(bind_ids):
                            raise _ToolError('关联机器列表中包含不存在的机器', code='node_not_found')
                    c.execute('DELETE FROM target_nodes WHERE target_id=?', (tid,))
                    if bind_ids:
                        c.executemany(
                            'INSERT OR IGNORE INTO target_nodes(target_id,node_id) VALUES(?,?)',
                            [(tid, nid) for nid in bind_ids],
                        )
                    srv.prune_overview_latency_for_target(c, tid, keep_node_ids=set(bind_ids))
                c.execute(
                    'UPDATE observation_targets SET name=?,host=?,port=?,enabled=?,protocol=?,interval_sec=?,sort_order=? '
                    'WHERE id=?',
                    (cfg['name'], cfg['host'], cfg['port'], cfg['enabled'], cfg['protocol'], cfg['interval_sec'], cfg['sort_order'], tid),
                )
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_probe_trigger',
                    node_id=None, target_name=f"端点「{cfg['name']}」", detail='更新自定义探测配置',
                )
            self.server.targets_changed()
            return {'ok': True, 'action': 'update_custom_target', 'target_id': tid}

        if action == 'delete_custom_target':
            tid = args.get('target_id')
            if type(tid) is not int:
                raise _ToolError('delete_custom_target 需提供整数 target_id', code='invalid_params')
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                existing = c.execute(
                    "SELECT * FROM observation_targets WHERE id=? AND category='custom'", (tid,)
                ).fetchone()
                if existing is None:
                    raise _ToolError(f'自定义探测任务不存在（target_id={tid}）', code='not_found')
                c.execute('DELETE FROM target_nodes WHERE target_id=?', (tid,))
                enqueue_latency_purge(c, 'target', tid)
                c.execute('DELETE FROM route_traces WHERE target_id=?', (tid,))
                c.execute('DELETE FROM route_changes WHERE target_id=?', (tid,))
                c.execute('DELETE FROM observation_targets WHERE id=?', (tid,))
                srv.prune_overview_latency_for_target(c, tid, keep_node_ids=set())
                self._record_write_audit(
                    c, token_row=token_row, tool_name='hop_probe_trigger',
                    node_id=None, target_name=f"端点「{existing['name']}」", detail='删除自定义探测任务',
                )
            self.server.wake_latency_purge()
            self.server.targets_changed()
            return {'ok': True, 'action': 'delete_custom_target', 'deleted_target_id': tid}

        raise _ToolError(f'不支持的操作：{action}', code='invalid_params')

    def _resolve_forwarder_hop_ids(
        self,
        c: sqlite3.Connection,
        *,
        forwarder_node_ids: list[int] | None,
        monitor_node_ids: list[int] | None,
    ) -> list[int] | None:
        if forwarder_node_ids is not None:
            if not forwarder_node_ids:
                raise _ToolError('forwarder_node_ids 不能为空列表', code='invalid_params')
            return [int(x) for x in forwarder_node_ids]
        if monitor_node_ids is not None:
            if not monitor_node_ids:
                raise _ToolError('monitor_node_ids 不能为空列表', code='invalid_params')
            _fb, p2f, _f2p, _by_id = self._forwarder_inventory_maps(c)
            resolved: list[int] = []
            for pid in monitor_node_ids:
                fid = p2f.get(int(pid))
                if fid is None:
                    nrow = c.execute('SELECT name FROM nodes WHERE id=?', (int(pid),)).fetchone()
                    lbl = f"「{nrow['name']}」(#{pid})" if nrow else f'#{pid}'
                    raise _ToolError(f'探针机器 {lbl} 尚未绑定转发服务，无法作为转发跳点', code='forwarder_unlinked')
                resolved.append(fid)
            return resolved
        return None

    def _wait_orchestrator_apply_outside_lock(self, route_id: int, timeout_sec: float = 30.0) -> dict[str, Any]:
        """Poll orchestrator state OUTSIDE any reserve() context until route_id finishes syncing."""
        orch = self.server.forwarder_orchestrator
        deadline = time.monotonic() + max(0.5, timeout_sec)
        while time.monotonic() < deadline:
            st = orch.get_state()
            if route_id not in st['syncing_ids']:
                return {
                    'settled': True,
                    'apply_error': (st.get('route_errors') or {}).get(str(route_id), ''),
                }
            time.sleep(0.1)
        st = orch.get_state()
        return {
            'settled': route_id not in st['syncing_ids'],
            'apply_error': (st.get('route_errors') or {}).get(str(route_id), ''),
        }

    def _tool_forwarder_route_manage(self, args: dict[str, Any], token_row: dict[str, Any]) -> dict[str, Any]:
        action = args['action']
        orch = self.server.forwarder_orchestrator
        wait_apply = bool(args.get('wait_apply', True))

        with self.server.connection() as c:
            hop_fids = self._resolve_forwarder_hop_ids(
                c,
                forwarder_node_ids=args.get('forwarder_node_ids'),
                monitor_node_ids=args.get('monitor_node_ids'),
            )

        with self._forwarder_session() as tok:
            if action == 'create':
                name = (args.get('name') or '').strip()
                target = (args.get('target') or '').strip()
                if not name or not target or not hop_fids:
                    raise _ToolError(
                        '创建转发链路需提供 name、target（如 host:port）以及 monitor_node_ids 或 forwarder_node_ids',
                        code='invalid_params',
                    )
                quota_bytes: int | None = None
                if args.get('quota_gb') is not None:
                    quota_bytes = int(round(float(args['quota_gb']) * (1024**3)))
                elif args.get('quota_bytes') is not None:
                    quota_bytes = int(args['quota_bytes'])
                entry_port = args.get('entry_port')
                if entry_port == 0:
                    entry_port = None

                route_input: dict[str, Any] = {
                    'name': name,
                    'target': target,
                    'protocol': args.get('protocol') or 'tcp+udp',
                    'node_ids': hop_fids,
                    'entry_port': entry_port,
                    'enabled': bool(args.get('enabled', True)),
                    'listen_ipv6': bool(args.get('listen_ipv6', False)),
                    'quota_bytes': quota_bytes,
                    'quota_reset_day': int(args.get('quota_reset_day', 1)),
                }
                req_nodes = extract_input_nodes(route_input)
                req_name_key = extract_name_key(route_input)
                queued_apply = False

                with orch.reserve(req_nodes, name_key=req_name_key):
                    st, created = self._forwarder_loopback('POST', '/api/routes', route_input, session_token=tok)
                    self._forwarder_expect_ok(st, created, ok_codes=(200, 201), action_label='创建转发链路')
                    if not isinstance(created, dict) or type(created.get('id')) is not int:
                        raise _ToolError('转发服务返回链路格式异常', code='forwarder_bad_response')
                    rid = int(created['id'])
                    if created.get('enabled') is True:
                        actual_nodes = extract_route_nodes(created) or req_nodes
                        orch.enqueue_auto_apply(rid, str(created.get('name') or name), actual_nodes, session_token='')
                        queued_apply = True

                # CRITICAL: wait_apply MUST run AFTER exiting orchestrator.reserve() to avoid self-deadlock
                apply_meta: dict[str, Any] = {'auto_apply': 'queued' if queued_apply else 'skipped'}
                latest_route = created
                if queued_apply and wait_apply:
                    apply_meta.update(self._wait_orchestrator_apply_outside_lock(rid, timeout_sec=30.0))
                    gst, gdata = self._forwarder_loopback('GET', f'/api/routes/{rid}', session_token=tok)
                    if gst == 200 and isinstance(gdata, dict):
                        latest_route = gdata

                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_route_manage',
                        node_id=None, target_name=name,
                        detail=f'创建转发链路 #{rid} → {target}（{len(hop_fids)} 跳）',
                    )
                return {'ok': True, 'action': 'create', 'route': latest_route, **apply_meta}

            rid_arg = args.get('route_id')
            if type(rid_arg) is not int:
                raise _ToolError(f'{action} 操作需提供整数 route_id', code='invalid_params')
            rid = int(rid_arg)
            if orch.is_deleting(rid):
                raise _ToolError(f'链路 #{rid} 正在异步删除中', code='route_not_found')

            pre_st, old_route = self._forwarder_loopback('GET', f'/api/routes/{rid}', session_token=tok)
            self._forwarder_expect_ok(pre_st, old_route, ok_codes=(200,), action_label='读取转发链路')
            assert isinstance(old_route, dict)
            old_name = str(old_route.get('name') or f'#{rid}')

            if action == 'update':
                old_hop_ids = [
                    int(h['node_id'])
                    for h in (old_route.get('hops') or ())
                    if isinstance(h, dict) and type(h.get('node_id')) is int
                ]
                next_quota = old_route.get('quota_bytes')
                if 'quota_gb' in args:
                    next_quota = (
                        int(round(float(args['quota_gb']) * (1024**3)))
                        if args['quota_gb'] is not None and float(args['quota_gb']) > 0
                        else None
                    )
                elif 'quota_bytes' in args:
                    next_quota = int(args['quota_bytes']) if args['quota_bytes'] else None

                next_entry_port = args.get('entry_port', old_route.get('entry_port'))
                if next_entry_port == 0:
                    next_entry_port = None

                route_input = {
                    'name': (args.get('name') or old_name).strip(),
                    'target': (args.get('target') or str(old_route.get('target') or '')).strip(),
                    'protocol': args.get('protocol') or str(old_route.get('protocol') or 'tcp+udp'),
                    'node_ids': hop_fids if hop_fids is not None else old_hop_ids,
                    'entry_port': next_entry_port,
                    'enabled': bool(args['enabled']) if 'enabled' in args else bool(old_route.get('enabled', True)),
                    'listen_ipv6': (
                        bool(args['listen_ipv6'])
                        if 'listen_ipv6' in args
                        else bool(old_route.get('listen_ipv6', False))
                    ),
                    'quota_bytes': next_quota,
                    'quota_reset_day': int(args.get('quota_reset_day', old_route.get('quota_reset_day') or 1)),
                }
                old_nodes = extract_route_nodes(old_route)
                new_req_nodes = extract_input_nodes(route_input)
                lock_nodes = old_nodes | new_req_nodes
                req_name_key = extract_name_key(route_input)
                queued_apply = False

                with orch.reserve(lock_nodes, name_key=req_name_key):
                    if orch.is_deleting(rid):
                        raise _ToolError(f'链路 #{rid} 已删除', code='route_not_found')
                    ust, updated = self._forwarder_loopback('PUT', f'/api/routes/{rid}', route_input, session_token=tok)
                    self._forwarder_expect_ok(ust, updated, ok_codes=(200,), action_label='修改转发链路')
                    assert isinstance(updated, dict)
                    if updated.get('enabled') is True:
                        if is_deployable_changed(old_route, updated) or is_old_route_unhealthy(old_route):
                            actual_nodes = extract_route_nodes(updated) or new_req_nodes or old_nodes
                            orch.enqueue_auto_apply(
                                rid, str(updated.get('name') or route_input['name']), actual_nodes, session_token=''
                            )
                            queued_apply = True
                    else:
                        orch.cancel_pending_apply(rid, clear_error=True)

                # Wait outside reserve() lock
                apply_meta = {'auto_apply': 'queued' if queued_apply else 'skipped'}
                latest_route = updated
                if queued_apply and wait_apply:
                    apply_meta.update(self._wait_orchestrator_apply_outside_lock(rid, timeout_sec=30.0))
                    gst, gdata = self._forwarder_loopback('GET', f'/api/routes/{rid}', session_token=tok)
                    if gst == 200 and isinstance(gdata, dict):
                        latest_route = gdata

                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_route_manage',
                        node_id=None, target_name=str(route_input['name']),
                        detail=f"更新转发链路 #{rid} → {route_input['target']}",
                    )
                return {'ok': True, 'action': 'update', 'route': latest_route, **apply_meta}

            if action == 'delete':
                if args.get('confirm') is not True:
                    raise _ToolError('删除转发链路必须显式传入 confirm=true', code='confirm_required')
                orch.schedule_async_delete(old_route, session_token='')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_route_manage',
                        node_id=None, target_name=old_name, detail=f'异步秒删转发链路 #{rid}',
                    )
                return {'ok': True, 'action': 'delete', 'deleted_route_id': rid, 'async_scheduled': True}

            if action in ('apply', 'start', 'stop', 'verify'):
                if action == 'apply':
                    piggyback = orch.join_or_prepare_manual_apply(rid)
                    if piggyback is not None:
                        if not piggyback.done.wait(timeout=RESERVATION_WAIT_TIMEOUT):
                            raise ReservationTimeoutError('同节点前序转发任务仍在执行中，请稍后重试')
                        self._forwarder_expect_ok(
                            piggyback.status, piggyback.payload, ok_codes=(200, 207), action_label='下发转发链路'
                        )
                        return {'ok': True, 'action': 'apply', 'status': piggyback.status, 'result': piggyback.payload}
                elif action in ('stop', 'start'):
                    orch.cancel_pending_apply(rid, clear_error=(action == 'stop'))

                node_ids = extract_route_nodes(old_route)
                with orch.reserve(node_ids, all_nodes=not bool(node_ids)):
                    if orch.is_deleting(rid):
                        raise _ToolError(f'链路 #{rid} 已删除', code='route_not_found')
                    ast_code, a_data = self._forwarder_loopback(
                        'POST', f'/api/routes/{rid}/{action}', {}, session_token=tok, timeout=90.0
                    )
                    if action in ('apply', 'start') and ast_code in (200, 207):
                        orch.record_manual_apply_outcome(rid, ast_code, a_data)
                    elif action == 'stop' and ast_code == 200:
                        orch.cancel_pending_apply(rid, clear_error=True)
                    self._forwarder_expect_ok(ast_code, a_data, ok_codes=(200, 207), action_label=f'链路 {action}')

                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_route_manage',
                        node_id=None, target_name=old_name, detail=f'执行链路动作 {action} (#{rid})',
                    )
                return {'ok': True, 'action': action, 'route_id': rid, 'status': ast_code, 'result': a_data}

        raise _ToolError(f'不支持的操作：{action}', code='invalid_params')

    def _tool_forwarder_singbox_manage(self, args: dict[str, Any], token_row: dict[str, Any]) -> dict[str, Any]:
        action = args['action']

        with self.server.connection() as c:
            _fb, p2f, _f2p, _by_id = self._forwarder_inventory_maps(c)

        with self._forwarder_session() as tok:
            if action == 'create':
                forwarder_nid = args.get('forwarder_node_id')
                if forwarder_nid is None and args.get('node_id') is not None:
                    forwarder_nid = p2f.get(int(args['node_id']))
                    if forwarder_nid is None:
                        raise _ToolError(f"探针机器 #{args['node_id']} 尚未绑定转发服务节点", code='forwarder_unlinked')
                if type(forwarder_nid) is not int:
                    raise _ToolError('create 需提供 node_id 或 forwarder_node_id', code='invalid_params')
                name = (args.get('name') or '').strip()
                protocol = (args.get('protocol') or '').strip()
                if not name or not protocol:
                    raise _ToolError('create 需提供 name 与 protocol', code='invalid_params')
                quota_bytes = (
                    int(round(float(args['quota_gb']) * (1024**3)))
                    if args.get('quota_gb') is not None
                    else int(args.get('quota_bytes', 0))
                )
                payload = {
                    'node_id': int(forwarder_nid),
                    'name': name,
                    'protocol': protocol,
                    'port': int(args.get('port', 0)),
                    'quota_bytes': quota_bytes,
                    'cipher': str(args.get('cipher', '')),
                    'access_days': int(args.get('access_days', 0)),
                    'expires_at': args.get('expires_at') or None,
                    'upload_limit_mbps': int(args.get('upload_limit_mbps', 0)),
                    'download_limit_mbps': int(args.get('download_limit_mbps', 0)),
                }
                st, created = self._forwarder_loopback('POST', '/api/singbox/users', payload, session_token=tok, timeout=60.0)
                self._forwarder_expect_ok(st, created, ok_codes=(200, 201), action_label='创建 sing-box 代理节点')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_singbox_manage',
                        node_id=None, target_name=name, detail=f'部署 {protocol} 代理节点（机器 #{forwarder_nid}）',
                    )
                return {'ok': True, 'action': 'create', 'user': created}

            uid_arg = args.get('user_id')
            if type(uid_arg) is not int:
                raise _ToolError(f'{action} 需提供整数 user_id', code='invalid_params')
            uid = int(uid_arg)

            if action == 'delete':
                if args.get('confirm') is not True:
                    raise _ToolError('删除 sing-box 代理节点必须显式传入 confirm=true', code='confirm_required')
                st, res = self._forwarder_loopback('DELETE', f'/api/singbox/users/{uid}', session_token=tok, timeout=45.0)
                self._forwarder_expect_ok(st, res, ok_codes=(200, 204), action_label='删除代理节点')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_singbox_manage',
                        node_id=None, target_name=f'代理节点 #{uid}', detail='删除 sing-box 节点',
                    )
                return {'ok': True, 'action': 'delete', 'deleted_user_id': uid}

            if action == 'update':
                lst, raw_users = self._forwarder_loopback('GET', '/api/singbox/users', session_token=tok)
                self._forwarder_expect_ok(lst, raw_users, ok_codes=(200,), action_label='读取代理节点列表')
                old_u = next(
                    (u for u in (raw_users or ()) if isinstance(u, dict) and u.get('id') == uid),
                    None,
                )
                if old_u is None:
                    raise _ToolError(f'代理节点不存在（user_id={uid}）', code='user_not_found')
                next_quota = int(old_u.get('base_quota_bytes') or 0)
                if 'quota_gb' in args and args['quota_gb'] is not None:
                    next_quota = int(round(float(args['quota_gb']) * (1024**3)))
                elif 'quota_bytes' in args and args['quota_bytes'] is not None:
                    next_quota = int(args['quota_bytes'])

                old_up_mbps = int(round(int(old_u.get('upload_limit_bps') or 0) / 125000)) if old_u.get('upload_limit_bps') else 0
                old_down_mbps = int(round(int(old_u.get('download_limit_bps') or 0) / 125000)) if old_u.get('download_limit_bps') else 0
                upd_payload = {
                    'name': (args.get('name') or str(old_u.get('name') or '')).strip(),
                    'quota_bytes': next_quota,
                    'period_days': int(args.get('period_days') or old_u.get('period_days') or 30),
                    'expires_at': args.get('expires_at', old_u.get('expires_at') or ''),
                    'enabled': bool(args['enabled']) if 'enabled' in args else bool(old_u.get('enabled', True)),
                    'upload_limit_mbps': int(args.get('upload_limit_mbps', old_up_mbps)),
                    'download_limit_mbps': int(args.get('download_limit_mbps', old_down_mbps)),
                }
                st, res = self._forwarder_loopback('PUT', f'/api/singbox/users/{uid}', upd_payload, session_token=tok, timeout=45.0)
                self._forwarder_expect_ok(st, res, ok_codes=(200,), action_label='更新代理节点')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_singbox_manage',
                        node_id=None, target_name=str(upd_payload['name']), detail=f'修改代理节点 #{uid}',
                    )
                return {'ok': True, 'action': 'update', 'user_id': uid, 'result': res}

            if action == 'change_port':
                port = args.get('port')
                if type(port) is not int or not (1 <= port <= 65535):
                    raise _ToolError('change_port 需提供 1–65535 的整数 port', code='invalid_params')
                st, res = self._forwarder_loopback(
                    'PUT', f'/api/singbox/users/{uid}/port', {'port': port}, session_token=tok, timeout=45.0
                )
                self._forwarder_expect_ok(st, res, ok_codes=(200,), action_label='更换代理节点端口')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_singbox_manage',
                        node_id=None, target_name=f'代理节点 #{uid}', detail=f'更换监听端口 → {port}',
                    )
                return {'ok': True, 'action': 'change_port', 'user_id': uid, 'result': res}

            if action in ('start', 'stop', 'reset_traffic'):
                ep = 'reset' if action == 'reset_traffic' else action
                st, res = self._forwarder_loopback(
                    'POST', f'/api/singbox/users/{uid}/{ep}', {}, session_token=tok, timeout=45.0
                )
                self._forwarder_expect_ok(st, res, ok_codes=(200,), action_label=f'代理节点 {action}')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_singbox_manage',
                        node_id=None, target_name=f'代理节点 #{uid}', detail=f'执行 {action}',
                    )
                return {'ok': True, 'action': action, 'user_id': uid, 'result': res}

            if action == 'top_up':
                add_bytes = (
                    int(round(float(args['quota_gb']) * (1024**3)))
                    if args.get('quota_gb') is not None
                    else int(args.get('quota_bytes') or 0)
                )
                if add_bytes <= 0:
                    raise _ToolError('top_up 需通过 quota_gb 或 quota_bytes 指定大于 0 的流量包大小', code='invalid_params')
                st, res = self._forwarder_loopback(
                    'POST', f'/api/singbox/users/{uid}/top-up', {'bytes': add_bytes}, session_token=tok
                )
                self._forwarder_expect_ok(st, res, ok_codes=(200,), action_label='代理节点流量加包')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_singbox_manage',
                        node_id=None, target_name=f'代理节点 #{uid}',
                        detail=f'流量加包 +{format_bytes_human(add_bytes)}',
                    )
                return {'ok': True, 'action': 'top_up', 'user_id': uid, 'added_bytes': add_bytes}

            if action == 'set_expiry':
                exp = args.get('expires_at')
                if not isinstance(exp, str):
                    raise _ToolError('set_expiry 需提供 expires_at（RFC3339 时间字符串或空串清除）', code='invalid_params')
                st, res = self._forwarder_loopback(
                    'POST', f'/api/singbox/users/{uid}/expiry', {'expires_at': exp}, session_token=tok
                )
                self._forwarder_expect_ok(st, res, ok_codes=(200,), action_label='设置代理节点到期时间')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_singbox_manage',
                        node_id=None, target_name=f'代理节点 #{uid}', detail=f'设置到期时间 {exp or "不过期"}',
                    )
                return {'ok': True, 'action': 'set_expiry', 'user_id': uid, 'expires_at': exp}

        raise _ToolError(f'不支持的操作：{action}', code='invalid_params')

    def _tool_forwarder_subscription_manage(self, args: dict[str, Any], token_row: dict[str, Any]) -> dict[str, Any]:
        action = args['action']
        sub_origin = self._subscription_base_url()

        with self._forwarder_session() as tok:
            if action == 'create':
                name = (args.get('name') or '').strip()
                user_ids = args.get('user_ids')
                if not name or not isinstance(user_ids, list) or not user_ids:
                    raise _ToolError('创建订阅需提供 name 与非空 user_ids 数组', code='invalid_params')
                st, data = self._forwarder_loopback(
                    'POST', '/api/subscriptions', {'name': name, 'user_ids': user_ids}, session_token=tok
                )
                self._forwarder_expect_ok(st, data, ok_codes=(200, 201), action_label='创建客户端订阅')
                stok = str(data.get('token') or '') if isinstance(data, dict) else ''
                sub_url = f'{sub_origin}/sub/{stok}' if stok else ''
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_subscription_manage',
                        node_id=None, target_name=name, detail=f'创建订阅（含 {len(user_ids)} 个节点）',
                    )
                return {
                    'ok': True,
                    'action': 'create',
                    'subscription': data.get('subscription') if isinstance(data, dict) else data,
                    'subscription_url': sub_url,
                }

            sid_arg = args.get('subscription_id')
            if type(sid_arg) is not int:
                raise _ToolError(f'{action} 需提供整数 subscription_id', code='invalid_params')
            sid = int(sid_arg)

            if action == 'update':
                patch: dict[str, Any] = {}
                if 'name' in args and args['name'] is not None:
                    patch['name'] = str(args['name']).strip()
                if 'user_ids' in args and args['user_ids'] is not None:
                    patch['user_ids'] = args['user_ids']
                if 'info_nodes' in args and args['info_nodes'] is not None:
                    patch['info_nodes'] = bool(args['info_nodes'])
                if not patch:
                    raise _ToolError('update 至少需提供 name、user_ids 或 info_nodes 之一', code='invalid_params')
                st, data = self._forwarder_loopback('PATCH', f'/api/subscriptions/{sid}', patch, session_token=tok)
                self._forwarder_expect_ok(st, data, ok_codes=(200,), action_label='更新订阅')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_subscription_manage',
                        node_id=None, target_name=str(patch.get('name') or f'订阅 #{sid}'),
                        detail=f'更新订阅 #{sid}',
                    )
                return {'ok': True, 'action': 'update', 'subscription': data}

            if action == 'reset_token':
                st, data = self._forwarder_loopback(
                    'POST', f'/api/subscriptions/{sid}/reset-token', {}, session_token=tok
                )
                self._forwarder_expect_ok(st, data, ok_codes=(200,), action_label='重置订阅链接令牌')
                stok = str(data.get('token') or '') if isinstance(data, dict) else ''
                sub_url = f'{sub_origin}/sub/{stok}' if stok else ''
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_subscription_manage',
                        node_id=None, target_name=f'订阅 #{sid}', detail='重置订阅分享短链 Token',
                    )
                return {'ok': True, 'action': 'reset_token', 'subscription_id': sid, 'subscription_url': sub_url}

            if action == 'delete':
                if args.get('confirm') is not True:
                    raise _ToolError('删除订阅必须显式传入 confirm=true', code='confirm_required')
                st, data = self._forwarder_loopback('DELETE', f'/api/subscriptions/{sid}', session_token=tok)
                self._forwarder_expect_ok(st, data, ok_codes=(200, 204), action_label='删除客户端订阅')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_subscription_manage',
                        node_id=None, target_name=f'订阅 #{sid}', detail='删除订阅',
                    )
                return {'ok': True, 'action': 'delete', 'deleted_subscription_id': sid}

        raise _ToolError(f'不支持的操作：{action}', code='invalid_params')

    # ------------------------------------------------------------------
    # Tool Implementation (18 Controlled Node SSH Execution)
    # ------------------------------------------------------------------

    def _resolve_ssh_target(
        self, args: dict[str, Any]
    ) -> tuple[int, int | None, str]:
        """Resolve (forwarder_node_id, monitor_node_id_or_None, display_label) for hop_ssh_exec."""
        if not self.server.forwarder_bridge.enabled:
            raise _ToolError('内置转发服务未启用，无法使用节点 SSH 远程执行功能', code='forwarder_disabled')

        req_fid = args.get('forwarder_node_id')
        req_pid = args.get('node_id')
        req_name = (args.get('node_name') or '').strip()

        with self.server.connection() as c:
            _fb, p2f, f2p, forwarder_by_id = self._forwarder_inventory_maps(c)
            if req_fid is not None:
                fid = int(req_fid)
                pid = f2p.get(fid)
                fmeta = forwarder_by_id.get(fid)
                label = str((fmeta or {}).get('name') or '')
                if not label and pid is not None:
                    prow = c.execute('SELECT name FROM nodes WHERE id=?', (pid,)).fetchone()
                    if prow:
                        label = str(prow['name'])
                return fid, pid, (label or f'转发节点 #{fid}')

            if req_pid is not None:
                prow = self._resolve_monitor_node(c, node_id=int(req_pid))
                assert prow is not None
                pid = int(prow['id'])
                fid_hit = p2f.get(pid)
                if fid_hit is None:
                    raise _ToolError(
                        f"节点「{prow['name']}」(#{pid}) 尚未绑定转发服务 SSH 凭据，无法执行远程命令",
                        code='forwarder_unlinked',
                    )
                return fid_hit, pid, str(prow['name'])

            if req_name:
                prow = self._resolve_monitor_node(c, name=req_name, required=False)
                if prow is not None:
                    pid = int(prow['id'])
                    fid_hit = p2f.get(pid)
                    if fid_hit is None:
                        raise _ToolError(
                            f"节点「{prow['name']}」(#{pid}) 尚未绑定转发服务 SSH 凭据，无法执行远程命令",
                            code='forwarder_unlinked',
                        )
                    return fid_hit, pid, str(prow['name'])
                q = req_name.lower()
                exact_f = [
                    (fid_k, fn)
                    for fid_k, fn in forwarder_by_id.items()
                    if str(fn.get('name') or '').strip().lower() == q
                ]
                if len(exact_f) == 1:
                    fid_k, fn = exact_f[0]
                    return fid_k, f2p.get(fid_k), str(fn.get('name') or f'#{fid_k}')
                part_f = [
                    (fid_k, fn)
                    for fid_k, fn in forwarder_by_id.items()
                    if q in str(fn.get('name') or '').strip().lower()
                ]
                if len(part_f) == 1:
                    fid_k, fn = part_f[0]
                    return fid_k, f2p.get(fid_k), str(fn.get('name') or f'#{fid_k}')
                if len(part_f) > 1:
                    cands = '、'.join(f"forwarder#{k} {v.get('name')}" for k, v in part_f[:6])
                    raise _ToolError(f'名称「{req_name}」匹配到多台转发节点（{cands}），请指定精确 ID', code='ambiguous_node')
                raise _ToolError(f'未找到名称匹配「{req_name}」的节点', code='node_not_found')

        raise _ToolError('请提供 node_id、forwarder_node_id 或 node_name 以指定 SSH 目标机器', code='invalid_params')

    def _tool_ssh_exec(self, args: dict[str, Any], token_row: dict[str, Any]) -> dict[str, Any]:
        from hop.mcp import ssh as mcp_ssh
        from hop import server as srv

        command = args.get('command')
        if not isinstance(command, str) or not command.strip():
            raise _ToolError('command 不能为空', code='invalid_params')
        timeout_sec = int(args.get('timeout_sec', 30))
        max_output_bytes = int(args.get('max_output_bytes', 65536))

        forwarder_nid, monitor_nid, node_label = self._resolve_ssh_target(args)
        ssh_res = mcp_ssh.execute_node_ssh(
            self.server,
            forwarder_node_id=forwarder_nid,
            node_label=node_label,
            command=command,
            timeout_sec=timeout_sec,
            max_output_bytes=max_output_bytes,
        )

        # Audit rule: pass monitor_nid ONLY when linked to a Hop node; otherwise strictly None!
        audit_nid: int | None = int(monitor_nid) if monitor_nid is not None else None
        cmd_preview = srv.redact_forwarder_text(' '.join(command.strip().split())[:120])
        tok_name = str(token_row.get('name') or 'MCP')
        blocked = bool(ssh_res.get('blocked'))
        ok = bool(ssh_res.get('ok'))

        try:
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                if blocked:
                    srv.audit(
                        c,
                        'mcp_ssh_blocked',
                        audit_nid,
                        target_name=node_label,
                        detail=f'[{tok_name}] 拦截: {ssh_res.get("error", "")} | {cmd_preview}',
                    )
                else:
                    st_txt = (
                        f'exit={ssh_res.get("exit_code")} ({ssh_res.get("duration_ms", 0)}ms)'
                        if ok
                        else f'失败: {ssh_res.get("error", "")}'
                    )
                    srv.audit(
                        c,
                        'mcp_ssh_exec',
                        audit_nid,
                        target_name=node_label,
                        detail=f'[{tok_name}] {st_txt} | {cmd_preview}',
                    )
        except sqlite3.Error:
            pass

        payload: dict[str, Any] = {
            **ssh_res,
            'node_id': monitor_nid,
            'forwarder_node_id': forwarder_nid,
            'node_name': node_label,
        }
        if not ok:
            payload['_mcp_is_error'] = True
        return payload

    # ------------------------------------------------------------------
    # Complete 18 Golden Tools Registry (Strict top-level object schemas)
    # ------------------------------------------------------------------

    def _build_tool_registry(self) -> tuple[dict[str, Any], ...]:
        ro_ann = {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}
        rw_ann = {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': False, 'openWorldHint': False}
        del_ann = {'readOnlyHint': False, 'destructiveHint': True, 'idempotentHint': False, 'openWorldHint': False}

        return (
            {
                'name': 'hop_cluster_overview',
                'tier': 'read',
                'description': '获取全集群机器健康总览、全局带宽/流量 KPI、配额告警状态及转发服务绑定清单（支持按分组、在线状态、关键词筛选）。',
                'annotations': ro_ann,
                'handler': self._tool_cluster_overview,
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'group': {'type': 'string', 'description': '按机器分组名称筛选（如 香港、日本）'},
                        'status': {
                            'type': 'string',
                            'enum': ['all', 'online', 'offline', 'pending'],
                            'description': '按探针在线状态筛选，默认 all',
                        },
                        'published_only': {'type': 'boolean', 'description': '是否仅返回前台已公开机器，默认 false'},
                        'keyword': {'type': 'string', 'description': '按名称、服务商、地区、主机名或 IP 模糊搜索'},
                        'include_forwarder': {'type': 'boolean', 'description': '是否附带内置转发服务节点状态，默认 true'},
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_node_detail',
                'tier': 'read',
                'description': '查询单台机器的完整详情：硬件规格、系统负载、历史遥测曲线、流量计费配额、IP 质量/BGP/封锁/跑分摘要及转发绑定信息。',
                'annotations': ro_ann,
                'handler': self._tool_node_detail,
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'node_id': {'type': 'integer', 'minimum': 1, 'description': '机器 ID（与 name 二选一）'},
                        'name': {'type': 'string', 'description': '机器名称精确或唯一子串匹配（与 node_id 二选一）'},
                        'history_hours': {
                            'type': 'integer',
                            'minimum': 1,
                            'maximum': 72,
                            'description': '附带最近多少小时的 CPU/内存/带宽采样，默认 6',
                        },
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_latency_query',
                'tier': 'read',
                'description': '查询单机国内三网/国际/自定义探测的分时与晚高峰（20:00–01:00）延迟丢包统计、多机同省份横向对比或全网节点互测矩阵。',
                'annotations': ro_ann,
                'handler': self._tool_latency_query,
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'mode': {
                            'type': 'string',
                            'enum': ['single', 'compare', 'matrix'],
                            'description': '查询模式：single 单机明细、compare 多机同省对比、matrix 省份与节点互测矩阵，默认 single',
                        },
                        'node_id': {'type': 'integer', 'minimum': 1, 'description': 'single 模式机器 ID'},
                        'name': {'type': 'string', 'description': 'single 模式机器名称'},
                        'node_ids': {
                            'type': 'array',
                            'items': {'type': 'integer', 'minimum': 1},
                            'maxItems': 16,
                            'description': 'compare 或 matrix 模式的目标机器 ID 列表',
                        },
                        'region': {'type': 'string', 'description': '国内省份名称筛选（如 广东、上海、北京、四川）'},
                        'carrier': {
                            'type': 'string',
                            'enum': ['电信', '联通', '移动', '教育网'],
                            'description': '国内运营商筛选',
                        },
                        'range': {
                            'type': 'string',
                            'enum': ['1h', 'live', '4h', '6h', '24h', '7d', '30d'],
                            'description': '统计时间窗口，默认 24h',
                        },
                        'family': {'type': 'string', 'enum': ['ipv4', 'ipv6'], 'description': '地址族，默认 ipv4'},
                        'scope': {
                            'type': 'string',
                            'enum': ['all', 'cn', 'intl', 'custom'],
                            'description': 'single 模式探测范围，默认 cn',
                        },
                        'include_points': {
                            'type': 'boolean',
                            'description': '是否返回原始时序采样点数组，默认 false（仅返回统计与晚高峰指标以节省上下文）',
                        },
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_speed_route_query',
                'tier': 'read',
                'description': '查询单机国内三网单线程上下行测速结果、去程/回程路由线路识别（如 CN2 GIA / AS9929 / CMIN2）及历史路由跳变记录。',
                'annotations': ro_ann,
                'handler': self._tool_speed_route_query,
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'node_id': {'type': 'integer', 'minimum': 1, 'description': '机器 ID'},
                        'name': {'type': 'string', 'description': '机器名称'},
                        'family': {'type': 'string', 'enum': ['all', 'ipv4', 'ipv6'], 'description': '地址族，默认 all'},
                        'include_speed': {'type': 'boolean', 'description': '是否包含单线程测速，默认 true'},
                        'include_routes': {'type': 'boolean', 'description': '是否包含去回程路由，默认 true'},
                        'include_hops': {'type': 'boolean', 'description': '是否展开完整逐跳 ASN/RTT 列表，默认 false'},
                        'region': {'type': 'string', 'description': '按省份过滤'},
                        'carrier': {'type': 'string', 'description': '按运营商过滤（电信/联通/移动/教育网）'},
                        'direction': {
                            'type': 'string',
                            'enum': ['all', 'return', 'outbound'],
                            'description': '路由方向：return 回程、outbound 去程，默认 all',
                        },
                        'changes_limit': {
                            'type': 'integer',
                            'minimum': 0,
                            'maximum': 100,
                            'description': '返回最近路由变更条数，默认 20',
                        },
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_ip_health_query',
                'tier': 'read',
                'description': '查询单机或全集群 IP 健康状态：流媒体与 AI 服务（Netflix/Disney+/ChatGPT/Claude 等）解锁情况、欺诈风险分、BGP RPKI 状态及 6 级封锁检测。',
                'annotations': ro_ann,
                'handler': self._tool_ip_health_query,
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'node_id': {'type': 'integer', 'minimum': 1, 'description': '机器 ID（不传则巡检全集群）'},
                        'name': {'type': 'string', 'description': '机器名称（不传则巡检全集群）'},
                        'family': {'type': 'string', 'enum': ['all', 'ipv4', 'ipv6'], 'description': '地址族，默认 all'},
                        'only_abnormal': {
                            'type': 'boolean',
                            'description': '全集群巡检模式下是否仅返回存在封锁或高风险异常的机器，默认 false',
                        },
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_traffic_quota_report',
                'tier': 'read',
                'description': '生成永久每日流量账本报表、各机器计费周期流量配额消耗排行、即将到期续费提醒及全集群折算月均成本（CNY）。',
                'annotations': ro_ann,
                'handler': self._tool_traffic_quota_report,
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'days': {'type': 'integer', 'minimum': 7, 'maximum': 365, 'description': '统计最近天数，默认 30'},
                        'node_id': {'type': 'integer', 'minimum': 1, 'description': '可选单台机器 ID 筛选每日明细'},
                        'expiring_within_days': {
                            'type': 'integer',
                            'minimum': 1,
                            'maximum': 365,
                            'description': '筛选多少天内即将到期的机器，默认 30',
                        },
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_recommend_nodes',
                'tier': 'read',
                'description': '基于实时三网/晚高峰延迟、丢包率、精品回程线路、单线程测速、流媒体/AI 解锁、封锁状态与剩余流量智能评分并推荐最优机器。',
                'annotations': ro_ann,
                'handler': self._tool_recommend_nodes,
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'scenario': {
                            'type': 'string',
                            'enum': ['cn_relay', 'streaming_ai', 'transit_entry', 'cost_effective'],
                            'description': '选机场景：cn_relay 国内直连/落地、streaming_ai 流媒体与 AI 解锁、transit_entry 转发中转入口、cost_effective 高性价比，默认 cn_relay',
                        },
                        'target_province': {'type': 'string', 'description': '目标国内省份（如 广东、上海、四川）'},
                        'carrier': {
                            'type': 'string',
                            'enum': ['电信', '联通', '移动', '教育网'],
                            'description': '目标运营商',
                        },
                        'family': {'type': 'string', 'enum': ['ipv4', 'ipv6'], 'description': '地址族，默认 ipv4'},
                        'require_unlock': {
                            'type': 'array',
                            'items': {'type': 'string'},
                            'maxItems': 16,
                            'description': '必须支持解锁的流媒体或 AI 名称关键词列表（如 ["Netflix", "ChatGPT"]）',
                        },
                        'min_remaining_gb': {'type': 'number', 'minimum': 0, 'description': '最低剩余配额流量（GiB）'},
                        'require_forwarder_ready': {
                            'type': 'boolean',
                            'description': '是否仅推荐已接入且在线的转发服务机器，默认 false',
                        },
                        'top_k': {'type': 'integer', 'minimum': 1, 'maximum': 20, 'description': '返回前 K 台推荐，默认 5'},
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_forwarder_routes_query',
                'tier': 'read',
                'description': '查询内置转发服务的所有单跳/多跳 Realm 转发链路、各跳端口运行状态、链路流量消耗、在线活跃客户端及异步编排器状态。',
                'annotations': ro_ann,
                'handler': self._tool_forwarder_routes_query,
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'route_id': {'type': 'integer', 'minimum': 1, 'description': '可选指定单条转发链路 ID'},
                        'keyword': {'type': 'string', 'description': '按链路名称、目标地址或跳点机器名搜索'},
                        'enabled_only': {'type': 'boolean', 'description': '是否仅返回启用中的链路，默认 false'},
                        'include_traffic': {'type': 'boolean', 'description': '是否附带链路累计流量，默认 true'},
                        'include_online_ips': {'type': 'boolean', 'description': '是否附带当前在线客户端 IP 统计，默认 false'},
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_forwarder_singbox_query',
                'tier': 'read',
                'description': '查询受控机器上的 sing-box 代理节点（VLESS-Reality/Hysteria2/SS2022/AnyTLS/TUIC 等）、流量配额、分享链接及扫描外部实例。',
                'annotations': ro_ann,
                'handler': self._tool_forwarder_singbox_query,
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'user_id': {'type': 'integer', 'minimum': 1, 'description': '可选指定单个代理节点 ID'},
                        'node_id': {'type': 'integer', 'minimum': 1, 'description': '按探针机器 ID 过滤'},
                        'forwarder_node_id': {'type': 'integer', 'minimum': 1, 'description': '按转发服务节点 ID 过滤'},
                        'include_export': {
                            'type': 'boolean',
                            'description': '是否导出节点连接 URI 与客户端配置（自动剥离二维码图片），默认 false',
                        },
                        'address_family': {
                            'type': 'string',
                            'enum': ['ipv4', 'ipv6'],
                            'description': '导出链接使用的入口地址族，默认 ipv4',
                        },
                        'scan_unmanaged': {
                            'type': 'boolean',
                            'description': '是否扫描指定机器上未纳管的外部 sing-box 实例，默认 false',
                        },
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_forwarder_subscriptions_query',
                'tier': 'read',
                'description': '查询客户端聚合订阅列表、公开订阅分享短链（/sub/<token>）、可编排候选代理节点池及 Clash/Sing-box/Base64 配置预览。',
                'annotations': ro_ann,
                'handler': self._tool_forwarder_subscriptions_query,
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'subscription_id': {'type': 'integer', 'minimum': 1, 'description': '可选指定单个订阅 ID'},
                        'include_links': {'type': 'boolean', 'description': '是否获取公开订阅短链 URL，默认 true'},
                        'include_candidates': {'type': 'boolean', 'description': '是否返回全部可编排候选代理节点，默认 false'},
                        'preview_format': {
                            'type': 'string',
                            'enum': ['none', 'clash', 'base64', 'shadowrocket', 'loon', 'qx'],
                            'description': '可选预览订阅渲染内容格式，默认 none',
                        },
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_audit_alerts_query',
                'tier': 'read',
                'description': '查询管理后台安全与运维审计日志、告警通知投递历史、待执行定时检测任务，以及转发服务操作与流量审计记录。',
                'annotations': ro_ann,
                'handler': self._tool_audit_alerts_query,
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'include_audit': {'type': 'boolean', 'description': '包含探针后台审计日志，默认 true'},
                        'include_alerts': {'type': 'boolean', 'description': '包含告警通知投递记录，默认 true'},
                        'include_scheduled_tasks': {'type': 'boolean', 'description': '包含定时检测预约任务，默认 true'},
                        'include_forwarder_audit': {'type': 'boolean', 'description': '包含转发服务审计日志，默认 false'},
                        'include_traffic_audit': {'type': 'boolean', 'description': '包含转发连接审计明细，默认 false'},
                        'action_filter': {'type': 'string', 'description': '按审计动作名或前缀筛选（如 mcp_）'},
                        'node_id': {'type': 'integer', 'minimum': 1, 'description': '按机器 ID 过滤'},
                        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200, 'description': '返回条数上限，默认 50'},
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_node_manage',
                'tier': 'write',
                'description': '管理探针机器档案：新增机器、修改元数据/到期自动续费/检测模块与高频探测配置、上下架展示、批量分组、远程升级 Agent 或删除机器。',
                'annotations': del_ann,
                'handler': self._tool_node_manage,
                'inputSchema': {
                    'type': 'object',
                    'required': ['action'],
                    'properties': {
                        'action': {
                            'type': 'string',
                            'enum': ['create', 'update', 'set_published', 'batch_group', 'upgrade_agent', 'delete'],
                            'description': '操作类型',
                        },
                        'node_id': {'type': 'integer', 'minimum': 1, 'description': '单台目标机器 ID'},
                        'node_ids': {
                            'type': 'array',
                            'items': {'type': 'integer', 'minimum': 1},
                            'maxItems': 500,
                            'description': '批量操作目标机器 ID 列表',
                        },
                        'name': {'type': 'string', 'maxLength': 100, 'description': '机器名称'},
                        'provider': {'type': 'string', 'maxLength': 100, 'description': '服务商名称'},
                        'location': {'type': 'string', 'maxLength': 100, 'description': '展示地区'},
                        'specs': {'type': 'string', 'maxLength': 180, 'description': '硬件规格备注'},
                        'price': {'type': 'string', 'maxLength': 70, 'description': '价格与计费周期文本（如 $4.99/月、¥199/年）'},
                        'group_name': {'type': 'string', 'maxLength': 80, 'description': '自定义分组名称（空串恢复按地区自动归组）'},
                        'expires_at': {'type': 'string', 'description': '到期日期 YYYY-MM-DD、permanent 或空串'},
                        'auto_renew': {'type': 'boolean', 'description': '是否开启到期自动续期顺延'},
                        'renew_cycle': {
                            'type': 'string',
                            'description': '续费周期：auto / monthly / quarterly / semiannual / annual / biennial / triennial',
                        },
                        'published': {'type': 'boolean', 'description': 'set_published 时的目标公开状态'},
                        'tests_config': {
                            'type': 'object',
                            'description': '单机探针检测开关配置（ipquality IP 质量、bgp BGP/RPKI、block 封锁检测、benchmark 性能跑分；延迟、测速与去回程路由追踪统一由延迟任务与质量检测配置）',
                        },
                        'also_delete_forwarder': {'type': 'boolean', 'description': '删除机器时是否同步从转发服务移除，默认 true'},
                        'force_forwarder': {'type': 'boolean', 'description': '远端不可达时是否强制移除转发节点，默认 false'},
                        'confirm': {'type': 'boolean', 'description': 'action=delete 时必须显式传 true 确认删除'},
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_traffic_calibrate',
                'tier': 'write',
                'description': '设置或校准单机流量配额与计费策略：调整月流量限额（GiB）、单双向计费模式、月度重置日、预警阈值、校准当前已用流量或立即重置周期。',
                'annotations': rw_ann,
                'handler': self._tool_traffic_calibrate,
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'node_id': {'type': 'integer', 'minimum': 1, 'description': '机器 ID（与 name 二选一）'},
                        'name': {'type': 'string', 'description': '机器名称（与 node_id 二选一）'},
                        'limit_gb': {'type': 'number', 'minimum': 0, 'description': '周期流量限额（GiB），0 表示关闭限额'},
                        'limit_bytes': {'type': 'integer', 'minimum': 0, 'description': '精确字节数限额（可选替代 limit_gb）'},
                        'mode': {
                            'type': 'string',
                            'enum': ['sum', 'max', 'out'],
                            'description': '计费口径：sum 上下行总和、max 双向取大值、out 仅出站上行',
                        },
                        'reset_mode': {
                            'type': 'string',
                            'enum': ['auto', 'day', 'never'],
                            'description': '重置方式：auto 跟随到期日、day 指定每月固定日、never 不自动重置',
                        },
                        'reset_day': {'type': 'integer', 'minimum': 1, 'maximum': 31, 'description': '每月固定重置日（1–31）'},
                        'warn_pct': {'type': 'integer', 'minimum': 1, 'maximum': 100, 'description': '告警阈值百分比（如 85）'},
                        'set_used_gb': {'type': 'number', 'minimum': 0, 'description': '将当前周期已用流量精准校准为指定 GiB'},
                        'reset_cycle_now': {'type': 'boolean', 'description': '立即清零当前周期已用流量并解除超额停测保护'},
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_probe_trigger',
                'tier': 'write',
                'description': '即时触发单机或批量检测（测速/路由追踪/IP 质量/BGP/封锁/性能基准）、发起节点间实时互测、预约定时检测任务或增删改自定义 TCP/ICMP 监测目标。',
                'annotations': rw_ann,
                'handler': self._tool_probe_trigger,
                'inputSchema': {
                    'type': 'object',
                    'required': ['action'],
                    'properties': {
                        'action': {
                            'type': 'string',
                            'enum': [
                                'trigger_now',
                                'peer_probe',
                                'schedule',
                                'cancel_schedule',
                                'create_custom_target',
                                'update_custom_target',
                                'delete_custom_target',
                            ],
                            'description': '探测编排动作',
                        },
                        'kind': {
                            'type': 'string',
                            'enum': ['speedtest', 'route', 'ipquality', 'bgp', 'block', 'benchmark'],
                            'description': 'trigger_now 或 schedule 时的检测类型',
                        },
                        'node_ids': {
                            'type': 'array',
                            'items': {'type': 'integer', 'minimum': 1},
                            'maxItems': 256,
                            'description': '目标机器 ID 列表',
                        },
                        'include_geekbench': {'type': 'boolean', 'description': '触发 benchmark 时是否包含 Geekbench，默认 false'},
                        'route_options': {
                            'type': 'object',
                            'description': '路由追踪可选范围过滤：{"regions":["广东"],"carriers":["电信"],"protocols":["tcp"]}',
                        },
                        'run_at': {'type': 'integer', 'description': 'schedule 预约执行的 Unix 秒级时间戳'},
                        'task_id': {'type': 'integer', 'minimum': 1, 'description': 'cancel_schedule 要取消的预约任务 ID'},
                        'pairs': {
                            'type': 'array',
                            'items': {'type': 'object'},
                            'maxItems': 8,
                            'description': 'peer_probe 互测机器对列表，每项形如 {"src_id":1,"dst_id":2,"family":"ipv4"}',
                        },
                        'force': {'type': 'boolean', 'description': 'peer_probe 是否跳过短期缓存强制重测'},
                        'target_id': {'type': 'integer', 'minimum': 1, 'description': '更新或删除自定义探测目标的 ID'},
                        'target_config': {
                            'type': 'object',
                            'description': '自定义探测目标配置：{"name":"广州电信","protocol":"tcp","target":"example.com:443","interval_sec":60,"node_ids":[1,2]}',
                        },
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_forwarder_route_manage',
                'tier': 'write',
                'description': '编排单跳或多跳级联 Realm 转发链路：创建/修改链路并自动串行下发远端、启停、手动重下发、末跳抓包验证或毫秒级异步秒删（支持直接传探针 monitor_node_ids）。',
                'annotations': del_ann,
                'handler': self._tool_forwarder_route_manage,
                'inputSchema': {
                    'type': 'object',
                    'required': ['action'],
                    'properties': {
                        'action': {
                            'type': 'string',
                            'enum': ['create', 'update', 'start', 'stop', 'apply', 'verify', 'delete'],
                            'description': '转发链路编排动作',
                        },
                        'route_id': {'type': 'integer', 'minimum': 1, 'description': '目标链路 ID（除 create 外必填）'},
                        'name': {'type': 'string', 'maxLength': 100, 'description': '转发链路名称'},
                        'monitor_node_ids': {
                            'type': 'array',
                            'items': {'type': 'integer', 'minimum': 1},
                            'maxItems': 16,
                            'description': '按顺序排列的探针机器 ID 列表 [入口, 中转..., 出口]（自动映射为转发节点 ID）',
                        },
                        'forwarder_node_ids': {
                            'type': 'array',
                            'items': {'type': 'integer', 'minimum': 1},
                            'maxItems': 16,
                            'description': '按顺序排列的转发服务节点 ID 列表（与 monitor_node_ids 二选一）',
                        },
                        'target': {'type': 'string', 'maxLength': 256, 'description': '最终落地目标地址 host:port 或 [ipv6]:port'},
                        'protocol': {'type': 'string', 'enum': ['tcp+udp', 'tcp'], 'description': '转发协议，默认 tcp+udp'},
                        'entry_port': {
                            'type': 'integer',
                            'minimum': 0,
                            'maximum': 65535,
                            'description': '入口监听端口（0 或不传表示从机器端口池自动分配）',
                        },
                        'listen_ipv6': {'type': 'boolean', 'description': '入口是否启用 IPv6 监听，默认 false'},
                        'enabled': {'type': 'boolean', 'description': '是否启用链路，默认 true'},
                        'quota_gb': {'type': 'number', 'minimum': 0, 'description': '可选月流量配额（GiB）'},
                        'quota_bytes': {'type': 'integer', 'minimum': 0, 'description': '可选精确字节配额'},
                        'quota_reset_day': {'type': 'integer', 'minimum': 1, 'maximum': 28, 'description': '流量配额每月重置日（1–28）'},
                        'wait_apply': {
                            'type': 'boolean',
                            'description': 'create/update 后是否等待远端自动下发完成并返回真实生效状态（最长 30 秒），默认 true',
                        },
                        'confirm': {'type': 'boolean', 'description': 'action=delete 时必须显式传 true 确认删除'},
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_forwarder_singbox_manage',
                'tier': 'write',
                'description': '在受控节点上部署与管理 sing-box 代理实例（VLESS-Reality/Hysteria2/SS2022/AnyTLS/TUIC/Trojan 等）：创建、限速/配额更新、换端口、启停、流量加包、重置流量或卸载。',
                'annotations': del_ann,
                'handler': self._tool_forwarder_singbox_manage,
                'inputSchema': {
                    'type': 'object',
                    'required': ['action'],
                    'properties': {
                        'action': {
                            'type': 'string',
                            'enum': [
                                'create',
                                'update',
                                'change_port',
                                'start',
                                'stop',
                                'top_up',
                                'reset_traffic',
                                'set_expiry',
                                'delete',
                            ],
                            'description': '代理节点管理动作',
                        },
                        'user_id': {'type': 'integer', 'minimum': 1, 'description': '代理节点 ID（除 create 外必填）'},
                        'node_id': {'type': 'integer', 'minimum': 1, 'description': 'create 时指定探针机器 ID'},
                        'forwarder_node_id': {'type': 'integer', 'minimum': 1, 'description': 'create 时指定转发服务节点 ID'},
                        'name': {'type': 'string', 'maxLength': 100, 'description': '代理节点名称'},
                        'protocol': {
                            'type': 'string',
                            'enum': ['vless-reality', 'hysteria2', 'ss2022', 'anytls', 'tuic', 'trojan', 'vmess', 'vless-tls'],
                            'description': 'create 时的代理协议',
                        },
                        'port': {'type': 'integer', 'minimum': 0, 'maximum': 65535, 'description': '监听端口（create 传 0 自动分配）'},
                        'cipher': {'type': 'string', 'description': 'ss2022 可选加密套件'},
                        'quota_gb': {'type': 'number', 'minimum': 0, 'description': '流量配额或加包大小（GiB）'},
                        'quota_bytes': {'type': 'integer', 'minimum': 0, 'description': '精确字节配额或加包字节数'},
                        'period_days': {'type': 'integer', 'minimum': 1, 'maximum': 3650, 'description': '流量重置周期天数'},
                        'access_days': {'type': 'integer', 'minimum': 0, 'maximum': 3650, 'description': 'create 时有效天数（0 不过期）'},
                        'expires_at': {'type': 'string', 'description': 'RFC3339 到期时间字符串'},
                        'upload_limit_mbps': {'type': 'integer', 'minimum': 0, 'description': '上行限速 Mbps（0 不限速）'},
                        'download_limit_mbps': {'type': 'integer', 'minimum': 0, 'description': '下行限速 Mbps（0 不限速）'},
                        'enabled': {'type': 'boolean', 'description': 'update 时是否启用'},
                        'confirm': {'type': 'boolean', 'description': 'action=delete 时必须显式传 true 确认删除'},
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_forwarder_subscription_manage',
                'tier': 'write',
                'description': '创建、更新、重置短链令牌或删除客户端聚合订阅组（支持一键生成 Clash / Sing-box / Surge / Shadowrocket 通用 /sub/<token> 订阅地址）。',
                'annotations': del_ann,
                'handler': self._tool_forwarder_subscription_manage,
                'inputSchema': {
                    'type': 'object',
                    'required': ['action'],
                    'properties': {
                        'action': {
                            'type': 'string',
                            'enum': ['create', 'update', 'reset_token', 'delete'],
                            'description': '订阅管理动作',
                        },
                        'subscription_id': {'type': 'integer', 'minimum': 1, 'description': '目标订阅 ID（除 create 外必填）'},
                        'name': {'type': 'string', 'maxLength': 100, 'description': '订阅名称'},
                        'user_ids': {
                            'type': 'array',
                            'items': {'type': 'integer', 'minimum': 1},
                            'maxItems': 100,
                            'description': '包含的 sing-box 代理节点 user_id 列表',
                        },
                        'info_nodes': {'type': 'boolean', 'description': '是否在订阅顶部生成剩余流量/到期信息提示节点'},
                        'confirm': {'type': 'boolean', 'description': 'action=delete 时必须显式传 true 确认删除'},
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'hop_ssh_exec',
                'tier': 'ssh',
                'description': '在受控节点上执行非交互式 SSH 诊断或运维命令（如 systemctl status、journalctl、ss、ip、mtr、curl、docker ps 等）。受独立「允许节点 SSH」开关、高危毁灭性命令护栏与全量审计日志保护。',
                'annotations': {
                    'readOnlyHint': False,
                    'destructiveHint': False,
                    'idempotentHint': False,
                    'openWorldHint': True,
                },
                'handler': self._tool_ssh_exec,
                'inputSchema': {
                    'type': 'object',
                    'required': ['command'],
                    'properties': {
                        'node_id': {'type': 'integer', 'minimum': 1, 'description': '探针机器 ID（与 forwarder_node_id / node_name 三选一）'},
                        'forwarder_node_id': {'type': 'integer', 'minimum': 1, 'description': '转发服务节点 ID'},
                        'node_name': {'type': 'string', 'description': '机器名称精确或子串匹配'},
                        'command': {'type': 'string', 'maxLength': 16384, 'description': '要执行的非交互式 Shell 命令'},
                        'timeout_sec': {
                            'type': 'integer',
                            'minimum': 3,
                            'maximum': 120,
                            'description': '命令超时秒数（3–120），默认 30',
                        },
                        'max_output_bytes': {
                            'type': 'integer',
                            'minimum': 1024,
                            'maximum': 262144,
                            'description': '最大捕获输出字节数，默认 65536',
                        },
                    },
                    'additionalProperties': False,
                },
            },
        )
