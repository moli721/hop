package store

import (
	"context"
	"errors"
	"strings"
	"testing"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/storetest"
)

func openTemp(t *testing.T) *Store {
	t.Helper()
	st, err := Open(t.Context(), storetest.Path(t))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { st.Close() })
	return st
}

func routeNamed(nodeID int64, name, slug string, port int, v6 bool) *model.Route {
	return &model.Route{
		Name: name, Slug: slug, Target: "203.0.113.9:443",
		Protocol: model.ProtocolTCP, Enabled: true, ListenIPv6: v6, EntryPort: port,
		Hops: []model.RouteHop{{NodeID: nodeID, HopOrder: 0, RelayPort: port}},
	}
}

func seedNode(t *testing.T, st *Store) *model.Node {
	t.Helper()
	node := &model.Node{
		Name: "入口", Host: "203.0.113.5", SSHPort: 22, SSHUser: "root",
		AuthType: model.AuthKey, AuthSecret: []byte("k"),
		PortStart: 10000, PortEnd: 20000,
	}
	if err := storetest.CreateNode(context.Background(), st, node); err != nil {
		t.Fatalf("建节点: %v", err)
	}
	return node
}

// v4 和 v6 是两套各自列出、各自统计的链路，名称只需在同一套里唯一。
func TestRouteNameIsUniquePerFamily(t *testing.T) {
	ctx := context.Background()
	st := openTemp(t)
	node := seedNode(t, st)

	if err := st.CreateRoute(ctx, routeNamed(node.ID, "Zouter-FAC-TW", "a", 10001, false)); err != nil {
		t.Fatalf("建 v4 链路: %v", err)
	}
	if err := st.CreateRoute(ctx, routeNamed(node.ID, "Zouter-FAC-TW", "b", 10002, true)); err != nil {
		t.Fatalf("v6 转发用了和 v4 相同的名称就被拒，两套本应互不相干: %v", err)
	}

	err := st.CreateRoute(ctx, routeNamed(node.ID, "Zouter-FAC-TW", "c", 10003, true))
	if !errors.Is(err, ErrConflict) {
		t.Fatalf("同一套里重名应当报冲突，实际 %v", err)
	}
	if !strings.Contains(err.Error(), "IPv6") || strings.Contains(err.Error(), "existing record") {
		t.Errorf("报错要说清是哪一套里重名，且不带英文尾巴: %q", err.Error())
	}

	// 把 v4 那条切成 v6，会和已有的 v6 同名链路撞上，同样要被拦住。
	routes, err := st.ListRoutes(ctx)
	if err != nil {
		t.Fatalf("列链路: %v", err)
	}
	for _, r := range routes {
		if r.Slug == "a" {
			r.ListenIPv6 = true
			if err := st.UpdateRoute(ctx, r); !errors.Is(err, ErrConflict) {
				t.Errorf("改成 v6 后与已有 v6 链路重名，应当报冲突，实际 %v", err)
			}
		}
	}
}
