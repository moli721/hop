// Package sshtest stands in for a machine: an SSH server on this computer.
package sshtest

import (
	"crypto/ed25519"
	"crypto/rand"
	"io"
	"net"
	"os/exec"
	"syscall"
	"testing"

	"golang.org/x/crypto/ssh"
)

// Command handles one command, or an interactive shell when that is empty: it
// reads in, prints to out and returns the exit status.
type Command func(command string, in io.Reader, out io.Writer) int

// Machine starts a server that lets anybody in and returns its port.
func Machine(t testing.TB, run Command) int {
	t.Helper()
	_, key, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	signer, err := ssh.NewSignerFromKey(key)
	if err != nil {
		t.Fatal(err)
	}
	cfg := &ssh.ServerConfig{NoClientAuth: true}
	cfg.AddHostKey(signer)
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ln.Close() })
	go func() {
		for {
			conn, err := ln.Accept()
			if err != nil {
				return
			}
			go serve(conn, cfg, run)
		}
	}()
	return ln.Addr().(*net.TCPAddr).Port
}

func serve(conn net.Conn, cfg *ssh.ServerConfig, run Command) {
	defer conn.Close()
	_, chans, reqs, err := ssh.NewServerConn(conn, cfg)
	if err != nil {
		return
	}
	go ssh.DiscardRequests(reqs)
	for pending := range chans {
		ch, reqs, err := pending.Accept()
		if err != nil {
			return
		}
		go func() {
			for req := range reqs {
				var wanted struct{ Command string }
				switch req.Type {
				case "exec":
					_ = ssh.Unmarshal(req.Payload, &wanted)
				case "shell":
				default:
					_ = req.Reply(req.Type == "pty-req", nil)
					continue
				}
				_ = req.Reply(true, nil)
				go func() {
					defer ch.Close()
					status := run(wanted.Command, ch, ch)
					_, _ = ch.SendRequest("exit-status", false, ssh.Marshal(struct{ Status uint32 }{uint32(status)}))
				}()
			}
		}()
	}
}

// Succeed is a machine on which everything works and nothing prints.
func Succeed(string, io.Reader, io.Writer) int { return 0 }

// Shell runs the command on this computer, in a process group of its own and
// with the output held open until its last process ends, as sshd does.
func Shell(command string, _ io.Reader, out io.Writer) int {
	cmd := exec.Command("sh", "-c", command)
	cmd.Stdout = out
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err := cmd.Run(); err != nil && cmd.ProcessState == nil {
		return 255
	}
	return max(cmd.ProcessState.ExitCode(), 0)
}
