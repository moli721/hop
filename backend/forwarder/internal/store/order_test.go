package store

import (
	"errors"
	"reflect"
	"testing"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/storetest"
)

func routeIDs(t *testing.T, st *Store) []int64 {
	t.Helper()
	routes, err := st.ListRoutes(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	ids := []int64{}
	for _, r := range routes {
		ids = append(ids, r.ID)
	}
	return ids
}

func TestRouteOrderIsKept(t *testing.T) {
	ctx := t.Context()
	path := storetest.Path(t)
	st, err := Open(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	node := seedNode(t, st)
	z, b := routeNamed(node.ID, "z", "z", 10001, false), routeNamed(node.ID, "b", "b", 10002, false)
	for _, r := range []*model.Route{z, b} {
		if err := st.CreateRoute(ctx, r); err != nil {
			t.Fatal(err)
		}
	}
	if got := routeIDs(t, st); !reflect.DeepEqual(got, []int64{b.ID, z.ID}) {
		t.Fatalf("default order %v", got)
	}
	before, err := st.RouteByID(ctx, z.ID)
	if err != nil {
		t.Fatal(err)
	}
	want := []int64{z.ID, b.ID}
	if err := st.ReorderRoutes(ctx, want); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []struct {
		ids  []int64
		want error
	}{
		{[]int64{z.ID, z.ID}, ErrInvalidOrder}, {[]int64{0, b.ID}, ErrInvalidOrder}, {[]int64{-1, b.ID}, ErrInvalidOrder},
		{want[:1], ErrConflict}, {[]int64{z.ID, 9999}, ErrConflict}, {[]int64{z.ID, b.ID, 9999}, ErrConflict},
	} {
		if err := st.ReorderRoutes(ctx, bad.ids); !errors.Is(err, bad.want) {
			t.Fatalf("%v: error %v, want %v", bad.ids, err, bad.want)
		}
		if got := routeIDs(t, st); !reflect.DeepEqual(got, want) {
			t.Fatalf("invalid request changed order %v", got)
		}
	}
	after, err := st.RouteByID(ctx, z.ID)
	if err != nil || !reflect.DeepEqual(before, after) {
		t.Fatalf("reorder changed the route itself: %+v, %v", after, err)
	}

	// Saving a route keeps its place, and a new one goes last.
	if err := st.UpdateRoute(ctx, z); err != nil {
		t.Fatal(err)
	}
	a := routeNamed(node.ID, "a", "a", 10003, false)
	if err := st.CreateRoute(ctx, a); err != nil {
		t.Fatal(err)
	}
	st.Close()
	if st, err = Open(ctx, path); err != nil {
		t.Fatal(err)
	}
	defer st.Close()
	if got := routeIDs(t, st); !reflect.DeepEqual(got, append(want, a.ID)) {
		t.Fatalf("order after reopening %v", got)
	}
}

func TestRouteOrderIsSavedWholeOrNotAtAll(t *testing.T) {
	ctx := t.Context()
	st := openTemp(t)
	node := seedNode(t, st)
	first, second := routeNamed(node.ID, "a", "a", 10001, false), routeNamed(node.ID, "b", "b", 10002, false)
	for _, r := range []*model.Route{first, second} {
		if err := st.CreateRoute(ctx, r); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := st.db.ExecContext(ctx, `CREATE TRIGGER reject_order BEFORE UPDATE OF sort_order ON routes WHEN NEW.sort_order=1 BEGIN SELECT RAISE(ABORT, 'test failure'); END`); err != nil {
		t.Fatal(err)
	}
	if err := st.ReorderRoutes(ctx, []int64{second.ID, first.ID}); err == nil {
		t.Fatal("expected write failure")
	}
	if got := routeIDs(t, st); !reflect.DeepEqual(got, []int64{first.ID, second.ID}) {
		t.Fatalf("partially committed order %v", got)
	}
}

// The panel owns the machines' names and order. One without a place goes last.
func TestMachinesFollowThePanelsList(t *testing.T) {
	ctx := t.Context()
	st := openTemp(t)
	node := seedNode(t, st)
	other := &model.Node{Name: "other", Host: "192.0.2.2", SSHPort: 22, SSHUser: "root", AuthType: model.AuthKey, AuthSecret: []byte("k"), PortStart: 1, PortEnd: 2}
	if err := storetest.CreateNode(ctx, st, other); err != nil {
		t.Fatal(err)
	}
	if _, err := storetest.AddMachine(ctx, st, "only monitored"); err != nil {
		t.Fatal(err)
	}
	unplaced := seedNode(t, st)
	for _, change := range []struct {
		set string
		id  int64
	}{{`name='renamed', sort_order=9, public_ipv4='198.51.100.7'`, node.ID}, {`sort_order=3`, other.ID}} {
		if _, err := st.db.ExecContext(ctx, `UPDATE nodes SET `+change.set+` WHERE id=?`, change.id); err != nil {
			t.Fatal(err)
		}
	}
	nodes, err := st.ListNodes(ctx)
	if err != nil || len(nodes) != 3 || nodes[0].ID != other.ID || nodes[2].ID != unplaced.ID || nodes[1].Name != "renamed" || nodes[1].PublicIPv4 != "198.51.100.7" {
		t.Fatalf("machines %v, %v", nodes, err)
	}
}

func TestNodeMetricsComeFromTheMonitoring(t *testing.T) {
	ctx := t.Context()
	st := openTemp(t)
	fresh, stale := seedNode(t, st), seedNode(t, st)
	for id, age := range map[int64]int{fresh.ID: 5, stale.ID: 3600} {
		if _, err := st.DB().Exec(`UPDATE nodes SET metrics_at = unixepoch() - ?, uptime_seconds = 60, hardware_json = '{"vcpu": 2}',
			metrics_json = '{"cpu_percent": 7, "memory_total_bytes": 2048, "load_1": null, "rx_bytes_per_second": 1.5}' WHERE id = ?`, age, id); err != nil {
			t.Fatal(err)
		}
	}
	all, err := st.NodeMetrics(ctx)
	if err != nil || len(all) != 1 {
		t.Fatalf("got %v, %v", all, err)
	}
	m := all[fresh.ID]
	if *m.CPUPercent != 7 || *m.Cores != 2 || m.CPUModel != "" || *m.MemTotal != 2048 || m.MemUsed != nil || m.Load1 != nil || *m.UptimeSec != 60 || *m.NetRxRate != 1.5 {
		t.Fatalf("metrics = %+v", m)
	}
}
