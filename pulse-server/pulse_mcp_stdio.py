#!/usr/bin/env python3
"""Zero-dependency local stdio <-> Streamable HTTP MCP bridge for Pulse Observatory."""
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

BRIDGE_VERSION = '1.4.0'
DEFAULT_TIMEOUT_SEC = 120.0


def _truthy(value: str | None) -> bool:
    """Return True when an environment flag represents an enabled boolean."""
    if value is None:
        return False
    return value.strip().lower() in ('1', 'true', 'yes', 'on')


def _normalize_token(raw: str) -> str:
    """Strip optional leading 'Bearer ' prefix from a configured MCP token."""
    val = (raw or '').strip()
    if val.lower().startswith('bearer '):
        val = val[7:].strip()
    return val


def _redact_token(text: str, token: str) -> str:
    """Mask any occurrence of the raw MCP token before logging or error reporting."""
    if not text:
        return ''
    out = text
    if token:
        out = out.replace(token, 'pmcp_***REDACTED***')
        if len(token) > 12:
            out = out.replace(token[5:], '***REDACTED***')
    return out


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse to leak Bearer Authorization headers across HTTP redirects."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def _extract_request_ids(msg: Any) -> tuple[bool, list[Any], bool]:
    """Classify a parsed JSON-RPC payload as notification vs request(s).

    Returns ``(is_pure_notification, request_ids, is_batch)``.
    Per JSON-RPC 2.0, a message object is a notification iff ``"id" not in obj``.
    """
    if isinstance(msg, dict):
        if 'id' not in msg:
            return True, [], False
        return False, [msg.get('id')], False
    if isinstance(msg, list):
        if not msg:
            return False, [None], True
        ids: list[Any] = []
        all_notif = True
        for item in msg:
            if isinstance(item, dict):
                if 'id' in item:
                    all_notif = False
                    ids.append(item.get('id'))
            else:
                all_notif = False
                ids.append(None)
        return all_notif, ids, True
    return False, [None], False


def _compact_json_line(obj: Any) -> bytes:
    """Serialize a JSON-RPC payload onto a single compact UTF-8 line without CRLF."""
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def _build_jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        'jsonrpc': '2.0',
        'id': req_id,
        'error': {
            'code': code,
            'message': message,
        },
    }


