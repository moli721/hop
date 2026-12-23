"""Removes everything Hop recorded about a machine."""
from __future__ import annotations

import sqlite3

from hop.checks.route_settings import load_route_config, save_route_config
from hop.monitoring.latency_rollup import enqueue_latency_purge
from hop.monitoring.latency_settings import load_cn_latency_display, save_cn_latency_display
from hop.nodes.overview import prune_overview_latency_for_target

NODE_TABLES = (
    'heartbeats', 'telemetry_history', 'node_traffic_daily', 'node_reports',
    'route_traces', 'route_changes', 'speed_samples', 'benchmark_samples',
    'scheduled_tasks', 'block_checks', 'target_nodes',
)
# In the order their references allow. The engine has cleaned the machine by now; these are what it left.
FORWARDING_TABLES = (
    'enroll_tokens', 'subscription_members', 'singbox_users', 'forwarding_metrics', 'forwarding_agents',
)


def delete_node_records(c: sqlite3.Connection, node_id: int) -> None:
    """Delete a machine inside the caller's transaction; its latency samples are only queued for deletion."""
    for table in NODE_TABLES:
        c.execute(f'DELETE FROM {table} WHERE node_id=?', (node_id,))
    for table in FORWARDING_TABLES:
        c.execute(f'DELETE FROM {table} WHERE node_id=?', (node_id,))
    c.execute('DELETE FROM forwarding_nodes WHERE id=?', (node_id,))
    enqueue_latency_purge(c, 'node', node_id)
    c.execute(
        'DELETE FROM alert_states WHERE state_key IN (?,?,?,?) OR state_key LIKE ?',
        (f'node_online:{node_id}', f'expiry:{node_id}', f'route:{node_id}', f'traffic:{node_id}', f'block:{node_id}:%'),
    )
    # Other machines may have been measuring latency to this one.
    peers = c.execute('SELECT id FROM observation_targets WHERE peer_node_id=?', (node_id,)).fetchall()
    for target_id in [int(row[0]) for row in peers]:
        enqueue_latency_purge(c, 'target', target_id)
        c.execute('DELETE FROM route_traces WHERE target_id=?', (target_id,))
        c.execute('DELETE FROM route_changes WHERE target_id=?', (target_id,))
        c.execute('DELETE FROM observation_targets WHERE id=?', (target_id,))
        prune_overview_latency_for_target(c, target_id, keep_node_ids=set())
    c.execute('DELETE FROM nodes WHERE id=?', (node_id,))
    for load, save in ((load_cn_latency_display, save_cn_latency_display), (load_route_config, save_route_config)):
        settings = load(c)
        if node_id in settings['node_ids']:
            settings['node_ids'] = [x for x in settings['node_ids'] if x != node_id]
            save(c, settings)
