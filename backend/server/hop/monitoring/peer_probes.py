"""Limits and request format of machine-to-machine latency."""
from __future__ import annotations

import re
from urllib.parse import parse_qs

from hop.errors import Problem


PEER_PROBE_CACHE_SECONDS = 90
PEER_PROBE_FAIL_CACHE_SECONDS = 20
PEER_PROBE_FORCE_COOLDOWN = 10
PEER_PROBE_TIMEOUT_SECONDS = 22
PEER_PROBE_MAX_PAIRS = 8
PEER_PROBE_MAX_QUEUE_PER_NODE = 12
PEER_PROBE_MAX_QUEUE_GLOBAL = 40
PEER_PROBE_TCP_PORTS = (443, 80, 22)
PEER_PROBE_MIN_AGENT = (2, 6, 0)


def parse_probe_pairs_post(body: dict) -> tuple[list[tuple[int, int, str]], bool]:
    """Validate POST /api/network/probe request payload."""
    pairs_raw = body.get('pairs')
    if not isinstance(pairs_raw, list) or not pairs_raw or len(pairs_raw) > PEER_PROBE_MAX_PAIRS:
        raise Problem(400, f'pairs 需为 1–{PEER_PROBE_MAX_PAIRS} 条机器对')
    force = bool(body.get('force', False))
    seen = set()
    out: list[tuple[int, int, str]] = []
    for item in pairs_raw:
        if not isinstance(item, dict):
            raise Problem(400, 'pairs 项格式错误')
        src_id, dst_id = item.get('src_id'), item.get('dst_id')
        fam = item.get('family', 'ipv4')
        if type(src_id) is not int or type(dst_id) is not int or src_id < 1 or dst_id < 1:
            raise Problem(400, '节点 ID 无效')
        if fam not in ('ipv4', 'ipv6'):
            raise Problem(400, '地址族仅支持 ipv4 / ipv6')
        key = (src_id, dst_id, fam)
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out, force


def parse_probe_pairs_query(query: str) -> list[tuple[int, int, str]]:
    """Validate GET /api/network/probe?pairs=2-3-ipv4,3-4-ipv4 query string."""
    try:
        args = parse_qs(query, keep_blank_values=False, max_num_fields=8)
    except ValueError:
        raise Problem(400, '查询参数过多') from None
    raw = (args.get('pairs') or [''])[0]
    if not raw:
        raise Problem(400, '缺少 pairs 参数')
    tokens = [t.strip() for t in raw.split(',') if t.strip()]
    if not tokens or len(tokens) > PEER_PROBE_MAX_PAIRS:
        raise Problem(400, f'pairs 需为 1–{PEER_PROBE_MAX_PAIRS} 项')
    seen = set()
    out: list[tuple[int, int, str]] = []
    for tok in tokens:
        m = re.fullmatch(r'([1-9]\d{0,10})-([1-9]\d{0,10})-(ipv4|ipv6)', tok)
        if not m:
            raise Problem(400, 'pairs 项格式错误')
        key = (int(m.group(1)), int(m.group(2)), m.group(3))
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out
