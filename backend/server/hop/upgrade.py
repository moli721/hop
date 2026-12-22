"""Carry a Hop 1.x database over to the names 2.0 uses."""
import sqlite3

# old table -> new table, {old column: new column}
RENAMED_TABLES = {
    'flux_node_links': ('forwarder_node_links', {'pulse_node_id': 'monitor_node_id', 'flux_node_id': 'forwarder_node_id'}),
    'flux_manual_unlinks': ('forwarder_manual_unlinks', {'pulse_node_id': 'monitor_node_id', 'flux_node_id': 'forwarder_node_id'}),
    'flux_pending_tickets': ('forwarder_pending_tickets', {'flux_token': 'forwarder_token', 'pulse_node_id': 'monitor_node_id'}),
    'flux_ssh_deployments': ('forwarder_ssh_deployments', {'pulse_node_id': 'monitor_node_id', 'flux_node_id': 'forwarder_node_id'}),
    'singbox_user_profiles': ('singbox_user_profiles', {'flux_user_id': 'forwarder_user_id'}),
}


def rename_v1_tables(conn: sqlite3.Connection) -> None:
    """Rename in place, inside the caller's transaction and before any table is created."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for old, (new, columns) in RENAMED_TABLES.items():
        if old not in tables:
            continue
        if old != new:
            conn.execute(f'ALTER TABLE {old} RENAME TO {new}')
        present = {row[1] for row in conn.execute(f'PRAGMA table_info({new})')}
        for before, after in columns.items():
            if before in present:
                conn.execute(f'ALTER TABLE {new} RENAME COLUMN {before} TO {after}')
    if 'mcp_tokens' in tables:
        conn.execute("UPDATE mcp_tokens SET last_tool = 'hop_' || replace(substr(last_tool, 7), 'flux_', 'forwarder_') "
                     "WHERE last_tool LIKE 'pulse\\_%' ESCAPE '\\'")
