package service

import (
	"context"
	"errors"
	"net"
	"os"
	"os/exec"
	"runtime"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/agenthub"
	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/sshtest"
)

func TestAgentReadingsOutrankSSHSamples(t *testing.T) {
	ctx := context.Background()
	st, svc := newTestLookup(t)
	svc.EnableAgents("test")
	node := seedNode(t, st, "edge")
	if err := st.PutNodeAgent(ctx, node.ID, hashAgentToken("token")); err != nil {
		t.Fatal(err)
	}

	cpu, badLoad := 42.0, -3.0
	// The agent's clock is a year off; the panel's clock dates the reading.
	svc.agentMetrics(node.ID, &model.NodeMetrics{CPUPercent: &cpu, Load1: &badLoad, CollectedAt: time.Now().AddDate(1, 0, 0)})
	shown := func() *model.NodeMetrics {
		t.Helper()
		all, err := svc.NodeMetrics(ctx)
		if err != nil {
			t.Fatal(err)
		}
		m := all[node.ID]
		if m == nil || m.CPUPercent == nil {
			t.Fatal("no reading shown")
		}
		return m
	}
	m := shown()
	if *m.CPUPercent != 42 || m.Source != model.MetricsAgent || m.Load1 != nil {
		t.Fatalf("agent reading = %v from %q, load %v", *m.CPUPercent, m.Source, m.Load1)
	}
	if d := time.Since(m.CollectedAt); d < 0 || d > time.Minute {
		t.Fatalf("reading dated by the agent's clock: %s", m.CollectedAt)
	}

	ssh := func() *model.NodeMetrics {
		one := 1.0
		return &model.NodeMetrics{CPUPercent: &one, Source: model.MetricsSSH, CollectedAt: time.Now().UTC()}
	}
	if err := svc.storeMetrics(ctx, node, ssh()); err != nil {
		t.Fatal(err)
	}
	if m := shown(); *m.CPUPercent != 42 {
		t.Fatal("an SSH sample replaced a fresh agent reading")
	}

	svc.dropAgent(node.ID)
	if err := st.DeleteNodeAgent(ctx, node.ID); err != nil {
		t.Fatal(err)
	}
	if err := svc.storeMetrics(ctx, node, ssh()); err != nil {
		t.Fatal(err)
	}
	if m := shown(); *m.CPUPercent != 1 || m.Source != model.MetricsSSH {
		t.Fatal("SSH sampling did not resume once the agent was gone")
	}
}

// 上报只进内存，攒到落库时一次写进去；这正是改动的目的：19 台机器每 3 秒一次的
// 上报曾经是每秒十几次提交。
func TestAgentReadingsReachTheDatabaseOnFlush(t *testing.T) {
	ctx := context.Background()
	st, svc := newTestLookup(t)
	svc.EnableAgents("test")
	kept := seedNode(t, st, "kept")
	removed := seedNode(t, st, "removed")
	for _, n := range []*model.Node{kept, removed} {
		if err := st.PutNodeAgent(ctx, n.ID, hashAgentToken(n.Name)); err != nil {
			t.Fatal(err)
		}
	}
	stored := func(id int64) *model.NodeMetrics {
		t.Helper()
		all, err := st.ListNodeMetrics(ctx)
		if err != nil {
			t.Fatal(err)
		}
		return all[id]
	}
	agentLastReport := func(id int64) *time.Time {
		t.Helper()
		a, err := st.NodeAgent(ctx, id)
		if err != nil {
			t.Fatal(err)
		}
		return a.LastReportAt
	}

	for i := range 3 {
		cpu := float64(10 + i)
		svc.agentMetrics(kept.ID, &model.NodeMetrics{CPUPercent: &cpu})
	}
	if stored(kept.ID) != nil || agentLastReport(kept.ID) != nil {
		t.Fatal("上报不该直接写库")
	}
	if agents, err := svc.NodeAgents(ctx); err != nil || agents[kept.ID].LastReportAt == nil {
		t.Fatalf("页面上应看得到刚才的上报: %+v %v", agents[kept.ID], err)
	}

	cpu := 5.0
	svc.agentMetrics(removed.ID, &model.NodeMetrics{CPUPercent: &cpu})
	// agent 在等待落库期间被卸载（没走 dropAgent 的竞态）：这条读数不写、也不再留着。
	if err := st.DeleteNodeAgent(ctx, removed.ID); err != nil {
		t.Fatal(err)
	}

	if err := svc.FlushAgentReadings(ctx); err != nil {
		t.Fatal(err)
	}
	if m := stored(kept.ID); m == nil || *m.CPUPercent != 12 || m.Source != model.MetricsAgent || agentLastReport(kept.ID) == nil {
		t.Fatalf("落库后应是最后一次读数: %+v", m)
	}
	if stored(removed.ID) != nil {
		t.Fatal("卸载了 agent 的机器不该写入读数")
	}
	if all, _ := svc.NodeMetrics(ctx); all[removed.ID] != nil {
		t.Fatal("卸载了 agent 的机器的读数不该继续显示")
	}

	if pending := svc.agents.readings.takeDirty(); len(pending) != 0 {
		t.Fatalf("没有新上报时不该再写库: %d 条待写", len(pending))
	}
}

