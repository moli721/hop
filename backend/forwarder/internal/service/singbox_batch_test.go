package service

import (
	"fmt"
	"io"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/sshtest"
)

func addUser(t *testing.T, s *Service, u model.SingBoxUser) *model.SingBoxUser {
	t.Helper()
	now := time.Now().UTC()
	u.Protocol, u.ServiceName, u.ConfigPath, u.ConfigBlob = model.SingBoxSS2022, "pending", "pending", []byte("x")
	u.PeriodDays, u.PeriodStartedAt, u.PeriodEndsAt = 30, now, now.Add(30*24*time.Hour)
	if u.Source == "" {
		u.Source = model.SingBoxManaged
	}
	if err := s.store.CreateSingBoxUser(t.Context(), &u); err != nil {
		t.Fatal(err)
	}
	u.ServiceName = "hop-forwarder-singbox-" + strconv.FormatInt(u.ID, 10)
	if err := s.store.UpdateSingBoxUser(t.Context(), &u); err != nil {
		t.Fatal(err)
	}
	return &u
}

func TestBatchChangesProxyNodes(t *testing.T) {
	const gb = int64(1) << 30
	ctx := t.Context()
	s := newMachineService(t)
	now := time.Now().UTC().Truncate(time.Second)
	a, b := seedMachine(t, s, "A", sshtest.Succeed), seedMachine(t, s, "B", sshtest.Succeed)
	active := addUser(t, s, model.SingBoxUser{NodeID: a.ID, Name: "active", Port: 30001, Enabled: true, BaseQuotaBytes: 100 * gb, ExpiresAt: now.AddDate(0, 0, 10)})
	expired := addUser(t, s, model.SingBoxUser{NodeID: b.ID, Name: "expired", Port: 30001, BaseQuotaBytes: 200 * gb, ExpiresAt: now.AddDate(0, 0, -5), Status: model.SingBoxStatusExpired})
	forever := addUser(t, s, model.SingBoxUser{NodeID: b.ID, Name: "forever", Port: 30002, Enabled: true})
	foreign := addUser(t, s, model.SingBoxUser{NodeID: b.ID, Name: "foreign", Port: 30003, Source: model.SingBoxExternal, BaseQuotaBytes: 1})
	ids := []int64{active.ID, expired.ID, forever.ID, active.ID} // one of them twice
	user := func(u *model.SingBoxUser) *model.SingBoxUser {
		t.Helper()
		got, err := s.store.SingBoxUserByID(ctx, u.ID)
		if err != nil {
			t.Fatal(err)
		}
		return got
	}
	batch := func(in SingBoxBatch, succeeded, failed, skipped int) *SingBoxBatchResult {
		t.Helper()
		if in.UserIDs == nil {
			in.UserIDs = ids
		}
		r, err := s.BatchSingBoxUsers(ctx, in)
		if err != nil {
			t.Fatalf("%s: %v", in.Action, err)
		}
		if r.SucceededCount != succeeded || r.FailedCount != failed || r.SkippedCount != skipped ||
			r.RequestedCount != succeeded+failed+skipped || r.OK != (failed == 0) {
			t.Fatalf("%s: %+v", in.Action, r)
		}
		return r
	}

	// An expired node counts from now and runs again; one without an end keeps it.
	batch(SingBoxBatch{Action: " Extend_Expiry ", DaysDelta: 30}, 2, 0, 1)
	if got := user(active).ExpiresAt; !got.Equal(now.AddDate(0, 0, 40)) {
		t.Fatalf("active until %s", got)
	}
	if got := user(expired); !got.Enabled || got.ExpiresAt.Before(now.Add(30*24*time.Hour)) || got.ExpiresAt.After(now.Add(30*24*time.Hour+time.Minute)) {
		t.Fatalf("expired one: %+v", got)
	}

	bytes := 50 * gb
	batch(SingBoxBatch{Action: "top_up", Bytes: &bytes}, 2, 0, 1)
	bytes = 20 * gb
	batch(SingBoxBatch{Action: "reduce_quota", Bytes: &bytes}, 2, 0, 1)
	if got := user(active); got.TopUpBytes != 30*gb || got.BaseQuotaBytes != 100*gb {
		t.Fatalf("quota %d + %d", got.BaseQuotaBytes, got.TopUpBytes)
	}
	bytes = 1000 * gb
	if r := batch(SingBoxBatch{Action: "reduce_quota", Bytes: &bytes}, 0, 2, 1); r.Failed[0].Name != "active" || r.Failed[0].Error == "" {
		t.Fatalf("failed %+v", r.Failed)
	}
	bytes = 0
	batch(SingBoxBatch{Action: "set_quota", Bytes: &bytes}, 3, 0, 0)
	if got := user(active); got.QuotaBytes() != 0 || !got.ExpiresAt.Equal(now.AddDate(0, 0, 40)) || !got.Enabled {
		t.Fatalf("without a limit: %+v", got)
	}

	batch(SingBoxBatch{Action: "disable"}, 3, 0, 0)
	if user(active).Enabled {
		t.Fatal("still enabled")
	}
	batch(SingBoxBatch{Action: "enable"}, 3, 0, 0)
	batch(SingBoxBatch{Action: "reset_usage"}, 3, 0, 0)
	batch(SingBoxBatch{Action: "set_expiry", Permanent: true}, 3, 0, 0)
	if got := user(active); !got.ExpiresAt.IsZero() || !got.Enabled {
		t.Fatalf("not permanent: %+v", got)
	}

	// What Hop did not make is only ever forgotten, and what is gone is no failure.
	batch(SingBoxBatch{Action: "enable", UserIDs: []int64{foreign.ID, 9999}}, 0, 1, 1)
	batch(SingBoxBatch{Action: "delete", UserIDs: append(ids, foreign.ID, 9999)}, 4, 0, 1)
	if left, err := s.store.ListSingBoxUsers(ctx); err != nil || len(left) != 0 {
		t.Fatalf("left %+v, %v", left, err)
	}
}

