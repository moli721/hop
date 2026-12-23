package api

import (
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/service"
	"github.com/moli721/hop/backend/forwarder/internal/sshtest"
)

// tap presses a button and say writes a message, as the bot's person.
func tap(t *testing.T, s *Server, data string) (string, telegramButtons, error) {
	t.Helper()
	return s.telegramDispatch(t.Context(), testBot(t, s), data, true)
}

func say(t *testing.T, s *Server, text string) (string, telegramButtons, error) {
	t.Helper()
	return s.telegramDispatch(t.Context(), testBot(t, s), text, false)
}

// ask presses a button that wants confirming and returns the question and the
// button that confirms.
func ask(t *testing.T, s *Server, data string) (question, confirm string) {
	t.Helper()
	text, buttons, err := tap(t, s, data)
	if err != nil {
		t.Fatal(err)
	}
	return text, buttons[0][0]["callback_data"].(string)
}

// steps walks through a wizard; what starts with : is a button of that stage.
func steps(t *testing.T, s *Server, inputs ...string) {
	t.Helper()
	for _, input := range inputs {
		var err error
		if data, button := strings.CutPrefix(input, ":"); button {
			_, _, err = tap(t, s, "wiz:"+s.telegram.wizard.Nonce+":"+data)
		} else {
			_, _, err = say(t, s, input)
		}
		if err != nil {
			t.Fatalf("%s: %v", input, err)
		}
	}
}

func onlyConfirmation(t *testing.T, s *Server) telegramConfirmation {
	t.Helper()
	if len(s.telegram.confirmations) != 1 {
		t.Fatalf("%d confirmations", len(s.telegram.confirmations))
	}
	for _, c := range s.telegram.confirmations {
		return c
	}
	panic("unreachable")
}

func TestTelegramConfirmationSingleUse(t *testing.T) {
	s := newTelegramServer(t)
	st := s.svc.Store()
	n := addMachine(t, st, "HK", sshtest.Succeed)
	question, confirm := ask(t, s, fmt.Sprintf("act:nodes:delete:%d", n.ID))
	if !strings.Contains(question, "HK") || !strings.Contains(question, "监控不受影响") {
		t.Fatal(question)
	}
	if _, _, err := tap(t, s, confirm); err != nil {
		t.Fatal(err)
	}
	if _, err := st.NodeByID(t.Context(), n.ID); err == nil {
		t.Fatal("still forwarding")
	}
	if _, err := st.MachineName(t.Context(), n.ID); err != nil {
		t.Fatal("the machine itself was deleted")
	}
	if _, _, err := tap(t, s, confirm); err == nil {
		t.Fatal("replayed confirmation accepted")
	}
	entries := audits(t, st, "telegram.nodes:delete")
	if len(entries) != 1 || entries[0].Actor != "telegram:42" || entries[0].Detail != "success" {
		t.Fatalf("%+v", entries)
	}
}

func TestTelegramConfirmationRejectsInvalidScope(t *testing.T) {
	for _, kind := range []string{"expired", "revoked", "generation", "control off", "other person", "changed", "typed"} {
		t.Run(kind, func(t *testing.T) {
			s := newTelegramServer(t)
			st := s.svc.Store()
			n := addMachine(t, st, "HK", sshtest.Succeed)
			_, confirm := ask(t, s, fmt.Sprintf("act:nodes:delete:%d", n.ID))
			nonce := strings.TrimPrefix(confirm, "confirm:")
			press := tap
			switch kind {
			case "expired":
				c := s.telegram.confirmations[nonce]
				c.Scope.Expires = time.Now().Add(-time.Second)
				s.telegram.confirmations[nonce] = c
			case "revoked":
				s.telegram.revoke()
			case "generation":
				s.telegram.generation++
			case "control off":
				setTelegramControl(t, s.svc, false)
			case "other person":
				setTelegram(t, st, true, "43")
			case "changed":
				if _, err := st.DB().Exec(`UPDATE forwarding_nodes SET host='192.0.2.2' WHERE id=?`, n.ID); err != nil {
					t.Fatal(err)
				}
			case "typed": // only a button confirms
				press = say
			}
			if text, _, err := press(t, s, confirm); err == nil && kind != "typed" {
				t.Fatal("invalid confirmation accepted", text)
			}
			if _, err := st.NodeByID(t.Context(), n.ID); err != nil {
				t.Fatal("invalid confirmation deleted node")
			}
		})
	}
}

