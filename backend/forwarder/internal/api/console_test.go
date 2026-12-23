package api

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/coder/websocket"
)

// A terminal in the page is a shell on the machine: what is typed goes there
// and what it prints comes back.
func TestConsoleOpensAShell(t *testing.T) {
	srv, st := newTestServer(t)
	panel := httptest.NewServer(srv.Handler())
	t.Cleanup(panel.Close)
	node := addMachine(t, st, "HK", func(command string, in io.Reader, out io.Writer) int {
		if command != "" {
			return 1 // not a shell
		}
		fmt.Fprint(out, "welcome\n")
		buf := make([]byte, 100)
		n, _ := in.Read(buf)
		fmt.Fprintf(out, "got %s", buf[:n])
		return 0
	})
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	open := func(id int64) *websocket.Conn {
		t.Helper()
		conn, _, err := websocket.Dial(ctx, fmt.Sprintf("ws%s/api/nodes/%d/console", strings.TrimPrefix(panel.URL, "http"), id),
			&websocket.DialOptions{HTTPHeader: http.Header{"X-Hop-Actor": {"admin"}}})
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = conn.CloseNow() })
		return conn
	}

	conn := open(node.ID)
	if err := conn.Write(ctx, websocket.MessageText, []byte(`{"cols":120,"rows":40}`)); err != nil {
		t.Fatal(err)
	}
	if err := conn.Write(ctx, websocket.MessageBinary, []byte("ls")); err != nil {
		t.Fatal(err)
	}
	var shown strings.Builder
	for {
		kind, data, err := conn.Read(ctx)
		if err != nil {
			break
		}
		if kind != websocket.MessageBinary {
			t.Fatalf("%s", data)
		}
		shown.Write(data)
	}
	if shown.String() != "welcome\ngot ls" {
		t.Fatalf("%q", shown.String())
	}
	eventually(t, "the audit entries", func() bool {
		return len(audits(t, st, "console.open")) == 1 && len(audits(t, st, "console.close")) == 1
	})

	down := addMachineAt(t, st, "down", closedPort(t))
	conn = open(down.ID)
	if _, reason, err := conn.Read(ctx); err != nil || !strings.HasPrefix(string(reason), "连接节点失败") {
		t.Fatalf("%s %v", reason, err)
	}
}

func TestCloseReasonFitsAndStaysReadable(t *testing.T) {
	for _, reason := range []string{"short", strings.Repeat("连接节点失败", 40), strings.Repeat("a", 99) + "节点"} {
		got := truncateReason(reason)
		if len(got) > 123 || !utf8.ValidString(got) || !strings.HasPrefix(reason, got) {
			t.Fatalf("%q", got)
		}
	}
}

func TestConsoleCommands(t *testing.T) {
	srv, _ := newTestServer(t)
	h := srv.Handler()
	admin(t, h, 400, "POST", "/api/console/commands", map[string]string{"name": " ", "command": "uptime"})
	made := decode[struct{ ID int64 }](t, admin(t, h, 201, "POST", "/api/console/commands", map[string]string{"name": "负载", "command": "uptime"}))
	if w := admin(t, h, 200, "GET", "/api/console/commands", nil); !strings.Contains(w.Body.String(), "uptime") {
		t.Fatal(w.Body)
	}
	path := fmt.Sprintf("/api/console/commands/%d", made.ID)
	admin(t, h, 200, "DELETE", path, nil)
	admin(t, h, 404, "DELETE", path, nil)
}
