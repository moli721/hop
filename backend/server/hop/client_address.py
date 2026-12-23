"""Where a request really comes from when a reverse proxy sits in front of Hop."""
from __future__ import annotations

import ipaddress
from http.server import BaseHTTPRequestHandler

_NEAR = tuple(ipaddress.ip_network(net) for net in (
    '127.0.0.0/8', '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16', '::1/128', 'fc00::/7', 'fe80::/10',
))


def client_ip(handler: BaseHTTPRequestHandler) -> str:
    """The visitor's address: what the proxy reports when the request came through one.

    In a container the proxy on the host arrives from the container network's
    gateway, so a private peer counts as a proxy just like a loopback one.
    """
    peer = handler.client_address[0] if handler.client_address else ''
    address = _address(peer)
    if address is None:
        return peer or 'unknown'
    if not _near(address):
        return peer
    real = _address(handler.headers.get('X-Real-IP', ''))
    if real:
        return str(real)
    # Every proxy adds the address it saw at the end; what comes before the last
    # outside address was sent by the visitor and may be made up.
    passed = [_address(part) for part in ','.join(handler.headers.get_all('X-Forwarded-For', [])).split(',')]
    known = [part for part in reversed(passed) if part]
    return str(next((part for part in known if not _near(part)), known[0] if known else peer))


def _address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(text.strip())
    except ValueError:
        return None


def _near(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any(address in net for net in _NEAR)