class StdioMcpBridge:
    """Line-delimited UTF-8 stdio transport forwarding to Pulse Streamable HTTP MCP."""

    def __init__(
        self,
        url: str,
        token: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SEC,
        no_proxy: bool = False,
        insecure: bool = False,
        stderr: Any = None,
    ) -> None:
        """Validate target URL and build an isolated urllib opener."""
        clean_url = (url or '').strip()
        parsed = urllib.parse.urlsplit(clean_url)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            raise ValueError('MCP URL 必须以 http:// 或 https:// 开头（例如 https://admin.example.com/api/admin/mcp）')

        clean_tok = _normalize_token(token)
        if not clean_tok:
            raise ValueError('未配置 MCP 密钥（请传入 --token 或设置环境变量 PULSE_MCP_TOKEN）')

        self.url = clean_url
        self.token = clean_tok
        self.timeout = max(3.0, float(timeout))
        self.session_id: str = ''
        self._stderr = sys.stderr if stderr is None else stderr

        handlers: list[Any] = [_NoRedirectHandler()]
        if no_proxy:
            handlers.append(urllib.request.ProxyHandler({}))
        if parsed.scheme == 'https':
            ctx = ssl._create_unverified_context() if insecure else ssl.create_default_context()
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        self._opener = urllib.request.build_opener(*handlers)

    def _log_err(self, message: str) -> None:
        safe = _redact_token(message, self.token)
        try:
            self._stderr.write(f'[pulse-mcp-stdio] {safe}\n')
            self._stderr.flush()
        except OSError:
            pass

    def _capture_session_id(self, headers: Any) -> None:
        if headers is None:
            return
        sid = (headers.get('Mcp-Session-Id') or '').strip()
        if sid and all(0x21 <= ord(c) <= 0x7E for c in sid):
            self.session_id = sid

    def _extract_sse_messages(self, raw_body: bytes) -> list[bytes]:
        """Extract JSON-RPC lines if an upstream gateway wrapped responses as SSE."""
        text = raw_body.decode('utf-8', errors='replace')
        events: list[bytes] = []
        data_lines: list[str] = []
        for line in text.splitlines():
            if not line.strip():
                if data_lines:
                    joined = '\n'.join(data_lines).strip()
                    data_lines.clear()
                    if joined:
                        try:
                            parsed = json.loads(joined)
                            events.append(_compact_json_line(parsed))
                        except ValueError:
                            pass
                continue
            if line.startswith('data:'):
                data_lines.append(line[5:].lstrip(' '))
        if data_lines:
            joined = '\n'.join(data_lines).strip()
            if joined:
                try:
                    parsed = json.loads(joined)
                    events.append(_compact_json_line(parsed))
                except ValueError:
                    pass
        return events

    def _synthesize_upstream_error(
        self,
        request_ids: list[Any],
        is_batch: bool,
        message: str,
        raw_err_body: bytes = b'',
    ) -> bytes:
        """Preserve upstream JSON-RPC error objects or synthesize valid error frame(s)."""
        safe_msg = _redact_token(message, self.token)
        if raw_err_body:
            try:
                parsed_err = json.loads(raw_err_body.decode('utf-8', errors='replace'))
                if isinstance(parsed_err, dict) and parsed_err.get('jsonrpc') == '2.0' and 'error' in parsed_err:
                    if not is_batch and request_ids and parsed_err.get('id') is None and request_ids[0] is not None:
                        parsed_err['id'] = request_ids[0]
                    if isinstance(parsed_err.get('error'), dict) and 'message' in parsed_err['error']:
                        parsed_err['error']['message'] = _redact_token(
                            str(parsed_err['error']['message']), self.token
                        )
                    return _compact_json_line(parsed_err)
            except ValueError:
                pass

        if is_batch:
            frames = [_build_jsonrpc_error(rid, -32000, safe_msg) for rid in (request_ids or [None])]
            return _compact_json_line(frames)
        rid = request_ids[0] if request_ids else None
        return _compact_json_line(_build_jsonrpc_error(rid, -32000, safe_msg))

    def handle_line(self, raw_line: bytes) -> list[bytes]:
        """Process one input line and return zero or more compact UTF-8 JSON lines to emit."""
        stripped = raw_line.strip()
        if not stripped:
            return []

        try:
            parsed = json.loads(stripped.decode('utf-8'))
        except (UnicodeDecodeError, ValueError) as exc:
            self._log_err(f'本地 stdin JSON 解析失败：{exc}')
            return [_compact_json_line(_build_jsonrpc_error(None, -32700, 'Parse error'))]

        is_notif, req_ids, is_batch = _extract_request_ids(parsed)
        outbound_bytes = _compact_json_line(parsed)

        headers = {
            'Content-Type': 'application/json; charset=utf-8',
            'Accept': 'application/json, text/event-stream',
            'Authorization': f'Bearer {self.token}',
            'User-Agent': f'pulse-mcp-stdio/{BRIDGE_VERSION}',
        }
        if self.session_id:
            headers['Mcp-Session-Id'] = self.session_id

        req = urllib.request.Request(self.url, data=outbound_bytes, headers=headers, method='POST')
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                status = resp.status
                self._capture_session_id(resp.headers)
                ctype = (resp.headers.get('Content-Type') or '').lower()
                resp_body = resp.read()
        except urllib.error.HTTPError as exc:
            err_body = b''
            with exc:
                self._capture_session_id(exc.headers)
                try:
                    err_body = exc.read(65536)
                except OSError:
                    err_body = b''
            detail = ''
            if err_body:
                try:
                    err_obj = json.loads(err_body.decode('utf-8', errors='replace'))
                    if isinstance(err_obj, dict):
                        if isinstance(err_obj.get('error'), dict):
                            detail = str(err_obj['error'].get('message') or '')
                        elif err_obj.get('error'):
                            detail = str(err_obj['error'])
                except ValueError:
                    detail = err_body.decode('utf-8', errors='replace').strip()[:200]
            msg = f'远端 MCP HTTP {exc.code}' + (f'：{detail}' if detail else f' ({exc.reason})')
            self._log_err(msg)
            if is_notif:
                return []
            return [self._synthesize_upstream_error(req_ids, is_batch, msg, err_body)]
        except (urllib.error.URLError, HTTPException, TimeoutError, OSError, ValueError) as exc:
            msg = f'连接远端 MCP 服务失败：{exc}'
            self._log_err(msg)
            if is_notif:
                return []
            return [self._synthesize_upstream_error(req_ids, is_batch, msg)]

        if is_notif or status in (202, 204) or not resp_body.strip():
            return []

        if ctype.startswith('text/event-stream'):
            return self._extract_sse_messages(resp_body)

        try:
            resp_json = json.loads(resp_body.decode('utf-8'))
        except (UnicodeDecodeError, ValueError) as exc:
            msg = f'远端 MCP 返回了非法的 JSON 响应：{exc}'
            self._log_err(msg)
            return [self._synthesize_upstream_error(req_ids, is_batch, msg)]

        return [_compact_json_line(resp_json)]

    def close_session(self) -> None:
        """Best-effort DELETE to release the remote Mcp-Session-Id upon stdin EOF."""
        if not self.session_id:
            return
        headers = {
            'Authorization': f'Bearer {self.token}',
            'Mcp-Session-Id': self.session_id,
            'User-Agent': f'pulse-mcp-stdio/{BRIDGE_VERSION}',
        }
        req = urllib.request.Request(self.url, headers=headers, method='DELETE')
        try:
            with self._opener.open(req, timeout=min(self.timeout, 3.0)) as resp:
                resp.read(1024)
        except Exception:
            pass
        finally:
            self.session_id = ''

    def serve_stdio(self, stdin_buf: Any = None, stdout_buf: Any = None) -> int:
        """Run the blocking line-by-line binary UTF-8 JSON-RPC loop until EOF."""
        in_stream = sys.stdin.buffer if stdin_buf is None else stdin_buf
        out_stream = sys.stdout.buffer if stdout_buf is None else stdout_buf
        try:
            while True:
                raw_line = in_stream.readline()
                if not raw_line:
                    break
                responses = self.handle_line(raw_line)
                for frame in responses:
                    out_stream.write(frame + b'\n')
                    out_stream.flush()
            return 0
        except KeyboardInterrupt:
            return 0
        except BrokenPipeError:
            return 0
        finally:
            self.close_session()