func TestTelegramConfirmationConcurrentReplay(t *testing.T) {
	s := newTelegramServer(t)
	n := addMachine(t, s.svc.Store(), "HK", sshtest.Succeed)
	_, confirm := ask(t, s, fmt.Sprintf("act:nodes:delete:%d", n.ID))
	bot := testBot(t, s)
	results := make(chan error, 2)
	for range 2 {
		go func() {
			_, _, err := s.telegramDispatch(t.Context(), bot, confirm, true)
			results <- err
		}()
	}
	success := 0
	for range 2 {
		if <-results == nil {
			success++
		}
	}
	if success != 1 {
		t.Fatalf("got %d executions", success)
	}
}

func TestTelegramRouteWizard(t *testing.T) {
	s := newTelegramServer(t)
	st := s.svc.Store()
	first, second := addMachine(t, st, "first", sshtest.Succeed), addMachine(t, st, "second", sshtest.Succeed)
	if _, _, err := tap(t, s, "add:routes"); err != nil {
		t.Fatal(err)
	}
	w := s.telegram.wizard
	steps(t, s, "example route")
	if _, _, err := tap(t, s, "wiz:"+w.Nonce+":protocol:tcp"); err == nil {
		t.Fatal("a button of another stage worked")
	}
	if steps(t, s, ":hops:done"); w.Stage != "hops" {
		t.Fatal("empty hops accepted")
	}
	// In the order they were picked, each machine once.
	hop := func(n *model.Node) string { return fmt.Sprintf(":hops:%d", n.ID) }
	steps(t, s, hop(second), hop(first), hop(second), ":hops:done", "not-a-host-port")
	if len(w.Route.NodeIDs) != 2 || w.Route.NodeIDs[0] != second.ID || w.Route.NodeIDs[1] != first.ID {
		t.Fatal("hop order or duplicate handling", w.Route.NodeIDs)
	}
	if w.Stage != "target" {
		t.Fatal("invalid target advanced")
	}
	steps(t, s, "example.com:443", ":protocol:tcp", "auto", "0")
	if c := onlyConfirmation(t, s); c.Wizard.Route.Enabled || c.Wizard.Route.QuotaBytes != nil || len(c.Nodes) != 2 {
		t.Fatal("unsafe route defaults")
	}
	if _, _, err := say(t, s, "/cancel"); err != nil {
		t.Fatal(err)
	}
	if len(s.telegram.confirmations) != 0 || s.telegram.wizard != nil {
		t.Fatal("cancel did not clear state")
	}

	// Once more to the end: created, and left stopped.
	if _, _, err := tap(t, s, "add:routes"); err != nil {
		t.Fatal(err)
	}
	steps(t, s, "example route", hop(first), ":hops:done", "example.com:443", ":protocol:tcp", "auto", "1")
	for nonce := range s.telegram.confirmations {
		if text, _, err := tap(t, s, "confirm:"+nonce); err != nil || !strings.Contains(text, "尚未部署") {
			t.Fatal(text, err)
		}
	}
	routes, err := s.svc.Routes(t.Context())
	if err != nil || len(routes) != 1 || routes[0].Enabled || routes[0].Name != "example route" || *routes[0].QuotaBytes != 1<<30 {
		t.Fatalf("%+v %v", routes, err)
	}
	if work := s.svc.RouteWork(0); len(work.SyncingIDs) != 0 {
		t.Fatal("deployed without being asked", work)
	}
}

// Machines are added in Hop's admin, with their credentials.
func TestTelegramCannotAddMachines(t *testing.T) {
	s := newTelegramServer(t)
	addMachine(t, s.svc.Store(), "HK", sshtest.Succeed)
	if _, _, err := tap(t, s, "add:nodes"); err == nil || s.telegram.wizard != nil {
		t.Fatal("a wizard for machines")
	}
	_, buttons, err := tap(t, s, "nodes")
	if err != nil {
		t.Fatal(err)
	}
	for _, row := range buttons {
		for _, b := range row {
			if strings.HasPrefix(b["callback_data"].(string), "add:") {
				t.Fatal(b)
			}
		}
	}
}

