package service

import (
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/sshtest"
)

// proxyMachine stands in for a machine with proxy nodes on it: it answers what
// they have carried and writes down what it is told to do.
type proxyMachine struct {
	mu         sync.Mutex
	users      []*model.SingBoxUser
	counted    map[int64][2]int64
	connected  []int
	limited    bool   // has the speed limits it was given
	broken     string // the one command that fails
	mute       bool   // does what it is told, but the answer gets lost
	unreadable bool
	log        []string
}

var proxyUnit = regexp.MustCompile(`(enable|disable) --now 'hop-forwarder-singbox-(\d+)`)

func (m *proxyMachine) run(command string, _ io.Reader, out io.Writer) int {
	m.mu.Lock()
	defer m.mu.Unlock()
	did := ""
	switch unit := proxyUnit.FindStringSubmatch(command); {
	case strings.Contains(command, "$bin-save"):
		m.answer(out)
		return 0
	case unit != nil:
		did = map[string]string{"enable": "start ", "disable": "stop "}[unit[1]] + unit[2]
	case strings.Contains(command, "tag='hop-forwarder-sb:"):
		did = "rules"
		if m.broken != did {
			fmt.Fprintln(out, "started over")
		}
	case strings.Contains(command, "tc actions replace"):
		did = "limit"
	default:
		did = command
	}
	m.log = append(m.log, did)
	if did == m.broken || m.mute {
		return 1
	}
	return 0
}

func (m *proxyMachine) answer(out io.Writer) {
	if m.unreadable {
		fmt.Fprintln(out, "unreadable iptables")
	}
	for _, bin := range []string{"iptables", "ip6tables"} {
		fmt.Fprintf(out, "hook %s INPUT good\nhook %s OUTPUT good\n", bin, bin)
		for _, u := range m.users {
			counted, ok := m.counted[u.ID]
			if !ok {
				continue
			}
			if bin == "ip6tables" {
				counted = [2]int64{}
			}
			fmt.Fprintf(out, "rule %[1]s hop-forwarder-sb:%[2]d:in tcp %[3]d %[4]d\nrule %[1]s hop-forwarder-sb:%[2]d:in udp %[3]d 0\n"+
				"rule %[1]s hop-forwarder-sb:%[2]d:out tcp %[3]d 0\nrule %[1]s hop-forwarder-sb:%[2]d:out udp %[3]d %[5]d\n",
				bin, u.ID, u.Port, counted[0], counted[1])
		}
	}
	for _, port := range m.connected {
		fmt.Fprintf(out, "tcp %04X\n", port)
	}
	fmt.Fprintln(out, "device lo")
	for _, u := range m.users {
		if m.limited {
			for _, filter := range singBoxLimitFilters(u) {
				fmt.Fprintln(out, "limit lo "+filter)
			}
		}
	}
}

// did returns what the machine was told since the last time this was asked.
func (m *proxyMachine) did() []string {
	m.mu.Lock()
	defer m.mu.Unlock()
	log := m.log
	m.log = nil
	slices.Sort(log)
	return log
}

type proxyTest struct {
	*testing.T
	s       *Service
	node    *model.Node
	machine *proxyMachine
}

func newProxyTest(t *testing.T) *proxyTest {
	s, m := newMachineService(t), &proxyMachine{counted: map[int64][2]int64{}}
	return &proxyTest{t, s, seedMachine(t, s, "A", m.run), m}
}

func (p *proxyTest) add(u model.SingBoxUser) *model.SingBoxUser {
	p.Helper()
	u.NodeID, u.Port = p.node.ID, 30001+len(p.machine.users)
	u.Name = fmt.Sprint("node ", u.Port)
	added := addUser(p.T, p.s, u)
	p.machine.users = append(p.machine.users, added)
	p.machine.counted[added.ID] = [2]int64{u.RawIn, u.RawOut}
	return added
}

func (p *proxyTest) collect() error { return p.s.CollectSingBox(p.Context(), p.node) }

func (p *proxyTest) must(err error) {
	p.Helper()
	if err != nil {
		p.Fatal(err)
	}
}

