"""Who may use the MCP address: keys, limits on wrong keys, and sessions."""
from __future__ import annotations

import re
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from typing import Any

from hop.failure_limit import FailureLimit

MCP_TOKEN_RE = re.compile(r'pmcp_[A-Za-z0-9_-]{43}\Z')
MAX_MCP_SESSIONS = 512
MCP_SESSION_TTL_SEC = 86400.0
MCP_RATE_IP_MAX = 15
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


class McpKeyLimit(FailureLimit):
    ip_max = MCP_RATE_IP_MAX
    total_max = 60
    alert_ip = 8
    alert_total = 25
    ip_refusal = 'MCP 鉴权失败次数过多，请 {} 秒后再试'
    total_refusal = 'MCP 全局防爆破保护已触发，请 {} 秒后再试'
    action = 'mcp_auth_failed'
    failure = '鉴权失败'
    event = 'mcp_auth_bruteforce'
    title = '⚠️ MCP 接口连续鉴权失败告警'
    advice = '系统已自动启用 MCP 独立防爆破限流保护。若非本人配置调试，请检查管理台「个人中心 → MCP 接入」密钥状态。'


class McpSessionStore:
    """Which key opened which Mcp-Session-Id. The ones unused for longest go first."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: OrderedDict[str, tuple[int, float]] = OrderedDict()

    def create(self, token_id: int) -> str:
        sid = secrets.token_urlsafe(24)
        with self._lock:
            if len(self._sessions) >= MAX_MCP_SESSIONS:
                self._sessions.popitem(last=False)
            self._sessions[sid] = (token_id, time.monotonic())
        return sid

    def get(self, sid: str) -> int | None:
        """The key a session belongs to; asking keeps the session alive."""
        now = time.monotonic()
        with self._lock:
            token_id, seen = self._sessions.pop(sid, (None, now))
            if token_id is None or now - seen >= MCP_SESSION_TTL_SEC:
                return None
            self._sessions[sid] = (token_id, now)
            return token_id

    def delete(self, sid: str) -> None:
        with self._lock:
            self._sessions.pop(sid, None)

    def evict_for_token(self, token_id: int) -> None:
        with self._lock:
            for sid in [sid for sid, (owner, _) in self._sessions.items() if owner == token_id]:
                del self._sessions[sid]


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
