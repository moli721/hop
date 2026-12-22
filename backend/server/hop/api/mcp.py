"""The MCP address, the script for assistants that only speak stdio, and the keys for both."""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

from hop.api.request import Request
from hop.api.routes import route
from hop.audit import audit
from hop.errors import Problem
from hop.mcp import stdio
from hop.mcp.server import RpcRefusal, rpc_error

MAX_MCP_TOKENS = 32
_SCOPE_LABELS = {'read': '只读监控', 'write': '读写编排'}


class McpApi(Request):
    def _send_mcp(
        self, status: int, payload: Any = None, headers: dict[str, str] | None = None,
        *, blob: bytes | None = None, kind: str = 'application/json; charset=utf-8',
    ) -> None:
        """Answer with JSON or a blob, or with nothing at all, which then must not name a content type."""
        if payload is not None:
            blob = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()
        self.send_response(status)
        if blob is not None:
            self.send_header('Content-Type', kind)
        for name, value in {
            'Content-Length': str(len(blob or b'')),
            'Cache-Control': 'no-store',
            'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'no-referrer',
            **(headers or {}),
        }.items():
            self.send_header(name, value)
        self.end_headers()
        if blob and self.command != 'HEAD':
            self.wfile.write(blob)

    @route('*', '/api/admin/mcp', own_auth=True)
    @route('*', '/api/mcp')
    def mcp_messages(self):
        try:
            self._send_mcp(*self.app.mcp_runtime.answer_http(self))
        except RpcRefusal as exc:
            self._send_mcp(exc.status, rpc_error(None, exc.code, exc.message), exc.headers)

    @route('*', '/api/admin/mcp/stdio.py', own_auth=True)
    def mcp_stdio_script(self):
        if self.command not in ('GET', 'HEAD'):
            return self._send_mcp(405, {'error': 'Method Not Allowed'}, {'Allow': 'GET, HEAD'})
        try:
            self._check_stdio_reader()
        except RpcRefusal as exc:
            return self._send_mcp(exc.status, {'error': exc.message}, exc.headers)
        self._send_mcp(200, blob=Path(stdio.__file__).read_bytes(), kind='text/x-python; charset=utf-8', headers={
            'Content-Disposition': 'attachment; filename="hop_mcp_stdio.py"',
            'Content-Security-Policy':
                "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        })

    def _check_stdio_reader(self) -> None:
        """Let in the admin page, the admin token and any working MCP key."""
        if self.headers.get('Authorization'):
            try:
                self.admin_auth()
            except Problem:
                self.app.mcp_runtime.authenticate(self)
            return
        with self.server.connection() as c:
            signed_in = c.execute('SELECT 1 FROM admin_sessions WHERE hash=? AND expires>?',
                                  (self.session_hash(), int(time.time()))).fetchone()
        if not signed_in:
            raise RpcRefusal(401, -32000, '请先登录管理台或提供有效的 Bearer pmcp_... 密钥',
                             {'WWW-Authenticate': 'Bearer realm="hop-mcp"'})

    @route('GET', '/api/admin/mcp/tokens')
    def mcp_tokens(self):
        with self.server.connection() as c:
            tokens = [_public_token(row) for row in c.execute('SELECT * FROM mcp_tokens ORDER BY id DESC')]
        base = self.server.admin_url.rstrip('/')
        return self.reply(200, {
            'endpoints': {
                'http_url': f'{base}/api/admin/mcp',
                'alias_http_url': f'{base}/api/mcp',
                'stdio_download_url': f'{base}/api/admin/mcp/stdio.py',
            },
            'stats': {
                'total': len(tokens),
                'enabled': sum(token['enabled'] for token in tokens),
                'ssh_enabled': sum(token['enabled'] and token['allow_ssh'] for token in tokens),
                'total_calls': sum(token['call_count'] for token in tokens),
                'last_used_at': max((token['last_used_at'] for token in tokens if token['last_used_at'] is not None),
                                    default=None),
            },
            'ssh_available': self.app.forwarder_bridge.enabled,
            'tokens': tokens,
        })

    @route('POST', '/api/admin/mcp/tokens')
    def create_mcp_token(self):
        wanted = _token_fields(self.body())
        token = f'pmcp_{secrets.token_urlsafe(32)}'
        prefix = f'{token[:9]}…{token[-4:]}'
        now = int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT count(*) FROM mcp_tokens').fetchone()[0] >= MAX_MCP_TOKENS:
                raise Problem(400, f'MCP 密钥数量已达上限（{MAX_MCP_TOKENS} 个），请先吊销旧密钥')
            row = _find_token(c, c.execute(
                'INSERT INTO mcp_tokens(name,scope,allow_ssh,enabled,token_prefix,token_hash,created_at,updated_at) '
                'VALUES(:name,:scope,:allow_ssh,:enabled,:prefix,:hash,:now,:now)',
                {**wanted, 'prefix': prefix, 'hash': hashlib.sha256(token.encode()).hexdigest(), 'now': now},
            ).lastrowid)
            audit(c, 'mcp_token_create', target_name=wanted['name'], detail=f'{_rights_label(wanted)} · {prefix}')
        return self.reply(201, {'ok': True, 'token': token, 'item': _public_token(row)})

    @route('POST', '/api/admin/mcp/tokens/{id}/update')
    def update_mcp_token(self, token_id):
        body = self.body()
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            old = _find_token(c, token_id)
            wanted = _token_fields(body, old)
            c.execute(
                'UPDATE mcp_tokens SET name=:name, scope=:scope, allow_ssh=:allow_ssh, enabled=:enabled, updated_at=:now '
                'WHERE id=:id',
                {**wanted, 'now': int(time.time()), 'id': old['id']},
            )
            row = _find_token(c, token_id)
            audit(c, 'mcp_token_update', target_name=wanted['name'],
                  detail=f"{'已启用' if wanted['enabled'] else '已停用'} · {_rights_label(wanted)}")
        lost_rights = old['scope'] == 'write' and row['scope'] == 'read' or old['allow_ssh'] > row['allow_ssh']
        if lost_rights or not row['enabled']:
            self.app.mcp_runtime.session_store.evict_for_token(row['id'])
        return self.reply(200, {'ok': True, 'item': _public_token(row)})

    @route('POST', '/api/admin/mcp/tokens/{id}/delete')
    def delete_mcp_token(self, token_id):
        if (self.headers.get('Content-Length') or '0') != '0' or self.headers.get('Transfer-Encoding'):
            self.body()
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row = _find_token(c, token_id)
            c.execute('DELETE FROM mcp_tokens WHERE id=?', (row['id'],))
            audit(c, 'mcp_token_revoke', target_name=row['name'], detail=f"已吊销 {row['token_prefix']}")
        self.app.mcp_runtime.session_store.evict_for_token(row['id'])
        return self.reply(200, {'ok': True, 'deleted_id': row['id']})


def _find_token(c: sqlite3.Connection, token_id: str | int | None) -> sqlite3.Row:
    row = c.execute('SELECT * FROM mcp_tokens WHERE id=?', (token_id,)).fetchone()
    if row is None:
        raise Problem(404, 'MCP 密钥不存在')
    return row


def _token_fields(body: dict[str, Any], old: sqlite3.Row | None = None) -> dict[str, Any]:
    """What the request asks a new key, or the key `old`, to be."""
    if old:
        fields = {key: old[key] for key in ('name', 'scope', 'allow_ssh', 'enabled')}
    else:
        fields = {'scope': 'read', 'allow_ssh': False, 'enabled': True}
    if not old or 'name' in body:
        if not isinstance(body.get('name'), str):
            raise Problem(400, '密钥名称格式错误')
        fields['name'] = ''.join(ch for ch in body['name'].strip() if ord(ch) >= 32)
        if not 1 <= len(fields['name']) <= 64:
            raise Problem(400, '密钥名称长度须为 1–64 个字符')
    if 'scope' in body:
        if body['scope'] not in ('read', 'write'):
            raise Problem(400, '权限范围仅支持 read 或 write' if old else '权限范围仅支持 read（只读监控）或 write（读写编排）')
        fields['scope'] = body['scope']
    for key in ('allow_ssh', 'enabled') if old else ('allow_ssh',):
        if key in body:
            if type(body[key]) is not bool:
                raise Problem(400, f'{key} 须为布尔值')
            fields[key] = body[key]
    return fields


def _rights_label(token: dict[str, Any]) -> str:
    return f"{_SCOPE_LABELS[token['scope']]} · {'允许 SSH' if token['allow_ssh'] else '禁止 SSH'}"


def _public_token(row: sqlite3.Row) -> dict[str, Any]:
    token = {key: row[key] for key in (
        'id', 'name', 'token_prefix', 'scope', 'allow_ssh', 'enabled', 'created_at', 'updated_at',
        'last_used_at', 'last_used_ip', 'last_tool', 'call_count',
    )}
    return {**token, 'allow_ssh': bool(row['allow_ssh']), 'enabled': bool(row['enabled'])}
