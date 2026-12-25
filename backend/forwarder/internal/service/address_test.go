package service

import (
	"encoding/base64"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"testing"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/singbox"
	"github.com/moli721/hop/backend/forwarder/internal/store"
)

func TestPublicHostRules(t *testing.T) {
	for _, c := range []struct{ raw, host, kind string }{
		{"", "", ""}, {"  ", "", ""},
		{"198.51.100.9", "198.51.100.9", familyIPv4},
		{"[2001:0db8:0000::10]", "2001:db8::10", familyIPv6},
		{"2001:db8::1:443", "2001:db8::1:443", familyIPv6}, // a valid address, not a port
		{"node.example.com.", "node.example.com", hostDomain},
	} {
		if host, kind, err := normalizePublicHost(c.raw, false); err != nil || host != c.host || kind != c.kind {
			t.Errorf("%q: %q %q %v", c.raw, host, kind, err)
		}
	}
	for _, bad := range []string{
		"fe80::1", "[fe80::1234]", "fd00:1::5", "fc00::1", "::", "0.0.0.0", "224.0.0.1", "169.254.1.1",
		"198.51.100.1:8443", "https://example.com", "bad host", "a@b.com", "[]", "localhost2", "-a.example.com",
	} {
		if host, _, err := normalizePublicHost(bad, true); err == nil {
			t.Errorf("%q accepted as %q", bad, host)
		}
	}
	// Only a panel on the operator's own computer may hand out loopback.
	for _, own := range []string{"127.0.0.1", "::1", "localhost"} {
		if _, _, err := normalizePublicHost(own, false); err == nil {
			t.Errorf("%q accepted", own)
		}
		if _, _, err := normalizePublicHost(own, true); err != nil {
			t.Errorf("%q: %v", own, err)
		}
	}
}

func TestEntryAddressMustSuitTheMachine(t *testing.T) {
	s := &Service{publicURL: "https://panel.example.com"}
	v4 := &model.Node{Host: "198.51.100.20"}
	v6 := &model.Node{Host: "2001:db8:30::1"}
	both := &model.Node{Host: "198.51.100.10", PublicIPv6: "2001:db8:10::88"}
	for _, c := range []struct {
		name         string
		node         *model.Node
		family, host string
		port         int
		wantErr      string
	}{
		{"nothing chosen", v4, "", "", 0, ""},
		{"IPv6 on an IPv4 machine", v4, "ipv6", "", 0, "暂无公网 IPv6"},
		{"IPv6 through a forwarded address", v4, "ipv6", "2001:db8::7", 0, ""},
		{"IPv6 through a domain", v4, "ipv6", "node.example.com", 0, ""},
		{"IPv4 on an IPv6 machine", v6, "ipv4", "", 0, "纯 IPv6 机器"},
		{"both on an IPv4 machine", v4, "dual", "", 0, "缺少公网 IPv6"},
		{"both on an IPv6 machine", v6, "dual", "", 0, "缺少公网 IPv4"},
		{"both", both, " DUAL ", "", 0, ""},
		{"IPv4 literal for IPv6", both, "ipv6", "198.51.100.1", 0, "不能填写 IPv4"},
		{"IPv6 literal for IPv4", both, "ipv4", "2001:db8::1", 0, "不能填写 IPv6"},
		{"unknown family", both, "ipv5", "", 0, "入口地址族"},
		{"port of a NAT machine", both, "ipv4", "", 45101, ""},
		{"no such port", both, "ipv4", "", 65536, "1–65535"},
		{"negative port", both, "ipv4", "", -1, "1–65535"},
		{"loopback", both, "", "127.0.0.1", 0, "回环地址"},
	} {
		at, err := s.address(c.node, model.SingBoxAddress{}, SingBoxAddressInput{&c.family, &c.host, &c.port})
		if c.wantErr != "" {
			if err == nil || !strings.Contains(err.Error(), c.wantErr) {
				t.Errorf("%s: %v", c.name, err)
			}
			continue
		}
		if err != nil || at.AddressFamily != strings.ToLower(strings.TrimSpace(c.family)) || at.PublicHost != c.host || at.PublicPort != c.port {
			t.Errorf("%s: %+v, %v", c.name, at, err)
		}
	}
	// What a request leaves out stays.
	old := model.SingBoxAddress{AddressFamily: "ipv6", PublicPort: 45101}
	if at, err := s.address(both, old, SingBoxAddressInput{}); err != nil || at != old {
		t.Fatalf("%+v, %v", at, err)
	}
	port := 45102
	if at, err := s.address(both, old, SingBoxAddressInput{PublicPort: &port}); err != nil || at.AddressFamily != "ipv6" || at.PublicPort != port {
		t.Fatalf("%+v, %v", at, err)
	}
}

