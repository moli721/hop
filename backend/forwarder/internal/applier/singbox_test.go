package applier

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

type roundTrip func(*http.Request) (*http.Response, error)

func (f roundTrip) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func singBoxArchive(t *testing.T, script string) []byte {
	t.Helper()
	var out bytes.Buffer
	gz := gzip.NewWriter(&out)
	tw := tar.NewWriter(gz)
	if err := tw.WriteHeader(&tar.Header{Name: singBoxRelease("amd64") + "/sing-box", Mode: 0o755, Size: int64(len(script))}); err != nil {
		t.Fatal(err)
	}
	if _, err := tw.Write([]byte(script)); err != nil {
		t.Fatal(err)
	}
	tw.Close()
	gz.Close()
	return out.Bytes()
}

func TestSingBoxArchiveRejectsWrongContentAndCachesTheRightOne(t *testing.T) {
	good := singBoxArchive(t, "#!/bin/sh\n")
	sum := sha256.Sum256(good)
	requests := 0
	s := NewSingBoxSource(filepath.Join(t.TempDir(), "sing-box"))
	s.checksums = map[string]string{"amd64": hex.EncodeToString(sum[:])}
	s.client = &http.Client{Transport: roundTrip(func(r *http.Request) (*http.Response, error) {
		requests++
		body := good
		if r.URL.Host == "github.com" { // the first source answers with something else
			body = []byte("not sing-box")
		}
		return &http.Response{StatusCode: http.StatusOK, Body: io.NopCloser(bytes.NewReader(body)), Request: r}, nil
	})}
	for range 2 {
		got, err := s.archive(context.Background(), "amd64")
		if err != nil || !bytes.Equal(got, good) {
			t.Fatalf("archive: %d bytes, %v", len(got), err)
		}
	}
	if requests != 2 {
		t.Errorf("made %d requests, want the rejected one and one download", requests)
	}
	if _, err := s.archive(context.Background(), "mips"); err == nil {
		t.Error("an architecture without a release was accepted")
	}
}

func TestInstallSingBoxCommandKeepsOnlyAProgramThatRuns(t *testing.T) {
	for _, tc := range []struct {
		name, script string
		installed    bool
	}{{"works", "#!/bin/sh\nexit 0\n", true}, {"does not run here", "#!/bin/sh\nexit 126\n", false}} {
		t.Run(tc.name, func(t *testing.T) {
			dir := filepath.Join(t.TempDir(), "install")
			target := filepath.Join(t.TempDir(), "bin", "sing-box")
			if err := os.MkdirAll(dir, 0o700); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(filepath.Join(dir, "sing-box.tar.gz"), singBoxArchive(t, tc.script), 0o600); err != nil {
				t.Fatal(err)
			}
			out, err := exec.Command("sh", "-c", installSingBoxCommand(dir, target, "amd64")).CombinedOutput()
			if (err == nil) != tc.installed {
				t.Fatalf("exit %v: %s", err, strings.TrimSpace(string(out)))
			}
			if _, err := os.Stat(target); (err == nil) != tc.installed {
				t.Errorf("program in place: %v", err)
			}
			if _, err := os.Stat(dir); !os.IsNotExist(err) {
				t.Error("the uploaded archive was left behind")
			}
		})
	}
}
