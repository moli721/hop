package service

import (
	"context"
	"errors"
	"log/slog"
	"strings"
	"testing"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/cryptox"
	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/store"
	"github.com/moli721/hop/backend/forwarder/internal/storetest"
)

func newReinstallService(t *testing.T) *Service {
	t.Helper()
	st, err := store.Open(context.Background(), storetest.Path(t))
	if err != nil {
		t.Fatalf("open store: %v", err)
	}
	t.Cleanup(func() { st.Close() })
	// The applier is deliberately left nil: these tests assert on paths that
	// must never dial a machine, so touching it is a panic rather than a
	// silently-passing test. The logger is real because deleteRoute reports
	// leftovers through it.
	s := &Service{store: st, log: slog.Default()}
	s.jobs = newRouteJobs(s)
	return s
}

func seedReinstallNode(t *testing.T, s *Service) *model.Node {
	t.Helper()
	n := &model.Node{
		Name:         "香港中转",
		Host:         "203.0.113.9",
		SSHPort:      22,
		SSHUser:      "root",
		AuthType:     model.AuthPassword,
		AuthSecret:   []byte("old-sealed-password"),
		PortStart:    10000,
		PortEnd:      20000,
		HostKey:      "ssh-ed25519 AAAAOLD original-host-key",
		Arch:         "amd64",
		OSID:         "debian",
		InitSystem:   model.InitSystemd,
		RealmVersion: "2.9.4",
	}
	if err := storetest.CreateNode(context.Background(), s.store, n); err != nil {
		t.Fatalf("seed node: %v", err)
	}
	return n
}

func reinstallToken(node int64) *store.EnrollToken {
	return &store.EnrollToken{
		Token: "tok",
		// Deliberately different from the node's own values: a ticket can be
		// minutes old and the operator may have corrected the address since.
		NodeID:        node,
		Host:          "198.51.100.1",
		SSHPort:       2222,
		SSHUser:       "someone",
		PortStart:     1,
		PortEnd:       65535,
		PrivateKey:    []byte("new-sealed-key"),
		AuthorizedKey: "ssh-ed25519 AAAANEW hop-forwarder",
		ExpiresAt:     time.Now().UTC().Add(time.Hour),
	}
}

func addMachine(t *testing.T, s *Service, name string) int64 {
	t.Helper()
	id, err := storetest.AddMachine(t.Context(), s.store, name)
	if err != nil {
		t.Fatal(err)
	}
	return id
}

var reinstallReport = EnrollReport{
	Arch:         "arm64",
	OSID:         "alpine",
	InitSystem:   "openrc",
	RealmVersion: "2.9.5",
}

// A reinstall must land on the node that already exists. Creating a second one
// is the failure that matters: the original stays unreachable, every route
// keeps pointing at it, and the panel looks like it succeeded.
func TestApplyEnrollmentReusesTargetNodeAndKeepsRoutes(t *testing.T) {
	ctx := context.Background()
	s := newReinstallService(t)
	node := seedReinstallNode(t, s)

	route := &model.Route{
		Name:      "香港转台湾",
		Slug:      "hk-tw",
		Target:    "203.0.113.200:443",
		Protocol:  model.ProtocolTCP,
		Enabled:   true,
		EntryPort: 10001,
		Hops:      []model.RouteHop{{NodeID: node.ID, HopOrder: 0, RelayPort: 10001}},
	}
	if err := s.store.CreateRoute(ctx, route); err != nil {
		t.Fatalf("seed route: %v", err)
	}

	reinstalled, err := s.applyEnrollment(ctx, reinstallToken(node.ID), reinstallReport, model.InitOpenRC)
	if err != nil {
		t.Fatalf("applyEnrollment: %v", err)
	}
	if !reinstalled {
		t.Error("带目标节点的券应当被标记为重装")
	}
	nodes, err := s.store.ListNodes(ctx)
	if err != nil {
		t.Fatalf("list nodes: %v", err)
	}
	if len(nodes) != 1 {
		t.Fatalf("重装不该新增节点，现在有 %d 个", len(nodes))
	}

	routes, err := s.store.RoutesOnNode(ctx, node.ID)
	if err != nil {
		t.Fatalf("routes on node: %v", err)
	}
	if len(routes) != 1 {
		t.Fatalf("链路应当仍挂在这个节点上，实际 %d 条", len(routes))
	}

	fresh, err := s.store.NodeByID(ctx, node.ID)
	if err != nil {
		t.Fatalf("reload node: %v", err)
	}
	// Replaced, because the reinstall invalidated them.
	if fresh.HostKey != "" {
		t.Errorf("主机指纹没清空，重装后的机器会因指纹不符连不上: %q", fresh.HostKey)
	}
	if string(fresh.AuthSecret) != "new-sealed-key" {
		t.Errorf("私钥没换成券里的新私钥: %q", fresh.AuthSecret)
	}
	if fresh.AuthType != model.AuthKey {
		t.Errorf("认证方式应改为密钥，实际 %q", fresh.AuthType)
	}
	if fresh.Arch != "arm64" || fresh.OSID != "alpine" || fresh.RealmVersion != "2.9.5" {
		t.Errorf("系统信息没按新机器刷新: %s/%s realm %s", fresh.OSID, fresh.Arch, fresh.RealmVersion)
	}
	// Kept, because they describe how to reach the machine and the node record
	// is newer than the ticket.
	if fresh.Name != "香港中转" || fresh.Host != "203.0.113.9" || fresh.SSHPort != 22 {
		t.Errorf("券里的旧值覆盖了节点自己的连接信息: %s %s:%d", fresh.Name, fresh.Host, fresh.SSHPort)
	}
	if fresh.PortStart != 10000 || fresh.PortEnd != 20000 {
		t.Errorf("端口池被券覆盖了: %d-%d", fresh.PortStart, fresh.PortEnd)
	}
}

