"""Database tables and the counters that hand out ids."""
from __future__ import annotations

import json
import sqlite3


SCHEMA = '''CREATE TABLE IF NOT EXISTS nodes (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, provider TEXT NOT NULL, location TEXT NOT NULL,
 specs TEXT NOT NULL, price TEXT NOT NULL, published INTEGER NOT NULL DEFAULT 0,
 enroll_hash TEXT UNIQUE, enroll_expires INTEGER, agent_hash TEXT UNIQUE, last_seen INTEGER,
 hostname TEXT, os TEXT, agent_version TEXT, uptime_seconds INTEGER, ipv6_configured INTEGER
);'''
ADMIN_SCHEMA = '''
CREATE TABLE IF NOT EXISTS node_id_counter(id INTEGER PRIMARY KEY CHECK(id=1), last_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS quick_enrollments(hash TEXT PRIMARY KEY, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS admin_accounts(
 id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL UNIQUE,
 display_name TEXT NOT NULL DEFAULT '管理员', password_hash TEXT NOT NULL,
 must_change_password INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL,
 updated_at INTEGER NOT NULL, last_login_at INTEGER, last_login_ip TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS admin_sessions(hash TEXT PRIMARY KEY, expires INTEGER NOT NULL,
 created_at INTEGER NOT NULL DEFAULT 0, ip TEXT NOT NULL DEFAULT '', user_agent TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS audit_events(id INTEGER PRIMARY KEY, at INTEGER NOT NULL, action TEXT NOT NULL, node_id INTEGER, target_name TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS heartbeats(node_id INTEGER NOT NULL, bucket INTEGER NOT NULL, seen_at INTEGER NOT NULL,
 uptime_seconds INTEGER, ipv6_configured INTEGER, PRIMARY KEY(node_id,bucket));
CREATE INDEX IF NOT EXISTS heartbeat_expiry ON heartbeats(bucket);
CREATE TABLE IF NOT EXISTS telemetry_history(node_id INTEGER NOT NULL, bucket INTEGER NOT NULL,
 metrics_json TEXT, management_probe_json TEXT, metrics_at INTEGER, management_probe_at INTEGER, PRIMARY KEY(node_id,bucket));
CREATE INDEX IF NOT EXISTS telemetry_expiry ON telemetry_history(bucket);
CREATE TABLE IF NOT EXISTS node_reports(node_id INTEGER NOT NULL, kind TEXT NOT NULL, family TEXT NOT NULL,
 collected_at INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(node_id,kind,family));
CREATE TABLE IF NOT EXISTS observation_targets(id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,
 region TEXT NOT NULL DEFAULT '', carrier TEXT NOT NULL DEFAULT '', host TEXT NOT NULL, port INTEGER NOT NULL DEFAULT 443,
 peer_node_id INTEGER, trace_enabled INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1,
 protocol TEXT NOT NULL DEFAULT 'tcp', interval_sec INTEGER NOT NULL DEFAULT 60, sort_order INTEGER NOT NULL DEFAULT 0,
 created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS target_nodes(target_id INTEGER NOT NULL, node_id INTEGER NOT NULL, PRIMARY KEY(target_id,node_id));
CREATE INDEX IF NOT EXISTS target_nodes_node_idx ON target_nodes(node_id);
CREATE TABLE IF NOT EXISTS latency_samples(node_id INTEGER NOT NULL, target_id INTEGER NOT NULL, family TEXT NOT NULL,
 bucket INTEGER NOT NULL, measured_at INTEGER NOT NULL, status TEXT NOT NULL, rtt_ms REAL,
 sent INTEGER NOT NULL DEFAULT 1, lost INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(node_id,target_id,family,bucket));
CREATE INDEX IF NOT EXISTS latency_expiry ON latency_samples(bucket);
CREATE INDEX IF NOT EXISTS latency_node_bucket_idx ON latency_samples(node_id,bucket);
CREATE TABLE IF NOT EXISTS route_traces(node_id INTEGER NOT NULL, target_id INTEGER NOT NULL,
 direction TEXT NOT NULL DEFAULT 'return', protocol TEXT NOT NULL, family TEXT NOT NULL,
 measured_at INTEGER NOT NULL, route_label TEXT NOT NULL DEFAULT '', hops_json TEXT NOT NULL,
 PRIMARY KEY(node_id,target_id,direction,protocol,family));
CREATE TABLE IF NOT EXISTS route_changes(id INTEGER PRIMARY KEY AUTOINCREMENT, node_id INTEGER NOT NULL,
 target_id INTEGER NOT NULL, direction TEXT NOT NULL, region TEXT NOT NULL, carrier TEXT NOT NULL,
 protocol TEXT NOT NULL, family TEXT NOT NULL, scope TEXT NOT NULL DEFAULT 'cn',
 old_label TEXT NOT NULL, new_label TEXT NOT NULL, changed_at INTEGER NOT NULL, recovered_at INTEGER);
CREATE INDEX IF NOT EXISTS route_changes_node_idx ON route_changes(node_id,changed_at DESC);
CREATE TABLE IF NOT EXISTS speed_samples(id INTEGER PRIMARY KEY AUTOINCREMENT, node_id INTEGER NOT NULL,
 round_at INTEGER NOT NULL, family TEXT NOT NULL, target_name TEXT NOT NULL, region TEXT NOT NULL,
 carrier TEXT NOT NULL, direction TEXT NOT NULL, status TEXT NOT NULL, avg_mbps REAL, max_mbps REAL,
 tcp_rtt_ms REAL, retrans_pkt INTEGER, per_sec_json TEXT NOT NULL, measured_at INTEGER NOT NULL,
 UNIQUE(node_id,round_at,family,target_name,direction));
CREATE INDEX IF NOT EXISTS speed_node_round_idx ON speed_samples(node_id,family,round_at DESC);
CREATE TABLE IF NOT EXISTS app_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS benchmark_samples(node_id INTEGER NOT NULL, day_bucket TEXT NOT NULL,
 measured_at INTEGER NOT NULL, payload_json TEXT NOT NULL, PRIMARY KEY(node_id,day_bucket));
CREATE TABLE IF NOT EXISTS scheduled_tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
 node_id INTEGER NOT NULL, run_at INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
 created_at INTEGER NOT NULL, dispatched_at INTEGER, options_json TEXT);
CREATE INDEX IF NOT EXISTS scheduled_tasks_due_idx ON scheduled_tasks(status,run_at);
CREATE INDEX IF NOT EXISTS scheduled_tasks_node_idx ON scheduled_tasks(node_id,status);
CREATE TABLE IF NOT EXISTS block_checks(node_id INTEGER NOT NULL, family INTEGER NOT NULL,
 kind TEXT NOT NULL, label TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
 targets_json TEXT NOT NULL, checked_at INTEGER NOT NULL, PRIMARY KEY(node_id,family));
CREATE TABLE IF NOT EXISTS alert_states(state_key TEXT PRIMARY KEY, status TEXT NOT NULL,
 last_value TEXT NOT NULL DEFAULT '', pending_since INTEGER,
 notified_at INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS alert_logs(id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
 event_type TEXT NOT NULL, node_id INTEGER, node_name TEXT NOT NULL DEFAULT '',
 title TEXT NOT NULL, body TEXT NOT NULL, channel TEXT NOT NULL,
 ok INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS alert_logs_at_idx ON alert_logs(at DESC);
'''


