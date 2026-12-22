"""The MCP address AI assistants connect to."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from hop import __version__
from hop.accounts import TOKEN_RE, digest
from hop.audit import audit
from hop.errors import Problem
from hop.forwarding.bridge import ForwarderBridgeError
from hop.forwarding.nodes import redact_forwarder_text
from hop.forwarding.orchestrator import ReservationTimeoutError
from hop.forwarding.proxy import is_public_only_host
from hop.mcp.access import (
    DUMMY_MCP_TOKEN_HASH, MAX_MCP_TOKENS, MCP_RATE_IP_MAX, MCP_TOKEN_RE, McpAuthRateLimiter,
    McpSessionStore, clean_token_name, serialize_token_row,
)
from hop.mcp.arguments import ToolError, validate_tool_arguments
from hop.mcp.forwarding_tools import ForwardingTools
from hop.mcp.manage_tools import ManageTools
from hop.mcp.monitoring_tools import MonitoringTools
from hop.mcp.tool_list import ToolList
from hop.nodes.fields import text


SUPPORTED_MCP_VERSIONS: tuple[str, ...] = ('2025-06-18', '2025-03-26', '2024-11-05')
DEFAULT_MCP_VERSION = '2025-06-18'
MCP_SERVER_NAME = 'hop'
MCP_SERVER_VERSION = __version__
MCP_INSTRUCTIONS = (
    'Hop 原生运维与网络观测 MCP 服务。'
    '提供集群与单机实时遥测、国内三网分时/晚高峰延迟、单线程测速、去回程路由追踪、'
    '流媒体/AI 解锁与封锁检测、流量账本与智能选机推荐，以及转发链路/代理节点/订阅编排与受控节点 SSH 诊断。'
)
MAX_MCP_BODY_BYTES = 262144
MAX_MCP_BATCH_SIZE = 32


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


class McpRuntime(MonitoringTools, ForwardingTools, ManageTools, ToolList):
    """Stateful/stateless Streamable HTTP MCP endpoint + multi-key manager + 18 tools."""

    def __init__(self, hop_server: Any) -> None:
        self.server = hop_server
        self.rate_limiter = McpAuthRateLimiter()
        self.session_store = McpSessionStore()
        self._tools: tuple[dict[str, Any], ...] = self._build_tool_registry()
        self._tool_map: dict[str, dict[str, Any]] = {t['name']: t for t in self._tools}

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

        if ip_cnt in (1, 5, MCP_RATE_IP_MAX):
            try:
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    audit(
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

    def handle_http(self, handler: Any) -> None:
        """Handle /api/admin/mcp and /api/mcp according to MCP Streamable HTTP specification."""

        if is_public_only_host(handler):
            raise Problem(404, '页面或接口不存在')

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

        if is_public_only_host(handler):
            raise Problem(404, '页面或接口不存在')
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
                if TOKEN_RE.fullmatch(cand) and hmac.compare_digest(
                    digest(cand), self.server.admin_digest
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

        if is_public_only_host(handler):
            raise Problem(404, '页面或接口不存在')

        if path == '/api/admin/mcp/tokens' and method == 'GET':
            with self.server.connection() as c:
                rows = c.execute('SELECT * FROM mcp_tokens ORDER BY id DESC').fetchall()
            items = [serialize_token_row(r) for r in rows]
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
                name = clean_token_name(body.get('name'))
            except ValueError as exc:
                raise Problem(400, str(exc)) from None
            scope = body.get('scope', 'read')
            if scope not in ('read', 'write'):
                raise Problem(400, '权限范围仅支持 read（只读监控）或 write（读写编排）')
            allow_ssh = body.get('allow_ssh', False)
            if type(allow_ssh) is not bool:
                raise Problem(400, 'allow_ssh 须为布尔值')

            plain_token = f'pmcp_{secrets.token_urlsafe(32)}'
            token_prefix = f'{plain_token[:9]}…{plain_token[-4:]}'
            token_hash = hashlib.sha256(plain_token.encode('utf-8')).hexdigest()
            now = int(time.time())

            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                cnt = int(c.execute('SELECT count(*) FROM mcp_tokens').fetchone()[0])
                if cnt >= MAX_MCP_TOKENS:
                    raise Problem(400, f'MCP 密钥数量已达上限（{MAX_MCP_TOKENS} 个），请先吊销旧密钥')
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
                audit(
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
                    'item': serialize_token_row(row),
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
                        raise Problem(404, 'MCP 密钥不存在')
                    c.execute('DELETE FROM mcp_tokens WHERE id=?', (tid,))
                    audit(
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
                    raise Problem(404, 'MCP 密钥不存在')
                next_name = str(row['name'])
                if 'name' in body:
                    try:
                        next_name = clean_token_name(body.get('name'))
                    except ValueError as exc:
                        raise Problem(400, str(exc)) from None
                next_scope = str(row['scope'])
                if 'scope' in body:
                    sc = body.get('scope')
                    if sc not in ('read', 'write'):
                        raise Problem(400, '权限范围仅支持 read 或 write')
                    next_scope = sc
                next_ssh = bool(row['allow_ssh'])
                if 'allow_ssh' in body:
                    ash = body.get('allow_ssh')
                    if type(ash) is not bool:
                        raise Problem(400, 'allow_ssh 须为布尔值')
                    next_ssh = ash
                next_enabled = bool(row['enabled'])
                if 'enabled' in body:
                    enb = body.get('enabled')
                    if type(enb) is not bool:
                        raise Problem(400, 'enabled 须为布尔值')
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
                audit(
                    c,
                    'mcp_token_update',
                    None,
                    target_name=next_name,
                    detail=f'{st_lbl} · {scope_lbl} · {ssh_lbl}',
                )
            if evict_sessions:
                self.session_store.evict_for_token(tid)
            return handler.reply(200, {'ok': True, 'item': serialize_token_row(updated_row)})

        raise Problem(404, '页面或接口不存在')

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
            validate_tool_arguments(tool_def['inputSchema'], args)
            handler_fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] = tool_def['handler']
            result_payload = handler_fn(args, active_token)
            is_err = bool(result_payload.pop('_mcp_is_error', False))
            return self._wrap_tool_output(result_payload, is_error=is_err)
        except ToolError as exc:
            return self._wrap_tool_output(
                {'ok': False, 'code': exc.code, 'error': exc.message, **exc.extra},
                is_error=True,
            )
        except Problem as exc:
            return self._wrap_tool_output(
                {'ok': False, 'code': f'http_{exc.code}', 'error': exc.message},
                is_error=True,
            )
        except ForwarderBridgeError as exc:
            return self._wrap_tool_output(
                {
                    'ok': False,
                    'code': exc.code or f'forwarder_{exc.status}',
                    'error': redact_forwarder_text(str(exc)),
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
                raise ToolError(f'探针机器不存在（node_id={node_id}）', code='node_not_found')
            return row
        if isinstance(name, str) and name.strip():
            q = name.strip().lower()
            rows = c.execute('SELECT * FROM nodes ORDER BY id').fetchall()
            exact = [r for r in rows if str(r['name'] or '').strip().lower() == q]
            if len(exact) == 1:
                return exact[0]
            if len(exact) > 1:
                cands = '、'.join(f"#{r['id']} {r['name']}" for r in exact[:6])
                raise ToolError(f'存在多台同名机器（{cands}），请指定精确 node_id', code='ambiguous_node')
            partial = [r for r in rows if q in str(r['name'] or '').strip().lower()]
            if len(partial) == 1:
                return partial[0]
            if len(partial) > 1:
                cands = '、'.join(f"#{r['id']} {r['name']}" for r in partial[:6])
                raise ToolError(f'名称「{name}」匹配到多台机器（{cands}），请指定精确 node_id', code='ambiguous_node')
            if required:
                raise ToolError(f'未找到名称匹配「{name}」的探针机器', code='node_not_found')
            return None
        if required:
            raise ToolError('请提供 node_id 或 name 以指定目标机器', code='invalid_params')
        return None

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

        prefix = f"[{token_row.get('name', 'MCP')}] {tool_name}"
        full_detail = f'{prefix} · {detail}' if detail else prefix
        audit(c, 'mcp_tool_write', node_id, target_name=target_name, detail=full_detail)