// The ordinary path must stay untouched: a machine without forwarding gets a
// record of its own under the id it has in Hop.
func TestApplyEnrollmentTurnsForwardingOn(t *testing.T) {
	s := newReinstallService(t)
	id := addMachine(t, s, "new")

	reinstalled, err := s.applyEnrollment(t.Context(), reinstallToken(id), reinstallReport, model.InitOpenRC)
	if err != nil || reinstalled {
		t.Fatalf("reinstalled %v, %v", reinstalled, err)
	}
	got, err := s.store.NodeByID(t.Context(), id)
	if err != nil || got.Name != "new" || got.Host != "198.51.100.1" || got.SSHPort != 2222 {
		t.Errorf("新建节点应当用券里的连接信息，实际 %+v, %v", got, err)
	}
}

func TestEnrollTicketDefaultsAndValidation(t *testing.T) {
	ctx := t.Context()
	s := newReinstallService(t)
	sealer, err := cryptox.NewSealer(make([]byte, 32))
	if err != nil {
		t.Fatal(err)
	}
	s.sealer = sealer
	id := addMachine(t, s, "机器 A")
	for _, req := range []EnrollRequest{
		{Host: "host\u2003name"}, {SSHPort: -1}, {SSHPort: 65536}, {ViaNodeID: &id},
		{PortStart: 1}, {PortEnd: 1}, {PortStart: 10, PortEnd: 9}, {PortStart: 1, PortEnd: 65536},
	} {
		req.NodeID = id
		if _, err := s.CreateEnrollTicket(ctx, req); err == nil {
			t.Errorf("created ticket with invalid request %+v", req)
		}
	}
	if _, err := s.CreateEnrollTicket(ctx, EnrollRequest{NodeID: 4242}); !errors.Is(err, store.ErrNotFound) {
		t.Fatalf("ticket for an unknown machine: %v", err)
	}
	ticket, err := s.CreateEnrollTicket(ctx, EnrollRequest{NodeID: id})
	if err != nil {
		t.Fatal(err)
	}
	stored, err := s.store.EnrollTokenByValue(ctx, ticket.Token)
	if err != nil {
		t.Fatal(err)
	}
	if stored.Host != "" || stored.SSHPort != 0 || stored.SSHUser != "root" ||
		stored.PortStart != 10000 || stored.PortEnd != 65535 || !strings.HasSuffix(stored.AuthorizedKey, " hop-forwarder-机器 A") {
		t.Fatalf("defaults %+v", stored)
	}

	ticket, err = s.CreateEnrollTicket(ctx, EnrollRequest{NodeID: id, Host: " nat.example ", SSHPort: 2222, SSHUser: "ops", PortStart: 1, PortEnd: 1})
	if err != nil {
		t.Fatal(err)
	}
	out, err := s.consumeEnrollTicket(ctx, EnrollReport{Token: ticket.Token, InitSystem: "systemd", RemoteIP: "192.0.2.1", SSHPort: 22})
	if err != nil || out.NodeID != id || out.Name != "机器 A" || out.Reinstalled {
		t.Fatalf("outcome %+v, %v", out, err)
	}
	node, err := s.store.NodeByID(ctx, id)
	if err != nil || node.Host != "nat.example" || node.SSHPort != 2222 || node.SSHUser != "ops" {
		t.Fatalf("manual overrides not applied: %+v, %v", node, err)
	}

	// Forwarding already on: the stored settings win over the request.
	ticket, err = s.CreateEnrollTicket(ctx, EnrollRequest{NodeID: id, Host: "other.example", SSHPort: 1})
	if err != nil {
		t.Fatal(err)
	}
	if stored, err = s.store.EnrollTokenByValue(ctx, ticket.Token); err != nil || stored.Host != "nat.example" || stored.SSHPort != 2222 || stored.PortEnd != 1 {
		t.Fatalf("reinstall ticket %+v, %v", stored, err)
	}
}

