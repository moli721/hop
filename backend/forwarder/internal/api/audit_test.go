package api

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
)

// audit() runs after the action it describes has already taken effect, so a
// client that walks away must not be able to erase the record of it. This bit
// the panel for real: a reinstall report that a reverse proxy timed out lost
// the entry saying the node's pinned host key had been reset — the one action
// on that path most worth having written down.
func TestAuditSurvivesCancelledRequest(t *testing.T) {
	srv, st := newTestServer(t)

	ctx, cancel := context.WithCancel(context.Background())
	r := httptest.NewRequest(http.MethodPost, "/api/enroll/report", nil).WithContext(ctx)
	cancel()

	srv.audit(r, "enroll.reinstall_complete", "CDT-HK", "主机指纹已重置")

	entries, err := st.ListAudit(context.Background(), 10)
	if err != nil {
		t.Fatalf("list audit: %v", err)
	}
	if len(entries) != 1 {
		t.Fatalf("请求被取消后审计记录丢了，应有 1 条，实际 %d 条", len(entries))
	}
	if entries[0].Action != "enroll.reinstall_complete" {
		t.Errorf("记下的动作不对: %q", entries[0].Action)
	}
	if entries[0].Target != "CDT-HK" {
		t.Errorf("记下的目标不对: %q", entries[0].Target)
	}
}

func TestAuditRecordsNormalRequest(t *testing.T) {
	srv, st := newTestServer(t)

	r := httptest.NewRequest(http.MethodPost, "/api/enroll/report", nil)
	r.Header.Set("X-Real-IP", "192.0.2.7")
	srv.audit(r, "enroll.complete", "Lam-JP", "")

	entries, err := st.ListAudit(context.Background(), 10)
	if err != nil {
		t.Fatalf("list audit: %v", err)
	}
	if len(entries) != 1 {
		t.Fatalf("应有 1 条审计记录，实际 %d 条", len(entries))
	}
	if entries[0].Actor != "anonymous" {
		t.Errorf("没有登录用户时应记为 anonymous，实际 %q", entries[0].Actor)
	}
	if entries[0].IP != "192.0.2.7" {
		t.Errorf("来访地址不对：%q", entries[0].IP)
	}
}

// Whoever Hop names is who the record names, not what the request claims.
func TestAuditRecordsWhoAndFromWhere(t *testing.T) {
	srv, st := newTestServer(t)
	r := request(t, "POST", "/api/console/commands", "moli", "192.0.2.8", map[string]string{"name": "负载", "command": "uptime"})
	r.RemoteAddr = "198.51.100.1:1"
	r.Header.Set("X-Forwarded-For", "198.51.100.2")
	if w := serve(srv.Handler(), r); w.Code != 201 {
		t.Fatal(w.Code, w.Body)
	}
	entries := audits(t, st, "console.command_create")
	if len(entries) != 1 || entries[0].Actor != "moli" || entries[0].IP != "192.0.2.8" {
		t.Fatalf("%+v", entries)
	}
}
