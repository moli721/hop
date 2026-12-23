package api

import (
	"fmt"
	"io"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/service"
	"github.com/moli721/hop/backend/forwarder/internal/sshtest"
)

func workOf(t *testing.T, srv *Server, query string) service.RouteWork {
	t.Helper()
	return decode[service.RouteWork](t, admin(t, srv.Handler(), 200, "GET", "/api/routes/state"+query, nil))
}

func routeNames(t *testing.T, srv *Server) string {
	t.Helper()
	var names []string
	for _, r := range decode[[]model.Route](t, admin(t, srv.Handler(), 200, "GET", "/api/routes", nil)) {
		names = append(names, r.Name)
	}
	return strings.Join(names, ",")
}

// A deleted route is gone from every page before its machines are cleaned up.
func TestDeleteRouteAnswersAtOnce(t *testing.T) {
	srv, st := newTestServer(t)
	h := srv.Handler()
	release := make(chan struct{})
	node := addMachine(t, st, "HK", heldMachine(release))
	gone := addRoute(t, st, "gone", 12000, true, node.ID)
	kept := addRoute(t, st, "kept", 12001, true, node.ID)

	path := fmt.Sprintf("/api/routes/%d", gone.ID)
	w := admin(t, h, 200, "DELETE", path, nil)
	if got := strings.TrimSpace(w.Body.String()); got != `{"leftovers":[],"ok":true}` {
		t.Fatal(got)
	}
	if names := routeNames(t, srv); names != "kept" {
		t.Fatalf("still listed: %s", names)
	}
	admin(t, h, 404, "GET", path, nil)
	admin(t, h, 404, "POST", path+"/apply", nil)
	admin(t, h, 200, "PUT", "/api/routes/order", map[string]any{"ids": []int64{kept.ID}})
	if work := workOf(t, srv, ""); len(work.DeletingIDs) != 1 || work.DeletingIDs[0] != gone.ID {
		t.Fatalf("%+v", work)
	}
	if _, err := st.RouteByID(t.Context(), gone.ID); err != nil {
		t.Fatal("forgotten before the machine was cleaned up", err)
	}

	close(release)
	eventually(t, "the clean-up", func() bool { return len(workOf(t, srv, "").DeletingIDs) == 0 })
	work := workOf(t, srv, "?since=0")
	if len(work.Events) != 1 || work.Events[0].Kind != "delete_done" || !work.Events[0].OK || work.Events[0].RouteName != "gone" {
		t.Fatalf("%+v", work)
	}
	if later := workOf(t, srv, fmt.Sprintf("?since=%d", work.Seq)); len(later.Events) != 0 {
		t.Fatalf("told twice: %+v", later)
	}
	admin(t, h, 400, "GET", "/api/routes/state?since=-1", nil)
	if len(audits(t, st, "route.delete")) != 1 || len(audits(t, st, "route.delete_leftovers")) != 0 {
		t.Fatal("audit")
	}
}

// What a machine that is down keeps is written to the audit log by name.
func TestDeleteRouteRecordsLeftovers(t *testing.T) {
	srv, st := newTestServer(t)
	node := addMachine(t, st, "SG-Edge", sshtest.Succeed)
	if err := st.SetNodeStatus(t.Context(), node.ID, model.StatusOffline, nil); err != nil {
		t.Fatal(err)
	}
	route := addRoute(t, st, "route", 12000, true, node.ID)
	admin(t, srv.Handler(), 200, "DELETE", fmt.Sprintf("/api/routes/%d", route.ID), nil)
	eventually(t, "the event", func() bool { return len(workOf(t, srv, "").Events) == 1 })
	if e := workOf(t, srv, "").Events[0]; e.Kind != "delete_leftovers" || !strings.Contains(e.Message, "SG-Edge") {
		t.Fatalf("%+v", e)
	}
	entries := audits(t, st, "route.delete_leftovers")
	if len(entries) != 1 || entries[0].Actor != "admin" || entries[0].IP != "192.0.2.3" ||
		entries[0].Target != fmt.Sprint(route.ID) || !strings.Contains(entries[0].Detail, "SG-Edge（") {
		t.Fatalf("%+v", entries)
	}
	if _, err := st.RouteByID(t.Context(), route.ID); err == nil {
		t.Fatal("the route is still there")
	}
}