func TestAgentTokens(t *testing.T) {
	ctx := context.Background()
	st, svc := newTestLookup(t)
	node := seedNode(t, st, "edge")
	for _, token := range []string{"", "never-issued"} {
		if _, err := svc.agentNode(ctx, token); !errors.Is(err, agenthub.ErrUnknownAgent) {
			t.Fatalf("token %q: %v", token, err)
		}
	}
	if err := st.PutNodeAgent(ctx, node.ID, hashAgentToken("old")); err != nil {
		t.Fatal(err)
	}
	if err := st.PutNodeAgent(ctx, node.ID, hashAgentToken("new")); err != nil {
		t.Fatal(err)
	}
	if _, err := svc.agentNode(ctx, "old"); !errors.Is(err, agenthub.ErrUnknownAgent) {
		t.Fatalf("a reinstall left the old token working: %v", err)
	}
	if id, err := svc.agentNode(ctx, "new"); err != nil || id != node.ID {
		t.Fatalf("new token: %d %v", id, err)
	}
}

func TestAgentUnitsForEachInitSystem(t *testing.T) {
	shell := "sh"
	if runtime.GOOS == "windows" {
		shell = "C:/Program Files/Git/bin/bash.exe"
		if _, err := os.Stat(shell); err != nil {
			t.Skip("POSIX shell unavailable")
		}
	} else if _, err := exec.LookPath(shell); err != nil {
		t.Skip("POSIX shell unavailable")
	}
	for _, init := range []model.InitSystem{model.InitSystemd, model.InitOpenRC} {
		path, unit, start, err := agentUnit(init)
		if err != nil || path == "" || !strings.Contains(unit, agentBinaryPath) || !strings.Contains(unit, agentConfigPath) {
			t.Fatalf("%s unit: %q %q %v", init, path, unit, err)
		}
		removal, err := agentRemoval(init)
		if err != nil || !strings.Contains(removal, "rm -f "+agentBinaryPath+" "+agentConfigPath) {
			t.Fatalf("%s removal: %q %v", init, removal, err)
		}
		for _, cmd := range []string{start, removal} {
			if out, err := exec.Command(shell, "-n", "-c", cmd).CombinedOutput(); err != nil {
				t.Fatalf("%s command does not parse: %v: %s", init, err, out)
			}
		}
	}
	if _, _, _, err := agentUnit(model.InitUnknown); err == nil {
		t.Fatal("unit for an unknown init system")
	}
	if _, err := agentRemoval(model.InitUnknown); err == nil {
		t.Fatal("removal for an unknown init system")
	}
}

// An upgrade of Hop keeps trying machines that are down. That must not lock out
// the agent still running there.
func TestReinstallingKeepsTheAgentOfAnUnreachableMachine(t *testing.T) {
	ctx := t.Context()
	s := newMachineService(t)
	s.EnableAgents("test")
	node := seedMachine(t, s, "down", sshtest.Succeed)
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	node.SSHPort = ln.Addr().(*net.TCPAddr).Port
	ln.Close() // nothing answers there now
	if err := s.store.UpdateNode(ctx, node); err != nil {
		t.Fatal(err)
	}
	if err := s.store.PutNodeAgent(ctx, node.ID, hashAgentToken("running")); err != nil {
		t.Fatal(err)
	}
	if err := s.store.SetAgentsToReinstall(ctx, []int64{node.ID}); err != nil {
		t.Fatal(err)
	}

	if _, err := s.InstallAgent(ctx, node.ID); err == nil || !strings.Contains(err.Error(), "连接「down」失败") {
		t.Fatalf("did not get as far as connecting: %v", err)
	}
	for range 2 {
		if err := s.ReinstallAgents(ctx); err != nil {
			t.Fatal(err)
		}
	}
	if id, err := s.agentNode(ctx, "running"); err != nil || id != node.ID {
		t.Fatalf("the running agent was locked out: %d %v", id, err)
	}
	if waiting, err := s.store.AgentsToReinstall(ctx); err != nil || !slices.Equal(waiting, []int64{node.ID}) {
		t.Fatalf("waiting %v, %v", waiting, err)
	}
}
