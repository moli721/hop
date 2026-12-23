"""Who may use the MCP address: keys, limits on wrong keys, and sessions."""
from __future__ import annotations

import re
import secrets
import threading
import time
from collections import OrderedDict

from hop.failure_limit import FailureLimit

MCP_TOKEN_RE = re.compile(r'pmcp_[A-Za-z0-9_-]{43}\Z')
MAX_MCP_SESSIONS = 512
MCP_SESSION_TTL_SEC = 86400.0
MCP_RATE_IP_MAX = 15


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
