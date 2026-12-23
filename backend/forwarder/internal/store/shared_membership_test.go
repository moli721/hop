package store

import (
	"bytes"
	"context"
	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/storetest"
	"testing"
	"time"
)

func seedSingBoxUsers(t *testing.T, s *Store, names ...string) []int64 {
	t.Helper()
	ctx := context.Background()
	n := &model.Node{Name: "machine", Host: "127.0.0.1", SSHPort: 22, SSHUser: "root", AuthType: model.AuthPassword, AuthSecret: []byte("k"), PortStart: 10000, PortEnd: 10100}
	if e := storetest.CreateNode(ctx, s, n); e != nil {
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

// The same node may be in several subscriptions, once in each.
func TestNodesAreSharedBetweenSubscriptions(t *testing.T) {
	ctx := t.Context()
	s := openTemp(t)
	ids := seedSingBoxUsers(t, s, "a", "b")
	first, second := &Subscription{Name: "first"}, &Subscription{Name: "second"}
	if err := s.CreateSubscription(ctx, first, ids, bytes.Repeat([]byte{1}, 32), []byte("t")); err != nil {
		t.Fatal(err)
	}
	if err := s.CreateSubscription(ctx, second, ids[:1], bytes.Repeat([]byte{2}, 32), []byte("t")); err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct{ id, members int64 }{{first.ID, 2}, {second.ID, 1}} {
		if got, err := s.SubscriptionByID(ctx, c.id); err != nil || int64(len(got.Members)) != c.members {
			t.Fatalf("subscription %d: %+v, %v", c.id, got, err)
		}
	}
}
