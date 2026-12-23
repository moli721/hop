-- The tables of port forwarding, proxy nodes and subscriptions, in hop.sqlite3
-- next to everything else. database.py creates them; the forwarding engine
-- (backend/forwarder) reads and writes them and its tests load this file.

-- A machine that takes part in forwarding, under the same id as in nodes,
-- which has its name, its place in the list and its public addresses.
CREATE TABLE IF NOT EXISTS forwarding_nodes (
	id             INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
	host           TEXT    NOT NULL,
	ssh_port       INTEGER NOT NULL,
	ssh_user       TEXT    NOT NULL,
	auth_type      TEXT    NOT NULL,
	auth_secret    BLOB    NOT NULL,
	via_node_id    INTEGER REFERENCES forwarding_nodes(id) ON DELETE RESTRICT,
	port_start     INTEGER NOT NULL,
	port_end       INTEGER NOT NULL,
	host_key       TEXT    NOT NULL DEFAULT '',
	arch           TEXT    NOT NULL DEFAULT '',
	os_id          TEXT    NOT NULL DEFAULT '',
	init_system    TEXT    NOT NULL DEFAULT '',
	udp_capable    INTEGER,
	skip_udp_probe INTEGER NOT NULL DEFAULT 0,
	ipv6_capable   INTEGER,
	ipv6_address   TEXT    NOT NULL DEFAULT '',
	ipv6_entry     TEXT    NOT NULL DEFAULT '',
	realm_version  TEXT    NOT NULL DEFAULT '',
	status         TEXT    NOT NULL DEFAULT 'unknown',
	last_seen      DATETIME,
	created_at     DATETIME NOT NULL,
	updated_at     DATETIME NOT NULL
);

-- A node may run an agent that pushes its metrics every few seconds instead of
-- waiting for the next SSH sample. Its token is stored only as a hash.
CREATE TABLE IF NOT EXISTS forwarding_agents (
	node_id        INTEGER PRIMARY KEY REFERENCES forwarding_nodes(id) ON DELETE CASCADE,
	token_hash     TEXT NOT NULL UNIQUE,
	installed_at   DATETIME NOT NULL,
	last_report_at DATETIME
);

CREATE TABLE IF NOT EXISTS forwarding_metrics (
	node_id      INTEGER PRIMARY KEY REFERENCES forwarding_nodes(id) ON DELETE CASCADE,
	cpu_percent  REAL,
	cores        INTEGER,
	cpu_model    TEXT NOT NULL DEFAULT '',
	mem_total    INTEGER,
	mem_used     INTEGER,
	swap_total   INTEGER,
	swap_used    INTEGER,
	disk_total   INTEGER,
	disk_used    INTEGER,
	load1        REAL,
	load5        REAL,
	load15       REAL,
	uptime_sec   INTEGER,
	kernel       TEXT NOT NULL DEFAULT '',
	net_rx_bytes INTEGER,
	net_tx_bytes INTEGER,
	net_rx_rate  INTEGER,
	net_tx_rate  INTEGER,
	mem_source   TEXT NOT NULL DEFAULT 'host',
	container    TEXT NOT NULL DEFAULT '',
	collected_at DATETIME NOT NULL,
	source       TEXT NOT NULL DEFAULT 'ssh'
);