func TestTelegramNumericInputValidation(t *testing.T) {
	for _, value := range []string{"NaN", "Inf", "-1", "999999999999999999999999"} {
		if _, e := tgQuota(value); e == nil {
			t.Fatalf("accepted quota %q", value)
		}
	}
	for _, value := range []string{"0", "65536", "-1", "x"} {
		if _, e := tgPort(value, false); e == nil {
			t.Fatalf("accepted port %q", value)
		}
	}
	if n, e := tgQuota("0.5"); e != nil || n != 1<<29 {
		t.Fatal("fractional quota")
	}
}

func TestTelegramProxyProtocolWizardConfirmation(t *testing.T) {
	s := newTelegramServer(t)
	n := addMachine(t, s.svc.Store(), "HK", sshtest.Succeed)
	for _, protocol := range []string{"ss2022", "anytls", "vless-reality", "hysteria2", "tuic", "trojan", "vmess", "vless-tls"} {
		t.Run(protocol, func(t *testing.T) {
			if _, _, err := tap(t, s, "add:singbox"); err != nil {
				t.Fatal(err)
			}
			nonce := s.telegram.wizard.Nonce
			steps(t, s, fmt.Sprintf(":machine:%d", n.ID), "proxy", ":protocol:"+protocol, "auto", "0.5", "30")
			c := onlyConfirmation(t, s)
			if p := c.Wizard.Proxy; c.Action != "singbox:create" || string(p.Protocol) != protocol || p.NodeID != n.ID || p.QuotaBytes != 1<<29 || p.AccessDays != 30 || len(c.Nodes) != 1 {
				t.Fatalf("bad create input: %+v", p)
			}
			if _, _, err := tap(t, s, "wiz:"+nonce+":protocol:"+protocol); err == nil {
				t.Fatal("completed wizard callback accepted")
			}
			if _, _, err := tap(t, s, "cancel"); err != nil {
				t.Fatal(err)
			}
		})
	}
}

func TestTelegramMachineDeleteBindsAffectedProxySet(t *testing.T) {
	s := newTelegramServer(t)
	st := s.svc.Store()
	n := addMachine(t, st, "HK", sshtest.Succeed)
	addProxy(t, st, n.ID, "one", 10001)
	addProxy(t, st, n.ID, "two", 10002)
	question, confirm := ask(t, s, fmt.Sprintf("act:nodes:delete:%d", n.ID))
	if !strings.Contains(question, "2 个托管代理节点") {
		t.Fatal(question)
	}
	addProxy(t, st, n.ID, "three", 10003)
	if _, _, err := tap(t, s, confirm); err == nil {
		t.Fatal("changed affected set accepted")
	}
	if _, err := st.NodeByID(t.Context(), n.ID); err != nil {
		t.Fatal("machine removed despite changed dependencies")
	}
}

func TestTelegramExternalProxyDeleteIsRecordOnly(t *testing.T) {
	s := newTelegramServer(t)
	st := s.svc.Store()
	n := addMachineAt(t, st, "HK", closedPort(t)) // must not even be asked
	u := addProxy(t, st, n.ID, "external", 12000)
	if _, err := st.DB().Exec(`UPDATE singbox_users SET source='external' WHERE id=?`, u.ID); err != nil {
		t.Fatal(err)
	}
	question, confirm := ask(t, s, fmt.Sprintf("act:singbox:delete:%d", u.ID))
	if !strings.Contains(question, "仅删除扫描记录") {
		t.Fatal(question)
	}
	if _, _, err := tap(t, s, confirm); err != nil {
		t.Fatal(err)
	}
	if _, err := st.SingBoxUserByID(t.Context(), u.ID); err == nil {
		t.Fatal("record not deleted")
	}
}

func TestTelegramProxyIdentityRejectsAdoptionOrConfigChanges(t *testing.T) {
	for _, change := range []string{"source='external'", "service_name='changed'", "config_blob=x'010203'"} {
		t.Run(change, func(t *testing.T) {
			s := newTelegramServer(t)
			st := s.svc.Store()
			u := addProxy(t, st, addMachine(t, st, "HK", sshtest.Succeed).ID, "proxy", 12000)
			_, confirm := ask(t, s, fmt.Sprintf("act:singbox:delete:%d", u.ID))
			if _, err := st.DB().Exec("UPDATE singbox_users SET "+change+" WHERE id=?", u.ID); err != nil {
				t.Fatal(err)
			}
			if _, _, err := tap(t, s, confirm); err == nil {
				t.Fatal("changed proxy accepted")
			}
			if _, err := st.SingBoxUserByID(t.Context(), u.ID); err != nil {
				t.Fatal("changed proxy deleted")
			}
		})
	}
}

