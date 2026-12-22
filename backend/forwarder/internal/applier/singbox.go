package applier

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"golang.org/x/crypto/ssh"

	"github.com/moli721/hop/backend/forwarder/internal/sshx"
)

// SingBoxVersion is the sing-box release put on a machine that has none.
const SingBoxVersion = "1.14.7"

// singBoxChecksums pins the archive of each architecture, because a mirror may
// serve it. The musl builds are statically linked and run on every distribution.
var singBoxChecksums = map[string]string{
	"amd64": "eeefe94753321ecf679d5f12e5e7c287889304be50a7185b975a55a6e900fc39",
	"arm64": "bac1ea2997b5483704d851bc734a88bad97843c026f3458b6440b064ecc2594f",
}

// SingBoxSource downloads each sing-box archive once and keeps it on disk.
type SingBoxSource struct {
	dir       string
	client    *http.Client
	checksums map[string]string

	mu sync.Mutex
}

func NewSingBoxSource(dir string) *SingBoxSource {
	return &SingBoxSource{dir: dir, client: &http.Client{Timeout: 5 * time.Minute}, checksums: singBoxChecksums}
}

func singBoxRelease(arch string) string {
	return fmt.Sprintf("sing-box-%s-linux-%s-musl", SingBoxVersion, arch)
}

func (s *SingBoxSource) archive(ctx context.Context, arch string) ([]byte, error) {
	want, ok := s.checksums[arch]
	if !ok {
		return nil, fmt.Errorf("没有适合 %q 处理器的版本", arch)
	}
	check := func(r io.Reader) ([]byte, error) {
		content, err := io.ReadAll(r)
		if err != nil {
			return nil, err
		}
		if sum := sha256.Sum256(content); hex.EncodeToString(sum[:]) != want {
			return nil, fmt.Errorf("下载的文件校验不通过")
		}
		return content, nil
	}

	s.mu.Lock()
	defer s.mu.Unlock()
	name := singBoxRelease(arch) + ".tar.gz"
	path := filepath.Join(s.dir, name)
	if f, err := os.Open(path); err == nil {
		content, err := check(f)
		f.Close()
		if err == nil {
			return content, nil
		}
	}
	content, err := downloadRelease(ctx, s.client,
		fmt.Sprintf("https://github.com/SagerNet/sing-box/releases/download/v%s/%s", SingBoxVersion, name), check)
	if err != nil {
		return nil, fmt.Errorf("面板下载 sing-box 失败：%w", err)
	}
	if err := os.MkdirAll(s.dir, 0o700); err != nil {
		return nil, err
	}
	return content, os.WriteFile(path, content, 0o600)
}

// SingBoxInstallError explains why a machine has no sing-box to run a node with.
type SingBoxInstallError struct {
	Node  string
	cause error
}

func (e *SingBoxInstallError) Error() string {
	return fmt.Sprintf("在「%s」上安装 sing-box 失败：%v", e.Node, e.cause)
}
func (e *SingBoxInstallError) Unwrap() error { return e.cause }

// EnsureSingBox returns the path of sing-box on a machine, installing it first
// when the machine has none. A sing-box already there is left as it is.
func (a *Applier) EnsureSingBox(ctx context.Context, client *ssh.Client, name, arch string) (string, error) {
	fail := func(err error) (string, error) { return "", &SingBoxInstallError{name, err} }
	res, err := sshx.Run(ctx, client, "command -v sing-box || command -v /usr/local/bin/sing-box")
	if err != nil {
		return fail(err)
	}
	if res.ExitCode == 0 {
		return strings.TrimSpace(strings.Split(res.Stdout, "\n")[0]), nil
	}
	archive, err := a.singBox.archive(ctx, arch)
	if err != nil {
		return fail(err)
	}
	const dir = "/var/lib/hop-forwarder-singbox/install"
	if err := sshx.WriteFile(ctx, client, dir+"/sing-box.tar.gz", archive, "0600"); err != nil {
		return fail(err)
	}
	res, err = sshx.Run(ctx, client, installSingBoxCommand(dir, "/usr/local/bin/sing-box", arch))
	if err != nil {
		return fail(err)
	}
	if res.ExitCode != 0 {
		return fail(fmt.Errorf("%s", strings.TrimSpace(res.Stderr)))
	}
	return "/usr/local/bin/sing-box", nil
}

// installSingBoxCommand unpacks the uploaded archive and only puts the program
// in place after it has run on this machine.
func installSingBoxCommand(dir, target, arch string) string {
	return fmt.Sprintf(`cd %[1]s && tar -xzf sing-box.tar.gz && chmod 0755 %[2]s/sing-box && ./%[2]s/sing-box version >/dev/null &&
mkdir -p "$(dirname %[3]s)" && mv -f %[2]s/sing-box %[3]s
code=$?; cd / && rm -rf %[1]s; exit $code`, dir, singBoxRelease(arch), target)
}
