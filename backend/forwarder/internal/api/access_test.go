package api

import (
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"

	"github.com/go-chi/chi/v5"

	"github.com/moli721/hop/backend/forwarder/internal/sshtest"
)

// endpoints lists everything under prefix, with ids filled in.
func endpoints(t *testing.T, h http.Handler, prefix string) [][2]string {
	t.Helper()
	var found [][2]string
	err := chi.Walk(h.(chi.Routes), func(method, route string, _ http.Handler, _ ...func(http.Handler) http.Handler) error {
		if strings.HasPrefix(route, prefix) {
			found = append(found, [2]string{method, strings.ReplaceAll(route, "{id}", "1")})
		}
		return nil
	})
	if err != nil || len(found) == 0 {
		t.Fatal(found, err)
	}
	return found
}

// What does not come through Hop, which says for whom it asks, gets nowhere.
func TestAdminEndpointsNeedAnActor(t *testing.T) {
	srv, st := newTestServer(t)
	h := srv.Handler()
	node := addMachine(t, st, "HK", sshtest.Succeed)
	route := addRoute(t, st, "route", 12000, true, node.ID)
	open := []string{"/api/telegram/", "/api/enroll/key", "/api/enroll/realm", "/api/enroll/report", "/api/agent/"}
	checked := 0
	for _, e := range endpoints(t, h, "/api/") {
		if slices.ContainsFunc(open, func(p string) bool { return strings.HasPrefix(e[1], p) }) {
			continue
		}
		checked++
		w := serve(h, httptest.NewRequest(e[0], e[1], strings.NewReader("{}")))
		if w.Code != http.StatusUnauthorized || !strings.Contains(w.Body.String(), "请先登录后台") {
			t.Errorf("%s %s: %d %s", e[0], e[1], w.Code, w.Body)
		}
	}
	if checked < 50 {
		t.Fatalf("only %d endpoints checked", checked)
	}
	if work := srv.svc.RouteWork(0); len(work.DeletingIDs) != 0 || len(work.SyncingIDs) != 0 {
		t.Fatalf("a refused request started work: %+v", work)
	}
	if _, err := st.RouteByID(t.Context(), route.ID); err != nil {
		t.Fatal("a refused request deleted the route", err)
	}
}

func TestHealthAndUnknownPaths(t *testing.T) {
	srv, _ := newTestServer(t)
	h := srv.Handler()
	if w := serve(h, httptest.NewRequest("GET", "/healthz", nil)); w.Code != 200 || strings.TrimSpace(w.Body.String()) != `{"ok":true}` {
		t.Fatal(w.Code, w.Body)
	}
	// The accounts, pages and scripts are Hop's.
	for _, path := range []string{"/", "/api/login", "/api/me", "/api/setup", "/api/account/password", "/install.sh"} {
		w := call(t, h, "GET", path, "admin", "192.0.2.1", nil)
		if w.Code != http.StatusNotFound || !strings.Contains(w.Header().Get("Content-Type"), "application/json") {
			t.Errorf("%s: %d %s", path, w.Code, w.Body)
		}
	}
}

// The Telegram page gets what its screens need and nothing that opens a shell,
// adds machines or hands out subscriptions.
func TestTelegramAllowlist(t *testing.T) {
	srv := newTelegramServer(t)
	h := srv.Handler()
	token := telegramLogin(t, srv)
	ask := func(method, path string) int {
		r := httptest.NewRequest(method, path, strings.NewReader("{}"))
		r.Header.Set("Authorization", "Bearer "+token)
		r.Header.Set("X-Hop-Actor", "admin") // must not widen anything
		return serve(h, r).Code
	}

	const prefix = "/api/telegram"
	allowed := map[[2]string]bool{}
	for _, e := range endpoints(t, h, prefix+"/") {
		allowed[[2]string{e[0], strings.TrimPrefix(e[1], prefix)}] = true
	}
	for _, e := range [][2]string{
		{"GET", "/nodes"}, {"PUT", "/nodes/1"}, {"POST", "/nodes/1/probe"}, {"POST", "/nodes/1/realm"}, {"POST", "/nodes/1/agent"},
		{"GET", "/routes"}, {"POST", "/routes"}, {"PUT", "/routes/order"}, {"GET", "/routes/state"}, {"DELETE", "/routes/1"}, {"POST", "/routes/1/apply"},
		{"GET", "/metrics"}, {"GET", "/singbox/users"}, {"POST", "/singbox/batch"}, {"GET", "/singbox/users/1/export"}, {"GET", "/subscriptions"},
	} {
		if !allowed[e] {
			t.Errorf("%s %s is not open to Telegram", e[0], e[1])
		}
	}
	for _, e := range [][2]string{
		{"POST", "/nodes"}, {"DELETE", "/nodes/1"}, {"POST", "/nodes/1/exec"}, {"GET", "/nodes/1/console"},
		{"GET", "/console/commands"}, {"POST", "/console/commands"}, {"DELETE", "/console/commands/1"}, {"POST", "/enroll/tickets"},
		{"POST", "/subscriptions"}, {"PATCH", "/subscriptions/1"}, {"DELETE", "/subscriptions/1"}, {"POST", "/subscriptions/1/reset-token"},
		{"GET", "/subscriptions/1/link"}, {"GET", "/subscriptions/1/preview"}, {"GET", "/subscriptions/candidates"},
		{"GET", "/audit"}, {"GET", "/traffic-audit"}, {"GET", "/events"},
		{"GET", "/alerts/settings"}, {"PUT", "/alerts/settings"}, {"POST", "/alerts/test"},
	} {
		if code := ask(e[0], prefix+e[1]); allowed[e] || code != http.StatusNotFound && code != http.StatusMethodNotAllowed {
			t.Errorf("%s %s is open to Telegram: %d", e[0], e[1], code)
		}
	}
	if code := ask("GET", prefix+"/nodes"); code != 200 {
		t.Fatalf("the session itself does not work: %d", code)
	}
	// A Telegram session is nothing outside its own part.
	r := httptest.NewRequest("GET", "/api/nodes", nil)
	r.Header.Set("Authorization", "Bearer "+token)
	if w := serve(h, r); w.Code != http.StatusUnauthorized {
		t.Fatal(w.Code)
	}
}
