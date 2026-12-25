package service

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"strconv"
	"strings"

	"golang.org/x/crypto/ssh"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/sshx"
)

// The counting rules of proxy nodes live in two chains, one hooked into INPUT
// for what arrives at a node's port and one into OUTPUT for what leaves from
// it. Together in one chain they would count what a relay on the same machine
// hands to a node twice, as it passes both hooks. The rules have no target:
// they count and fall through. A node has one per protocol and direction,
// tagged with its id. IPv4 and IPv6 are counted apart, as neither tool sees
// the other's packets.
const singBoxChainIn, singBoxChainOut = "HOP_FWD_SB_IN", "HOP_FWD_SB_OUT"

// A shell opened over SSH does not always look where these tools are.
const singBoxToolPath = "PATH=\"$PATH:/usr/sbin:/sbin\"\n"

func singBoxAcctTag(id int64) string { return fmt.Sprintf("hop-forwarder-sb:%d:", id) }

// ensureSingBoxAccounting makes the machine count a node's port once. Rules
// that are right already are left alone, as replacing one restarts its counter;
// startedOver says that it had to. With fresh they start over in any case: a
// node that is new to a port begins at zero.
func ensureSingBoxAccounting(ctx context.Context, client *ssh.Client, id int64, port int, fresh bool) (startedOver bool, err error) {
	res, err := sshx.Run(ctx, client, ensureSingBoxAccountingScript(id, port, fresh))
	if err != nil {
		return false, err
	}
	if res.ExitCode != 0 {
		return false, fmt.Errorf("install counting rules: exit %d: %s", res.ExitCode, strings.TrimSpace(res.Stderr))
	}
	return strings.Contains(res.Stdout, "started over"), nil
}

func ensureSingBoxAccountingScript(id int64, port int, fresh bool) string {
	whole := 1
	if fresh {
		whole = 0
	}
	return singBoxToolPath + fmt.Sprintf(`set -e
tag=%s port=%d whole=%d doubled=0
each() {
    for bin in iptables ip6tables; do
        $1 INPUT %s dport in
        $1 OUTPUT %s sport out
    done
}
rules() { "$bin" -S "$1" | grep -F -- "$tag" || true; }
unhook() { while "$bin" -D "$1" -j "$2" 2>/dev/null; do :; done; }
check() {
    "$bin" -nL "$2" >/dev/null 2>&1 || "$bin" -N "$2"
    # An ACCEPT above the hook would let packets past uncounted.
    hooked=$("$bin" -S "$1" | awk -v chain="$2" '
        $(NF-1) == "-j" && $NF == chain { hooks++; if (!hidden) good++ }
        { for (i = 1; i < NF; i++) if ($i == "-j" && $(i+1) == "ACCEPT") hidden = 1 }
        END { print hooks + 0, good + 0 }')
    if [ "$hooked" != "1 1" ]; then
        [ "${hooked%% *}" -le 1 ] || doubled=1
        unhook "$1" "$2"
        "$bin" -I "$1" 1 -j "$2"
    fi
    for p in tcp udp; do
        "$bin" -C "$2" -p $p --$3 "$port" -m comment --comment "$tag$4" >/dev/null 2>&1 || whole=0
    done
    [ "$(rules "$2" | wc -l)" -eq 2 ] || whole=0
}
clear() { "$bin" -F "$2"; }
drop() { rules "$2" | sed 's/^-A /-D /' | while read -r rule; do eval "\"$bin\" $rule"; done; }
add() { for p in tcp udp; do "$bin" -A "$2" -p $p --$3 "$port" -m comment --comment "$tag$4"; done; }
# Until 3.4 both directions were counted in one chain.
retire() {
    "$bin" -nL HOP_FWD_SB_ACCT >/dev/null 2>&1 || return 0
    unhook "$1" HOP_FWD_SB_ACCT
    [ "$1" = OUTPUT ] || return 0
    "$bin" -F HOP_FWD_SB_ACCT
    "$bin" -X HOP_FWD_SB_ACCT
}
each check
# A chain hooked twice has counted every node twice.
if [ "$doubled" = 1 ]; then each clear; whole=0; fi
if [ "$whole" = 1 ]; then exit 0; fi
# All of a node's counters start over together. If only some did, their sum
# would drop without being new, and the rest would be added a second time.
each drop
each add
each retire
echo "started over"
`, shellQuote(singBoxAcctTag(id)), port, whole, singBoxChainIn, singBoxChainOut)
}

// singBoxSample is what one look at a machine says about its proxy nodes.
type singBoxSample struct {
	// counted holds the bytes that came in and went out by node, for those
	// whose counting rules are all there.
	counted map[int64][2]int64
	// connected holds the ports with a client connected over TCP.
	connected map[int]bool
	// unlimited holds the nodes whose speed limit the machine does not have.
	unlimited map[int64]bool
	// unreadable says why nothing was counted, when it could not be read.
	unreadable error
}