-- Names repeat only between the IPv4 and IPv6 lists, which are shown and
-- counted apart.
CREATE TABLE IF NOT EXISTS routes (
	id              INTEGER PRIMARY KEY AUTOINCREMENT,
	name            TEXT    NOT NULL,
	target          TEXT    NOT NULL,
	protocol        TEXT    NOT NULL,
	enabled         INTEGER NOT NULL DEFAULT 1,
	created_at      DATETIME NOT NULL,
	updated_at      DATETIME NOT NULL,
	slug            TEXT    NOT NULL DEFAULT '',
	quota_bytes     INTEGER,
	quota_reset_day INTEGER NOT NULL DEFAULT 1,
	quota_paused_at DATETIME,
	listen_ipv6     INTEGER NOT NULL DEFAULT 0,
	sort_order      INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_routes_slug ON routes(slug);
CREATE UNIQUE INDEX IF NOT EXISTS idx_routes_family_name ON routes(listen_ipv6, name);

CREATE TABLE IF NOT EXISTS route_hops (
	route_id   INTEGER NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
	hop_order  INTEGER NOT NULL,
	node_id    INTEGER NOT NULL REFERENCES forwarding_nodes(id) ON DELETE RESTRICT,
	relay_port INTEGER NOT NULL,
	latency_ms INTEGER,
	latency_at DATETIME,
	running    INTEGER,
	checked_at DATETIME,
	reachable  INTEGER,
	reach_at   DATETIME,
	PRIMARY KEY (route_id, hop_order)
);
-- One listener per port per node: this is what stops two routes from silently
-- claiming the same port on the same machine.
CREATE UNIQUE INDEX IF NOT EXISTS idx_route_hops_node_port ON route_hops(node_id, relay_port);
CREATE INDEX IF NOT EXISTS idx_route_hops_node ON route_hops(node_id);

-- raw_in and raw_out are the last counters read from the machine; bytes_in and
-- bytes_out are the running total, which survives those counters resetting.
CREATE TABLE IF NOT EXISTS route_traffic (
	route_id   INTEGER NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
	hop_order  INTEGER NOT NULL,
	bytes_in   INTEGER NOT NULL DEFAULT 0,
	bytes_out  INTEGER NOT NULL DEFAULT 0,
	raw_in     INTEGER,
	raw_out    INTEGER,
	updated_at DATETIME,
	PRIMARY KEY (route_id, hop_order)
);
CREATE TABLE IF NOT EXISTS route_traffic_daily (
	route_id  INTEGER NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
	day       TEXT    NOT NULL,
	bytes_in  INTEGER NOT NULL DEFAULT 0,
	bytes_out INTEGER NOT NULL DEFAULT 0,
	PRIMARY KEY (route_id, day)
);

CREATE TABLE IF NOT EXISTS forwarding_audit (
	id     INTEGER PRIMARY KEY AUTOINCREMENT,
	ts     DATETIME NOT NULL,
	actor  TEXT NOT NULL,
	action TEXT NOT NULL,
	target TEXT NOT NULL DEFAULT '',
	detail TEXT NOT NULL DEFAULT '',
	ip     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS forwarding_audit_ts ON forwarding_audit(ts DESC);

CREATE TABLE IF NOT EXISTS console_commands (
	id         INTEGER PRIMARY KEY AUTOINCREMENT,
	name       TEXT NOT NULL,
	command    TEXT NOT NULL,
	created_at DATETIME NOT NULL
);

-- address_family, public_host and public_port are the address clients are given;
-- blank means the machine's own public address.
CREATE TABLE IF NOT EXISTS singbox_users (
	id                 INTEGER PRIMARY KEY AUTOINCREMENT,
	node_id            INTEGER NOT NULL REFERENCES forwarding_nodes(id) ON DELETE CASCADE,
	name               TEXT    NOT NULL,
	protocol           TEXT    NOT NULL,
	port               INTEGER NOT NULL,
	enabled            INTEGER NOT NULL DEFAULT 1,
	source             TEXT    NOT NULL DEFAULT 'managed',
	status             TEXT    NOT NULL DEFAULT 'unknown',
	service_name       TEXT    NOT NULL DEFAULT '',
	config_path        TEXT    NOT NULL DEFAULT '',
	external_path      TEXT    NOT NULL DEFAULT '',
	config_blob        BLOB,
	base_quota_bytes   INTEGER NOT NULL,
	top_up_bytes       INTEGER NOT NULL DEFAULT 0,
	used_in            INTEGER NOT NULL DEFAULT 0,
	used_out           INTEGER NOT NULL DEFAULT 0,
	raw_in             INTEGER NOT NULL DEFAULT 0,
	raw_out            INTEGER NOT NULL DEFAULT 0,
	period_started_at  DATETIME NOT NULL,
	period_ends_at     DATETIME NOT NULL,
	period_days        INTEGER NOT NULL DEFAULT 30,
	quota_paused_at    DATETIME,
	created_at         DATETIME NOT NULL,
	updated_at         DATETIME NOT NULL,
	expires_at         DATETIME,
	upload_limit_bps   INTEGER NOT NULL DEFAULT 0,
	download_limit_bps INTEGER NOT NULL DEFAULT 0,
	rate_limit_error   TEXT    NOT NULL DEFAULT '',
	address_family     TEXT    NOT NULL DEFAULT '',
	public_host        TEXT    NOT NULL DEFAULT '',
	public_port        INTEGER NOT NULL DEFAULT 0,
	UNIQUE(node_id, name),
	UNIQUE(node_id, port)
);

-- Every subscription Hop makes has mode 'collection'. enabled, status, the
-- quota and the expiry keep their defaults; they are part of the API answer.
CREATE TABLE IF NOT EXISTS subscriptions (
	id           INTEGER PRIMARY KEY AUTOINCREMENT,
	name         TEXT    NOT NULL,
	enabled      INTEGER NOT NULL,
	status       TEXT    NOT NULL,
	quota_bytes  INTEGER NOT NULL CHECK(quota_bytes>=0),
	used_bytes   INTEGER NOT NULL DEFAULT 0,
	expires_at   DATETIME,
	created_at   DATETIME NOT NULL,
	token_hash   BLOB    NOT NULL UNIQUE CHECK(length(token_hash)=32),
	token_secret BLOB,
	mode         TEXT    NOT NULL DEFAULT 'owned',
	info_nodes   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS subscription_members (
	subscription_id INTEGER NOT NULL REFERENCES subscriptions(id) ON DELETE RESTRICT,
	user_id         INTEGER NOT NULL REFERENCES singbox_users(id) ON DELETE RESTRICT,
	node_id         INTEGER NOT NULL REFERENCES forwarding_nodes(id) ON DELETE RESTRICT,
	protocol        TEXT    NOT NULL,
	last_in         INTEGER NOT NULL DEFAULT 0,
	last_out        INTEGER NOT NULL DEFAULT 0,
	PRIMARY KEY (subscription_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_subscription_members_user ON subscription_members(user_id);

-- One-time tickets that let a machine turn forwarding on by itself. The key
-- pair is made here, so the private key never leaves the panel.
CREATE TABLE IF NOT EXISTS enroll_tokens (
	token          TEXT PRIMARY KEY,
	node_id        INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
	host           TEXT    NOT NULL,
	ssh_port       INTEGER NOT NULL,
	ssh_user       TEXT    NOT NULL,
	port_start     INTEGER NOT NULL,
	port_end       INTEGER NOT NULL,
	via_node_id    INTEGER REFERENCES forwarding_nodes(id) ON DELETE SET NULL,
	skip_udp_probe INTEGER NOT NULL DEFAULT 0,
	private_key    BLOB    NOT NULL,
	authorized_key TEXT    NOT NULL,
	expires_at     DATETIME NOT NULL,
	used_at        DATETIME,
	created_at     DATETIME NOT NULL
);
