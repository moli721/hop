package service

import (
	"context"
	"testing"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/sshx"
)

// A top-up is for the current period only: editing a node must neither fold it
// into the base quota nor drop it.
func TestEditingNodeKeepsTopUpForThisPeriod(t *testing.T) {
	ctx := context.Background()
	s, n := subscriptionTestService(t)
	u := collectionUser(t, s, n.ID, 10001)
	u.BaseQuotaBytes, u.TopUpBytes, u.UsedIn = 100, 20, 110
	if err := s.store.UpdateSingBoxUser(ctx, u); err != nil {
		t.Fatal(err)
	}
	// The machine is unreachable here, so only what is stored matters.
	s.pool = sshx.NewPool(sshx.NewDialer(s.store, s.sealer, nil, time.Second))
	edit := SingBoxUserUpdate{Name: "renamed", QuotaBytes: 100, PeriodDays: 30, Enabled: u.Enabled}
	if err := s.UpdateSingBoxUser(ctx, u.ID, edit); err != nil {
		t.Fatal(err)
	}
	got, err := s.store.SingBoxUserByID(ctx, u.ID)
	if err != nil || got.Name != "renamed" || got.BaseQuotaBytes != 100 || got.TopUpBytes != 20 {
		t.Fatal(got, err)
	}
	if err := s.store.RollSingBoxPeriod(ctx, got, got.PeriodEndsAt); err != nil || got.QuotaBytes() != 100 {
		t.Fatalf("next period starts with %d bytes, %v", got.QuotaBytes(), err)
	}
}

// Clearing usage must hold after the next sample, and must not open a node
// that was closed by hand or has expired.
func TestResetKeepsNodeClosedAndUsageCleared(t *testing.T) {
	ctx := context.Background()
	s, n := subscriptionTestService(t)
	paused := time.Now().UTC()
	for port, expired := range map[int]bool{10001: false, 10002: true} {
		u := collectionUser(t, s, n.ID, port)
		u.Enabled, u.BaseQuotaBytes = false, 1000
		u.UsedIn, u.UsedOut, u.RawIn, u.RawOut = 400, 300, 5000, 4000
		if expired {
			u.ExpiresAt, u.QuotaPausedAt = paused.Add(-time.Hour), &paused
		}
		if err := s.store.UpdateSingBoxUser(ctx, u); err != nil {
			t.Fatal(err)
		}
		if err := s.ResetSingBoxUsage(ctx, u.ID); err != nil {
			t.Fatal(err)
		}
		got, err := s.store.RecordSingBoxTraffic(ctx, u.ID, 5010, 4005)
		if err != nil || got.Enabled || got.UsedBytes() != 15 {
			t.Fatalf("expired=%v: enabled=%v used=%d, %v", expired, got.Enabled, got.UsedBytes(), err)
		}
	}
}
