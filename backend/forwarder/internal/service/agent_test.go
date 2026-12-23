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

	"github.com/moli721/hop/backend/forwarder/internal/agenthub"
	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/sshtest"
)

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
