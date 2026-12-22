package store

import (
	"context"
	"database/sql"
	"path/filepath"
	"testing"
	"time"
)

// Hop 1.x named everything on a machine fluxlite. Opening such a database must
// point at the renamed services and leave nodes taken over from elsewhere alone.
func TestMigrateRenamesV1Services(t *testing.T) {
	ctx := context.Background()
	path := filepath.Join(t.TempDir(), "forwarder.db")
	st, err := Open(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	tok := &EnrollToken{Token: "t1", Name: "hk", SSHPort: 22, SSHUser: "root", PortStart: 1, PortEnd: 2,
		PrivateKey: []byte("key"), AuthorizedKey: "ssh-ed25519 AAAA fluxlite-hk", ExpiresAt: time.Now().Add(time.Hour)}
	if err := st.CreateEnrollToken(ctx, tok); err != nil {
		t.Fatal(err)
	}
	st.Close()

	db, err := sql.Open("sqlite", path)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	for _, q := range []string{
		`INSERT INTO nodes (id, name, host, ssh_port, ssh_user, auth_type, auth_secret, port_start, port_end, created_at, updated_at) VALUES (1,'hk','192.0.2.1',22,'root','key',x'00',1,2,datetime(),datetime())`,
		`INSERT INTO singbox_users (id, node_id, name, protocol, port, base_quota_bytes, service_name, config_path, period_started_at, period_ends_at, created_at, updated_at)
			VALUES (6,1,'mine','vless-reality',10001,0,'fluxlite-singbox-6','/etc/fluxlite/singbox/6/config.json',datetime(),datetime(),datetime(),datetime()),
			       (7,1,'taken over','vless-reality',10002,0,'sb-sing-box','/etc/sing-box/config.json',datetime(),datetime(),datetime(),datetime())`,
		`INSERT INTO audit_logs (actor, action, target, ts) VALUES ('pulse','auth.sso_issue','',datetime())`,
		`UPDATE schema_version SET version = version - 1`,
	} {
		if _, err := db.Exec(q); err != nil {
			t.Fatalf("%v\n%s", err, q)
		}
	}

	st, err = Open(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	defer st.Close()
	for q, want := range map[string]string{
		`SELECT service_name || ' ' || config_path FROM singbox_users WHERE id = 6`: "hop-forwarder-singbox-6 /etc/hop-forwarder/singbox/6/config.json",
		`SELECT service_name || ' ' || config_path FROM singbox_users WHERE id = 7`: "sb-sing-box /etc/sing-box/config.json",
		`SELECT authorized_key FROM enroll_tokens`:                                  "ssh-ed25519 AAAA hop-forwarder-hk",
		`SELECT actor FROM audit_logs`:                                              "hop",
	} {
		var got string
		if err := db.QueryRow(q).Scan(&got); err != nil || got != want {
			t.Errorf("%s = %q (%v), want %q", q, got, err, want)
		}
	}
}