def build_arg_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser supporting both flags and PULSE_MCP_* env vars."""
    parser = argparse.ArgumentParser(
        prog='pulse_mcp_stdio.py',
        description='Pulse Observatory (心率跳动) zero-dependency local stdio MCP bridge.',
    )
    parser.add_argument(
        '--url',
        default=os.environ.get('PULSE_MCP_URL', ''),
        help='Remote Pulse MCP HTTP endpoint (or env PULSE_MCP_URL), e.g. https://admin.example.com/api/admin/mcp',
    )
    parser.add_argument(
        '--token',
        default=os.environ.get('PULSE_MCP_TOKEN', ''),
        help='Pulse MCP Bearer token pmcp_... (or env PULSE_MCP_TOKEN)',
    )
    parser.add_argument(
        '--timeout',
        type=float,
        default=float(os.environ.get('PULSE_MCP_TIMEOUT', str(DEFAULT_TIMEOUT_SEC)) or DEFAULT_TIMEOUT_SEC),
        help='Per-request HTTP timeout in seconds (default: 120, or env PULSE_MCP_TIMEOUT)',
    )
    parser.add_argument(
        '--no-proxy',
        action='store_true',
        default=_truthy(os.environ.get('PULSE_MCP_NO_PROXY')),
        help='Bypass system HTTP(S)_PROXY environment variables (or env PULSE_MCP_NO_PROXY=1)',
    )
    parser.add_argument(
        '--insecure',
        action='store_true',
        default=_truthy(os.environ.get('PULSE_MCP_INSECURE')),
        help='Skip TLS certificate verification for self-signed local testing only',
    )
    parser.add_argument(
        '--version',
        action='version',
        version=f'pulse-mcp-stdio {BRIDGE_VERSION}',
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Entry point for command-line execution."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        bridge = StdioMcpBridge(
            args.url,
            args.token,
            timeout=args.timeout,
            no_proxy=args.no_proxy,
            insecure=args.insecure,
        )
    except ValueError as exc:
        safe = _redact_token(str(exc), _normalize_token(args.token))
        sys.stderr.write(f'[pulse-mcp-stdio] 配置错误：{safe}\n')
        sys.stderr.flush()
        return 2
    return bridge.serve_stdio()


if __name__ == '__main__':
    raise SystemExit(main())
