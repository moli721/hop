package sshx

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"golang.org/x/crypto/ssh"

	"github.com/moli721/hop/backend/forwarder/internal/sshtest"
)

func execClient(t *testing.T) *ssh.Client {
	t.Helper()
	client, err := ssh.Dial("tcp", fmt.Sprintf("127.0.0.1:%d", sshtest.Machine(t, sshtest.Shell)),
		&ssh.ClientConfig{User: "root", HostKeyCallback: ssh.InsecureIgnoreHostKey()})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { client.Close() })
	return client
}

func TestExecReportsOutputAndExitCode(t *testing.T) {
	client := execClient(t)
	for _, c := range []struct {
		command, want string
		code          int
		truncated     bool
	}{
		{"echo out; echo err >&2; exit 3", "out\nerr\n", 3, false},
		{"printf 'no newline'", "no newline", 0, false},
		{"true", "", 0, false},
		{"cat", "", 0, false}, // nothing to read from
		{"printf 'it'\"'\"'s $HOME' | tr a-z A-Z", "IT'S $HOME", 0, false},
		{"printf '%0100d' 0", strings.Repeat("0", 64), 0, true},
		{"i=0; while [ $i -lt 3000 ]; do echo 0123456789; i=$((i+1)); done; exit 7", strings.Repeat("0123456789\n", 6)[:64], 7, true},
	} {
		out, err := Exec(t.Context(), client, c.command, 64)
		if err != nil || out.ExitCode == nil || *out.ExitCode != c.code || out.Text != c.want || out.Truncated != c.truncated {
			t.Errorf("%q: %+v, %v", c.command, out, err)
		}
	}
	// Some shells also say "Killed".
	out, err := Exec(t.Context(), client, "kill -9 $$", 64)
	if err != nil || out.ExitCode == nil || *out.ExitCode != 137 {
		t.Errorf("a killed command: %+v, %v", out, err)
	}
}

// A program left running in the background keeps the channel open; the result
// must not wait for it.
func TestExecDoesNotWaitForWhatTheCommandLeavesBehind(t *testing.T) {
	client := execClient(t)
	start := time.Now()
	out, err := Exec(t.Context(), client, "sleep 5 & echo started", 1000)
	if err != nil || out.Text != "started\n" || time.Since(start) > 3*time.Second {
		t.Fatalf("%+v, %v after %s", out, err, time.Since(start))
	}
}

// Giving up ends the command on the machine, together with what it started.
func TestExecEndsTheCommandWhenTimeIsUp(t *testing.T) {
	client := execClient(t)
	pidFile := filepath.Join(t.TempDir(), "pid")
	ctx, cancel := context.WithTimeout(t.Context(), time.Second)
	defer cancel()
	out, err := Exec(ctx, client, "echo before; sleep 60 & echo $! >"+pidFile+"; wait", 1000)
	if !errors.Is(err, context.DeadlineExceeded) || out.Text != "before\n" || out.ExitCode != nil {
		t.Fatalf("%+v, %v", out, err)
	}
	raw, err := os.ReadFile(pidFile)
	if err != nil {
		t.Fatal(err)
	}
	pid, err := strconv.Atoi(strings.TrimSpace(string(raw)))
	if err != nil {
		t.Fatal(err)
	}
	for deadline := time.Now().Add(3 * time.Second); syscall.Kill(pid, 0) == nil; time.Sleep(20 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("the command is still running")
		}
	}
	// The connection itself is still good.
	if out, err := Exec(t.Context(), client, "echo again", 1000); err != nil || out.Text != "again\n" {
		t.Fatalf("%+v, %v", out, err)
	}
}

func TestExecReportsALostConnection(t *testing.T) {
	client := execClient(t)
	time.AfterFunc(300*time.Millisecond, func() { client.Close() })
	if out, err := Exec(t.Context(), client, "echo partial; sleep 3", 1000); !errors.Is(err, ErrCommandLost) || out.Text != "partial\n" {
		t.Fatalf("%+v, %v", out, err)
	}
}
