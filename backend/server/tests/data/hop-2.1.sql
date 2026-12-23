-- The structure of hop.sqlite3 as Hop 2.1.0 creates it, for the upgrade tests.
CREATE TABLE nodes (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, provider TEXT NOT NULL, location TEXT NOT NULL,
 specs TEXT NOT NULL, price TEXT NOT NULL, published INTEGER NOT NULL DEFAULT 0,
 enroll_hash TEXT UNIQUE, enroll_expires INTEGER, agent_hash TEXT UNIQUE, last_seen INTEGER,
 hostname TEXT, os TEXT, agent_version TEXT, uptime_seconds INTEGER, ipv6_configured INTEGER
, group_name TEXT NOT NULL DEFAULT '', group_manual INTEGER NOT NULL DEFAULT 0, auto_publish INTEGER NOT NULL DEFAULT 0, expires_at TEXT NOT NULL DEFAULT '', auto_renew INTEGER NOT NULL DEFAULT 0, renew_cycle TEXT NOT NULL DEFAULT '', last_auto_renew_at INTEGER, sort_order INTEGER NOT NULL DEFAULT 0, hardware_json TEXT, geo_json TEXT, overview_latency_json TEXT, metrics_json TEXT, metrics_at INTEGER, management_probe_json TEXT, management_probe_at INTEGER, public_ipv4 TEXT, public_ipv6 TEXT, public_ip_at INTEGER, traffic_config_json TEXT, tests_config_json TEXT, net_rx_cursor INTEGER, net_tx_cursor INTEGER, net_cursor_at INTEGER);
CREATE TABLE node_id_counter(id INTEGER PRIMARY KEY CHECK(id=1), last_id INTEGER NOT NULL);
CREATE TABLE quick_enrollments(hash TEXT PRIMARY KEY, expires INTEGER NOT NULL, auto_publish INTEGER NOT NULL DEFAULT 1, preset_json TEXT);
CREATE TABLE admin_accounts(
 id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL UNIQUE,
 display_name TEXT NOT NULL DEFAULT '管理员', password_hash TEXT NOT NULL,
 must_change_password INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL,
 updated_at INTEGER NOT NULL, last_login_at INTEGER, last_login_ip TEXT NOT NULL DEFAULT ''
);
CREATE TABLE admin_sessions(hash TEXT PRIMARY KEY, expires INTEGER NOT NULL,
 created_at INTEGER NOT NULL DEFAULT 0, ip TEXT NOT NULL DEFAULT '', user_agent TEXT NOT NULL DEFAULT '');
CREATE TABLE audit_events(id INTEGER PRIMARY KEY, at INTEGER NOT NULL, action TEXT NOT NULL, node_id INTEGER, target_name TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '');
CREATE TABLE heartbeats(node_id INTEGER NOT NULL, bucket INTEGER NOT NULL, seen_at INTEGER NOT NULL,
 uptime_seconds INTEGER, ipv6_configured INTEGER, PRIMARY KEY(node_id,bucket));
CREATE TABLE telemetry_history(node_id INTEGER NOT NULL, bucket INTEGER NOT NULL,
 metrics_json TEXT, management_probe_json TEXT, metrics_at INTEGER, management_probe_at INTEGER, PRIMARY KEY(node_id,bucket));
CREATE TABLE node_reports(node_id INTEGER NOT NULL, kind TEXT NOT NULL, family TEXT NOT NULL,
 collected_at INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(node_id,kind,family));
CREATE TABLE observation_targets(id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,
 region TEXT NOT NULL DEFAULT '', carrier TEXT NOT NULL DEFAULT '', host TEXT NOT NULL, port INTEGER NOT NULL DEFAULT 443,
 peer_node_id INTEGER, trace_enabled INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1,
 protocol TEXT NOT NULL DEFAULT 'tcp', interval_sec INTEGER NOT NULL DEFAULT 60, sort_order INTEGER NOT NULL DEFAULT 0,
 created_at INTEGER NOT NULL);
