"""The operation log."""
from __future__ import annotations

import sqlite3
import time


_NON_NODE_AUDIT_ACTIONS = frozenset({
    'target_create', 'target_edit', 'target_delete',
    'cn_latency_display_save', 'intl_latency_config_save', 'node_tests_save',
    'mcp_token_create', 'mcp_token_update', 'mcp_token_revoke', 'mcp_auth_failed',
})


def audit(
    c: sqlite3.Connection,
    action: str,
    node: int | None = None,
    *,
    target_name: str = '',
    detail: str = '',
) -> None:
    """Record an administrative or lifecycle event with snapshot target name and sanitized summary."""
    tname = (target_name or '').strip()[:120]
    det = (detail or '').strip()[:240]
    if node is not None and not tname and action not in _NON_NODE_AUDIT_ACTIONS:
        nrow = c.execute('SELECT name FROM nodes WHERE id=?', (node,)).fetchone()
        if nrow and nrow[0]:
            tname = str(nrow[0]).strip()[:120]
    i = c.execute(
        'INSERT INTO audit_events(at,action,node_id,target_name,detail) VALUES(?,?,?,?,?)',
        (int(time.time()), action, node, tname, det),
    ).lastrowid
    c.execute('DELETE FROM audit_events WHERE id<=?', (i - 2000,))