func TestEntryAddressShownToClients(t *testing.T) {
	both := model.Node{Host: "192.0.2.1", IPv6Address: "2001:db8::1"}
	for _, c := range []struct {
		name          string
		node          model.Node
		at            model.SingBoxAddress
		ask           string
		host, family  string
		available     string
		subscriptions string
	}{
		{"both, IPv4 first", both, model.SingBoxAddress{}, "", "192.0.2.1", "ipv4", "ipv4 ipv6", "192.0.2.1"},
		{"both, asked for IPv6", both, model.SingBoxAddress{}, "ipv6", "2001:db8::1", "ipv6", "ipv4 ipv6", "192.0.2.1"},
		{"typed entry wins", model.Node{Host: "192.0.2.1", IPv6Address: "2001:db8::1", IPv6Entry: "2001:db8::2"}, model.SingBoxAddress{}, "ipv6", "2001:db8::2", "ipv6", "ipv4 ipv6", "192.0.2.1"},
		{"seen by Hop's agent", model.Node{Host: "192.0.2.1", PublicIPv6: "2001:db8::9"}, model.SingBoxAddress{AddressFamily: "ipv6"}, "", "2001:db8::9", "ipv6", "ipv4 ipv6", "2001:db8::9"},
		{"IPv4 only", model.Node{Host: "192.0.2.1"}, model.SingBoxAddress{}, "ipv6", "", "", "", "192.0.2.1"},
		{"IPv6 only", model.Node{Host: "[2001:db8::1]"}, model.SingBoxAddress{}, "", "2001:db8::1", "ipv6", "ipv6", "2001:db8::1"},
		{"IPv6 only, asked for IPv4", model.Node{Host: "2001:db8::1"}, model.SingBoxAddress{}, "ipv4", "", "", "", "2001:db8::1"},
		{"machine with a name", model.Node{Host: "node.example.com", IPv6Address: "2001:db8::1"}, model.SingBoxAddress{}, "", "node.example.com", "ipv4", "ipv4 ipv6", "node.example.com"},
		{"dual", both, model.SingBoxAddress{AddressFamily: "dual"}, "", "192.0.2.1", "ipv4", "ipv4 ipv6", "192.0.2.1 2001:db8::1"},
		{"dual behind a domain", both, model.SingBoxAddress{AddressFamily: "dual", PublicHost: "a.example.com"}, "", "a.example.com", "ipv4", "ipv4 ipv6", "a.example.com"},
		{"own IPv4", both, model.SingBoxAddress{PublicHost: "198.51.100.3"}, "", "198.51.100.3", "ipv4", "ipv4", "198.51.100.3"},
		{"own IPv6", both, model.SingBoxAddress{PublicHost: "2001:db8::3"}, "", "2001:db8::3", "ipv6", "ipv6", "2001:db8::3"},
		{"asked for nonsense", both, model.SingBoxAddress{}, "ipv5", "", "", "", "192.0.2.1"},
	} {
		u := &model.SingBoxUser{Port: 1000, SingBoxAddress: c.at}
		at := entryOf(u, &c.node)
		host, family, available, err := at.target(c.ask)
		if (err != nil) != (c.host == "") || host != c.host || family != c.family || strings.Join(available, " ") != c.available {
			t.Errorf("%s: %q %q %v %v", c.name, host, family, available, err)
		}
		if got := strings.Join(at.subscribed(u, &c.node), " "); got != c.subscriptions {
			t.Errorf("%s: subscriptions name %q, want %q", c.name, got, c.subscriptions)
		}
	}
}

