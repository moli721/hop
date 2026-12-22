"""Reads a request body, whether its length is announced or it comes in chunks."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler


def read_request_body(handler: BaseHTTPRequestHandler, limit: int) -> bytes:
    """Raise OverflowError past `limit` bytes and ValueError when the length makes no sense."""
    headers, source = handler.headers, handler.rfile
    coding = headers.get('Transfer-Encoding', '').strip().lower()
    if not coding:
        lengths = headers.get_all('Content-Length', ['0'])
        if len(lengths) != 1 or not lengths[0].strip().isdecimal():
            raise ValueError('bad length')
        size = int(lengths[0])
        if size > limit:
            raise OverflowError
        return _read_exactly(source, size)
    if coding != 'chunked':
        raise ValueError('unknown transfer encoding')
    body = bytearray()
    while size := int(source.readline(4096).split(b';', 1)[0].strip(), 16):
        if size < 0:
            raise ValueError('bad chunk size')
        if len(body) + size > limit:
            raise OverflowError
        body += _read_exactly(source, size)
        if source.readline(2) not in (b'\r\n', b'\n'):
            raise ValueError('chunk longer than announced')
    while source.readline(4096) not in (b'', b'\r\n', b'\n'):
        pass
    return bytes(body)


def _read_exactly(source, size: int) -> bytes:
    data = source.read(size)
    if len(data) != size:
        raise ValueError('body shorter than announced')
    return data