CREATE TABLE target_nodes(target_id INTEGER NOT NULL, node_id INTEGER NOT NULL, PRIMARY KEY(target_id,node_id));
CREATE TABLE latency_samples(node_id INTEGER NOT NULL, target_id INTEGER NOT NULL, family TEXT NOT NULL,
 bucket INTEGER NOT NULL, measured_at INTEGER NOT NULL, status TEXT NOT NULL, rtt_ms REAL,
 sent INTEGER NOT NULL DEFAULT 1, lost INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(node_id,target_id,family,bucket));
CREATE TABLE route_traces(node_id INTEGER NOT NULL, target_id INTEGER NOT NULL,
 direction TEXT NOT NULL DEFAULT 'return', protocol TEXT NOT NULL, family TEXT NOT NULL,
 measured_at INTEGER NOT NULL, route_label TEXT NOT NULL DEFAULT '', hops_json TEXT NOT NULL,
 PRIMARY KEY(node_id,target_id,direction,protocol,family));
CREATE TABLE route_changes(id INTEGER PRIMARY KEY AUTOINCREMENT, node_id INTEGER NOT NULL,
 target_id INTEGER NOT NULL, direction TEXT NOT NULL, region TEXT NOT NULL, carrier TEXT NOT NULL,
 protocol TEXT NOT NULL, family TEXT NOT NULL, scope TEXT NOT NULL DEFAULT 'cn',
 old_label TEXT NOT NULL, new_label TEXT NOT NULL, changed_at INTEGER NOT NULL, recovered_at INTEGER);
CREATE TABLE speed_samples(id INTEGER PRIMARY KEY AUTOINCREMENT, node_id INTEGER NOT NULL,
 round_at INTEGER NOT NULL, family TEXT NOT NULL, target_name TEXT NOT NULL, region TEXT NOT NULL,
 carrier TEXT NOT NULL, direction TEXT NOT NULL, status TEXT NOT NULL, avg_mbps REAL, max_mbps REAL,
 tcp_rtt_ms REAL, retrans_pkt INTEGER, per_sec_json TEXT NOT NULL, measured_at INTEGER NOT NULL,
 UNIQUE(node_id,round_at,family,target_name,direction));
CREATE TABLE app_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE benchmark_samples(node_id INTEGER NOT NULL, day_bucket TEXT NOT NULL,
 measured_at INTEGER NOT NULL, payload_json TEXT NOT NULL, PRIMARY KEY(node_id,day_bucket));
CREATE TABLE scheduled_tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
 node_id INTEGER NOT NULL, run_at INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
 created_at INTEGER NOT NULL, dispatched_at INTEGER, options_json TEXT);
CREATE TABLE block_checks(node_id INTEGER NOT NULL, family INTEGER NOT NULL,
 kind TEXT NOT NULL, label TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
 targets_json TEXT NOT NULL, checked_at INTEGER NOT NULL, PRIMARY KEY(node_id,family));
CREATE TABLE alert_states(state_key TEXT PRIMARY KEY, status TEXT NOT NULL,
 last_value TEXT NOT NULL DEFAULT '', pending_since INTEGER,
 notified_at INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL);
CREATE TABLE alert_logs(id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
 event_type TEXT NOT NULL, node_id INTEGER, node_name TEXT NOT NULL DEFAULT '',
 title TEXT NOT NULL, body TEXT NOT NULL, channel TEXT NOT NULL,
 ok INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '');
CREATE TABLE node_traffic_daily(
  node_id INTEGER NOT NULL,
  day_date TEXT NOT NULL,
  rx_bytes INTEGER NOT NULL DEFAULT 0,
  tx_bytes INTEGER NOT NULL DEFAULT 0,
  peak_rx_bps REAL,
  peak_rx_at INTEGER,
  peak_tx_bps REAL,
  peak_tx_at INTEGER,
  updated_at INTEGER NOT NULL,
  PRIMARY KEY(node_id, day_date)
);
CREATE TABLE forwarder_node_links (
    monitor_node_id INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
    forwarder_node_id INTEGER NOT NULL UNIQUE,
    sync_name INTEGER NOT NULL DEFAULT 1,
    linked_at INTEGER NOT NULL
);
CREATE TABLE forwarder_manual_unlinks (
        monitor_node_id INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
        forwarder_node_id INTEGER NOT NULL
    );
