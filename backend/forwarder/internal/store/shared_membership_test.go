package store

import (
	"bytes"
	"context"
	"github.com/moli721/hop/backend/forwarder/internal/model"
	"path/filepath"
	"testing"
	"time"
)

func seedSingBoxUsers(t *testing.T, s *Store, names ...string) []int64 {
	t.Helper()
	ctx := context.Background()
	n := &model.Node{Name: "machine", Host: "127.0.0.1", SSHPort: 22, SSHUser: "root", AuthType: model.AuthPassword, AuthSecret: []byte("k"), PortStart: 10000, PortEnd: 10100}
	if e := s.CreateNode(ctx, n); e != nil {
		t.Fatal(e)
	}
	now := time.Now()
	ids := []int64{}
	for i, name := range names {
		u := &model.SingBoxUser{NodeID: n.ID, Name: name, Protocol: model.SingBoxSS2022, Port: 10000 + i, Enabled: true, Source: model.SingBoxManaged, ServiceName: "test", ConfigPath: "test", PeriodStartedAt: now, PeriodEndsAt: now.Add(time.Hour), PeriodDays: 30}
		if e := s.CreateSingBoxUser(ctx, u); e != nil {
			t.Fatal(e)
		}
		ids = append(ids, u.ID)
	}
	return ids
}

// A database from before nodes could be shared keeps every membership and its
// counters, and then accepts the same node in a second collection.
func TestSharedMembershipMigrationKeepsMembers(t *testing.T) {
	ctx := context.Background()
	path := filepath.Join(t.TempDir(), "db")
	s, e := Open(ctx, path)
	if e != nil {
		t.Fatal(e)
	}
	ids := seedSingBoxUsers(t, s, "a", "b")
	first := &Subscription{Name: "first"}
	if e = s.CreateSubscription(ctx, first, ids, bytes.Repeat([]byte{1}, 32), []byte("t")); e != nil {
		t.Fatal(e)
	}
	// The table as it was: one row per node.
	if _, e = s.DB().Exec(`DROP TABLE subscription_members;
		CREATE TABLE subscription_members (subscription_id INTEGER NOT NULL REFERENCES subscriptions(id) ON DELETE RESTRICT,user_id INTEGER PRIMARY KEY REFERENCES singbox_users(id) ON DELETE RESTRICT,node_id INTEGER NOT NULL REFERENCES nodes(id) ON DELETE RESTRICT,protocol TEXT NOT NULL,last_in INTEGER NOT NULL DEFAULT 0,last_out INTEGER NOT NULL DEFAULT 0);
		INSERT INTO subscription_members SELECT 1,id,node_id,protocol,5,6 FROM singbox_users`); e != nil {
		t.Fatal(e)
	}
	if _, e = s.DB().Exec(`UPDATE schema_version SET version=101`); e != nil {
		t.Fatal(e)
	}
	s.Close()
	if s, e = Open(ctx, path); e != nil {
		t.Fatal(e)
	}
	defer s.Close()
	var rows, counted int
	if e = s.DB().QueryRow(`SELECT COUNT(*),SUM(last_in=5 AND last_out=6) FROM subscription_members`).Scan(&rows, &counted); e != nil || rows != 2 || counted != 2 {
		t.Fatal(rows, counted, e)
	}
	second := &Subscription{Name: "second"}
	if e = s.CreateSubscription(ctx, second, ids[:1], bytes.Repeat([]byte{2}, 32), []byte("t")); e != nil {
		t.Fatal(e)
	}
	if got, e := s.SubscriptionByID(ctx, first.ID); e != nil || len(got.Members) != 2 {
		t.Fatal(got, e)
	}
}
