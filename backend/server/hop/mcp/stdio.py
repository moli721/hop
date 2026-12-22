#!/usr/bin/env python3
"""Lets an assistant that only speaks MCP over stdio use Hop. One file, nothing to install."""
from __future__ import annotations

import argparse
from http.client import HTTPException
import json
import os
import ssl
import sys
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

BRIDGE_VERSION = '2.1.0'


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Do not take the key along to wherever a redirect points."""

    def redirect_request(self, *_args: Any) -> None:
        return None


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': code, 'message': message}}


def _awaited_ids(message: Any) -> list[Any]:
    """The ids of the requests in a message. Notifications have none and get no answer, not even an error."""
    items = message if isinstance(message, list) and message else [message]
    return [
        item['id'] if isinstance(item, dict) else None
        for item in items if not isinstance(item, dict) or 'id' in item
    ]


def _json_or_none(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def _event_stream_messages(text: str) -> list[Any]:
    """The messages in an event stream, for gateways that wrap Hop's plain answers in one."""
    messages, data = [], []
    for line in [*text.splitlines(), '']:
        if line.startswith('data:'):
            data.append(line[5:])
        elif not line.strip():
            messages.append(_json_or_none('\n'.join(data)))
            data = []
    return [message for message in messages if message is not None]


class StdioMcpBridge:
    """Sends every line from stdin to Hop and prints the answers."""

    def __init__(self, url: str, token: str, *, timeout: float, no_proxy: bool, insecure: bool) -> None:
        self.url = url.strip()
        parsed = urllib.parse.urlsplit(self.url)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            raise ValueError('MCP URL 必须以 http:// 或 https:// 开头（例如 https://admin.example.com/api/admin/mcp）')
        self.token = token.strip()
        if self.token.lower().startswith('bearer '):
            self.token = self.token[7:].strip()
        if not self.token:
            raise ValueError('未配置 MCP 密钥（请传入 --token 或设置环境变量 HOP_MCP_TOKEN）')
        self.timeout = max(3.0, timeout)
        self.session_id = ''
        handlers: list[Any] = [_NoRedirectHandler()]
        if no_proxy:
            handlers.append(urllib.request.ProxyHandler({}))
        if insecure:
            handlers.append(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
        self._opener = urllib.request.build_opener(*handlers)

    def _without_token(self, text: str) -> str:
        text = text.replace(self.token, 'pmcp_***REDACTED***')
        return text.replace(self.token[5:], '***REDACTED***') if len(self.token) > 12 else text

    def _log(self, message: str) -> None:
        try:
            print(f'[hop-mcp-stdio] {self._without_token(message)}', file=sys.stderr, flush=True)
        except OSError:
            pass

    def _keep_session(self, headers: Any) -> None:
        self.session_id = headers.get('Mcp-Session-Id') or self.session_id

    def _open(self, method: str, timeout: float, data: bytes | None = None) -> Any:
        headers = {'Authorization': f'Bearer {self.token}', 'User-Agent': f'hop-mcp-stdio/{BRIDGE_VERSION}'}
        if data is not None:
            headers['Content-Type'] = 'application/json; charset=utf-8'
            headers['Accept'] = 'application/json, text/event-stream'
        if self.session_id:
            headers['Mcp-Session-Id'] = self.session_id
        request = urllib.request.Request(self.url, data=data, headers=headers, method=method)
        return self._opener.open(request, timeout=timeout)

    def handle_line(self, line: bytes) -> list[Any]:
        """Pass one message on and return what to print."""
        try:
            message = json.loads(line.strip().decode('utf-8'))
        except ValueError as exc:
            self._log(f'本地 stdin JSON 解析失败：{exc}')
            return [_rpc_error(None, -32700, 'Parse error')]
        ids = _awaited_ids(message)
        refusal = None
        try:
            data = json.dumps(message, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            with self._open('POST', self.timeout, data) as response:
                self._keep_session(response.headers)
                body = response.read()
            if not ids or response.status in (202, 204) or not body.strip():
                return []
            if response.headers.get('Content-Type', '').lower().startswith('text/event-stream'):
                return _event_stream_messages(body.decode('utf-8', 'replace'))
            try:
                return [json.loads(body.decode('utf-8'))]
            except ValueError as exc:
                problem = f'远端 MCP 返回了非法的 JSON 响应：{exc}'
        except urllib.error.HTTPError as exc:
            self._keep_session(exc.headers)
            refusal, problem = self._explain(exc)
        except (HTTPException, OSError, ValueError) as exc:
            problem = f'连接远端 MCP 服务失败：{exc}'
        self._log(problem)
        if not ids:
            return []
        if refusal:
            if refusal.get('id') is None and not isinstance(message, list):
                refusal['id'] = ids[0]
            return [refusal]
        errors = [_rpc_error(req_id, -32000, self._without_token(problem)) for req_id in ids]
        return [errors] if isinstance(message, list) else errors

    def _explain(self, exc: urllib.error.HTTPError) -> tuple[dict[str, Any] | None, str]:
        """Hop's own JSON-RPC error, if it sent one, and what went wrong in words."""
        try:
            with exc:
                text = exc.read(65536).decode('utf-8', 'replace')
        except OSError:
            text = ''
        answer = _json_or_none(text)
        error = answer.get('error') if isinstance(answer, dict) else None
        detail = error.get('message') if isinstance(error, dict) else error
        if answer is None:
            detail = text.strip()[:200]
        problem = f'远端 MCP HTTP {exc.code}' + (f'：{detail}' if detail else f' ({exc.reason})')
        if not isinstance(error, dict) or answer.get('jsonrpc') != '2.0':
            return None, problem
        error['message'] = self._without_token(str(detail or ''))
        return answer, problem

    def serve_stdio(self) -> None:
        """Answer line by line until stdin ends, then give the session back."""
        try:
            for line in sys.stdin.buffer:
                for answer in self.handle_line(line) if line.strip() else ():
                    text = json.dumps(answer, ensure_ascii=False, separators=(',', ':'))
                    sys.stdout.buffer.write(text.encode('utf-8') + b'\n')
                    sys.stdout.buffer.flush()
        except (KeyboardInterrupt, BrokenPipeError):
            pass
        finally:
            if self.session_id:
                try:
                    self._open('DELETE', min(self.timeout, 3.0)).close()
                except (HTTPException, OSError):
                    pass


def _is_set(name: str) -> bool:
    return os.environ.get(name, '').strip().lower() in ('1', 'true', 'yes', 'on')


def main() -> int:
    parser = argparse.ArgumentParser(
        prog='hop_mcp_stdio.py', description='Hop zero-dependency local stdio MCP bridge.')
    parser.add_argument(
        '--url', default=os.environ.get('HOP_MCP_URL', ''),
        help='Remote Hop MCP HTTP endpoint (or env HOP_MCP_URL), e.g. https://admin.example.com/api/admin/mcp')
    parser.add_argument(
        '--token', default=os.environ.get('HOP_MCP_TOKEN', ''),
        help='Hop MCP Bearer token pmcp_... (or env HOP_MCP_TOKEN)')
    parser.add_argument(
        '--timeout', type=float, default=float(os.environ.get('HOP_MCP_TIMEOUT') or 120),
        help='Per-request HTTP timeout in seconds (default: 120, or env HOP_MCP_TIMEOUT)')
    parser.add_argument(
        '--no-proxy', action='store_true', default=_is_set('HOP_MCP_NO_PROXY'),
        help='Bypass system HTTP(S)_PROXY environment variables (or env HOP_MCP_NO_PROXY=1)')
    parser.add_argument(
        '--insecure', action='store_true', default=_is_set('HOP_MCP_INSECURE'),
        help='Skip TLS certificate verification for self-signed local testing only')
    parser.add_argument('--version', action='version', version=f'hop-mcp-stdio {BRIDGE_VERSION}')
    args = parser.parse_args()
    try:
        bridge = StdioMcpBridge(
            args.url, args.token, timeout=args.timeout, no_proxy=args.no_proxy, insecure=args.insecure)
    except ValueError as exc:
        print(f'[hop-mcp-stdio] 配置错误：{exc}', file=sys.stderr)
        return 2
    bridge.serve_stdio()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
