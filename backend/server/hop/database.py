"""Opens the database and brings an older one up to date."""
from __future__ import annotations

import sqlite3

from hop.catalogs.speed import SPEED_CONFIG_SETTING_KEY
from hop.checks.route_settings import load_route_config, save_route_config
from hop.forwarding.bridge import ensure_forwarder_bridge_schema
from hop.forwarding.singbox import ensure_singbox_profile_schema
from hop.mcp.access import ensure_mcp_schema
from hop.monitoring.latency_rollup import ensure_rollup_schema
from hop.monitoring.traffic_ledger import TRAFFIC_LEDGER_SCHEMA, backfill_from_telemetry_history
from hop.nodes.fields import auto_group_from_geo
from hop.schema import (
    ADMIN_SCHEMA, SCHEMA, add_columns, ensure_audit_columns, first_time, read_setting, stored_dict, write_setting,
)
from hop.upgrade import rename_v1_tables

FLAG = 'INTEGER NOT NULL DEFAULT 0'
LABEL = "TEXT NOT NULL DEFAULT ''"
# What later releases added to the tables of the first one.
ADDED_COLUMNS = {
    'admin_sessions': {'created_at': FLAG, 'ip': LABEL, 'user_agent': LABEL},
    'nodes': {
        'group_name': LABEL, 'group_manual': FLAG, 'auto_publish': FLAG,
        'expires_at': LABEL, 'auto_renew': FLAG, 'renew_cycle': LABEL, 'last_auto_renew_at': 'INTEGER',
        'sort_order': FLAG, 'hardware_json': 'TEXT', 'geo_json': 'TEXT', 'overview_latency_json': 'TEXT',
        'metrics_json': 'TEXT', 'metrics_at': 'INTEGER',
        'management_probe_json': 'TEXT', 'management_probe_at': 'INTEGER',
        'public_ipv4': 'TEXT', 'public_ipv6': 'TEXT', 'public_ip_at': 'INTEGER',
        'traffic_config_json': 'TEXT', 'tests_config_json': 'TEXT',
        'net_rx_cursor': 'INTEGER', 'net_tx_cursor': 'INTEGER', 'net_cursor_at': 'INTEGER',
    },
    'scheduled_tasks': {'options_json': 'TEXT'},
    'quick_enrollments': {'auto_publish': 'INTEGER NOT NULL DEFAULT 1', 'preset_json': 'TEXT'},
    'observation_targets': {
        'protocol': "TEXT NOT NULL DEFAULT 'tcp'", 'interval_sec': 'INTEGER NOT NULL DEFAULT 60', 'sort_order': FLAG,
    },
    'latency_samples': {'sent': 'INTEGER NOT NULL DEFAULT 1', 'lost': FLAG},
}


def prepare_database(c: sqlite3.Connection) -> None:
    """Create the tables, bring an older database up to date, and leave a transaction open."""
    c.execute('PRAGMA journal_mode=WAL')
    c.executescript(SCHEMA+ADMIN_SCHEMA+TRAFFIC_LEDGER_SCHEMA)
    c.execute('BEGIN IMMEDIATE')
    rename_v1_tables(c)
    ensure_forwarder_bridge_schema(c)
    ensure_mcp_schema(c)
    ensure_audit_columns(c)
    added = {table: add_columns(c, table, columns) for table, columns in ADDED_COLUMNS.items()}
    if 'group_manual' in added['nodes']:
        c.execute("UPDATE nodes SET group_manual=1 WHERE group_name!=''")
    if 'lost' in added['latency_samples']:
        c.execute("UPDATE latency_samples SET lost=sent WHERE status='failed'")
    ungrouped = "SELECT id,geo_json,location FROM nodes WHERE group_name='' AND group_manual=0 AND geo_json IS NOT NULL"
    for r in c.execute(ungrouped).fetchall():
        group = auto_group_from_geo(stored_dict(r['geo_json']), r['location'])
        if group:
            c.execute('UPDATE nodes SET group_name=? WHERE id=?', (group, r['id']))
    if 'direction' not in {r['name'] for r in c.execute('PRAGMA table_info(route_traces)')}:
        # The direction is part of the primary key, so the table has to be rebuilt.
        c.execute('''CREATE TABLE route_traces_v2(node_id INTEGER NOT NULL, target_id INTEGER NOT NULL,
         direction TEXT NOT NULL DEFAULT 'return', protocol TEXT NOT NULL, family TEXT NOT NULL,
         measured_at INTEGER NOT NULL, route_label TEXT NOT NULL DEFAULT '', hops_json TEXT NOT NULL,
         PRIMARY KEY(node_id,target_id,direction,protocol,family))''')
        columns = 'node_id,target_id,protocol,family,measured_at,route_label,hops_json'
        c.execute(f'INSERT INTO route_traces_v2({columns}) SELECT {columns} FROM route_traces')
        c.execute('DROP TABLE route_traces')
        c.execute('ALTER TABLE route_traces_v2 RENAME TO route_traces')
    c.execute("UPDATE observation_targets SET trace_enabled=1 WHERE category='cn' AND trace_enabled=0 AND host LIKE '%.ip.zstaticcdn.com'")
    ensure_rollup_schema(c)
    if first_time(c, 'traffic_daily_backfilled_v1'):
        backfill_from_telemetry_history(c)
    ensure_singbox_profile_schema(c)
    if first_time(c, 'migrated_24h_speed_route_v1'):
        for key in (SPEED_CONFIG_SETTING_KEY, 'route_config'):
            cfg = read_setting(c, key)
            if cfg.get('interval') == 21600:
                write_setting(c, key, {**cfg, 'interval': 86400})
    if first_time(c, 'migrated_route_nodes_v1'):
        # Route checks used to be switched per machine; keep them on where they were on.
        nodes = c.execute('SELECT id,tests_config_json FROM nodes ORDER BY id').fetchall()
        if nodes and not isinstance(read_setting(c, 'route_config').get('node_ids'), list):
            tested = [r['id'] for r in nodes if stored_dict(r['tests_config_json']).get('route') is not False]
            save_route_config(c, {**load_route_config(c), 'node_ids': tested})
    c.execute('INSERT OR IGNORE INTO node_id_counter SELECT 1, max(COALESCE((SELECT max(id) FROM nodes),0),COALESCE((SELECT max(node_id) FROM audit_events),0))')
    c.execute("INSERT OR IGNORE INTO target_id_counter SELECT 1, max(COALESCE((SELECT max(id) FROM observation_targets),0),COALESCE((SELECT max(entity_id) FROM latency_purge_queue WHERE kind='target'),0))")
