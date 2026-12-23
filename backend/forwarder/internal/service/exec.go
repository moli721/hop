package service

import (
	"context"
	"errors"
	"strings"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/sshx"
)

// execConnectWait bounds connecting, which comes on top of the command's time.
const execConnectWait = 10 * time.Second

// ExecInput is one command to run on a machine.
type ExecInput struct {
	Command        string `json:"command"`
	TimeoutSec     int    `json:"timeout_sec"`
	MaxOutputBytes int    `json:"max_output_bytes"`
}

// ExecResult is what became of it. ExitCode is nil when it did not run to its
// end; Error or TimedOut then says why.
type ExecResult struct {
	ExitCode  *int   `json:"exit_code"`
	Output    string `json:"output"`
	Truncated bool   `json:"truncated"`
	TimedOut  bool   `json:"timed_out"`
	Error     string `json:"error"`
}

func (in ExecInput) validate() error {
	switch {
	case strings.TrimSpace(in.Command) == "":
		return errors.New("命令不能为空")
	case in.TimeoutSec < 1 || in.TimeoutSec > 600:
		return errors.New("超时时间必须在 1–600 秒之间")
	case in.MaxOutputBytes < 1 || in.MaxOutputBytes > 4<<20:
		return errors.New("输出上限必须在 1 字节到 4 MB 之间")
	}
	return nil
}

// Exec runs one command on a machine over a connection of its own: ending it
// must not disturb the shared one.
func (s *Service) Exec(ctx context.Context, nodeID int64, in ExecInput) (*ExecResult, error) {
	if err := in.validate(); err != nil {
		return nil, err
	}
	node, err := s.store.NodeByID(ctx, nodeID)
	if err != nil {
		return nil, err
	}
	dialCtx, cancel := context.WithTimeout(ctx, execConnectWait)
	defer cancel()
	client, err := s.pool.Dedicated(dialCtx, node)
	if err != nil {
		return &ExecResult{Error: err.Error()}, nil
	}
	defer client.Close()

	runCtx, cancel := context.WithTimeout(ctx, time.Duration(in.TimeoutSec)*time.Second)
	defer cancel()
	out, err := sshx.Exec(runCtx, client.Client, in.Command, in.MaxOutputBytes)
	result := &ExecResult{ExitCode: out.ExitCode, Output: out.Text, Truncated: out.Truncated}
	if errors.Is(err, context.DeadlineExceeded) {
		result.TimedOut = true
	} else if err != nil {
		result.Error = err.Error()
	}
	return result, nil
}
