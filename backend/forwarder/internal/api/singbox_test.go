package api

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"image/png"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/service"
	"github.com/moli721/hop/backend/forwarder/internal/singbox"
	"github.com/moli721/hop/backend/forwarder/internal/sshtest"
	"github.com/moli721/hop/backend/forwarder/internal/storetest"
)

// exportFixture has an adopted proxy node with one user per password.
func exportFixture(t *testing.T, passwords ...string) (h http.Handler, path string) {
	t.Helper()
	srv, st := newTestServer(t)
	node := &model.Node{Name: "export-test", Host: "203.0.113.11", IPv6Address: "2001:db8::11", SSHPort: 22, SSHUser: "root", AuthType: model.AuthPassword, AuthSecret: []byte("test"), PortStart: 21000, PortEnd: 21999}
	if err := storetest.CreateNode(t.Context(), st, node); err != nil {
		t.Fatal(err)
	}
	users := make([]map[string]string, 0, len(passwords))
	for _, password := range passwords {
		users = append(users, map[string]string{"password": password})
	}
	raw, err := json.Marshal(map[string]any{"inbounds": []any{map[string]any{"type": "anytls", "listen": "0.0.0.0", "listen_port": 21200, "users": users, "tls": map[string]any{"enabled": true, "certificate_path": "/server/cert.pem", "key_path": "/server/key.pem"}}}})
	if err != nil {
		t.Fatal(err)
	}
	plain, err := json.Marshal(&singbox.Bundle{Config: raw, Protocol: model.SingBoxAnyTLS, Name: "adopted-test", Port: 21200})
	if err != nil {
		t.Fatal(err)
	}
	blob, err := testSealer(t).Seal(plain)
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now().UTC()
	u := &model.SingBoxUser{NodeID: node.ID, Name: "adopted-test", Protocol: model.SingBoxAnyTLS, Port: 21200, Source: model.SingBoxManaged, Enabled: true, ConfigBlob: blob, ServiceName: "hop-forwarder-singbox-test", ConfigPath: "/server/config.json", PeriodDays: 30, PeriodStartedAt: now, PeriodEndsAt: now.Add(30 * 24 * time.Hour)}
	if err := st.CreateSingBoxUser(t.Context(), u); err != nil {
		t.Fatal(err)
	}
	return srv.Handler(), fmt.Sprintf("/api/singbox/users/%d/export", u.ID)
}

func TestExportAdoptedNodeHTTPHasClientLinkAndQRCode(t *testing.T) {
	h, path := exportFixture(t, "private-qa-node-secret")
	w := admin(t, h, 200, "GET", path, nil)
	if w.Header().Get("Cache-Control") != "no-store" {
		t.Fatal("credentials may be cached")
	}
	result := decode[struct {
		Link   string
		QR     string `json:"qr_data_url"`
		Config json.RawMessage
	}](t, w)
	if !strings.HasPrefix(result.Link, "anytls://") || !strings.Contains(result.Link, "203.0.113.11:21200") {
		t.Fatal("client link missing")
	}
	data, ok := strings.CutPrefix(result.QR, "data:image/png;base64,")
	if !ok {
		t.Fatal("QR PNG missing")
	}
	raw, err := base64.StdEncoding.DecodeString(data)
	if err != nil {
		t.Fatal(err)
	}
	img, err := png.Decode(bytes.NewReader(raw))
	if err != nil || img.Bounds().Dx() != 256 || img.Bounds().Dy() != 256 {
		t.Fatal("invalid QR PNG", err)
	}
	if strings.Contains(string(result.Config), `"inbounds"`) || strings.Contains(string(result.Config), "/server/") || !strings.Contains(string(result.Config), `"outbounds"`) {
		t.Fatal("server configuration exposed as client JSON")
	}
}

func TestExportAmbiguousNodeHTTPReturnsUsefulError(t *testing.T) {
	h, path := exportFixture(t, "private-one", "private-two")
	w := admin(t, h, http.StatusUnprocessableEntity, "GET", path, nil)
	if strings.Contains(w.Body.String(), "private-one") || strings.Contains(w.Body.String(), "private-two") || strings.Contains(w.Body.String(), `"config"`) {
		t.Fatal("error response exposes server credentials")
	}
}

func TestExportAddressFamiliesStaySynchronized(t *testing.T) {
	h, path := exportFixture(t, "synthetic-secret")
	var previousQR string
	for _, tc := range []struct{ query, family, host string }{
		{"", "ipv4", "203.0.113.11"},
		{"?address_family=ipv6", "ipv6", "2001:db8::11"},
		{"?address_family=ipv4", "ipv4", "203.0.113.11"},
	} {
		out := decode[struct {
			Link      string
			QR        string   `json:"qr_data_url"`
			Family    string   `json:"address_family"`
			Available []string `json:"available_families"`
			Config    struct{ Outbounds []struct{ Server string } }
		}](t, admin(t, h, 200, "GET", path+tc.query, nil))
		if out.Family != tc.family || len(out.Available) != 2 || !strings.Contains(out.Link, tc.host) || len(out.Config.Outbounds) != 1 || out.Config.Outbounds[0].Server != tc.host {
			t.Fatal("link/config/family mismatch")
		}
		qr, err := qrDataURL(out.Link)
		if err != nil || qr != out.QR || out.QR == previousQR {
			t.Fatal("QR did not match changed link")
		}
		previousQR = out.QR
	}
	admin(t, h, 400, "GET", path+"?address_family=invalid", nil)
}

func TestBatchHTTP(t *testing.T) {
	srv, st := newTestServer(t)
	h := srv.Handler()
	node := addMachine(t, st, "HK", sshtest.Succeed)
	u := addProxy(t, st, node.ID, "proxy", 12001)
	ids := make([]int64, 201)
	for i := range ids {
		ids[i] = int64(i + 1)
	}
	for _, bad := range []map[string]any{
		{"action": "extend_expiry", "user_ids": []int64{}, "days_delta": 30}, {"action": "extend_expiry", "user_ids": ids, "days_delta": 30},
		{"action": "format-disk", "user_ids": []int64{u.ID}}, {"action": "extend_expiry", "user_ids": "all"},
	} {
		admin(t, h, 400, "POST", "/api/singbox/batch", bad)
	}
	got := decode[service.SingBoxBatchResult](t, admin(t, h, 200, "POST", "/api/singbox/batch", map[string]any{"action": "set_expiry", "user_ids": []int64{u.ID, 9999}, "expires_at": time.Now().Add(time.Hour)}))
	if got.SucceededCount != 1 || got.FailedCount != 1 {
		t.Fatalf("%+v", got)
	}
	entries := audits(t, st, "singbox.batch_set_expiry")
	if len(entries) != 1 || entries[0].Detail != "成功 1，跳过 0，失败 1" {
		t.Fatalf("%+v", entries)
	}
}