// expect checks a node's switch, state and usage, and what the machine was told.
func (p *proxyTest) expect(u *model.SingBoxUser, enabled bool, status model.SingBoxStatus, used int64, did ...string) {
	p.Helper()
	got, err := p.s.store.SingBoxUserByID(p.Context(), u.ID)
	p.must(err)
	if got.Enabled != enabled || got.Status != status || got.UsedBytes() != used {
		p.Fatalf("enabled=%v %s used=%d, want enabled=%v %s used=%d", got.Enabled, got.Status, got.UsedBytes(), enabled, status, used)
	}
	if told := p.machine.did(); !slices.Equal(told, did) {
		p.Fatalf("machine was told %q, want %q", told, did)
	}
}

func TestQuotaStopsAndResumesNode(t *testing.T) {
	p := newProxyTest(t)
	u := p.add(model.SingBoxUser{Enabled: true, Status: model.SingBoxStatusStopped, BaseQuotaBytes: 100, RawIn: 1000})
	start, stop := fmt.Sprint("start ", u.ID), fmt.Sprint("stop ", u.ID)

	p.machine.counted[u.ID] = [2]int64{1040, 30}
	p.must(p.collect())
	p.expect(u, true, model.SingBoxStatusRunning, 70)

	// The stop does not get through: it is tried again until it does, and the
	// node is not handed out meanwhile.
	p.machine.counted[u.ID] = [2]int64{1060, 50}
	p.machine.broken = stop
	if p.collect() == nil {
		t.Fatal("a failed stop was not reported")
	}
	p.expect(u, true, model.SingBoxStatusRunning, 110, stop)
	if got, _ := p.s.store.SingBoxUserByID(t.Context(), u.ID); got.QuotaPausedAt == nil {
		t.Fatal("still handed out")
	}
	p.machine.broken = ""
	p.must(p.collect())
	p.expect(u, false, model.SingBoxStatusExhausted, 110, stop)
	p.must(p.collect())
	p.expect(u, false, model.SingBoxStatusExhausted, 110)
	if err := p.s.SetSingBoxEnabled(t.Context(), u.ID, true); err != ErrSingBoxQuotaExhausted {
		t.Fatal(err)
	}

	// More quota is saved even while the start fails, and the start is tried again.
	p.machine.broken = start
	p.must(p.s.AddSingBoxTopUp(t.Context(), u.ID, 50))
	p.expect(u, false, model.SingBoxStatusExhausted, 110, start)
	p.machine.broken = ""
	p.must(p.collect())
	p.expect(u, true, model.SingBoxStatusStopped, 110, start)

	// Taking exactly what is left stops it.
	p.must(p.s.ReduceSingBoxQuota(t.Context(), u.ID, 40))
	p.expect(u, false, model.SingBoxStatusExhausted, 110, stop)
	p.must(p.s.ResetSingBoxUsage(t.Context(), u.ID))
	p.expect(u, true, model.SingBoxStatusStopped, 0, start)
}

// An exhausted node can be edited, and a higher quota brings it back.
func TestEditingNode(t *testing.T) {
	p := newProxyTest(t)
	u := p.add(model.SingBoxUser{Enabled: true, Status: model.SingBoxStatusRunning, BaseQuotaBytes: 100, UsedIn: 60})
	edit := SingBoxUserUpdate{Name: "renamed", QuotaBytes: 100, PeriodDays: 30, Enabled: true}
	p.must(p.s.UpdateSingBoxUser(t.Context(), u.ID, edit))
	p.expect(u, true, model.SingBoxStatusRunning, 60) // nothing on the machine changes, so nothing restarts

	edit.QuotaBytes = 59
	if err := p.s.UpdateSingBoxUser(t.Context(), u.ID, edit); err != model.ErrSingBoxQuotaBelowUsed {
		t.Fatal(err)
	}
	p.machine.counted[u.ID] = [2]int64{45, 0}
	p.must(p.collect())
	p.expect(u, false, model.SingBoxStatusExhausted, 105, fmt.Sprint("stop ", u.ID))
	edit.QuotaBytes, edit.Enabled, edit.Name = 100, false, "renamed again"
	p.must(p.s.UpdateSingBoxUser(t.Context(), u.ID, edit))
	p.expect(u, false, model.SingBoxStatusExhausted, 105)
	edit.QuotaBytes, edit.DownloadLimitMbps = 0, 20
	p.must(p.s.UpdateSingBoxUser(t.Context(), u.ID, edit))
	p.expect(u, true, model.SingBoxStatusStopped, 105, "limit", fmt.Sprint("start ", u.ID))
}

