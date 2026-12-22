-- The database as it was at version 101, when Hop first shipped the forwarding
-- service. A new database starts from here and then runs the later migrations
-- in store.go. Never edit this file: append a migration instead.

CREATE TABLE nodes (
	id             INTEGER PRIMARY KEY AUTOINCREMENT,
	name           TEXT    NOT NULL UNIQUE,
	host           TEXT    NOT NULL,
	ssh_port       INTEGER NOT NULL,
	ssh_user       TEXT    NOT NULL,
	auth_type      TEXT    NOT NULL,
	auth_secret    BLOB    NOT NULL,
	via_node_id    INTEGER REFERENCES nodes(id) ON DELETE RESTRICT,
	port_start     INTEGER NOT NULL,
	port_end       INTEGER NOT NULL,
	host_key       TEXT    NOT NULL DEFAULT '',
	arch           TEXT    NOT NULL DEFAULT '',
	os_id          TEXT    NOT NULL DEFAULT '',
	init_system    TEXT    NOT NULL DEFAULT '',
	udp_capable    INTEGER,
	realm_version  TEXT    NOT NULL DEFAULT '',
	status         TEXT    NOT NULL DEFAULT 'unknown',
	last_seen      DATETIME,
	created_at     DATETIME NOT NULL,
	updated_at     DATETIME NOT NULL,
	skip_udp_probe INTEGER NOT NULL DEFAULT 0,
	ipv6_capable   INTEGER,
	ipv6_address   TEXT    NOT NULL DEFAULT '',
	ipv6_entry     TEXT    NOT NULL DEFAULT '',
	sort_order     INTEGER
);

-- A node may run an agent that pushes its metrics every few seconds instead of
-- waiting for the next SSH sample. Its token is stored only as a hash.
CREATE TABLE node_agents (
	node_id        INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
	token_hash     TEXT NOT NULL UNIQUE,
	installed_at   DATETIME NOT NULL,
	last_report_at DATETIME
);

CREATE TABLE node_metrics (
	node_id      INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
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
CREATE TABLE routes (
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
CREATE UNIQUE INDEX idx_routes_slug ON routes(slug);
CREATE UNIQUE INDEX idx_routes_family_name ON routes(listen_ipv6, name);

CREATE TABLE route_hops (
	route_id   INTEGER NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
	hop_order  INTEGER NOT NULL,
	node_id    INTEGER NOT NULL REFERENCES nodes(id) ON DELETE RESTRICT,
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
CREATE UNIQUE INDEX idx_route_hops_node_port ON route_hops(node_id, relay_port);
CREATE INDEX idx_route_hops_node ON route_hops(node_id);

-- raw_in and raw_out are the last counters read from the machine; bytes_in and
-- bytes_out are the running total, which survives those counters resetting.
CREATE TABLE route_traffic (
	route_id   INTEGER NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
	hop_order  INTEGER NOT NULL,
	bytes_in   INTEGER NOT NULL DEFAULT 0,
	bytes_out  INTEGER NOT NULL DEFAULT 0,
	raw_in     INTEGER,
	raw_out    INTEGER,
	updated_at DATETIME,
	PRIMARY KEY (route_id, hop_order)
);
CREATE TABLE route_traffic_daily (
	route_id  INTEGER NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
	day       TEXT    NOT NULL,
	bytes_in  INTEGER NOT NULL DEFAULT 0,
	bytes_out INTEGER NOT NULL DEFAULT 0,
	PRIMARY KEY (route_id, day)
);

CREATE TABLE users (
	id            INTEGER PRIMARY KEY AUTOINCREMENT,
	username      TEXT    NOT NULL UNIQUE,
	password_hash TEXT    NOT NULL,
	totp_secret   TEXT    NOT NULL DEFAULT '',
	totp_enrolled INTEGER NOT NULL DEFAULT 0,
	failed_count  INTEGER NOT NULL DEFAULT 0,
	locked_until  DATETIME,
	created_at    DATETIME NOT NULL,
	updated_at    DATETIME NOT NULL,
	avatar        BLOB
);
CREATE TABLE user_recovery (
	user_id     INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
	question    TEXT NOT NULL,
	answer_hash TEXT NOT NULL,
	code_hash   BLOB NOT NULL CHECK(length(code_hash) = 32)
);
CREATE TABLE sessions (
	token               TEXT PRIMARY KEY,
	user_id             INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
	expires_at          DATETIME NOT NULL,
	created_at          DATETIME NOT NULL,
	console_unlocked_at DATETIME
);
CREATE INDEX idx_sessions_expiry ON sessions(expires_at);

CREATE TABLE audit_logs (
	id     INTEGER PRIMARY KEY AUTOINCREMENT,
	ts     DATETIME NOT NULL,
	actor  TEXT NOT NULL,
	action TEXT NOT NULL,
	target TEXT NOT NULL DEFAULT '',
	detail TEXT NOT NULL DEFAULT '',
	ip     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_audit_ts ON audit_logs(ts DESC);

-- One-time enrollment for machines that only offer key login. The panel
-- generates the keypair, so the private key never leaves it.
CREATE TABLE enroll_tokens (
	token          TEXT PRIMARY KEY,
	name           TEXT    NOT NULL,
	host           TEXT    NOT NULL,
	ssh_port       INTEGER NOT NULL,
	ssh_user       TEXT    NOT NULL,
	port_start     INTEGER NOT NULL,
	port_end       INTEGER NOT NULL,
	via_node_id    INTEGER REFERENCES nodes(id) ON DELETE SET NULL,
	private_key    BLOB    NOT NULL,
	authorized_key TEXT    NOT NULL,
	expires_at     DATETIME NOT NULL,
	used_at        DATETIME,
	node_id        INTEGER REFERENCES nodes(id) ON DELETE SET NULL,
	created_at     DATETIME NOT NULL,
	skip_udp_probe INTEGER NOT NULL DEFAULT 0,
	target_node_id INTEGER
);
CREATE INDEX idx_enroll_expiry ON enroll_tokens(expires_at);

CREATE TABLE console_commands (
	id         INTEGER PRIMARY KEY AUTOINCREMENT,
	name       TEXT NOT NULL,
	command    TEXT NOT NULL,
	created_at DATETIME NOT NULL
);

CREATE TABLE singbox_users (
	id                 INTEGER PRIMARY KEY AUTOINCREMENT,
	node_id            INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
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
	UNIQUE(node_id, name),
	UNIQUE(node_id, port)
);

-- Every subscription Hop makes has mode 'collection'. enabled, status, the
-- quota and the expiry keep their defaults; they are part of the API answer.
CREATE TABLE subscriptions (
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
CREATE TABLE subscription_members (
	subscription_id INTEGER NOT NULL REFERENCES subscriptions(id) ON DELETE RESTRICT,
	user_id         INTEGER PRIMARY KEY REFERENCES singbox_users(id) ON DELETE RESTRICT,
	node_id         INTEGER NOT NULL REFERENCES nodes(id) ON DELETE RESTRICT,
	protocol        TEXT    NOT NULL,
	last_in         INTEGER NOT NULL DEFAULT 0,
	last_out        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE telegram_integration (id INTEGER PRIMARY KEY CHECK(id=1), config BLOB NOT NULL);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
