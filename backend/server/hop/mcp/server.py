"""Answers the messages AI assistants send to the MCP address."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import nullcontext
from typing import Any
from urllib.parse import urlsplit

from hop import __version__
from hop.audit import audit
from hop.errors import Problem
from hop.forwarding.bridge import ForwarderBridgeError
from hop.forwarding.nodes import redact_forwarder_text
from hop.forwarding.orchestrator import ReservationTimeoutError
from hop.mcp.access import MCP_TOKEN_RE, McpKeyLimit, McpSessionStore
from hop.mcp.arguments import ToolError, validate_tool_arguments
from hop.mcp.forwarding_tools import ForwardingTools
from hop.mcp.manage_tools import ManageTools
from hop.mcp.monitoring_tools import MonitoringTools
from hop.mcp.tool_list import ToolList
from hop.request_body import read_request_body

SUPPORTED_MCP_VERSIONS: tuple[str, ...] = ('2025-06-18', '2025-03-26', '2024-11-05')
DEFAULT_MCP_VERSION = '2025-06-18'
MCP_INSTRUCTIONS = (
    'Hop 原生运维与网络观测 MCP 服务。'
    '提供集群与单机实时遥测、国内三网分时/晚高峰延迟、单线程测速、去回程路由追踪、'
    '流媒体/AI 解锁与封锁检测、流量账本与智能选机推荐，以及转发链路/代理节点/订阅编排与受控节点 SSH 诊断。'
)
MAX_MCP_BODY_BYTES = 262144
MAX_MCP_BATCH_SIZE = 32
# Methods of the protocol that Hop has nothing to say to.
_FIXED_ANSWERS: dict[str, dict[str, Any]] = {
    'ping': {},
    'resources/list': {'resources': []},
    'resources/templates/list': {'resourceTemplates': []},
    'prompts/list': {'prompts': []},
    'logging/setLevel': {},
    'completion/complete': {'completion': {'values': [], 'hasMore': False}},
}


class RpcError(Exception):
    """Answers one JSON-RPC message with an error."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class RpcRefusal(RpcError):
    """Refuses a whole HTTP request before any of its messages is looked at."""

    def __init__(self, status: int, code: int, message: str, headers: dict[str, str] | None = None) -> None:
        super().__init__(code, message)
        self.status = status
        self.headers = headers


def rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': code, 'message': message}}


