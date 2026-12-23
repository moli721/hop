package singbox

import (
	"bytes"
	"encoding/json"
	"net/url"
	"strings"
	"testing"
)

func parametersBundle() *Bundle {
	return &Bundle{Port: 21200, Name: "Original panel name", Config: json.RawMessage(`{"inbounds":[{"type":"anytls","listen_port":21200,"users":[{"password":"test-private:+/#password"}],"tls":{"enabled":true,"certificate_path":"/server/cert.pem","key_path":"/server/key.pem"}}]}`)}
}

func TestClientParametersPreserveServerIdentity(t *testing.T) {
	b := parametersBundle()
	before := bytes.Clone(b.Config)
	b.ClientParameters = &ClientParameters{SNI: "developer.apple.com", Insecure: true, Fingerprint: "chrome"}
	link, raw, err := b.ExportClient("203.0.113.11", b.Port)
	if err != nil {
		t.Fatal(err)
	}
	u, err := url.Parse(link)
	if err != nil {
		t.Fatal(err)
	}
	if u.Query().Get("sni") != "developer.apple.com" || u.Query().Get("insecure") != "1" || u.Query().Get("fp") != "chrome" || u.Fragment != b.Name || u.User.Username() != "test-private:+/#password" {
		t.Fatal("link and original client identity differ")
	}
	for _, option := range []string{`"server_name": "developer.apple.com"`, `"insecure": true`, `"fingerprint": "chrome"`} {
		if !strings.Contains(string(raw), option) {
			t.Fatalf("client JSON lacks %s", option)
		}
	}
	if !bytes.Equal(before, b.Config) || strings.Contains(string(raw), "certificate_path") {
		t.Fatal("server configuration modified or leaked")
	}
	encoded, err := json.Marshal(b)
	if err != nil {
		t.Fatal(err)
	}
	var reread Bundle
	if err := json.Unmarshal(encoded, &reread); err != nil {
		t.Fatal(err)
	}
	link2, raw2, err := reread.ExportClient("203.0.113.11", reread.Port)
	if err != nil || link != link2 || !bytes.Equal(raw, raw2) {
		t.Fatal("bundle serialization loses export preferences", err)
	}
}

func TestClientParametersValidationAndProtocolSafety(t *testing.T) {
	for _, name := range []string{"developer.apple.com", "localhost", "203.0.113.11", "2001:db8::1", "example.test."} {
		if err := (ClientParameters{SNI: name}).Validate(); err != nil {
			t.Fatal("valid SNI rejected", err)
		}
	}
	for _, name := range []string{"evil.test?secret=x", "example.test:443", " https://example.test", "a\n.test", "a..test", "-bad.test", strings.Repeat("a", 254)} {
		if err := (ClientParameters{SNI: name}).Validate(); err == nil {
			t.Fatal("invalid SNI accepted")
		}
	}
	b := parametersBundle()
	b.Config = json.RawMessage(strings.Replace(string(b.Config), `"anytls"`, `"hysteria2"`, 1))
	if err := b.ValidateClientParameters(ClientParameters{Fingerprint: "chrome"}); err == nil {
		t.Fatal("QUIC fingerprint accepted")
	}
	if err := b.ValidateClientParameters(ClientParameters{SNI: "example.test", Insecure: true}); err != nil {
		t.Fatal(err)
	}
	b.Config = json.RawMessage(`{"inbounds":[{"type":"vless","listen_port":21200,"tls":{"enabled":true,"reality":{"enabled":true}}}]}`)
	if err := b.ValidateClientParameters(ClientParameters{Insecure: true}); err == nil {
		t.Fatal("Reality override accepted")
	}
}