def stored_dict(raw: str | dict | None) -> dict:
    """A JSON object from a text column; empty when there is none or it cannot be read."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def read_setting(c: sqlite3.Connection, key: str) -> dict:
    """A JSON object from app_settings; empty when it was never saved or cannot be read."""
    row = c.execute('SELECT value FROM app_settings WHERE key=?', (key,)).fetchone()
    return stored_dict(row[0]) if row else {}


def write_setting(c: sqlite3.Connection, key: str, value: dict | str) -> None:
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    c.execute(
        'INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
        (key, value),
    )


def add_columns(c: sqlite3.Connection, table: str, columns: dict[str, str]) -> set[str]:
    """Give an older table the columns it lacks; return the ones that were added."""
    present = {r[1] for r in c.execute(f'PRAGMA table_info({table})')}
    missing = {name: kind for name, kind in columns.items() if name not in present}
    for name, kind in missing.items():
        c.execute(f'ALTER TABLE {table} ADD COLUMN {name} {kind}')
    return set(missing)


def ensure_audit_columns(c: sqlite3.Connection) -> None:
    """Idempotently add target_name and detail columns to audit_events on existing DBs."""
    add_columns(c, 'audit_events', {'target_name': "TEXT NOT NULL DEFAULT ''", 'detail': "TEXT NOT NULL DEFAULT ''"})


def first_time(c: sqlite3.Connection, key: str) -> bool:
    """Whether a one-time conversion still has to run; it counts as done from here on."""
    if c.execute('SELECT 1 FROM app_settings WHERE key=?', (key,)).fetchone():
        return False
    write_setting(c, key, '1')
    return True


def stored_node_ids(c: sqlite3.Connection, value: object) -> list[int]:
    """The machines of a saved list that still exist, each one once."""
    existing = {r[0] for r in c.execute('SELECT id FROM nodes')}
    ids = value if isinstance(value, list) else ()
    return list(dict.fromkeys(nid for nid in ids if type(nid) is int and nid in existing))


def next_node_id(c):
    c.execute('UPDATE node_id_counter SET last_id=max(last_id,COALESCE((SELECT max(id) FROM nodes),0))+1 WHERE id=1')
    return c.execute('SELECT last_id FROM node_id_counter WHERE id=1').fetchone()[0]


def next_target_id(c: sqlite3.Connection) -> int:
    """Allocate a monotonically increasing target ID so deleted target purges never collide."""
    c.execute(
        'UPDATE target_id_counter SET last_id=max('
        'last_id,'
        'COALESCE((SELECT max(id) FROM observation_targets),0),'
        "COALESCE((SELECT max(entity_id) FROM latency_purge_queue WHERE kind='target'),0)"
        ')+1 WHERE id=1'
    )
    return int(c.execute('SELECT last_id FROM target_id_counter WHERE id=1').fetchone()[0])