func TestBatchRefusesNonsense(t *testing.T) {
	now := time.Now()
	zero, minus, past := int64(0), int64(-1), now.Add(-time.Hour)
	one := []int64{1}
	for name, in := range map[string]SingBoxBatch{
		"nobody":         {Action: "delete"},
		"too many":       {Action: "delete", UserIDs: slices.Repeat(one, maxBatchUsers+1)},
		"no such id":     {Action: "delete", UserIDs: []int64{0}},
		"no action":      {UserIDs: one},
		"no days":        {UserIDs: one, Action: "extend_expiry"},
		"too many days":  {UserIDs: one, Action: "extend_expiry", DaysDelta: 3651},
		"past expiry":    {UserIDs: one, Action: "set_expiry", ExpiresAt: &past},
		"no expiry":      {UserIDs: one, Action: "set_expiry"},
		"no bytes":       {UserIDs: one, Action: "top_up"},
		"zero bytes":     {UserIDs: one, Action: "reduce_quota", Bytes: &zero},
		"negative quota": {UserIDs: one, Action: "set_quota", Bytes: &minus},
	} {
		if err := in.check(now); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	most := SingBoxBatch{Action: "delete", UserIDs: slices.Repeat(one, maxBatchUsers)}
	if err := most.check(now); err != nil || maxBatchUsers != 200 {
		t.Fatal(err)
	}
}

func TestExtendingAnExpiry(t *testing.T) {
	now := time.Date(2026, 1, 2, 3, 4, 5, 600, time.UTC)
	day := 24 * time.Hour
	for _, c := range []struct {
		name    string
		batch   SingBoxBatch
		expires time.Time
		want    time.Time // zero: skipped
	}{
		{"longer", SingBoxBatch{DaysDelta: 1.5}, now.Add(day), now.Add(5 * day / 2)},
		{"shorter", SingBoxBatch{DaysDelta: -1}, now.Add(3 * day), now.Add(2 * day)},
		{"shorter than now", SingBoxBatch{DaysDelta: -3}, now.Add(3 * day), time.Time{}},
		{"expired", SingBoxBatch{DaysDelta: 2}, now.Add(-9 * day), now.Add(2 * day)},
		{"expired, shorter", SingBoxBatch{DaysDelta: -2}, now.Add(-9 * day), time.Time{}},
		{"permanent", SingBoxBatch{DaysDelta: 2}, time.Time{}, time.Time{}},
		{"permanent, included", SingBoxBatch{DaysDelta: 2, ApplyToPermanent: true}, time.Time{}, now.Add(2 * day)},
		{"permanent, included, shorter", SingBoxBatch{DaysDelta: -2, ApplyToPermanent: true}, time.Time{}, time.Time{}},
	} {
		got, err := c.batch.extended(c.expires, now)
		if _, skipped := err.(batchSkip); skipped != c.want.IsZero() || (!skipped && !got.Equal(c.want.Truncate(time.Second))) {
			t.Errorf("%s: %s, %v", c.name, got, err)
		}
	}
}

// Four machines at a time, and on each of them one node after the other.
func TestBatchWorksOnFourMachinesAtOnce(t *testing.T) {
	s := newMachineService(t)
	var machines, most atomic.Int32
	var mu sync.Mutex
	var ids []int64
	arrived := 0
	full := make(chan struct{})
	for i := range 6 {
		var here atomic.Int32
		n := seedMachine(t, s, fmt.Sprintf("m%d", i), func(command string, _ io.Reader, _ io.Writer) int {
			if !strings.Contains(command, "hop-forwarder-singbox-") {
				return 0
			}
			if here.Add(1) > 1 {
				t.Error("two nodes of one machine at a time")
			}
			defer here.Add(-1)
			now := machines.Add(1)
			defer machines.Add(-1)
			for old := most.Load(); now > old && !most.CompareAndSwap(old, now); old = most.Load() {
			}
			mu.Lock()
			if arrived++; arrived == batchConcurrency {
				close(full)
			}
			mu.Unlock()
			select {
			case <-full: // everybody who may work at once is here
			case <-time.After(3 * time.Second):
				t.Error("fewer machines at a time than allowed")
			}
			time.Sleep(20 * time.Millisecond)
			return 0
		})
		for port := range 2 {
			ids = append(ids, addUser(t, s, model.SingBoxUser{NodeID: n.ID, Name: fmt.Sprintf("u%d", port), Port: 30000 + port, Enabled: true}).ID)
		}
	}
	r, err := s.BatchSingBoxUsers(t.Context(), SingBoxBatch{Action: "disable", UserIDs: ids})
	if err != nil || r.SucceededCount != 12 {
		t.Fatalf("%+v, %v", r, err)
	}
	if got := most.Load(); got != 4 || batchConcurrency != 4 {
		t.Fatalf("%d machines at once", got)
	}
}
