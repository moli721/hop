package sshx

import (
	"bytes"
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"golang.org/x/crypto/ssh"
)

// ErrCommandLost means the machine hung up before the command had ended.
var ErrCommandLost = errors.New("SSH 连接在命令结束前断开了")

// Output is what a command printed, standard error included. ExitCode is nil
// when it did not run to its end.
type Output struct {
	ExitCode  *int
	Text      string
	Truncated bool
}

// The shell says its process id first, so that the command and everything it
// started can be ended, and the exit code last: a program left running in the
// background keeps the channel open long after the command is done.
const execScript = `echo $$
export COLUMNS=512 LINES=64 TERM=dumb NO_COLOR=1 PAGER=cat SYSTEMD_PAGER=cat GIT_PAGER=cat
sh=sh; command -v bash >/dev/null 2>&1 && sh=bash
"$sh" -c "$1" </dev/null 2>&1
printf '\n%s:%d\n' "$2" "$?"`

const (
	execMarkerRoom = 128 // more than the longest last line
	execKillWait   = 5 * time.Second
)

// Exec runs a command with nothing to read from and keeps the first limit
// bytes it prints. When ctx ends first, the command is killed and what it
// printed so far comes with the error.
func Exec(ctx context.Context, client *ssh.Client, command string, limit int) (Output, error) {
	marker := rand.Text()
	out := &execOutput{
		limit: limit, ended: make(chan struct{}),
		last: regexp.MustCompile(`\n` + marker + `:(\d+)\n`),
	}
	var session *ssh.Session
	err := withClientContext(ctx, client, func() (err error) {
		if session, err = client.NewSession(); err != nil {
			return fmt.Errorf("new session: %w", err)
		}
		session.Stdout = out
		// sshd makes what it starts the leader of a process group; exec keeps it so.
		return session.Start("exec sh -c " + Quote(execScript) + " sh " + Quote(command) + " " + marker)
	})
	if session != nil {
		defer session.Close()
	}
	if err != nil {
		return Output{}, err
	}
	gone := make(chan struct{})
	go func() {
		_ = session.Wait()
		close(gone)
	}()
	select {
	case <-out.ended:
	case <-gone:
	case <-ctx.Done():
		if pid := out.leader(); pid != "" {
			killCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), execKillWait)
			defer cancel()
			_, _ = Run(killCtx, client, "kill -9 -"+pid+" || kill -9 "+pid)
		}
		return out.result(), ctx.Err()
	}
	result := out.result()
	if result.ExitCode == nil {
		return result, ErrCommandLost
	}
	return result, nil
}

// execOutput keeps the start of what a command prints and looks for its last
// line in the rest.
type execOutput struct {
	limit int
	last  *regexp.Regexp
	ended chan struct{}

	mu   sync.Mutex
	pid  string
	buf  []byte
	code *int
}

func (o *execOutput) Write(p []byte) (int, error) {
	o.mu.Lock()
	defer o.mu.Unlock()
	if o.code != nil {
		return len(p), nil
	}
	unsearched := max(0, len(o.buf)-execMarkerRoom) // the last line may arrive in pieces
	o.buf = append(o.buf, p...)
	if o.pid == "" {
		first, rest, ok := bytes.Cut(o.buf, []byte("\n"))
		if !ok {
			return len(p), nil
		}
		o.pid, o.buf, unsearched = string(first), rest, 0
	}
	if m := o.last.FindSubmatchIndex(o.buf[unsearched:]); m != nil {
		code, _ := strconv.Atoi(string(o.buf[unsearched+m[2] : unsearched+m[3]]))
		o.code, o.buf = &code, o.buf[:unsearched+m[0]]
		close(o.ended)
	} else if over := len(o.buf) - o.limit - execMarkerRoom; over > 0 {
		o.buf = append(o.buf[:o.limit], o.buf[o.limit+over:]...)
	}
	return len(p), nil
}

// leader is the process group to end, once it is known.
func (o *execOutput) leader() string {
	o.mu.Lock()
	defer o.mu.Unlock()
	if n, err := strconv.Atoi(o.pid); err != nil || n <= 1 {
		return ""
	}
	return o.pid
}

func (o *execOutput) result() Output {
	o.mu.Lock()
	defer o.mu.Unlock()
	kept := o.buf[:min(len(o.buf), o.limit)]
	return Output{ExitCode: o.code, Text: strings.ToValidUTF8(string(kept), "\uFFFD"), Truncated: len(o.buf) > o.limit}
}