class McpRuntime(MonitoringTools, ForwardingTools, ManageTools, ToolList):
    """The 18 tools and the protocol around them."""

    def __init__(self, hop_server: Any) -> None:
        self.server = hop_server
        self.rate_limiter = McpKeyLimit(hop_server)
        self.session_store = McpSessionStore()
        self._tools: tuple[dict[str, Any], ...] = self._build_tool_registry()
        self._tool_map: dict[str, dict[str, Any]] = {t['name']: t for t in self._tools}

    def _is_allowed_origin(self, origins: list[str]) -> bool:
        """Only Hop's own pages and pages on this very computer may call from a browser."""
        if len(origins) != 1:
            return not origins
        origin = origins[0].strip().rstrip('/')
        if origin == self.server.admin_url.rstrip('/'):
            return True
        parsed = urlsplit(origin)
        return parsed.scheme in ('http', 'https') and parsed.hostname in ('127.0.0.1', 'localhost', '::1')

    def authenticate(self, handler: Any) -> dict[str, Any]:
        """The key a request comes with."""
        ip = handler.client_ip()
        refusal = self.rate_limiter.refusal(ip)
        if refusal:
            raise RpcRefusal(429, -32000, refusal[1], {'Retry-After': str(refusal[0])})
        challenge = {'WWW-Authenticate': 'Bearer realm="hop-mcp"'}
        given = handler.headers.get_all('Authorization', [])
        if not given:
            raise RpcRefusal(401, -32000, '缺少 Authorization: Bearer pmcp_... 凭据', challenge)
        kind, _, key = given[0].partition(' ')
        row = None
        if len(given) == 1 and kind == 'Bearer' and MCP_TOKEN_RE.fullmatch(key.strip()):
            with self.server.connection() as c:
                row = c.execute('SELECT * FROM mcp_tokens WHERE token_hash=? AND enabled=1',
                                (hashlib.sha256(key.strip().encode()).hexdigest(),)).fetchone()
        if row is None:
            self.rate_limiter.record(ip, target_name='MCP 接口')
            raise RpcRefusal(401, -32000, 'MCP 密钥无效或已停用', challenge)
        self.rate_limiter.clear_ip(ip)
        return dict(row)

    def answer_http(self, handler: Any) -> tuple[int, Any, dict[str, str]]:
        """Status, JSON (None for an empty answer) and extra headers, as MCP Streamable HTTP wants them."""
        if not self._is_allowed_origin(handler.headers.get_all('Origin', [])):
            raise RpcRefusal(403, -32001, 'Origin 未授权访问 MCP 接口')
        token = self.authenticate(handler)
        if handler.command == 'GET':
            return 405, {'error': 'Method Not Allowed: standalone GET SSE stream is not enabled'}, {'Allow': 'POST, DELETE'}
        if handler.command not in ('POST', 'DELETE'):
            return 405, {'error': 'Method Not Allowed'}, {'Allow': 'POST, DELETE'}
        sid = (handler.headers.get('Mcp-Session-Id') or '').strip()
        if self.session_store.get(sid) not in (None, token['id']):
            raise RpcRefusal(403, -32001, 'Mcp-Session-Id 与当前密钥不匹配')
        if handler.command == 'DELETE':
            self.session_store.delete(sid)
            return 204, None, {}

        payload = self._read_payload(handler)
        messages = payload if isinstance(payload, list) else [payload]
        issued: list[str] = []
        answers = [
            answer for message in messages
            if (answer := self._answer_message(message, token, handler.client_ip(), issued)) is not None
        ]
        headers = {'Mcp-Session-Id': issued[-1]} if issued else {}
        if not answers:
            return 202, None, headers
        return 200, answers if isinstance(payload, list) else answers[0], headers

    @staticmethod
    def _read_payload(handler: Any) -> dict[str, Any] | list[Any]:
        if handler.headers.get_content_type() != 'application/json':
            raise RpcRefusal(415, -32700, 'Content-Type 须为 application/json')
        try:
            body = read_request_body(handler, MAX_MCP_BODY_BYTES)
        except OverflowError:
            raise RpcRefusal(413, -32600, '请求体超出 256 KiB 限制') from None
        except ValueError:
            body = b''
        if not body:
            raise RpcRefusal(400, -32700, '请求体长度无效或为空')
        try:
            payload = json.loads(body.decode('utf-8'))
        except (ValueError, RecursionError):
            raise RpcRefusal(400, -32700, 'Parse error: 无效的 JSON 请求') from None
        if not isinstance(payload, (dict, list)):
            raise RpcRefusal(400, -32600, 'Invalid Request: 顶层须为 JSON 对象或数组')
        if payload == []:
            raise RpcRefusal(400, -32600, 'Invalid Request: 批量请求不能为空数组')
        if isinstance(payload, list) and len(payload) > MAX_MCP_BATCH_SIZE:
            raise RpcRefusal(400, -32600, f'批量请求最多支持 {MAX_MCP_BATCH_SIZE} 条')
        return payload

    def _answer_message(
        self, msg: Any, token: dict[str, Any], client_ip: str, issued: list[str],
    ) -> dict[str, Any] | None:
        """Answer one JSON-RPC message; a well-formed one without an id is a notification and gets no answer."""
        if not isinstance(msg, dict):
            return rpc_error(None, -32600, 'Invalid Request: 消息须为 JSON 对象')
        req_id = msg.get('id')
        if req_id is not None and type(req_id) not in (str, int, float):
            return rpc_error(None, -32600, 'Invalid Request: id 类型无效')
        method = msg.get('method')
        if msg.get('jsonrpc') != '2.0' or not isinstance(method, str) or not method:
            return rpc_error(req_id, -32600, 'Invalid Request: 缺少 jsonrpc="2.0" 或 method')
        if 'id' not in msg:
            return None
        try:
            result = self._call_method(method, msg.get('params'), token, client_ip, issued)
        except RpcError as exc:
            return rpc_error(req_id, exc.code, exc.message)
        return {'jsonrpc': '2.0', 'id': req_id, 'result': result}

    def _call_method(
        self, method: str, params: Any, token: dict[str, Any], client_ip: str, issued: list[str],
    ) -> dict[str, Any]:
        if params is not None and not isinstance(params, (dict, list)):
            raise RpcError(-32602, 'Invalid params: params 须为对象或数组')
        if method in _FIXED_ANSWERS:
            return _FIXED_ANSWERS[method]
        if method == 'initialize':
            if isinstance(params, list):
                raise RpcError(-32602, 'Invalid params: initialize 参数须为对象')
            version = (params or {}).get('protocolVersion')
            issued.append(self.session_store.create(token['id']))
            return {
                'protocolVersion': version if version in SUPPORTED_MCP_VERSIONS else DEFAULT_MCP_VERSION,
                'capabilities': {'tools': {'listChanged': False}},
                'serverInfo': {'name': 'hop', 'version': __version__},
                'instructions': MCP_INSTRUCTIONS,
            }
        if method == 'tools/list':
            return {'tools': [
                {key: tool[key] for key in ('name', 'description', 'inputSchema', 'annotations')}
                for tool in self._tools if _refused_tier(tool, token) is None
            ]}
        if method == 'tools/call':
            if not isinstance(params, dict):
                raise RpcError(-32602, 'Invalid params: tools/call 参数须为对象')
            name, args = params.get('name'), params.get('arguments')
            if not isinstance(name, str) or not name.strip():
                raise RpcError(-32602, 'Invalid params: 缺少工具名称 name')
            if args is not None and not isinstance(args, dict):
                raise RpcError(-32602, 'Invalid params: arguments 须为 JSON 对象')
            if name not in self._tool_map:
                raise RpcError(-32602, f'未知的 MCP 工具：{name}')
            return self._call_tool(self._tool_map[name], args or {}, token['id'], client_ip)
        raise RpcError(-32601, f'Method not found: {method}')

    def _call_tool(self, tool: dict[str, Any], args: dict[str, Any], token_id: int, client_ip: str) -> dict[str, Any]:
        try:
            token = self._admit_tool_call(tool, token_id, client_ip)
            validate_tool_arguments(tool['inputSchema'], args)
            given = {name: value for name, value in args.items() if value is not None}
            payload = tool['handler'](given, token)
            is_error = bool(payload.pop('_mcp_is_error', False))
        except (ToolError, Problem, ForwarderBridgeError, ValueError) as exc:
            payload, is_error = _failure(exc), True
        text = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        return {'content': [{'type': 'text', 'text': text}], 'structuredContent': payload, 'isError': is_error}

    def _admit_tool_call(self, tool: dict[str, Any], token_id: int, client_ip: str) -> dict[str, Any]:
        """Look the key up again for every call, so that taking a right away works at once, and count the call."""
        with self.server.connection() as c:
            row = c.execute('SELECT id, name, scope, allow_ssh FROM mcp_tokens WHERE id=? AND enabled=1',
                            (token_id,)).fetchone()
        if row is None:
            raise ToolError('当前 MCP 密钥已被停用或吊销', code='token_revoked')
        refused = _refused_tier(tool, row)
        if refused == 'write':
            raise ToolError(
                f'当前密钥「{row["name"]}」为只读权限（scope=read），禁止调用写编排工具 {tool["name"]}',
                code='permission_denied')
        if refused == 'ssh':
            raise ToolError(
                f'当前密钥「{row["name"]}」未开启「允许节点 SSH」开关（allow_ssh=false），禁止执行远程节点命令',
                code='ssh_permission_denied')
        try:
            with self.server.connection() as c:
                c.execute(
                    'UPDATE mcp_tokens SET call_count=call_count+1, last_used_at=?, last_used_ip=?, last_tool=? WHERE id=?',
                    (int(time.time()), client_ip[:64], tool['name'], token_id),
                )
        except sqlite3.Error:
            pass
        return dict(row)

    def _find_node(
        self, c: sqlite3.Connection, node_id: int | None = None, name: str | None = None,
    ) -> sqlite3.Row | None:
        """The machine with this ID or, failing that, the only one whose name is or contains `name`."""
        if node_id is not None:
            return c.execute('SELECT * FROM nodes WHERE id=?', (node_id,)).fetchone()
        wanted = (name or '').strip().lower()
        if not wanted:
            return None
        rows = c.execute('SELECT * FROM nodes ORDER BY id').fetchall()
        exact = [r for r in rows if r['name'].strip().lower() == wanted]
        found = exact or [r for r in rows if wanted in r['name'].lower()]
        if len(found) > 1:
            candidates = '、'.join(f"#{r['id']} {r['name']}" for r in found[:6])
            problem = '存在多台同名机器' if exact else f'名称「{name}」匹配到多台机器'
            raise ToolError(f'{problem}（{candidates}），请指定精确 node_id', code='ambiguous_node')
        return found[0] if found else None

    def _need_node(
        self, c: sqlite3.Connection, node_id: int | None = None, name: str | None = None,
    ) -> sqlite3.Row:
        row = self._find_node(c, node_id, name)
        if row is not None:
            return row
        if node_id is not None:
            raise ToolError(f'探针机器不存在（node_id={node_id}）', code='node_not_found')
        if name and name.strip():
            raise ToolError(f'未找到名称匹配「{name}」的探针机器', code='node_not_found')
        raise ToolError('请提供 node_id 或 name 以指定目标机器', code='invalid_params')

    def _log_write(
        self, token: dict[str, Any], tool: str, detail: str, *,
        node_id: int | None = None, target: str = '', c: sqlite3.Connection | None = None,
    ) -> None:
        """Put what an assistant changed into the operation log, inside `c`'s transaction if there is one."""
        with nullcontext(c) if c else self.server.connection() as log:
            audit(log, 'mcp_tool_write', node_id, target_name=target, detail=f"[{token['name']}] {tool} · {detail}")


def _refused_tier(tool: dict[str, Any], token: Any) -> str | None:
    """The right a key lacks for this tool."""
    if tool['tier'] == 'write' and token['scope'] != 'write':
        return 'write'
    if tool['tier'] == 'ssh' and not token['allow_ssh']:
        return 'ssh'
    return None


def _failure(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, ToolError):
        return {'ok': False, 'code': exc.code, 'error': exc.message, **exc.extra}
    if isinstance(exc, ReservationTimeoutError):
        return {'ok': False, 'code': 'reservation_timeout', 'error': exc.message}
    if isinstance(exc, Problem):
        return {'ok': False, 'code': f'http_{exc.code}', 'error': exc.message}
    if isinstance(exc, ForwarderBridgeError):
        code = exc.code or f'forwarder_{exc.status}'
        return {'ok': False, 'code': code, 'error': redact_forwarder_text(str(exc))}
    return {'ok': False, 'code': 'validation_error', 'error': str(exc)}