// A save says whether the machines are being updated.
func TestSavingARouteSaysWhetherItIsDeployed(t *testing.T) {
	srv, st := newTestServer(t)
	h := srv.Handler()
	// It tells which ports are taken, and nothing else works.
	node := addMachine(t, st, "HK", func(command string, _ io.Reader, _ io.Writer) int {
		if strings.Contains(command, "ss -") {
			return 0
		}
		return 1
	})
	route := map[string]any{"name": "route", "node_ids": []int64{node.ID}, "target": "example.com:443", "protocol": "tcp", "entry_port": 12000, "enabled": true}

	w := admin(t, h, 201, "POST", "/api/routes", route)
	id := decode[model.Route](t, w).ID
	if got := w.Header().Get("X-Hop-Auto-Apply"); got != "queued" {
		t.Fatalf("%q", got)
	}
	eventually(t, "the failure", func() bool { return workOf(t, srv, "").RouteErrors[id] != "" })
	if reason := workOf(t, srv, "").RouteErrors[id]; !strings.Contains(reason, "HK") {
		t.Fatalf("does not say which machine: %s", reason)
	}

	route["enabled"] = false
	w = admin(t, h, 200, "PUT", fmt.Sprintf("/api/routes/%d", id), route)
	if got := w.Header().Get("X-Hop-Auto-Apply"); got != "skipped" {
		t.Fatalf("%q", got)
	}
	if errs := workOf(t, srv, "").RouteErrors; len(errs) != 0 {
		t.Fatalf("a stopped route still shows %v", errs)
	}
	delete(route, "name")
	if w = admin(t, h, 400, "POST", "/api/routes", route); w.Header().Get("X-Hop-Auto-Apply") != "" {
		t.Fatal("a refused save claims a deployment")
	}
	if len(audits(t, st, "route.create")) != 1 || len(audits(t, st, "route.update")) != 1 {
		t.Fatal("audit")
	}
}

func TestStoppedRouteMustBeStartedNotApplied(t *testing.T) {
	srv, st := newTestServer(t)
	h := srv.Handler()
	node := addMachine(t, st, "relay", sshtest.Succeed)
	r := addRoute(t, st, "stopped", 10001, false, node.ID)
	admin(t, h, 409, "POST", fmt.Sprintf("/api/routes/%d/apply", r.ID), nil)

	now := time.Now()
	if err := st.SetQuotaPaused(t.Context(), r.ID, &now); err != nil {
		t.Fatal(err)
	}
	admin(t, h, 409, "POST", fmt.Sprintf("/api/routes/%d/start", r.ID), nil)
	if got, err := st.RouteByID(t.Context(), r.ID); err != nil || got.Enabled {
		t.Fatal("route enabled past its quota", err)
	}
}

// Starting on a machine that cannot be reached is an answer, not an error, so
// the page can show which hop refused.
func TestStartReportsTheHopThatFailed(t *testing.T) {
	srv, st := newTestServer(t)
	node := addMachineAt(t, st, "HK", closedPort(t))
	r := addRoute(t, st, "route", 10001, false, node.ID)
	w := admin(t, srv.Handler(), 200, "POST", fmt.Sprintf("/api/routes/%d/start", r.ID), nil)
	out := decode[struct {
		Started bool
		Result  struct {
			Hops []struct {
				NodeName string `json:"node_name"`
				Error    string
			}
		}
	}](t, w)
	if out.Started || len(out.Result.Hops) != 1 || out.Result.Hops[0].NodeName != "HK" || out.Result.Hops[0].Error == "" {
		t.Fatalf("%s", w.Body)
	}
	if got, err := st.RouteByID(t.Context(), r.ID); err != nil || got.Enabled {
		t.Fatal("enabled without running", err)
	}
}

func TestReorderRoutes(t *testing.T) {
	srv := newTelegramServer(t)
	st := srv.svc.Store()
	h := srv.Handler()
	node := addMachine(t, st, "node", sshtest.Succeed)
	first, second := addRoute(t, st, "first", 10001, true, node.ID), addRoute(t, st, "second", 10002, true, node.ID)
	const path = "/api/routes/order"
	for _, bad := range []struct {
		body   any
		status int
	}{
		{map[string]any{"ids": []int64{first.ID, first.ID}}, 400}, {map[string]any{"ids": []int64{0}}, 400},
		{map[string]any{"ids": []int64{}}, 409}, {map[string]any{"ids": []int64{first.ID, 9999}}, 409},
		{map[string]any{}, 400}, {map[string]any{"ids": nil}, 400},
	} {
		admin(t, h, bad.status, "PUT", path, bad.body)
	}
	admin(t, h, 200, "PUT", path, map[string]any{"ids": []int64{second.ID, first.ID}})
	if names := routeNames(t, srv); names != "second,first" {
		t.Fatal(names)
	}
	r := httptest.NewRequest("PUT", "/api/telegram/routes/order", strings.NewReader(fmt.Sprintf(`{"ids":[%d,%d]}`, first.ID, second.ID)))
	r.Header.Set("Authorization", "Bearer "+telegramLogin(t, srv))
	if w := serve(h, r); w.Code != 200 {
		t.Fatal(w.Code, w.Body)
	}
	if names := routeNames(t, srv); names != "first,second" {
		t.Fatal(names)
	}
	entries := audits(t, st, "routes.reorder")
	if len(entries) != 2 || entries[0].Actor != "telegram:42" || entries[1].Actor != "admin" {
		t.Fatalf("%+v", entries)
	}
}