func TestPeriodAndExpiry(t *testing.T) {
	p := newProxyTest(t)
	past, paused := time.Now().UTC().Add(-time.Hour), time.Now().UTC().Add(-2*time.Hour)
	exhausted := p.add(model.SingBoxUser{Status: model.SingBoxStatusExhausted, QuotaPausedAt: &paused, BaseQuotaBytes: 100, TopUpBytes: 10, UsedIn: 110})
	closed := p.add(model.SingBoxUser{Status: model.SingBoxStatusStopped, BaseQuotaBytes: 100, UsedIn: 30})
	expiring := p.add(model.SingBoxUser{Enabled: true, Status: model.SingBoxStatusRunning, UsedIn: 5, ExpiresAt: past})
	_, err := p.s.store.DB().ExecContext(t.Context(), `UPDATE singbox_users SET period_started_at=?, period_ends_at=?`, past.AddDate(0, 0, -30), past)
	p.must(err)
	p.machine.counted[expiring.ID] = [2]int64{0, 7}

	// A new period starts what the quota stopped, not what was closed by hand.
	// What an expiring node carried last still counts.
	p.must(p.collect())
	told := []string{fmt.Sprint("start ", exhausted.ID), fmt.Sprint("stop ", expiring.ID)}
	p.expect(exhausted, true, model.SingBoxStatusStopped, 0, told...)
	p.expect(closed, false, model.SingBoxStatusStopped, 0)
	p.expect(expiring, false, model.SingBoxStatusExpired, 12)
	if got, _ := p.s.store.SingBoxUserByID(t.Context(), exhausted.ID); got.TopUpBytes != 0 || got.QuotaPausedAt != nil || !got.PeriodEndsAt.After(time.Now()) {
		t.Fatalf("%+v", got)
	}

	p.must(p.s.SetSingBoxExpiry(t.Context(), expiring.ID, time.Now().Add(time.Hour)))
	p.expect(expiring, true, model.SingBoxStatusStopped, 0, fmt.Sprint("start ", expiring.ID))
	p.must(p.s.SetSingBoxExpiry(t.Context(), closed.ID, time.Now().Add(time.Hour)))
	p.must(p.s.AddSingBoxTopUp(t.Context(), closed.ID, 10))
	p.must(p.s.ResetSingBoxUsage(t.Context(), closed.ID))
	p.expect(closed, false, model.SingBoxStatusStopped, 0)

	// Closing an exhausted node by hand makes it stay closed.
	p.must(p.s.ReduceSingBoxQuota(t.Context(), exhausted.ID, 99))
	p.machine.counted[exhausted.ID] = [2]int64{1, 0}
	p.must(p.collect())
	p.must(p.s.SetSingBoxEnabled(t.Context(), exhausted.ID, false))
	p.must(p.s.ResetSingBoxUsage(t.Context(), exhausted.ID))
	stop := fmt.Sprint("stop ", exhausted.ID)
	p.expect(exhausted, false, model.SingBoxStatusStopped, 0, stop, stop)
}

// One node that will not stop, or one machine that is away, keeps no other from
// being counted and stopped.
func TestNodesAreCollectedIndependently(t *testing.T) {
	p := newProxyTest(t)
	past := time.Now().UTC().Add(-time.Hour)
	bad := p.add(model.SingBoxUser{Enabled: true, Status: model.SingBoxStatusRunning, ExpiresAt: past})
	good := p.add(model.SingBoxUser{Enabled: true, Status: model.SingBoxStatusRunning, ExpiresAt: past})
	p.machine.broken = fmt.Sprint("stop ", bad.ID)
	if p.collect() == nil {
		t.Fatal("a failed stop was not reported")
	}
	told := []string{p.machine.broken, fmt.Sprint("stop ", good.ID)}
	p.expect(good, false, model.SingBoxStatusExpired, 0, told...)
	p.expect(bad, true, model.SingBoxStatusStopped, 0)

	p.node.Status = model.StatusOffline
	p.must(p.collect())
	p.expect(bad, true, model.SingBoxStatusStopped, 0)

	// Rules that cannot be put back come after everything else.
	p = newProxyTest(t)
	lost := p.add(model.SingBoxUser{Enabled: true, Status: model.SingBoxStatusStopped})
	late := p.add(model.SingBoxUser{Enabled: true, Status: model.SingBoxStatusStopped, ExpiresAt: past})
	delete(p.machine.counted, lost.ID)
	p.machine.broken = "rules"
	if p.collect() == nil {
		t.Fatal("rules that were not put back were not reported")
	}
	if first := p.machine.log[0]; first != fmt.Sprint("stop ", late.ID) {
		t.Fatal("first came", first)
	}
}

