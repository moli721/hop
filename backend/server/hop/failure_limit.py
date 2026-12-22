"""Stops whoever keeps guessing a password or a key."""
from __future__ import annotations

import math
import sqlite3
import threading
import time
from typing import Any, Callable

from hop.audit import audit

WINDOW_SEC = 300
ALERT_COOLDOWN_SEC = 900
MAX_TOTAL_WAIT_SEC = 60


class FailureLimit:
    """Counts failures of the last five minutes, per address and for everyone together."""

    ip_max: int
    total_max: int
    alert_ip: int
    alert_total: int
    ip_refusal: str
    total_refusal: str
    action: str
    failure: str
    event: str
    title: str
    advice: str
    whole_seconds: Callable[[float], int] = staticmethod(math.ceil)

    def __init__(self, server: Any) -> None:
        self.server = server
        self._lock = threading.Lock()
        self._by_ip: dict[str, list[float]] = {}
        self._total: list[float] = []
        self._alerted_at: float | None = None

    def refusal(self, ip: str) -> tuple[int, str] | None:
        """How many seconds to wait, and the text that says so."""
        now = time.monotonic()
        with self._lock:
            mine, total = _recent(self._by_ip.get(ip, ()), now), _recent(self._total, now)
        if len(mine) >= self.ip_max:
            wait = max(1, self.whole_seconds(WINDOW_SEC - (now - mine[0])))
            return wait, self.ip_refusal.format(wait)
        if len(total) >= self.total_max:
            wait = max(1, min(MAX_TOTAL_WAIT_SEC, self.whole_seconds(WINDOW_SEC - (now - total[0]))))
            return wait, self.total_refusal.format(wait)
        return None

    def record(self, ip: str, *, target_name: str, who: tuple[str, ...] = ()) -> None:
        """Count one failure; log some of them and warn when they keep coming."""
        now = time.monotonic()
        with self._lock:
            self._by_ip = {key: times for key, old in self._by_ip.items() if (times := _recent(old, now))}
            mine = self._by_ip.setdefault(ip, [])
            mine.append(now)
            self._total = [*_recent(self._total, now), now]
            count, total = len(mine), len(self._total)
            alert = (count >= self.alert_ip or total >= self.alert_total) and (
                self._alerted_at is None or now - self._alerted_at >= ALERT_COOLDOWN_SEC)
            if alert:
                self._alerted_at = now
        if count in (1, 5, self.ip_max):
            try:
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    audit(c, self.action, target_name=target_name,
                          detail=f'来源 IP {ip} · 近 5 分钟{self.failure} {count} 次')
            except sqlite3.Error:
                pass
        if alert:
            self.server.alert_dispatcher.enqueue(
                event_type=self.event,
                rule_key='',
                node_id=None,
                node_name='',
                title=self.title,
                lines=[
                    f'来源地址：{ip}',
                    *who,
                    f'失败统计：该 IP 近 5 分钟连续失败 {count} 次（全局累计 {total} 次）',
                    self.advice,
                ],
                extra={'ip': ip, 'ip_failures': count, 'global_failures': total},
            )

    def clear_ip(self, ip: str) -> None:
        with self._lock:
            self._by_ip.pop(ip, None)


def _recent(times: Any, now: float) -> list[float]:
    return [at for at in times if now - at < WINDOW_SEC]
