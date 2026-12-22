"""Who may use the MCP address: tokens, sign-in limits and sessions."""
from __future__ import annotations

import hashlib
import math
import re
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from typing import Any


MCP_TOKEN_RE = re.compile(r'pmcp_[A-Za-z0-9_-]{43}\Z')
DUMMY_MCP_TOKEN_HASH = hashlib.sha256(b'pmcp_dummy_timing_guard_constant_compare').hexdigest()
MAX_MCP_TOKENS = 32
MAX_MCP_SESSIONS = 512
MCP_SESSION_TTL_SEC = 86400.0
MCP_RATE_WINDOW_SEC = 300.0
MCP_RATE_IP_MAX = 15
MCP_RATE_GLOBAL_MAX = 60
MCP_ALERT_IP_ATTEMPTS = 8
MCP_ALERT_GLOBAL_ATTEMPTS = 25
MCP_ALERT_COOLDOWN_SEC = 900.0
MCP_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS mcp_tokens(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  token_prefix TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  scope TEXT NOT NULL DEFAULT 'read' CHECK(scope IN ('read','write')),
  allow_ssh INTEGER NOT NULL DEFAULT 0 CHECK(allow_ssh IN (0,1)),
  enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  last_used_at INTEGER,
  last_used_ip TEXT NOT NULL DEFAULT '',
  last_tool TEXT NOT NULL DEFAULT '',
  call_count INTEGER NOT NULL DEFAULT 0
)
"""
MCP_INDEX_SQL = 'CREATE INDEX IF NOT EXISTS mcp_tokens_enabled_idx ON mcp_tokens(enabled)'


def ensure_mcp_schema(c: sqlite3.Connection) -> None:
    """Create mcp_tokens table and supporting index inside caller's transaction."""
    c.execute(MCP_TABLE_SQL)
    c.execute(MCP_INDEX_SQL)


