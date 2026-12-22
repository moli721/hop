"""Opens the database and brings an older one up to date."""
from __future__ import annotations

import json
import sqlite3

from hop.catalogs.speed import SPEED_CONFIG_SETTING_KEY
from hop.checks.route_settings import load_route_config, save_route_config
from hop.forwarding.bridge import ensure_forwarder_bridge_schema
from hop.forwarding.singbox import ensure_singbox_profile_schema
from hop.mcp.server import ensure_mcp_schema
from hop.monitoring.latency_rollup import ensure_rollup_schema
from hop.monitoring.traffic_ledger import TRAFFIC_LEDGER_SCHEMA, ensure_traffic_columns_and_backfill
from hop.nodes.fields import auto_group_from_geo
from hop.schema import ADMIN_SCHEMA, SCHEMA, ensure_audit_columns
from hop.upgrade import rename_v1_tables


def prepare_database(c: sqlite3.Connection) -> None:
    """Create the tables, bring an older database up to date, and leave a transaction open."""
    c.execute('PRAGMA journal_mode=WAL')
    c.executescript(SCHEMA+ADMIN_SCHEMA+TRAFFIC_LEDGER_SCHEMA)
    c.execute('BEGIN IMMEDIATE')
    rename_v1_tables(c)
    ensure_forwarder_bridge_schema(c)
    ensure_mcp_schema(c)
    ensure_audit_columns(c)
    sess_cols={r['name'] for r in c.execute('PRAGMA table_info(admin_sessions)')}
    if 'created_at' not in sess_cols: c.execute('ALTER TABLE admin_sessions ADD COLUMN created_at INTEGER NOT NULL DEFAULT 0')
    if 'ip' not in sess_cols: c.execute("ALTER TABLE admin_sessions ADD COLUMN ip TEXT NOT NULL DEFAULT ''")
    if 'user_agent' not in sess_cols: c.execute("ALTER TABLE admin_sessions ADD COLUMN user_agent TEXT NOT NULL DEFAULT ''")
    columns={r['name'] for r in c.execute('PRAGMA table_info(nodes)')}
    if 'group_name' not in columns: c.execute("ALTER TABLE nodes ADD COLUMN group_name TEXT NOT NULL DEFAULT ''")
    if 'group_manual' not in columns:
        c.execute('ALTER TABLE nodes ADD COLUMN group_manual INTEGER NOT NULL DEFAULT 0')
        c.execute("UPDATE nodes SET group_manual=1 WHERE group_name!=''")
    if 'auto_publish' not in columns:
        c.execute('ALTER TABLE nodes ADD COLUMN auto_publish INTEGER NOT NULL DEFAULT 0')
    if 'expires_at' not in columns:
        c.execute("ALTER TABLE nodes ADD COLUMN expires_at TEXT NOT NULL DEFAULT ''")
    if 'auto_renew' not in columns:
        c.execute('ALTER TABLE nodes ADD COLUMN auto_renew INTEGER NOT NULL DEFAULT 0')
    if 'renew_cycle' not in columns:
        c.execute("ALTER TABLE nodes ADD COLUMN renew_cycle TEXT NOT NULL DEFAULT ''")
    if 'last_auto_renew_at' not in columns:
        c.execute('ALTER TABLE nodes ADD COLUMN last_auto_renew_at INTEGER')
    if 'sort_order' not in columns:
        c.execute('ALTER TABLE nodes ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0')
    if 'hardware_json' not in columns: c.execute('ALTER TABLE nodes ADD COLUMN hardware_json TEXT')
    if 'geo_json' not in columns: c.execute('ALTER TABLE nodes ADD COLUMN geo_json TEXT')
    if 'overview_latency_json' not in columns: c.execute('ALTER TABLE nodes ADD COLUMN overview_latency_json TEXT')
    for name, kind in (('metrics_json','TEXT'),('metrics_at','INTEGER'),('management_probe_json','TEXT'),('management_probe_at','INTEGER'),('public_ipv4','TEXT'),('public_ipv6','TEXT'),('public_ip_at','INTEGER')):
        if name not in columns: c.execute(f'ALTER TABLE nodes ADD COLUMN {name} {kind}')
    qe_cols={r['name'] for r in c.execute('PRAGMA table_info(quick_enrollments)')}
    st_cols={r['name'] for r in c.execute('PRAGMA table_info(scheduled_tasks)')}
    if 'options_json' not in st_cols:
        c.execute('ALTER TABLE scheduled_tasks ADD COLUMN options_json TEXT')
    if 'auto_publish' not in qe_cols:
        c.execute('ALTER TABLE quick_enrollments ADD COLUMN auto_publish INTEGER NOT NULL DEFAULT 1')
    if 'preset_json' not in qe_cols:
        c.execute('ALTER TABLE quick_enrollments ADD COLUMN preset_json TEXT')
    for r in c.execute("SELECT id,geo_json,location FROM nodes WHERE group_name='' AND group_manual=0 AND geo_json IS NOT NULL").fetchall():
        try:
            auto_grp=auto_group_from_geo(json.loads(r['geo_json']), r['location'])
        except Exception:
            auto_grp=''
        if auto_grp:
            c.execute('UPDATE nodes SET group_name=? WHERE id=?',(auto_grp,r['id']))
    rt_cols={r['name'] for r in c.execute('PRAGMA table_info(route_traces)')}
    lat_cols={r['name'] for r in c.execute('PRAGMA table_info(latency_samples)')}
    ot_cols={r['name'] for r in c.execute('PRAGMA table_info(observation_targets)')}
    if 'protocol' not in ot_cols: c.execute("ALTER TABLE observation_targets ADD COLUMN protocol TEXT NOT NULL DEFAULT 'tcp'")
    if 'interval_sec' not in ot_cols: c.execute('ALTER TABLE observation_targets ADD COLUMN interval_sec INTEGER NOT NULL DEFAULT 60')
    if 'sort_order' not in ot_cols: c.execute('ALTER TABLE observation_targets ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0')
    if 'sent' not in lat_cols: c.execute('ALTER TABLE latency_samples ADD COLUMN sent INTEGER NOT NULL DEFAULT 1')
    if 'lost' not in lat_cols:
        c.execute('ALTER TABLE latency_samples ADD COLUMN lost INTEGER NOT NULL DEFAULT 0')
        c.execute("UPDATE latency_samples SET lost=sent WHERE status='failed'")
    if 'direction' not in rt_cols:
        c.execute('''CREATE TABLE route_traces_v2(node_id INTEGER NOT NULL, target_id INTEGER NOT NULL,
         direction TEXT NOT NULL DEFAULT 'return', protocol TEXT NOT NULL, family TEXT NOT NULL,
         measured_at INTEGER NOT NULL, route_label TEXT NOT NULL DEFAULT '', hops_json TEXT NOT NULL,
         PRIMARY KEY(node_id,target_id,direction,protocol,family))''')
        c.execute("INSERT INTO route_traces_v2(node_id,target_id,direction,protocol,family,measured_at,route_label,hops_json) SELECT node_id,target_id,'return',protocol,family,measured_at,route_label,hops_json FROM route_traces")
        c.execute('DROP TABLE route_traces')
        c.execute('ALTER TABLE route_traces_v2 RENAME TO route_traces')
    c.execute("UPDATE observation_targets SET trace_enabled=1 WHERE category='cn' AND trace_enabled=0 AND host LIKE '%.ip.zstaticcdn.com'")
    ensure_rollup_schema(c)
    ensure_traffic_columns_and_backfill(c)
    ensure_singbox_profile_schema(c)
    if not c.execute("SELECT 1 FROM app_settings WHERE key='migrated_24h_speed_route_v1'").fetchone():
        for skey in (SPEED_CONFIG_SETTING_KEY, 'route_config'):
            srow = c.execute('SELECT value FROM app_settings WHERE key=?', (skey,)).fetchone()
            if srow:
                try:
                    sc_obj = json.loads(srow['value'])
                except ValueError:
                    sc_obj = None
                if isinstance(sc_obj, dict) and sc_obj.get('interval') == 21600:
                    sc_obj['interval'] = 86400
                    c.execute(
                        'UPDATE app_settings SET value=? WHERE key=?',
                        (json.dumps(sc_obj, ensure_ascii=False, separators=(',', ':')), skey),
                    )
        c.execute(
            "INSERT INTO app_settings(key,value) VALUES('migrated_24h_speed_route_v1','1') "
            'ON CONFLICT(key) DO UPDATE SET value=excluded.value'
        )
    if not c.execute("SELECT 1 FROM app_settings WHERE key='migrated_route_nodes_v1'").fetchone():
        existing_node_rows = c.execute('SELECT id, tests_config_json FROM nodes ORDER BY id').fetchall()
        if existing_node_rows:
            rc_raw_row = c.execute("SELECT value FROM app_settings WHERE key='route_config'").fetchone()
            has_saved_nids = False
            if rc_raw_row:
                try:
                    rc_raw_obj = json.loads(rc_raw_row['value'])
                    has_saved_nids = isinstance(rc_raw_obj, dict) and isinstance(rc_raw_obj.get('node_ids'), list)
                except ValueError:
                    has_saved_nids = False
            if not has_saved_nids:
                rc_cur = load_route_config(c)
                migrated_nids: list[int] = []
                for nrow in existing_node_rows:
                    raw_tc = nrow['tests_config_json']
                    route_was_on = True
                    if raw_tc:
                        try:
                            tc_obj = json.loads(raw_tc)
                            if isinstance(tc_obj, dict) and tc_obj.get('route') is False:
                                route_was_on = False
                        except ValueError:
                            pass
                    if route_was_on:
                        migrated_nids.append(int(nrow['id']))
                rc_cur['node_ids'] = migrated_nids
                save_route_config(c, rc_cur)
        c.execute(
            "INSERT INTO app_settings(key,value) VALUES('migrated_route_nodes_v1','1') "
            'ON CONFLICT(key) DO UPDATE SET value=excluded.value'
        )
    c.execute('INSERT OR IGNORE INTO node_id_counter SELECT 1, max(COALESCE((SELECT max(id) FROM nodes),0),COALESCE((SELECT max(node_id) FROM audit_events),0))')
    c.execute("INSERT OR IGNORE INTO target_id_counter SELECT 1, max(COALESCE((SELECT max(id) FROM observation_targets),0),COALESCE((SELECT max(entity_id) FROM latency_purge_queue WHERE kind='target'),0))")
