"""Where a request really comes from when a reverse proxy sits in front of Hop."""
from __future__ import annotations

import ipaddress
from http.server import BaseHTTPRequestHandler


def client_ip(handler: BaseHTTPRequestHandler) -> str:
    """The visitor's address: what the proxy reports when the request came through one.

    In a container the proxy on the host arrives from the container network's
    gateway, so a private peer counts as a proxy just like a loopback one.
    """
    peer = handler.client_address[0] if handler.client_address else ''
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return peer or 'unknown'
    if address.is_loopback or address.is_private:
        for header in ('X-Real-IP', 'X-Forwarded-For'):
            value = (handler.headers.get(header) or '').split(',', 1)[0].strip()
            try:
                return str(ipaddress.ip_address(value))
            except ValueError:
                continue
    return peer