// What the ticket leaves open is taken from the machine. The panel sits behind
// a proxy, so the address the machine found for itself comes first.
func TestEnrollmentFillsInWhatTheMachineReports(t *testing.T) {
	s := newReinstallService(t)
	enroll := func(report EnrollReport) (*model.Node, error) {
		token := reinstallToken(addMachine(t, s, "edge"))
		token.Host, token.SSHPort = "", 0
		if _, err := s.applyEnrollment(t.Context(), token, report, model.InitSystemd); err != nil {
			return nil, err
		}
		return s.store.NodeByID(t.Context(), token.NodeID)
	}
	for _, host := range []string{"", "0.0.0.0", "::", "invalid"} {
		if _, err := enroll(EnrollReport{RemoteIP: host}); !errors.Is(err, model.ErrNodeHostEmpty) {
			t.Errorf("invalid address %q: %v", host, err)
		}
	}
	for reported, want := range map[int]int{0: 22, 65536: 22, -1: 22, 1: 1, 65535: 65535} {
		node, err := enroll(EnrollReport{RemoteIP: " 2001:db8::1 ", SSHPort: reported})
		if err != nil || node.Host != "2001:db8::1" || node.SSHPort != want {
			t.Errorf("reported port %d: %+v, %v", reported, node, err)
		}
	}
	for _, tc := range []struct{ public, want string }{
		{"203.0.113.9", "203.0.113.9"}, {"", "172.26.0.1"}, {"10.0.0.8", "172.26.0.1"}, {"$(id)", "172.26.0.1"},
	} {
		node, err := enroll(EnrollReport{RemoteIP: "172.26.0.1", PublicIP: tc.public})
		if err != nil || node.Host != tc.want {
			t.Errorf("reported %q: %+v, %v", tc.public, node, err)
		}
	}
}

func TestEnrollmentTicketWorksOnce(t *testing.T) {
	s := newReinstallService(t)
	token := reinstallToken(addMachine(t, s, "node"))
	if err := s.store.CreateEnrollToken(t.Context(), token); err != nil {
		t.Fatal(err)
	}
	results := make(chan error, 2)
	for range 2 {
		go func() {
			_, err := s.consumeEnrollTicket(t.Context(), EnrollReport{Token: token.Token, InitSystem: "systemd"})
			results <- err
		}()
	}
	first, second := <-results, <-results
	if first != nil {
		first, second = second, first
	}
	if first != nil || !errors.Is(second, ErrEnrollTokenInvalid) {
		t.Fatalf("want one success and one spent ticket, got %v, %v", first, second)
	}
}

// 删除链路时对着一台已知离线的机器拨号，等满 SSH 超时也改变不了结果，只会把
// 删除请求拖成「处理中」然后失败 —— 这正是 CDT-HK 换 IP 之后删不掉的原因。
//
// 这里把 applier 留成 nil：只要还去拨号就会 panic，所以这条测试守的是「一次
// 都不许碰 applier」，而不只是返回值对不对。
func TestDeleteRouteSkipsDialForOfflineNodeAndStillDeletes(t *testing.T) {
	ctx := context.Background()
	s := newReinstallService(t)

	node := seedReinstallNode(t, s)
	node.Status = model.StatusOffline
	if err := s.store.UpdateNode(ctx, node); err != nil {
		t.Fatalf("置为离线: %v", err)
	}

	route := &model.Route{
		Name: "要删掉的链路", Slug: "to-delete", Target: "203.0.113.9:443",
		Protocol: model.ProtocolTCP, Enabled: true, EntryPort: 10001,
		Hops: []model.RouteHop{{NodeID: node.ID, HopOrder: 0, RelayPort: 10001}},
	}
	if err := s.store.CreateRoute(ctx, route); err != nil {
		t.Fatalf("建链路: %v", err)
	}

	leftovers, err := s.deleteRoute(ctx, route.ID)
	if err != nil {
		t.Fatalf("删除应当成功（机器没了也要删得掉）: %v", err)
	}

	// 删除必须真的发生，而不是因为清理失败就把链路留下。
	if _, err := s.store.RouteByID(ctx, route.ID); err == nil {
		t.Fatal("链路还在，删除没生效")
	}
	// 机器上的 realm 没被清掉这件事必须如实报出来，不能默默吞掉。
	if len(leftovers) != 1 {
		t.Fatalf("应当报出 1 条未清理项，实际 %d 条", len(leftovers))
	}
	if leftovers[0].NodeName != node.Name {
		t.Errorf("未清理项指向的节点不对: %q", leftovers[0].NodeName)
	}
}
