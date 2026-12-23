"""What every API request can do: read the body, know the caller, answer."""
from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import re
import shutil
import time
from contextlib import contextmanager
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, cast
from urllib.parse import parse_qs, urlsplit

from hop.accounts import TOKEN_RE, digest
from hop.client_address import client_ip
from hop.errors import Problem

if TYPE_CHECKING:
    from hop.server import HopServer

JSON_TYPE = 'application/json; charset=utf-8'
PAGE_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


class EncodedJson(NamedTuple):
    """An answer encoded once, so that serving it from a cache costs neither JSON nor gzip work."""
    raw: bytes
    gzipped: bytes | None
    etag: str | None


def _json_bytes(payload) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()


def encode_json(payload) -> EncodedJson:
    raw = _json_bytes(payload)
    return EncodedJson(raw, gzip.compress(raw, compresslevel=5) if len(raw) > 1400 else None, weak_etag(raw))


def valid_or_400(check, *args, **kwargs):
    """Run a validator and answer its error text as a bad request."""
    try:
        return check(*args, **kwargs)
    except (ValueError, OverflowError, RecursionError) as e:
        raise Problem(400, str(e)) from None


def weak_etag(raw_bytes: bytes) -> str:
    """Compute a compact RFC 7232 weak ETag valid across raw and gzip encodings."""
    return f'W/"{hashlib.sha256(raw_bytes).hexdigest()[:20]}"'


def _etag_matches(etag: str | None, header_val: str | None) -> bool:
    """Return True when If-None-Match weak-matches the given ETag."""
    if not etag or not header_val:
        return False
    target = etag[2:] if etag.startswith('W/') else etag
    for raw_tok in header_val.split(','):
        tok = raw_tok.strip()
        if tok == '*':
            return True
        norm = tok[2:] if tok.startswith('W/') else tok
        if norm == target:
            return True
    return False