func TestInUse(t *testing.T) {
	p := newProxyTest(t)
	tcp := p.add(model.SingBoxUser{Enabled: true, Status: model.SingBoxStatusStopped})
	udp := p.add(model.SingBoxUser{Enabled: true, Status: model.SingBoxStatusStopped})
	for id, protocol := range map[int64]string{tcp.ID: "trojan", udp.ID: "hysteria2"} {
		_, err := p.s.store.DB().ExecContext(t.Context(), `UPDATE singbox_users SET protocol=? WHERE id=?`, protocol, id)
		p.must(err)
	}
	// Somebody knocking on a TCP port is not a client; UDP has only its packets to tell.
	p.machine.counted[tcp.ID], p.machine.counted[udp.ID] = [2]int64{60, 0}, [2]int64{60, 0}
	p.must(p.collect())
	p.expect(tcp, true, model.SingBoxStatusStopped, 60)
	p.expect(udp, true, model.SingBoxStatusRunning, 60)
	p.machine.connected = []int{tcp.Port}
	p.s.singBoxActive.Store(udp.ID, time.Now().Add(-singBoxActiveFor))
	p.must(p.collect())
	p.expect(tcp, true, model.SingBoxStatusRunning, 60)
	p.expect(udp, true, model.SingBoxStatusStopped, 60)
}

// 机器重启或防火墙重载后计数规则和限速都没了，要补回去；读不到计数不等于规则丢了，
// 不能去改防火墙。
func TestLostRulesArePutBack(t *testing.T) {
	p := newProxyTest(t)
	u := p.add(model.SingBoxUser{Enabled: true, Status: model.SingBoxStatusStopped, UploadLimitBps: 20_000_000, RawIn: 500})
	p.machine.unreadable, p.machine.limited = true, true
	if p.collect() == nil {
		t.Fatal("unreadable counters were not reported")
	}
	p.expect(u, true, model.SingBoxStatusStopped, 0)

	p.machine.unreadable, p.machine.limited = false, false
	delete(p.machine.counted, u.ID)
	p.must(p.collect())
	p.expect(u, true, model.SingBoxStatusStopped, 0, "limit", "rules")

	// Rebuilt counters start over, and all they show is new, even when it is
	// more than they had counted before.
	p.machine.counted[u.ID] = [2]int64{540, 2}
	p.must(p.collect())
	p.expect(u, true, model.SingBoxStatusRunning, 542) // the limit is not tried again at once

	// A machine that cannot limit says so, until it can.
	due := func() { p.s.singBoxLimitTried.Clear() }
	reason := func() string {
		got, err := p.s.store.SingBoxUserByID(t.Context(), u.ID)
		p.must(err)
		return got.RateLimitError
	}
	due()
	p.machine.broken = "limit"
	p.must(p.collect())
	if reason() == "" {
		t.Fatal("a refused limit was not recorded")
	}
	due()
	p.machine.broken, p.machine.limited = "", true
	p.must(p.collect())
	if reason() != "" {
		t.Fatal(reason())
	}
	p.machine.did()
	due()
	p.must(p.collect())
	p.expect(u, true, model.SingBoxStatusRunning, 542)
}

// The machine stopped a node but could not say so. The record still has it
// running, and so it has to run again once there is quota.
func TestLostAnswerIsMadeUpFor(t *testing.T) {
	p := newProxyTest(t)
	u := p.add(model.SingBoxUser{Enabled: true, Status: model.SingBoxStatusStopped, BaseQuotaBytes: 100, UsedIn: 100})
	start, stop := fmt.Sprint("start ", u.ID), fmt.Sprint("stop ", u.ID)
	p.machine.mute = true
	if p.s.settleSingBox(t.Context(), p.node, u.ID) == nil {
		t.Fatal("a lost answer was not reported")
	}
	p.machine.mute = false
	p.must(p.s.AddSingBoxTopUp(t.Context(), u.ID, 50))
	p.expect(u, true, model.SingBoxStatusStopped, 100, start, stop)
	p.must(p.collect())
	p.expect(u, true, model.SingBoxStatusStopped, 100)

	// The same when it was closed by hand.
	p.machine.broken = stop
	if p.s.SetSingBoxEnabled(t.Context(), u.ID, false) == nil {
		t.Fatal("a failed stop was not reported")
	}
	p.machine.broken = ""
	p.must(p.collect())
	p.expect(u, true, model.SingBoxStatusStopped, 100, start, stop)
}

