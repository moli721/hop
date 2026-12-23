package api

import (
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/service"
	"github.com/moli721/hop/backend/forwarder/internal/sshtest"
	"github.com/moli721/hop/backend/forwarder/internal/storetest"
)

// Forwarding is turned on for a machine Hop already has. One that cannot be
// reached leaves nothing behind, and nothing tells the password.
func TestTurningForwardingOn(t *testing.T) {
	srv, st := newTestServer(t)
	h := srv.Handler()
	id, err := storetest.AddMachine(t.Context(), st, "HK")
	if err != nil {
		t.Fatal(err)
	}
	const secret = "never-show-this-password"
	body := map[string]any{"id": id, "host": "127.0.0.1", "ssh_port": closedPort(t), "ssh_user": "root", "auth_type": "password", "secret": secret, "port_start": 20000, "port_end": 20100}

	w := admin(t, h, http.StatusBadGateway, "POST", "/api/nodes", body)
	if !strings.Contains(w.Body.String(), "HK") || strings.Contains(w.Body.String(), secret) {
		t.Fatal(w.Body)
	}
	if nodes, err := st.ListNodes(t.Context()); err != nil || len(nodes) != 0 {
		t.Fatal("an unreachable machine was kept", nodes, err)
	}
	if len(audits(t, st, "node.create")) != 0 {
		t.Fatal("a machine that was not added is in the audit log")
	}

	for _, unknown := range []int64{0, id + 100} {
		body["id"] = unknown
		if w := call(t, h, "POST", "/api/nodes", "admin", "192.0.2.3", body); w.Code < 400 || w.Code >= 500 {
			t.Fatalf("machine %v: %d %s", unknown, w.Code, w.Body)
		}
	}
	body["id"], body["name"] = id, "names belong to Hop"
	admin(t, h, 400, "POST", "/api/nodes", body)
}

// Turning forwarding on also installs the monitoring probe when asked to. A
// program that could not be installed is a warning; the machine stays.
func TestTurningForwardingOnInstallsTheProbe(t *testing.T) {
	for _, tc := range []struct {
		name   string
		status int
	}{{"installed", 0}, {"refused", 3}} {
		t.Run(tc.name, func(t *testing.T) {
			srv, st := newTestServer(t)
			id, err := storetest.AddMachine(t.Context(), st, "HK")
			if err != nil {
				t.Fatal(err)
			}
			var ran atomic.Int32
			port := sshtest.Machine(t, func(command string, _ io.Reader, out io.Writer) int {
				switch {
				case strings.Contains(command, "uname -m"):
					fmt.Fprint(out, "x86_64\ndebian\nsystemd\n\nhk-1\n0\n\n")
				case strings.Contains(command, "install-the-probe"):
					ran.Add(1)
					return tc.status
				}
				return 0
			})
			w := admin(t, srv.Handler(), http.StatusCreated, "POST", "/api/nodes", map[string]any{
				"id": id, "host": "127.0.0.1", "ssh_port": port, "ssh_user": "root", "auth_type": "password", "secret": "pw",
				"port_start": 20000, "port_end": 20100, "skip_udp_probe": true, "probe_command": "install-the-probe",
			})
			got := decode[struct {
				Node struct {
					ID                 int64
					Name, Arch, Status string
				}
				Probe          struct{ Facts struct{ Hostname string } }
				ProbeInstalled bool `json:"probe_installed"`
				Warning        string
			}](t, w)
			if got.Node.ID != id || got.Node.Name != "HK" || got.Node.Arch != "amd64" || got.Node.Status != "online" || got.Probe.Facts.Hostname != "hk-1" || ran.Load() != 1 {
				t.Fatalf("%+v, ran %d: %s", got, ran.Load(), w.Body)
			}
			if installed := tc.status == 0; got.ProbeInstalled != installed || (got.Warning == "") != installed {
				t.Fatalf("%+v", got)
			}
			if len(audits(t, st, "node.create")) != 1 {
				t.Fatal("no audit entry")
			}
			admin(t, srv.Handler(), 409, "POST", "/api/nodes", map[string]any{
				"id": id, "host": "127.0.0.1", "ssh_port": port, "ssh_user": "root", "auth_type": "password", "secret": "pw", "port_start": 20000, "port_end": 20100,
			})
		})
	}
}