class Request(BaseHTTPRequestHandler):
    server_version = 'Hop/3'

    @property
    def app(self) -> HopServer:
        """Return the application server behind the standard library request handler."""
        return cast('HopServer', self.server)

    def log_message(self, format, *args):
        # No URLs, request headers, bodies or credentials in application logs.
        pass

    def send_blob(self, code, body, kind, cookie=None, cache='no-store', *, precompressed_gzip=None, etag=None, csp=PAGE_CSP):
        headers = {
            'Cache-Control': cache,
            'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'no-referrer',
            'Content-Security-Policy': csp,
        }
        if etag:
            headers.update({'ETag': etag, 'Vary': 'Accept-Encoding'})
        if code == 200 and etag and self.command in ('GET', 'HEAD') and _etag_matches(etag, self.headers.get('If-None-Match')):
            code, body = 304, None
        else:
            if len(body) > 1400 and kind.startswith('application/json') and 'gzip' in (self.headers.get('Accept-Encoding') or '').lower():
                # Large observation payloads (1-minute latency, routes) compress ~8-10x;
                # without this slow cross-border links truncated multi-MB JSON mid-stream.
                body = precompressed_gzip or gzip.compress(body, compresslevel=5)
                headers.update({'Content-Encoding': 'gzip', 'Vary': 'Accept-Encoding'})
            headers.update({'Content-Type': kind, 'Content-Length': str(len(body))})
        self.send_response(code)
        for name, value in headers.items():
            self.send_header(name, value)
        for item in [cookie] if isinstance(cookie, str) else cookie or ():
            self.send_header('Set-Cookie', item)
        self.end_headers()
        if body is not None and self.command != 'HEAD':
            self.wfile.write(body)

    def reply(self, code, payload, cookie=None):
        self.send_blob(code, _json_bytes(payload), JSON_TYPE, cookie)

    def reply_encoded(self, answer: EncodedJson) -> None:
        self.send_blob(200, answer.raw, JSON_TYPE, precompressed_gzip=answer.gzipped, etag=answer.etag)

    @contextmanager
    def transaction(self):
        """A database connection holding the write lock; everything is undone when the request fails."""
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            yield c

    def query_args(self) -> dict[str, list[str]]:
        try:
            return parse_qs(self.path.partition('?')[2], keep_blank_values=True, max_num_fields=8)
        except ValueError:
            raise Problem(400, '观测参数过多') from None

    def send_file_download(self, file_path: Path, download_name: str, media_type: str) -> None:
        safe_name = re.sub(r'[^A-Za-z0-9._-]', '_', download_name)[:120] or 'download.bin'
        size = file_path.stat().st_size
        self.send_response(200)
        for k, v in {
            'Content-Type': media_type,
            'Content-Length': str(size),
            'Content-Disposition': f'attachment; filename="{safe_name}"',
            'Cache-Control': 'no-store',
            'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'no-referrer',
            'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        }.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            with file_path.open('rb') as f:
                shutil.copyfileobj(f, self.wfile)

    def body(self, max_size=8192):
        lengths=self.headers.get_all('Content-Length',[])
        if self.headers.get('Transfer-Encoding') or len(lengths)!=1 or not re.fullmatch(r'[0-9]{1,6}',lengths[0]):
            raise Problem(400,'请求长度无效')
        size=int(lengths[0])
        if size<1 or size>max_size: raise Problem(413,'请求体超出限额')
        if self.headers.get_content_type()!='application/json': raise Problem(415,'需要 JSON 请求')
        try:
            data=json.loads(self.rfile.read(size).decode('utf-8'))
        except (ValueError,RecursionError):
            raise Problem(400,'无效 JSON')
        if not isinstance(data,dict): raise Problem(400,'需要 JSON 对象')
        return data

    def bearer(self):
        headers=self.headers.get_all('Authorization',[])
        if len(headers)!=1 or not headers[0].startswith('Bearer '): raise Problem(401,'凭据缺失或无效')
        value=headers[0][7:]
        if not TOKEN_RE.fullmatch(value): raise Problem(401,'凭据缺失或无效')
        return digest(value)

    def client_ip(self) -> str:
        return client_ip(self)

    def admin_auth(self):
        if self.headers.get('Authorization'):
            if not self.server.admin_digest or not hmac.compare_digest(self.bearer(), self.server.admin_digest):
                raise Problem(401,'凭据无效，请使用账号密码登录')
            return
        if self.command!='GET': self.check_origin()
        token=self.session_hash()
        with self.server.connection() as c:
            if not token or not c.execute('SELECT 1 FROM admin_sessions WHERE hash=? AND expires>?',(token,int(time.time()))).fetchone():
                raise Problem(401,'会话无效，请重新登录')

    def check_origin(self):
        if self.headers.get_all('Origin') != [self.server.admin_url]: raise Problem(403,'请通过管理台地址操作后台')

    def refuse_public_host(self) -> None:
        """Hide the admin from the public address when it has an address of its own."""
        asked = (self.headers.get('X-Forwarded-Host') or self.headers.get('Host') or '').split(',', 1)[0].strip().lower()
        public, admin = (urlsplit(url).netloc.lower() for url in (self.server.public_url, self.server.admin_url))
        if public == admin:
            return
        names = [host.split(':', 1)[0] for host in (asked, public, admin)]
        if asked == public or names[1] != names[2] and names[0] == names[1]:
            raise Problem(404, '页面或接口不存在')

    def session_hash(self):
        c=SimpleCookie()
        try: c.load(self.headers.get('Cookie',''))
        except CookieError: return None
        v=c.get('hop_admin')
        return digest(v.value) if v and TOKEN_RE.fullmatch(v.value) else None

    def session_cookie(self, token='', age=0):
        secure='; Secure' if self.server.admin_url.startswith('https://') else ''
        return f'hop_admin={token}; Path=/api/admin/; Max-Age={age}; HttpOnly; SameSite=Strict{secure}'