// The script runs against what iptables-save prints, in this computer's shell.
func TestSampleScriptReadsCounters(t *testing.T) {
	first := &model.SingBoxUser{ID: 7, Port: 30001}
	second := &model.SingBoxUser{ID: 70, Port: 30002}
	users := []*model.SingBoxUser{first, second}
	rule := func(u *model.SingBoxUser, proto, side, direction string, bytes int) string {
		return fmt.Sprintf("[3:%d] -A HOP_FWD_SB_%s -p %s -m %s --%s %d -m comment --comment \"hop-forwarder-sb:%d:%s\"\n", bytes, strings.ToUpper(direction), proto, proto, side, u.Port, u.ID, direction)
	}
	rules := func(u *model.SingBoxUser, base int) string {
		return rule(u, "tcp", "dport", "in", base+1) + rule(u, "tcp", "sport", "out", base+2) +
			rule(u, "udp", "dport", "in", base+3) + rule(u, "udp", "sport", "out", base+4)
	}
	const hooks = "[9:900] -A INPUT -j HOP_FWD_SB_IN\n[9:900] -A INPUT -p tcp -m tcp --dport 22 -j ACCEPT\n[9:900] -A OUTPUT -j HOP_FWD_SB_OUT\n"
	const table = "*filter\n:INPUT ACCEPT [5:600]\n:HOP_FWD_SB_IN - [0:0]\n:HOP_FWD_SB_OUT - [0:0]\n"
	good := table + hooks + rules(first, 100) + rules(second, 1000)
	stale := rule(&model.SingBoxUser{ID: 7, Port: 29999}, "tcp", "dport", "in", 5555)

	for _, c := range []struct {
		name, v4   string
		want       map[int64][2]int64
		unreadable bool
	}{
		{"all there", good, map[int64][2]int64{7: {408, 412}, 70: {4008, 4012}}, false},
		{"rule of another port", good + stale, map[int64][2]int64{7: {408, 412}, 70: {4008, 4012}}, false},
		{"zero", table + hooks + strings.ReplaceAll(rules(first, 0), "[3:", "[0:"), map[int64][2]int64{7: {208, 212}}, false},
		{"one rule missing", table + hooks + rules(first, 100) + rule(second, "tcp", "dport", "in", 1), map[int64][2]int64{7: {408, 412}}, false},
		{"one rule twice", good + rule(first, "tcp", "dport", "in", 1), map[int64][2]int64{70: {4008, 4012}}, false},
		{"hook gone", strings.Replace(good, "[9:900] -A INPUT -j HOP_FWD_SB_IN\n", "", 1), nil, false},
		{"hooked twice", good + "[9:900] -A INPUT -j HOP_FWD_SB_IN\n", nil, false},
		{"hook below an accept", strings.Replace(good, "[9:900] -A INPUT -j", "[1:1] -A INPUT -p udp -m udp --dport 53 -j ACCEPT\n[9:900] -A INPUT -j", 1), nil, false},
		{"empty", "", nil, false},
		{"unreadable", "FAIL", nil, true},
	} {
		t.Run(c.name, func(t *testing.T) {
			bin := t.TempDir()
			v6 := table + hooks + rules(first, 100) + rules(second, 1000)
			for name, text := range map[string]string{"iptables-save": c.v4, "ip6tables-save": v6} {
				script := "#!/bin/sh\ncat <<'EOF'\n" + text + "EOF\n"
				if text == "FAIL" {
					script = "#!/bin/sh\nexit 1\n"
				}
				if err := os.WriteFile(filepath.Join(bin, name), []byte(script), 0o755); err != nil {
					t.Fatal(err)
				}
			}
			t.Setenv("PATH", bin+":"+os.Getenv("PATH"))
			var out strings.Builder
			if code := sshtest.Shell(singBoxSampleScript(users), nil, &out); code != 0 {
				t.Fatal("exit", code)
			}
			got := parseSingBoxSample(out.String(), users)
			if (got.unreadable != nil) != c.unreadable || len(got.counted) != len(c.want) {
				t.Fatalf("%+v from\n%s", got, out.String())
			}
			for id, want := range c.want {
				if got.counted[id] != want {
					t.Fatalf("node %d: %v, want %v", id, got.counted[id], want)
				}
			}
		})
	}
}