func TestUpdateNodeKeepsWhatIsLeftOut(t *testing.T) {
	srv, st := newTestServer(t)
	h := srv.Handler()
	jump := addMachine(t, st, "jump", sshtest.Succeed)
	node := addMachine(t, st, "HK", sshtest.Succeed)
	path := fmt.Sprintf("/api/nodes/%d", node.ID)

	w := admin(t, h, 200, "PUT", path, map[string]any{"via_node_id": jump.ID, "port_end": 30000})
	if strings.Contains(w.Body.String(), "secret") || strings.Contains(w.Body.String(), "machine-password") {
		t.Fatal(w.Body)
	}
	got, err := st.NodeByID(t.Context(), node.ID)
	if err != nil || got.ViaNodeID == nil || *got.ViaNodeID != jump.ID || got.PortEnd != 30000 ||
		got.Host != node.Host || got.SSHPort != node.SSHPort || got.PortStart != node.PortStart || string(got.AuthSecret) != string(node.AuthSecret) {
		t.Fatalf("%+v %v", got, err)
	}
	w = admin(t, h, 409, "DELETE", fmt.Sprintf("/api/nodes/%d", jump.ID), nil)
	if !strings.Contains(w.Body.String(), `"code":"node_in_use"`) {
		t.Fatal(w.Body)
	}
	admin(t, h, 200, "PUT", path, map[string]any{"via_node_id": nil})
	if got, err = st.NodeByID(t.Context(), node.ID); err != nil || got.ViaNodeID != nil {
		t.Fatalf("%+v %v", got, err)
	}
	admin(t, h, 404, "PUT", "/api/nodes/9999", map[string]any{})
}

// Hop first asks without force and offers to drop the record only when the
// machine does not answer.
func TestTurningForwardingOff(t *testing.T) {
	srv, st := newTestServer(t)
	h := srv.Handler()
	node := addMachineAt(t, st, "HK", closedPort(t))
	path := fmt.Sprintf("/api/nodes/%d", node.ID)
	route := addRoute(t, st, "route", 12000, true, node.ID)
	for _, query := range []string{"", "?force=1"} {
		if w := admin(t, h, 409, "DELETE", path+query, nil); !strings.Contains(w.Body.String(), `"code":"node_in_use"`) {
			t.Fatal(w.Body)
		}
	}
	if err := st.DeleteRoute(t.Context(), route.ID); err != nil {
		t.Fatal(err)
	}
	addProxy(t, st, node.ID, "proxy", 12001)
	if w := admin(t, h, 409, "DELETE", path, nil); !strings.Contains(w.Body.String(), `"code":"node_unreachable"`) {
		t.Fatal(w.Body)
	}
	if _, err := st.NodeByID(t.Context(), node.ID); err != nil {
		t.Fatal(err)
	}
	if w := admin(t, h, 200, "DELETE", path+"?force=1", nil); strings.TrimSpace(w.Body.String()) != `{"ok":true}` {
		t.Fatal(w.Body)
	}
	admin(t, h, 404, "DELETE", path, nil)
	if _, err := st.MachineName(t.Context(), node.ID); err != nil {
		t.Fatal("the machine itself is gone from Hop", err)
	}
	if entries := audits(t, st, "node.delete"); len(entries) != 1 || entries[0].Detail != "panel record only" {
		t.Fatalf("%+v", entries)
	}
}

