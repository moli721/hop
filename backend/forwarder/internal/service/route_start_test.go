package service

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/applier"
	"github.com/moli721/hop/backend/forwarder/internal/model"
)

func startFixture(t *testing.T, enabled bool) (*Service, *model.Route) {
	t.Helper()
	st, s := newTestLookup(t)
	return s, seedRoute(t, st, "start", 12000, enabled, seedNode(t, st, "relay").ID)
}

func successfulApply() *applier.Result {
	return &applier.Result{Hops: []applier.HopOutcome{{HopOrder: 0, Action: "applied"}}}
}
func TestStartRouteEnablesOnlyAfterSuccessfulDeployment(t *testing.T) {
	s, r := startFixture(t, false)
	calls := 0
	_, err := s.startRoute(context.Background(), r.ID, func(ctx context.Context, id int64) (*applier.Result, error) {
		calls++
		current, e := s.store.RouteByID(ctx, id)
		if e != nil || current.Enabled {
			t.Fatal("draft enabled before deployment finished")
		}
		return successfulApply(), nil
	})
	if err != nil || calls != 1 {
		t.Fatalf("start: %v calls %d", err, calls)
	}
	current, e := s.store.RouteByID(context.Background(), r.ID)
	if e != nil || !current.Enabled {
		t.Fatal("successful deployment not enabled")
	}
}
func TestStartRouteFailurePreservesPreviousEnabledFlag(t *testing.T) {
	for _, enabled := range []bool{false, true} {
		for _, kind := range []string{"partial", "error", "nil", "missing", "skipped", "cancel"} {
			t.Run(kind+map[bool]string{false: "-disabled", true: "-enabled"}[enabled], func(t *testing.T) {
				s, r := startFixture(t, enabled)
				ctx, cancel := context.WithCancel(context.Background())
				defer cancel()
				_, err := s.startRoute(ctx, r.ID, func(context.Context, int64) (*applier.Result, error) {
					switch kind {
					case "partial":
						return &applier.Result{Hops: []applier.HopOutcome{{Error: "private ssh error", Action: "unreachable"}}}, nil
					case "error":
						return nil, errors.New("private ssh error")
					case "nil":
						return nil, nil
					case "missing":
						return &applier.Result{}, nil
					case "skipped":
						return &applier.Result{Hops: []applier.HopOutcome{{Action: "skipped"}}}, nil
					case "cancel":
						cancel()
						return successfulApply(), nil
					}
					panic("unreachable")
				})
				if err == nil {
					t.Fatal("failed deployment accepted")
				}
				current, e := s.store.RouteByID(context.Background(), r.ID)
				if e != nil || current.Enabled != enabled {
					t.Fatalf("enabled flag changed: %+v %v", current, e)
				}
			})
		}
	}
}
func TestStartRouteCancellationRollbackUsesDetachedContext(t *testing.T) {
	s, r := startFixture(t, false)
	if e := s.store.SetRouteEnabled(context.Background(), r.ID, true); e != nil {
		t.Fatal(e)
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if e := s.enableStartedRoute(ctx, r); e == nil {
		t.Fatal("canceled write succeeded")
	}
	current, e := s.store.RouteByID(context.Background(), r.ID)
	if e != nil || current.Enabled {
		t.Fatal("rollback reused canceled context")
	}
}
func TestStartRouteRejectsQuotaAndNewPause(t *testing.T) {
	for _, kind := range []string{"paused", "zero", "exhausted", "during-apply"} {
		t.Run(kind, func(t *testing.T) {
			s, r := startFixture(t, false)
			ctx := context.Background()
			switch kind {
			case "paused":
				now := time.Now()
				if e := s.store.SetQuotaPaused(ctx, r.ID, &now); e != nil {
					t.Fatal(e)
				}
			case "zero":
				if _, e := s.store.DB().Exec(`UPDATE routes SET quota_bytes=0 WHERE id=?`, r.ID); e != nil {
					t.Fatal(e)
				}
			case "exhausted":
				if _, e := s.store.DB().Exec(`UPDATE routes SET quota_bytes=1 WHERE id=?`, r.ID); e != nil {
					t.Fatal(e)
				}
				if e := s.store.RecordTraffic(ctx, r.ID, 0, 100, 0, time.Now().Format("2006-01-02"), true); e != nil {
					t.Fatal(e)
				}
			}
			if kind == "exhausted" {
				if e := s.store.RecordTraffic(ctx, r.ID, 0, 200, 0, time.Now().Format("2006-01-02"), true); e != nil {
					t.Fatal(e)
				}
			}
			calls := 0
			_, err := s.startRoute(ctx, r.ID, func(context.Context, int64) (*applier.Result, error) {
				calls++
				if kind == "during-apply" {
					now := time.Now()
					if e := s.store.SetQuotaPaused(ctx, r.ID, &now); e != nil {
						t.Fatal(e)
					}
				}
				return successfulApply(), nil
			})
			if !errors.Is(err, ErrRouteQuota) {
				t.Fatalf("expected quota error: %v", err)
			}
			if kind != "during-apply" && calls != 0 {
				t.Fatal("exhausted route deployed")
			}
			current, e := s.store.RouteByID(ctx, r.ID)
			if e != nil || current.Enabled {
				t.Fatal("quota route enabled")
			}
		})
	}
}
