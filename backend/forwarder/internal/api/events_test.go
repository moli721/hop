package api

import (
	"bufio"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"

	"github.com/moli721/hop/backend/forwarder/internal/agentproto"
	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/storetest"
)

// agent 推上来的读数要通过打开着的事件流立刻送到页面，不等页面下一次轮询。
func TestEventsStreamAgentReadings(t *testing.T) {
	srv, st := newTestServer(t)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	srv.svc.EnableAgents("2.0.0")
	panel := httptest.NewServer(srv.Handler())
	t.Cleanup(panel.Close)

	n := &model.Node{Name: "edge", Host: "192.0.2.10", SSHPort: 22, SSHUser: "root", AuthType: model.AuthPassword, AuthSecret: []byte("x"), PortStart: 10000, PortEnd: 11000}
	if err := storetest.CreateNode(ctx, st, n); err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256([]byte("agent-token"))
	if err := st.PutNodeAgent(ctx, n.ID, hex.EncodeToString(sum[:])); err != nil {
		t.Fatal(err)
	}

	anonymous, err := http.Get(panel.URL + "/api/events")
	if err != nil {
		t.Fatal(err)
	}
	anonymous.Body.Close()
	if anonymous.StatusCode != http.StatusUnauthorized {
		t.Fatalf("没登录不该能订阅: %d", anonymous.StatusCode)
	}

	req, _ := http.NewRequestWithContext(ctx, "GET", panel.URL+"/api/events", nil)
	req.Header.Set("X-Hop-Actor", "admin")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK || !strings.HasPrefix(resp.Header.Get("Content-Type"), "text/event-stream") {
		t.Fatalf("事件流没打开: %d %s", resp.StatusCode, resp.Header.Get("Content-Type"))
	}
	lines := bufio.NewScanner(resp.Body)
	if !lines.Scan() || lines.Text() != ": connected" {
		t.Fatalf("应先收到连接确认: %q", lines.Text())
	}

	conn, _, err := websocket.Dial(ctx, "ws"+strings.TrimPrefix(panel.URL, "http")+agentproto.PathSocket,
		&websocket.DialOptions{HTTPHeader: http.Header{"Authorization": {"Bearer agent-token"}}})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.CloseNow() })
	if err := wsjson.Write(ctx, conn, agentproto.Message{Type: agentproto.TypeHello, Hello: &agentproto.Hello{Version: "2.0.0", Arch: "amd64"}}); err != nil {
		t.Fatal(err)
	}
	var welcome agentproto.Message
	if err := wsjson.Read(ctx, conn, &welcome); err != nil {
		t.Fatal(err)
	}
	cpu := 37.5
	if err := wsjson.Write(ctx, conn, agentproto.Message{Type: agentproto.TypeMetrics, Metrics: &model.NodeMetrics{CPUPercent: &cpu}}); err != nil {
		t.Fatal(err)
	}

	var event string
	for lines.Scan() {
		line := lines.Text()
		if name, ok := strings.CutPrefix(line, "event: "); ok {
			event = name
			continue
		}
		if data, ok := strings.CutPrefix(line, "data: "); ok && event == "metrics" {
			if !strings.Contains(data, `"cpu_percent":37.5`) || !strings.Contains(data, `"source":"agent"`) {
				t.Fatalf("读数内容不对: %s", data)
			}
			return
		}
	}
	t.Fatalf("没收到读数事件: %v", lines.Err())
}