// Deleting answers at once; what a machine keeps is told afterwards, in the
// chat and in the audit log.
func TestTelegramRouteDeleteReportsLeftoversLater(t *testing.T) {
	s := newTelegramServer(t)
	st := s.svc.Store()
	sent := make(chan string, 10)
	mockTelegram(t, recordTelegram(sent))
	n := addMachine(t, st, "HK", sshtest.Succeed)
	if err := st.SetNodeStatus(t.Context(), n.ID, model.StatusOffline, nil); err != nil {
		t.Fatal(err)
	}
	r := addRoute(t, st, "route", 12000, true, n.ID)
	_, confirm := ask(t, s, fmt.Sprintf("act:routes:delete:%d", r.ID))
	if text, _, err := tap(t, s, confirm); err != nil || !strings.Contains(text, "正在后台清理") {
		t.Fatal(text, err)
	}
	select {
	case text := <-sent:
		if !strings.Contains(text, "未当场清理") || !strings.Contains(text, "HK") {
			t.Fatal(text)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("not told what stayed behind")
	}
	if entries := audits(t, st, "route.delete_leftovers"); len(entries) != 1 || entries[0].Actor != "telegram:42" {
		t.Fatalf("%+v", entries)
	}
	eventually(t, "the route to go", func() bool { _, err := st.RouteByID(t.Context(), r.ID); return err != nil })
}

func TestTelegramPartialDeploymentAuditsFailure(t *testing.T) {
	s := newTelegramServer(t)
	st := s.svc.Store()
	n := addMachineAt(t, st, "HK", closedPort(t))
	r := addRoute(t, st, "route", 12000, false, n.ID)
	_, confirm := ask(t, s, fmt.Sprintf("act:routes:apply:%d", r.ID))
	_, _, err := tap(t, s, confirm)
	if !errors.Is(err, service.ErrRouteDeploy) {
		t.Fatal("partial deployment did not fail", err)
	}
	if text := telegramFailure(err); !strings.Contains(text, "残留") || strings.Contains(text, "127.0.0.1") {
		t.Fatal(text)
	}
	if entries := audits(t, st, "telegram.routes:apply"); len(entries) != 1 || entries[0].Detail != "failed" {
		t.Fatalf("%+v", entries)
	}
	if got, err := st.RouteByID(t.Context(), r.ID); err != nil || got.Enabled {
		t.Fatal("enabled without running", err)
	}
}

func TestTelegramListKeepsMetricsAndTrafficNavigation(t *testing.T) {
	s := newTelegramServer(t)
	addMachine(t, s.svc.Store(), "HK", sshtest.Succeed)
	text, _, err := say(t, s, "/nodes")
	if err != nil || !strings.Contains(text, "CPU 未知") || !strings.Contains(text, "内存 未知") || !strings.Contains(text, "磁盘 未知") {
		t.Fatalf("metrics: %s %v", text, err)
	}
	if _, err := s.svc.Store().DB().Exec(`UPDATE nodes SET metrics_at = unixepoch(),
		metrics_json = '{"cpu_percent": 12.5, "memory_used_bytes": 1, "memory_total_bytes": 4, "root_disk_used_bytes": 1, "root_disk_total_bytes": 2}'`); err != nil {
		t.Fatal(err)
	}
	text, _, err = say(t, s, "/nodes")
	if err != nil || !strings.Contains(text, "内存 25%") || !strings.Contains(text, "磁盘 50%") {
		t.Fatalf("metrics: %s %v", text, err)
	}
	_, buttons, err := tap(t, s, "routes")
	if err != nil {
		t.Fatal(err)
	}
	for _, row := range buttons {
		for _, b := range row {
			if b["callback_data"] == "traffic:0" {
				return
			}
		}
	}
	t.Fatal("missing traffic navigation")
}
