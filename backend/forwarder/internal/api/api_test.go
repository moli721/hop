package api

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/applier"
	"github.com/moli721/hop/backend/forwarder/internal/cryptox"
	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/service"
	"github.com/moli721/hop/backend/forwarder/internal/sshtest"
	"github.com/moli721/hop/backend/forwarder/internal/sshx"
	"github.com/moli721/hop/backend/forwarder/internal/store"
	"github.com/moli721/hop/backend/forwarder/internal/storetest"
)

func testSealer(t *testing.T) *cryptox.Sealer {
	t.Helper()
	sealer, err := cryptox.NewSealer(bytes.Repeat([]byte{3}, cryptox.MasterKeySize))
	if err != nil {
		t.Fatal(err)
	}
	return sealer
}

// noRealm keeps tests from downloading anything.
type noRealm struct{}

func (noRealm) Version() string { return "0.0.0" }
func (noRealm) Binary(context.Context, string) ([]byte, error) {
	return nil, errors.New("no realm in tests")
}

// newTestServer is a server that works on the machines addMachine makes.
func newTestServer(t *testing.T) (*Server, *store.Store) {
	t.Helper()
	st, err := store.Open(t.Context(), storetest.Path(t))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { st.Close() })
	sealer := testSealer(t)
	pool := sshx.NewPool(sshx.NewDialer(st, sealer, st, 2*time.Second))
	t.Cleanup(pool.Close)
	svc := service.New(st, sealer, pool, applier.New(pool, noRealm{}, nil), nil, nil, slog.New(slog.DiscardHandler))
	svc.UsePublicURL("https://panel.example")
	return NewServer(svc, slog.New(slog.DiscardHandler)), st
}

// request asks as the admin when actor is set, and as anybody otherwise.
func request(t *testing.T, method, path, actor, ip string, body any) *http.Request {
	t.Helper()
	data, err := json.Marshal(body)
	if err != nil {
		t.Fatal(err)
	}
	r := httptest.NewRequest(method, path, bytes.NewReader(data))
	r.Header.Set("X-Real-IP", ip)
	if actor != "" {
		r.Header.Set("X-Hop-Actor", actor)
	}
	return r
}

func serve(h http.Handler, r *http.Request) *httptest.ResponseRecorder {
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	return w
}

func call(t *testing.T, h http.Handler, method, path, actor, ip string, body any) *httptest.ResponseRecorder {
	t.Helper()
	return serve(h, request(t, method, path, actor, ip, body))
}

// admin asks as the admin and wants that status.
func admin(t *testing.T, h http.Handler, want int, method, path string, body any) *httptest.ResponseRecorder {
	t.Helper()
	w := call(t, h, method, path, "admin", "192.0.2.3", body)
	if w.Code != want {
		t.Fatalf("%s %s: %d, want %d: %s", method, path, w.Code, want, w.Body)
	}
	return w
}

func decode[T any](t *testing.T, w *httptest.ResponseRecorder) (v T) {
	t.Helper()
	if err := json.Unmarshal(w.Body.Bytes(), &v); err != nil {
		t.Fatalf("%v: %s", err, w.Body)
	}
	return v
}

// addMachine adds a machine that answers commands with run.
func addMachine(t *testing.T, st *store.Store, name string, run sshtest.Command) *model.Node {
	t.Helper()
	return addMachineAt(t, st, name, sshtest.Machine(t, run))
}

func addMachineAt(t *testing.T, st *store.Store, name string, port int) *model.Node {
	t.Helper()
	secret, err := testSealer(t).Seal([]byte("machine-password"))
	if err != nil {
		t.Fatal(err)
	}
	n := &model.Node{
		Name: name, Host: "127.0.0.1", SSHPort: port, SSHUser: "root",
		AuthType: model.AuthPassword, AuthSecret: secret, PortStart: 10000, PortEnd: 65535,
		Arch: "amd64", InitSystem: model.InitSystemd, Status: model.StatusOnline,
	}
	if err := storetest.CreateNode(t.Context(), st, n); err != nil {
		t.Fatal(err)
	}
	return n
}

// heldMachine succeeds at everything, but not before release is closed.
func heldMachine(release <-chan struct{}) sshtest.Command {
	return func(string, io.Reader, io.Writer) int {
		<-release
		return 0
	}
}

// closedPort is where nothing answers.
func closedPort(t *testing.T) int {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	return ln.Addr().(*net.TCPAddr).Port
}

func addRoute(t *testing.T, st *store.Store, name string, port int, enabled bool, nodes ...int64) *model.Route {
	t.Helper()
	r := &model.Route{Name: name, Slug: fmt.Sprintf("r%d", port), EntryPort: port, Target: "example.com:443", Protocol: model.ProtocolTCP, Enabled: enabled}
	for i, id := range nodes {
		r.Hops = append(r.Hops, model.RouteHop{NodeID: id, HopOrder: i, RelayPort: port})
	}
	if err := st.CreateRoute(t.Context(), r); err != nil {
		t.Fatal(err)
	}
	return r
}

func addProxy(t *testing.T, st *store.Store, node int64, name string, port int) *model.SingBoxUser {
	t.Helper()
	now := time.Now()
	u := &model.SingBoxUser{
		NodeID: node, Name: name, Protocol: model.SingBoxSS2022, Port: port, Source: model.SingBoxManaged,
		ServiceName: "pending", ConfigPath: "pending", ConfigBlob: []byte("sealed"), PeriodStartedAt: now, PeriodEndsAt: now.Add(time.Hour), PeriodDays: 30,
	}
	if err := st.CreateSingBoxUser(t.Context(), u); err != nil {
		t.Fatal(err)
	}
	u.ServiceName = "hop-forwarder-singbox-" + idText(u.ID)
	u.ConfigPath = "/etc/hop-forwarder/singbox/" + idText(u.ID) + "/config.json"
	if err := st.UpdateSingBoxUser(t.Context(), u); err != nil {
		t.Fatal(err)
	}
	return u
}

func eventually(t *testing.T, what string, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for !cond() {
		if time.Now().After(deadline) {
			t.Fatalf("timed out waiting for %s", what)
		}
		time.Sleep(10 * time.Millisecond)
	}
}

// audits returns the entries written for one action, newest first.
func audits(t *testing.T, st *store.Store, action string) []*model.AuditLog {
	t.Helper()
	all, err := st.ListAudit(t.Context(), 200)
	if err != nil {
		t.Fatal(err)
	}
	var found []*model.AuditLog
	for _, entry := range all {
		if entry.Action == action {
			found = append(found, entry)
		}
	}
	return found
}
