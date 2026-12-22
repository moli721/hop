"""What every API request can do: read the body, know the caller, answer."""
from __future__ import annotations

import gzip
import hashlib
import hmac
import ipaddress
import json
import re
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import TYPE_CHECKING, cast

from hop.accounts import TOKEN_RE, digest
from hop.errors import Problem

if TYPE_CHECKING:
    from hop.server import HopServer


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
    server_version = 'Hop/2'

    @property
    def app(self) -> HopServer:
        """Return the application server behind the standard library request handler."""
        return cast('HopServer', self.server)

    def log_message(self, format, *args):
        # No URLs, request headers, bodies or credentials in application logs.
        pass

    def send_blob(self, code, body, kind, cookie=None, cache='no-store', *, precompressed_gzip=None, etag=None, allow_same_origin_frame=False):
        sec_csp = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        if allow_same_origin_frame:
            sec_csp += "; frame-src 'self';"
        cookies = [cookie] if isinstance(cookie, str) else cookie or ()
        if code == 200 and etag and self.command in ('GET', 'HEAD') and _etag_matches(etag, self.headers.get('If-None-Match')):
            self.send_response(304)
            for k, v in {
                'ETag': etag,
                'Cache-Control': cache,
                'Vary': 'Accept-Encoding',
                'X-Content-Type-Options': 'nosniff',
                'Referrer-Policy': 'no-referrer',
                'Content-Security-Policy': sec_csp,
            }.items():
                self.send_header(k, v)
            for item in cookies:
                self.send_header('Set-Cookie', item)
            self.end_headers()
            return
        encoding=None
        if len(body)>1400 and kind.startswith('application/json') and 'gzip' in (self.headers.get('Accept-Encoding') or '').lower():
            # Large observation payloads (1-minute latency, routes) compress ~8-10x;
            # without this slow cross-border links truncated multi-MB JSON mid-stream.
            body=precompressed_gzip if precompressed_gzip is not None else gzip.compress(body,compresslevel=5)
            encoding='gzip'
        self.send_response(code)
        for k,v in {'Content-Type':kind,'Content-Length':str(len(body)),'Cache-Control':cache,'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer','Content-Security-Policy':sec_csp}.items():
            self.send_header(k,v)
        if etag:
            self.send_header('ETag', etag)
        if encoding:
            self.send_header('Content-Encoding',encoding)
            self.send_header('Vary','Accept-Encoding')
        elif etag:
            self.send_header('Vary','Accept-Encoding')
        for item in cookies:
            self.send_header('Set-Cookie', item)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def reply(self, code, payload, cookie=None):
        self.send_blob(code,json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode(), 'application/json; charset=utf-8',cookie)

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
        with file_path.open('rb') as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)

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
        """Determine client IP, trusting reverse-proxy headers only from loopback."""
        peer = self.client_address[0] if self.client_address else ''
        try:
            is_loop = ipaddress.ip_address(peer).is_loopback
        except ValueError:
            is_loop = peer in ('127.0.0.1', '::1')
        if is_loop:
            for hdr in ('X-Real-IP', 'X-Forwarded-For'):
                raw = (self.headers.get(hdr) or '').split(',')[0].strip()
                if raw:
                    try:
                        ipaddress.ip_address(raw)
                        return raw
                    except ValueError:
                        pass
        return peer or 'unknown'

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

    def session_hash(self):
        c=SimpleCookie()
        try: c.load(self.headers.get('Cookie',''))
        except CookieError: return None
        v=c.get('hop_admin')
        return digest(v.value) if v and TOKEN_RE.fullmatch(v.value) else None

    def session_cookie(self, token='', age=0):
        secure='; Secure' if self.server.admin_url.startswith('https://') else ''
        return f'hop_admin={token}; Path=/api/admin/; Max-Age={age}; HttpOnly; SameSite=Strict{secure}'
