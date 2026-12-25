package service

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"

	"golang.org/x/crypto/ssh"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/sshx"
)

// A node's speed is limited by the kernel, by port: what arrives for the port
// is the client's upload and what leaves from it the client's download. Each
// has one limiter, shared by IPv4 and IPv6 and by every way out of the machine.

func singBoxLinuxUser(id int64) string { return fmt.Sprintf("hop-forwarder-sb-%d", id) }

func ensureSingBoxLinuxUser(ctx context.Context, client *ssh.Client, id int64) error {
	name := shellQuote(singBoxLinuxUser(id))
	cmd := "set -e\nif ! id -u " + name + " >/dev/null 2>&1; then if command -v useradd >/dev/null 2>&1; then useradd --system --no-create-home --shell /usr/sbin/nologin " + name + "; elif command -v adduser >/dev/null 2>&1; then adduser -S -D -H -s /sbin/nologin " + name + "; else echo '无法创建 sing-box 独立系统用户' >&2; exit 1; fi; fi"
	_, err := sshx.RunCheck(ctx, client, cmd)
	return err
}

func singBoxLimited(u *model.SingBoxUser) bool { return u.UploadLimitBps > 0 || u.DownloadLimitBps > 0 }

// singBoxLimitPref is the first of a node's two filter priorities, IPv4 and
// IPv6, which have to differ. The kernel hands out its own from 49152 on.
func singBoxLimitPref(id int64) int64 { return 20000 + id%10000*2 }

// singBoxLimiter is the number of a node's upload limiter, followed by the one
// for downloads.
func singBoxLimiter(id int64) int64 { return 1_200_000_000 + id*2 }

// singBoxLimitFilters names the filters a limited node has on each device, as
// singBoxLimitsScript prints them.
func singBoxLimitFilters(u *model.SingBoxUser) []string {
	var filters []string
	pref := singBoxLimitPref(u.ID)
	if u.UploadLimitBps > 0 {
		filters = append(filters, fmt.Sprintf("ingress %d", pref), fmt.Sprintf("ingress %d", pref+1))
	}
	if u.DownloadLimitBps > 0 {
		filters = append(filters, fmt.Sprintf("egress %d", pref), fmt.Sprintf("egress %d", pref+1))
	}
	return filters
}

// Every device with a default route, and the machine itself for a route that
// lands on a node next to it.
const singBoxDevices = `devices=$({ ip -4 route show default; ip -6 route show default; } 2>/dev/null | awk '{ for (i = 1; i < NF; i++) if ($i == "dev") print $(i+1) }' | sort -u)
`

const singBoxLimitsScript = singBoxDevices + `for dev in $devices lo; do
    echo "device $dev"
    for side in ingress egress; do
        tc filter show dev "$dev" $side 2>/dev/null | awk -v dev="$dev" -v side=$side '
            $1 == "filter" { for (i = 2; i < NF; i++) if ($i == "pref") pref = $(i+1) }
            /police/ { print "limit", dev, side, pref }' | sort -u
    done
done
`

// singBoxRateScript puts a node's limits in force, or takes them away when it
// has none. The limiter is set before the filters refer to it: a filter that
// names an existing one takes it as it is, old speed included.
func singBoxRateScript(u *model.SingBoxUser) string {
	// A burst smaller than one packet as the kernel hands them over, up to 64
	// KB, would drop every one of them.
	burst := func(rate int64) int64 { return max(rate/8/10, 256<<10) }
	pref, limiter := singBoxLimitPref(u.ID), singBoxLimiter(u.ID)
	return singBoxToolPath + fmt.Sprintf(`set -e
command -v tc >/dev/null 2>&1 || exit 20
%s[ -n "$devices" ] || exit 21
limit() { # side, port field, limiter, bit/s, burst
    for dev in $devices lo; do
        tc filter del dev "$dev" $1 pref %d 2>/dev/null || true
        tc filter del dev "$dev" $1 pref %d 2>/dev/null || true
    done
    if [ "$4" = 0 ]; then
        # The filters let go of it a moment after they are gone.
        for try in 1 2 3; do
            tc actions get action police index $3 >/dev/null 2>&1 || return 0
            tc actions del action police index $3 2>/dev/null && return 0
            sleep 1
        done
        return 0
    fi
    tc actions replace action police rate "$4"bit burst $5 mtu 70000 conform-exceed drop index $3
    for dev in $devices lo; do
        tc qdisc show dev "$dev" | grep -q clsact || tc qdisc add dev "$dev" clsact
        tc filter add dev "$dev" $1 pref %d protocol ip u32 match ip $2 %d 0xffff action police index $3
        tc filter add dev "$dev" $1 pref %d protocol ipv6 u32 match ip6 $2 %d 0xffff action police index $3
    done
}
limit ingress dport %d %d %d
limit egress sport %d %d %d
`, singBoxDevices, pref, pref+1, pref, u.Port, pref+1, u.Port,
		limiter, u.UploadLimitBps, burst(u.UploadLimitBps),
		limiter+1, u.DownloadLimitBps, burst(u.DownloadLimitBps))
}

func applySingBoxRateLimit(ctx context.Context, client *ssh.Client, u *model.SingBoxUser) error {
	res, err := sshx.Run(ctx, client, singBoxRateScript(u))
	if err != nil {
		return err
	}
	switch res.ExitCode {
	case 0:
		return nil
	case 20, 21:
		if !singBoxLimited(u) { // then there is no limit to take away either
			return nil
		}
		if res.ExitCode == 21 {
			return errors.New("找不到机器的出口网卡")
		}
		return errors.New("机器上没有限速用的 tc 命令，请安装 iproute2")
	default:
		return fmt.Errorf("机器的系统不支持限速：%s", strings.TrimSpace(res.Stderr))
	}
}

// limitSingBox puts a node's speed limit in force and records whether it is.
func (s *Service) limitSingBox(ctx context.Context, node *model.Node, id int64) error {
	release, err := s.lockSingBox(ctx, id)
	if err != nil {
		return err
	}
	defer release()
	u, err := s.store.SingBoxUserByID(ctx, id)
	if err != nil {
		return err
	}
	reason := "机器连不上，恢复后会自动设置"
	if node.Status != model.StatusOffline {
		s.singBoxLimitTried.Store(id, time.Now())
		if client, err := s.pool.Get(ctx, node); err == nil {
			reason = ""
			if err := applySingBoxRateLimit(ctx, client.Client, u); err != nil {
				reason = err.Error()
			}
		}
	}
	if reason == u.RateLimitError {
		return nil
	}
	return s.store.SetSingBoxRateError(ctx, id, reason)
}

// singBoxLimitRetry spaces out attempts at a limit the machine will not take.
const singBoxLimitRetry = time.Minute

func (s *Service) singBoxLimitDue(id int64, now time.Time) bool {
	tried, ok := s.singBoxLimitTried.Load(id)
	return !ok || now.Sub(tried.(time.Time)) >= singBoxLimitRetry
}

func removeSingBoxRateLimit(ctx context.Context, client *ssh.Client, id int64) error {
	_, err := sshx.Run(ctx, client, singBoxRateScript(&model.SingBoxUser{ID: id}))
	return err
}
