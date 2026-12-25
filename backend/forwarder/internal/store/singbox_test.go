package store

import (
	"context"
	"testing"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/storetest"
)

func TestSingBoxTrafficAndPeriodRollover(t *testing.T) {
	ctx := context.Background()
	st, err := Open(ctx, storetest.Path(t))
	if err != nil {
		t.Fatal(err)
	}
	defer st.Close()
	node := &model.Node{Name: "n", Host: "127.0.0.1", SSHPort: 22, SSHUser: "root", AuthType: model.AuthPassword, AuthSecret: []byte("x"), PortStart: 10000, PortEnd: 10100}
	if err := storetest.CreateNode(ctx, st, node); err != nil {
		t.Fatal(err)
	}
	now := time.Now().UTC().Add(-31 * 24 * time.Hour)
	u := &model.SingBoxUser{NodeID: node.ID, Name: "alice", Protocol: model.SingBoxSS2022, Port: 10000, Enabled: true, Source: model.SingBoxManaged, ServiceName: "x", ConfigPath: "x", BaseQuotaBytes: 100, PeriodStartedAt: now, PeriodEndsAt: now.Add(30 * 24 * time.Hour), PeriodDays: 30}
	if err := st.CreateSingBoxUser(ctx, u); err != nil {
		t.Fatal(err)
	}
	if err := st.RecordSingBoxTraffic(ctx, u.ID, u.Port, [2]int64{60, 50}); err != nil {
		t.Fatal(err)
	}
	got, err := st.SingBoxUserByID(ctx, u.ID)
	if err != nil {
		t.Fatal(err)
	}
	if got.UsedBytes() != 110 || got.QuotaPausedAt == nil {
		t.Fatalf("quota not enforced: %+v", got)
	}
	if err := st.RollSingBoxPeriod(ctx, u.ID, time.Now().UTC()); err != nil {
		t.Fatal(err)
	}
	got, err = st.SingBoxUserByID(ctx, u.ID)
	if err != nil {
		t.Fatal(err)
	}
	if got.UsedBytes() != 0 || got.TopUpBytes != 0 {
		t.Fatalf("period did not reset: %+v", got)
	}
}

func TestReduceSingBoxQuotaUsesTopUpBeforeBase(t *testing.T) {
	ctx := context.Background()
	st, err := Open(ctx, storetest.Path(t))
	if err != nil {
		t.Fatal(err)
	}
	defer st.Close()
	node := &model.Node{Name: "n", Host: "127.0.0.1", SSHPort: 22, SSHUser: "root", AuthType: model.AuthPassword, AuthSecret: []byte("x"), PortStart: 10000, PortEnd: 10100}
	if err := storetest.CreateNode(ctx, st, node); err != nil {
		t.Fatal(err)
	}
	now := time.Now().UTC()
	u := &model.SingBoxUser{NodeID: node.ID, Name: "alice", Protocol: model.SingBoxSS2022, Port: 10000, Enabled: true, Source: model.SingBoxManaged, ServiceName: "x", ConfigPath: "x", BaseQuotaBytes: 100, TopUpBytes: 50, PeriodStartedAt: now, PeriodEndsAt: now.Add(30 * 24 * time.Hour), PeriodDays: 30}
	if err := st.CreateSingBoxUser(ctx, u); err != nil {
		t.Fatal(err)
	}
	if err := st.ReduceSingBoxQuota(ctx, u.ID, 30); err != nil {
		t.Fatal(err)
	}
	got, err := st.SingBoxUserByID(ctx, u.ID)
	if err != nil {
		t.Fatal(err)
	}
	if got.BaseQuotaBytes != 100 || got.TopUpBytes != 20 {
		t.Fatalf("reduction did not consume top-up first: %+v", got)
	}
	if err := st.ReduceSingBoxQuota(ctx, u.ID, 20); err != nil {
		t.Fatal(err)
	}
	got, err = st.SingBoxUserByID(ctx, u.ID)
	if err != nil {
		t.Fatal(err)
	}
	if got.BaseQuotaBytes != 100 || got.TopUpBytes != 0 {
		t.Fatalf("unexpected quota after top-up was removed: %+v", got)
	}
}

// Usage is added to what is stored at that moment, whatever anybody read
// before, and each byte once: a counter that started over, a port that moved
// and a reading that arrives late must not add any twice.
func TestSingBoxTrafficIsAddedOnce(t *testing.T) {
	ctx := t.Context()
	st, err := Open(ctx, storetest.Path(t))
	if err != nil {
		t.Fatal(err)
	}
	defer st.Close()
	node := &model.Node{Name: "n", Host: "127.0.0.1", SSHPort: 22, SSHUser: "root", AuthType: model.AuthPassword, AuthSecret: []byte("x"), PortStart: 10000, PortEnd: 10100}
	if err := storetest.CreateNode(ctx, st, node); err != nil {
		t.Fatal(err)
	}
	now := time.Now().UTC()
	u := &model.SingBoxUser{NodeID: node.ID, Name: "alice", Protocol: model.SingBoxSS2022, Port: 10000, Enabled: true, Source: model.SingBoxManaged, ServiceName: "x", ConfigPath: "x", ConfigBlob: []byte("old"), PeriodStartedAt: now, PeriodEndsAt: now.Add(30 * 24 * time.Hour), PeriodDays: 30}
	if err := st.CreateSingBoxUser(ctx, u); err != nil {
		t.Fatal(err)
	}
	step := func(name string, err error, in, out int64) {
		t.Helper()
		if err != nil {
			t.Fatal(name, err)
		}
		if got, err := st.SingBoxUserByID(ctx, u.ID); err != nil || got.UsedIn != in || got.UsedOut != out {
			t.Fatalf("%s: %d in, %d out, want %d and %d (%v)", name, got.UsedIn, got.UsedOut, in, out, err)
		}
	}
	record := func(port int, in, out int64) error {
		return st.RecordSingBoxTraffic(ctx, u.ID, port, [2]int64{in, out})
	}
	step("first", record(10000, 100, 200), 100, 200)
	step("same again", record(10000, 100, 200), 100, 200)
	step("more", record(10000, 150, 200), 150, 200)
	step("started over", record(10000, 30, 5), 180, 205)
	step("cleared", st.ResetSingBoxUsage(ctx, u.ID), 0, 0)
	step("goes on from there", record(10000, 40, 5), 10, 0)
	step("moved", st.MoveSingBoxPort(ctx, u.ID, 10000, 10001, []byte("old"), []byte("new"), &[2]int64{45, 9}), 15, 4)
	step("late reading of the old port", record(10000, 42, 6), 15, 4)
	step("new port", record(10001, 50, 1), 65, 5)
	if err := st.MoveSingBoxPort(ctx, u.ID, 10001, 10002, []byte("old"), []byte("newer"), &[2]int64{99, 99}); err == nil {
		t.Fatal("moved with a configuration that is not current")
	}
	step("refused move", nil, 65, 5)
}