// One node behind another port on IPv6 and one on both families, as every kind
// of client gets them.
func TestAddressesReachEveryExportAndSubscription(t *testing.T) {
	ctx := t.Context()
	s, node := subscriptionTestService(t)
	node.Host = "198.51.100.10"
	if err := s.store.UpdateNode(ctx, node); err != nil {
		t.Fatal(err)
	}
	if _, err := s.store.DB().ExecContext(ctx, `UPDATE nodes SET name='DMIT-JP', public_ipv6='2001:db8:10::88' WHERE id=?`, node.ID); err != nil {
		t.Fatal(err)
	}
	if view, err := s.Node(ctx, node.ID); err != nil || view.ResolvedIPv4 != "198.51.100.10" || view.ResolvedIPv6 != "2001:db8:10::88" {
		t.Fatalf("machine %+v, %v", view, err)
	}
	add := func(name string, port int, at model.SingBoxAddress) int64 {
		t.Helper()
		b, err := singbox.Generate(model.SingBoxTrojan, name, port, "/etc/test", "")
		if err != nil {
			t.Fatal(err)
		}
		u := seedExportBundle(t, s, node.ID, b, name)
		if _, err := s.store.EditSingBoxUser(ctx, u.ID, store.SingBoxEdit{Name: name, PeriodDays: 30, Address: at}); err != nil {
			t.Fatal(err)
		}
		return u.ID
	}
	v6 := add("JP-Direct-v6", 30101, model.SingBoxAddress{AddressFamily: "ipv6", PublicPort: 45101})
	dual := add("JP-Dual", 30102, model.SingBoxAddress{AddressFamily: "dual"})

	for _, c := range []struct{ ask, family, server, link string }{
		{"", "ipv6", "2001:db8:10::88", "@[2001:db8:10::88]:45101?"},
		{"ipv4", "ipv4", "198.51.100.10", "@198.51.100.10:45101?"},
	} {
		export, err := s.ExportSingBoxUser(ctx, v6, c.ask)
		if err != nil {
			t.Fatal(err)
		}
		var config struct {
			Outbounds []struct {
				Server string `json:"server"`
				Port   int    `json:"server_port"`
			} `json:"outbounds"`
		}
		if err := json.Unmarshal(export["config"].(json.RawMessage), &config); err != nil {
			t.Fatal(err)
		}
		if export["address_family"] != c.family || !slices.Equal(export["available_families"].([]string), []string{"ipv4", "ipv6"}) ||
			export["port"] != 45101 || !strings.Contains(export["link"].(string), c.link) ||
			config.Outbounds[0].Server != c.server || config.Outbounds[0].Port != 45101 {
			t.Fatalf("asked for %q: %+v", c.ask, export)
		}
	}
	users, err := s.ListSingBoxUsers(ctx)
	if err != nil || len(users) != 2 || users[0].EffectiveHost != "2001:db8:10::88" || users[0].EffectivePort != 45101 || users[0].NodeName != "DMIT-JP" || users[1].EffectivePort != 30102 {
		t.Fatalf("list %+v, %v", users, err)
	}

	_, token, err := s.CreateSubscription(ctx, SubscriptionInput{Name: "friend", UserIDs: []int64{v6, dual}})
	if err != nil {
		t.Fatal(err)
	}
	const copied = "JP-Dual / DMIT-JP / trojan [IPv6]"
	for format, want := range map[string][]string{
		"clash":        {"server: 2001:db8:10::88", "port: 45101", "server: 198.51.100.10", "name: " + copied},
		"base64":       {"@[2001:db8:10::88]:45101?", "@198.51.100.10:30102?", "@[2001:db8:10::88]:30102?"},
		"shadowrocket": {"@[2001:db8:10::88]:45101?", "@198.51.100.10:30102?", "@[2001:db8:10::88]:30102?"},
		"loon":         {"Trojan,[2001:db8:10::88],45101,", copied + " = Trojan,[2001:db8:10::88],30102,"},
		"qx":           {"trojan=[2001:db8:10::88]:45101,", "tag=" + copied},
	} {
		result, err := s.RenderSubscription(ctx, 0, token, format)
		if err != nil || result.IncludedCount != 3 {
			t.Fatalf("%s: %d nodes, %v", format, result.IncludedCount, err)
		}
		text := string(result.Content)
		if format == "base64" || format == "shadowrocket" {
			plain, err := base64.StdEncoding.DecodeString(text)
			if err != nil {
				t.Fatal(err)
			}
			text = string(plain)
		}
		if format == "clash" && strings.Count(text, copied) != 2 {
			t.Errorf("the second address is not among the choices:\n%s", text)
		}
		for _, part := range want {
			if !strings.Contains(strings.ReplaceAll(text, `"`, ""), part) {
				t.Errorf("%s lacks %q:\n%s", format, part, text)
			}
		}
	}
}

func TestNATPortReachesEveryProtocol(t *testing.T) {
	for i, protocol := range []model.SingBoxProtocol{
		model.SingBoxSS2022, model.SingBoxAnyTLS, model.SingBoxVLESSReality, model.SingBoxHysteria2,
		model.SingBoxTUIC, model.SingBoxTrojan, model.SingBoxVMess, model.SingBoxVLESSTLS,
	} {
		b, err := singbox.Generate(protocol, "Alice", 30001+i, "/etc/test", "")
		if err != nil {
			t.Fatal(err)
		}
		link, config, err := b.ExportClient("2001:db8::88", 44001)
		if err != nil {
			t.Fatalf("%s: %v", protocol, err)
		}
		if raw, ok := strings.CutPrefix(link, "vmess://"); ok {
			plain, err := base64.StdEncoding.DecodeString(raw)
			if err != nil {
				t.Fatal(err)
			}
			var fields map[string]any
			if err := json.Unmarshal(plain, &fields); err != nil || fields["add"] != "2001:db8::88" || fmt.Sprint(fields["port"]) != "44001" {
				t.Errorf("vmess link %s, %v", plain, err)
			}
		} else if !strings.Contains(link, "@[2001:db8::88]:44001") {
			t.Errorf("%s: link %s", protocol, link)
		}
		if text := string(config); !strings.Contains(text, `"2001:db8::88"`) || !strings.Contains(text, "44001") || strings.Contains(text, fmt.Sprint(30001+i)) {
			t.Errorf("%s: config %s", protocol, text)
		}
	}
}