func TestExecHTTP(t *testing.T) {
	srv, st := newTestServer(t)
	h := srv.Handler()
	node := addMachine(t, st, "HK", sshtest.Shell)
	path := fmt.Sprintf("/api/nodes/%d/exec", node.ID)
	run := func(command string, limit int) service.ExecResult {
		t.Helper()
		return decode[service.ExecResult](t, admin(t, h, 200, "POST", path, map[string]any{"command": command, "timeout_sec": 5, "max_output_bytes": limit}))
	}
	if got := run("echo out; exit 3", 1000); got.ExitCode == nil || *got.ExitCode != 3 || got.Output != "out\n" || got.Error != "" {
		t.Fatalf("%+v", got)
	}
	if got := run("printf 0123456789", 4); !got.Truncated || got.ExitCode == nil || *got.ExitCode != 0 {
		t.Fatalf("%+v", got)
	}
	for _, bad := range []map[string]any{
		{"command": " ", "timeout_sec": 5, "max_output_bytes": 10}, {"command": "id", "timeout_sec": 0, "max_output_bytes": 10},
		{"command": "id", "timeout_sec": 601, "max_output_bytes": 10}, {"command": "id", "timeout_sec": 5, "max_output_bytes": 0},
	} {
		admin(t, h, 400, "POST", path, bad)
	}
	in := map[string]any{"command": "id", "timeout_sec": 5, "max_output_bytes": 10}
	admin(t, h, 404, "POST", "/api/nodes/9999/exec", in)
	down := addMachineAt(t, st, "down", closedPort(t))
	w := admin(t, h, 200, "POST", fmt.Sprintf("/api/nodes/%d/exec", down.ID), in)
	if got := decode[service.ExecResult](t, w); got.ExitCode != nil || got.Error == "" {
		t.Fatalf("%+v", got)
	}
}

// The panel makes a ticket for a machine, and only its token opens the
// installer's side.
func TestEnrollTicketHTTP(t *testing.T) {
	srv, st := newTestServer(t)
	h := srv.Handler()
	id, err := storetest.AddMachine(t.Context(), st, "HK")
	if err != nil {
		t.Fatal(err)
	}
	admin(t, h, 404, "POST", "/api/enroll/tickets", map[string]any{"node_id": id + 1})
	ticket := decode[service.EnrollTicket](t, admin(t, h, 201, "POST", "/api/enroll/tickets", map[string]any{"node_id": id}))
	if ticket.Token == "" || time.Until(ticket.ExpiresAt) < 50*time.Minute {
		t.Fatalf("%+v", ticket)
	}
	ask := func(path string) *httptest.ResponseRecorder { return serve(h, httptest.NewRequest("GET", path, nil)) }
	if w := ask("/api/enroll/key?token=" + ticket.Token); w.Code != 200 || !strings.HasPrefix(w.Body.String(), "ssh-ed25519 ") {
		t.Fatal(w.Code, w.Body)
	}
	if w := ask("/api/enroll/key?token=wrong"); w.Code != 403 {
		t.Fatal(w.Code, w.Body)
	}
	if w := ask("/api/enroll/realm?arch=mips&token=" + ticket.Token); w.Code != 400 {
		t.Fatal(w.Code, w.Body)
	}
	for _, entry := range audits(t, st, "enroll.ticket") {
		if strings.Contains(entry.Detail+entry.Target, ticket.Token) {
			t.Fatal("the audit log has the token")
		}
	}
	var last int
	for range 10 {
		last = ask("/api/enroll/key?token=guess").Code
	}
	if last != http.StatusTooManyRequests {
		t.Fatalf("guessing is not limited: %d", last)
	}
}

func TestAlertSettingsHTTP(t *testing.T) {
	srv, st := newTestServer(t)
	h := srv.Handler()
	type answer struct {
		Settings service.AlertSettings
		Ready    bool `json:"telegram_ready"`
	}
	got := decode[answer](t, admin(t, h, 200, "GET", "/api/alerts/settings", nil))
	if got.Ready || got.Settings.TelegramControl || !got.Settings.Events.NodeOffline {
		t.Fatalf("%+v", got)
	}
	admin(t, h, 409, "POST", "/api/alerts/test", nil)
	setTelegram(t, st, true, "42")
	in := got.Settings
	in.DailyHour, in.TelegramControl, in.ExcludedNodes[service.EventNodeOffline] = 21, true, []int64{3}
	got = decode[answer](t, admin(t, h, 200, "PUT", "/api/alerts/settings", in))
	if !got.Ready || got.Settings.DailyHour != 21 || !got.Settings.TelegramControl || len(got.Settings.ExcludedNodes[service.EventNodeOffline]) != 1 {
		t.Fatalf("%+v", got)
	}
	in.DailyHour = 24
	admin(t, h, 400, "PUT", "/api/alerts/settings", in)
	if len(audits(t, st, "alerts.settings")) != 1 {
		t.Fatal("audit")
	}
}