class McpAuthRateLimiter:
    """Independent sliding-window brute-force limiter for MCP Bearer token checks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ip_failures: dict[str, list[float]] = {}
        self._global_failures: list[float] = []
        self._last_alert_at: float = 0.0

    def check(self, ip: str) -> tuple[bool, int, str]:
        """Return (allowed, retry_after_sec, reason) before verifying a token."""
        now_m = time.monotonic()
        with self._lock:
            hist = [ts for ts in self._ip_failures.get(ip, ()) if now_m - ts < MCP_RATE_WINDOW_SEC]
            if hist:
                self._ip_failures[ip] = hist
            else:
                self._ip_failures.pop(ip, None)
            if len(hist) >= MCP_RATE_IP_MAX:
                wait_sec = max(1, int(math.ceil(MCP_RATE_WINDOW_SEC - (now_m - hist[0]))))
                return False, wait_sec, f'MCP 鉴权失败次数过多，请 {wait_sec} 秒后再试'

            g_hist = [ts for ts in self._global_failures if now_m - ts < MCP_RATE_WINDOW_SEC]
            self._global_failures = g_hist
            if len(g_hist) >= MCP_RATE_GLOBAL_MAX:
                wait_sec = max(1, int(min(60.0, math.ceil(MCP_RATE_WINDOW_SEC - (now_m - g_hist[0])))))
                return False, wait_sec, f'MCP 全局防爆破保护已触发，请 {wait_sec} 秒后再试'
        return True, 0, ''

    def record_failure(self, ip: str) -> tuple[int, int, bool]:
        """Record one failed Bearer authentication and return (ip_cnt, global_cnt, should_alert)."""
        now_m = time.monotonic()
        should_alert = False
        with self._lock:
            hist = [ts for ts in self._ip_failures.get(ip, ()) if now_m - ts < MCP_RATE_WINDOW_SEC]
            hist.append(now_m)
            self._ip_failures[ip] = hist
            ip_cnt = len(hist)
            if len(self._ip_failures) > 512:
                stale = [
                    k for k, v in self._ip_failures.items()
                    if not v or (now_m - v[-1]) >= MCP_RATE_WINDOW_SEC
                ]
                for k in stale:
                    self._ip_failures.pop(k, None)

            g_hist = [ts for ts in self._global_failures if now_m - ts < MCP_RATE_WINDOW_SEC]
            g_hist.append(now_m)
            self._global_failures = g_hist
            g_cnt = len(g_hist)

            if (ip_cnt >= MCP_ALERT_IP_ATTEMPTS or g_cnt >= MCP_ALERT_GLOBAL_ATTEMPTS) and (
                self._last_alert_at == 0.0 or (now_m - self._last_alert_at) >= MCP_ALERT_COOLDOWN_SEC
            ):
                self._last_alert_at = now_m
                should_alert = True
        return ip_cnt, g_cnt, should_alert

    def clear_ip(self, ip: str) -> None:
        """Reset failure history for ip after a valid active token authentication."""
        with self._lock:
            self._ip_failures.pop(ip, None)


class McpSessionStore:
    """Bounded LRU session registry binding Mcp-Session-Id to mcp_tokens.id."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def create(self, token_id: int, protocol_version: str) -> str:
        """Issue a fresh session ID bound to token_id."""
        sid = secrets.token_urlsafe(24)
        now_m = time.monotonic()
        with self._lock:
            self._prune_locked(now_m)
            while len(self._sessions) >= MAX_MCP_SESSIONS:
                self._sessions.popitem(last=False)
            self._sessions[sid] = {
                'token_id': int(token_id),
                'protocol_version': protocol_version,
                'created_mono': now_m,
                'seen_mono': now_m,
            }
        return sid

    def get(self, sid: str) -> dict[str, Any] | None:
        """Lookup an active session and refresh its LRU recency."""
        if not sid or len(sid) > 128:
            return None
        now_m = time.monotonic()
        with self._lock:
            entry = self._sessions.get(sid)
            if entry is None:
                return None
            if (now_m - float(entry['seen_mono'])) >= MCP_SESSION_TTL_SEC:
                self._sessions.pop(sid, None)
                return None
            entry['seen_mono'] = now_m
            self._sessions.move_to_end(sid)
            return dict(entry)

    def delete(self, sid: str) -> None:
        """Remove a specific session ID."""
        if not sid:
            return
        with self._lock:
            self._sessions.pop(sid, None)

    def evict_for_token(self, token_id: int) -> int:
        """Evict all active sessions belonging to token_id upon disable/revoke."""
        tid = int(token_id)
        with self._lock:
            victims = [sid for sid, meta in self._sessions.items() if meta.get('token_id') == tid]
            for sid in victims:
                self._sessions.pop(sid, None)
            return len(victims)

    def _prune_locked(self, now_m: float) -> None:
        stale = [
            sid for sid, meta in self._sessions.items()
            if (now_m - float(meta['seen_mono'])) >= MCP_SESSION_TTL_SEC
        ]
        for sid in stale:
            self._sessions.pop(sid, None)


def clean_token_name(raw: object) -> str:
    if not isinstance(raw, str):
        raise ValueError('密钥名称格式错误')
    cleaned = ''.join(ch for ch in raw.strip() if ord(ch) >= 32)
    if not (1 <= len(cleaned) <= 64):
        raise ValueError('密钥名称长度须为 1–64 个字符')
    return cleaned


def index_block_list(entries: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    """Index query_block_summaries per-node list by 'ipv4' / 'ipv6'."""
    out: dict[str, dict[str, Any]] = {}
    for item in entries or ():
        if not isinstance(item, dict):
            continue
        fam_num = item.get('family')
        if fam_num == 4:
            out['ipv4'] = item
        elif fam_num == 6:
            out['ipv6'] = item
    return out


def serialize_token_row(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    return {
        'id': int(r['id']),
        'name': str(r['name']),
        'token_prefix': str(r['token_prefix']),
        'scope': str(r['scope']),
        'allow_ssh': bool(r['allow_ssh']),
        'enabled': bool(r['enabled']),
        'created_at': int(r['created_at']),
        'updated_at': int(r['updated_at']),
        'last_used_at': int(r['last_used_at']) if r['last_used_at'] is not None else None,
        'last_used_ip': str(r['last_used_ip'] or ''),
        'last_tool': str(r['last_tool'] or ''),
        'call_count': int(r['call_count'] or 0),
    }