// singBoxSampleScript reads everything in one command, so a machine costs the
// same however many nodes it has. iptables-save shows the hooks and the
// counters as they are at one moment.
func singBoxSampleScript(users []*model.SingBoxUser) string {
	var ports strings.Builder
	limits := false
	for _, u := range users {
		fmt.Fprintf(&ports, " %04X", u.Port)
		limits = limits || singBoxLimited(u)
	}
	script := singBoxToolPath + fmt.Sprintf(`for bin in iptables ip6tables; do
    command -v "$bin-save" >/dev/null 2>&1 || { echo "unreadable $bin"; continue; }
    { "$bin-save" -c -t filter 2>/dev/null || echo failed; } | awk -v bin="$bin" '
        BEGIN { chain["INPUT"] = "%s"; chain["OUTPUT"] = "%s" }
        $0 == "failed" { print "unreadable", bin; next }
        $2 == "-A" && ($3 in chain) {
            if ($(NF-1) == "-j" && $NF == chain[$3]) print "hook", bin, $3, (hidden[$3] ? "hidden" : "good")
            for (i = 4; i < NF; i++) if ($i == "-j" && $(i+1) == "ACCEPT") hidden[$3] = 1
        }
        $2 == "-A" && ($3 == chain["INPUT"] || $3 == chain["OUTPUT"]) {
            gsub(/[^0-9:]/, "", $1); split($1, count, ":"); proto = port = tag = "-"
            for (i = 4; i < NF; i++) {
                if ($i == "-p") proto = $(i+1)
                if ($i == "--dport" || $i == "--sport") port = $(i+1)
                if ($i == "--comment") { tag = $(i+1); gsub(/"/, "", tag) }
            }
            print "rule", bin, tag, proto, port, count[2]
        }'
done
cat /proc/net/tcp /proc/net/tcp6 2>/dev/null | awk -v ports=%s '
    $4 == "01" { n = split($2, at, ":"); if (index(ports, " " at[n] " ")) seen[at[n]] = 1 }
    END { for (port in seen) print "tcp", port }'
`, singBoxChainIn, singBoxChainOut, shellQuote(ports.String()+" "))
	if limits {
		script += singBoxLimitsScript
	}
	return script
}

// parseSingBoxSample reads the answer. Every rule has to be there exactly once
// and every hook in its place: a node counted twice or in part is not counted.
func parseSingBoxSample(out string, users []*model.SingBoxUser) singBoxSample {
	s := singBoxSample{counted: map[int64][2]int64{}, connected: map[int]bool{}, unlimited: map[int64]bool{}}
	hooks := map[string]int{}
	rules := map[string][]int64{}
	limits := map[string]bool{}
	var devices []string
	for _, line := range strings.Split(out, "\n") {
		f := strings.Fields(line)
		switch {
		case len(f) == 2 && f[0] == "unreadable":
			s.unreadable = errors.New("机器上读不到 " + f[1] + " 的计数")
		case len(f) == 4 && f[0] == "hook":
			hooks[f[1]+" "+f[2]]++
			if f[3] != "good" {
				hooks[f[1]+" "+f[2]]++
			}
		case len(f) == 6 && f[0] == "rule":
			if bytes, err := strconv.ParseInt(f[5], 10, 64); err == nil {
				key := strings.Join(f[1:5], " ")
				rules[key] = append(rules[key], bytes)
			}
		case len(f) == 2 && f[0] == "tcp":
			if port, err := strconv.ParseInt(f[1], 16, 32); err == nil {
				s.connected[int(port)] = true
			}
		case len(f) == 2 && f[0] == "device":
			devices = append(devices, f[1])
		case len(f) == 4 && f[0] == "limit":
			limits[strings.Join(f[1:], " ")] = true
		}
	}

	for _, u := range users {
		if singBoxLimited(u) {
			s.unlimited[u.ID] = len(devices) == 0 || slices.ContainsFunc(singBoxLimitFilters(u), func(filter string) bool {
				return slices.ContainsFunc(devices, func(dev string) bool { return !limits[dev+" "+filter] })
			})
		}
		if total, whole := countedSingBox(u, hooks, rules); whole && s.unreadable == nil {
			s.counted[u.ID] = total
		}
	}
	return s
}

func countedSingBox(u *model.SingBoxUser, hooks map[string]int, rules map[string][]int64) (total [2]int64, whole bool) {
	for _, bin := range []string{"iptables", "ip6tables"} {
		if hooks[bin+" INPUT"] != 1 || hooks[bin+" OUTPUT"] != 1 {
			return total, false
		}
		for i, direction := range []string{"in", "out"} {
			for _, proto := range []string{"tcp", "udp"} {
				counted := rules[fmt.Sprintf("%s %s%s %s %d", bin, singBoxAcctTag(u.ID), direction, proto, u.Port)]
				if len(counted) != 1 {
					return total, false
				}
				total[i] += counted[0]
			}
		}
	}
	return total, true
}

func (s *Service) sampleSingBox(ctx context.Context, client *ssh.Client, users []*model.SingBoxUser) (singBoxSample, error) {
	res, err := sshx.Run(ctx, client, singBoxSampleScript(users))
	if err != nil {
		return singBoxSample{}, err
	}
	if res.ExitCode != 0 {
		return singBoxSample{}, fmt.Errorf("read counters: exit %d: %s", res.ExitCode, strings.TrimSpace(res.Stderr))
	}
	return parseSingBoxSample(res.Stdout, users), nil
}