CREATE TABLE forwarder_pending_tickets (
        ticket_key TEXT PRIMARY KEY,
        forwarder_token TEXT NOT NULL,
        monitor_node_id INTEGER REFERENCES nodes(id) ON DELETE CASCADE,
        created_at INTEGER NOT NULL
    );
CREATE TABLE forwarder_ssh_deployments (
        ticket_key TEXT PRIMARY KEY,
        monitor_node_id INTEGER UNIQUE REFERENCES nodes(id) ON DELETE CASCADE,
        forwarder_node_id INTEGER UNIQUE,
        created_at INTEGER NOT NULL
    );
CREATE TABLE mcp_tokens(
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
);
CREATE TABLE latency_rollup_5m(target_id INTEGER NOT NULL, node_id INTEGER NOT NULL,
 family TEXT NOT NULL, bucket INTEGER NOT NULL, measured_at INTEGER NOT NULL, status TEXT NOT NULL,
 rtt_ms REAL, sent INTEGER NOT NULL, lost INTEGER NOT NULL, samples INTEGER NOT NULL,
 PRIMARY KEY(target_id,node_id,family,bucket)) WITHOUT ROWID;
CREATE TABLE latency_rollup_1h(target_id INTEGER NOT NULL, node_id INTEGER NOT NULL,
 family TEXT NOT NULL, bucket INTEGER NOT NULL, measured_at INTEGER NOT NULL, status TEXT NOT NULL,
 rtt_ms REAL, sent INTEGER NOT NULL, lost INTEGER NOT NULL, samples INTEGER NOT NULL,
 PRIMARY KEY(target_id,node_id,family,bucket)) WITHOUT ROWID;
CREATE TABLE latency_purge_queue(
 kind TEXT NOT NULL CHECK(kind IN ('node','target')),
 entity_id INTEGER NOT NULL,
 max_measured_at INTEGER,
 queued_at INTEGER NOT NULL,
 PRIMARY KEY(kind,entity_id)
);
CREATE TABLE target_id_counter(
 id INTEGER PRIMARY KEY CHECK(id=1),
 last_id INTEGER NOT NULL
);
CREATE TABLE singbox_user_profiles (
    forwarder_user_id   INTEGER PRIMARY KEY,
    address_family TEXT NOT NULL DEFAULT 'ipv4',
    public_host    TEXT NOT NULL DEFAULT '',
    public_port    INTEGER NOT NULL DEFAULT 0,
    updated_at     INTEGER NOT NULL
);
CREATE INDEX heartbeat_expiry ON heartbeats(bucket);
CREATE INDEX telemetry_expiry ON telemetry_history(bucket);
CREATE INDEX target_nodes_node_idx ON target_nodes(node_id);
CREATE INDEX latency_expiry ON latency_samples(bucket);
CREATE INDEX latency_node_bucket_idx ON latency_samples(node_id,bucket);
CREATE INDEX route_changes_node_idx ON route_changes(node_id,changed_at DESC);
CREATE INDEX speed_node_round_idx ON speed_samples(node_id,family,round_at DESC);
CREATE INDEX scheduled_tasks_due_idx ON scheduled_tasks(status,run_at);
CREATE INDEX scheduled_tasks_node_idx ON scheduled_tasks(node_id,status);
CREATE INDEX alert_logs_at_idx ON alert_logs(at DESC);
CREATE INDEX node_traffic_daily_date_idx ON node_traffic_daily(day_date DESC);
CREATE INDEX mcp_tokens_enabled_idx ON mcp_tokens(enabled);
CREATE INDEX latency_rollup_5m_node ON latency_rollup_5m(node_id,bucket);
CREATE INDEX latency_rollup_5m_bucket ON latency_rollup_5m(bucket);
CREATE INDEX latency_rollup_1h_node ON latency_rollup_1h(node_id,bucket);
CREATE INDEX latency_rollup_1h_bucket ON latency_rollup_1h(bucket);
CREATE INDEX latency_target_idx ON latency_samples(target_id,measured_at);
INSERT INTO app_settings(key,value) VALUES ('traffic_daily_backfilled_v1','1'),('migrated_24h_speed_route_v1','1'),('migrated_route_nodes_v1','1');
INSERT INTO node_id_counter VALUES (1,0);
INSERT INTO target_id_counter VALUES (1,0);
