#!/bin/sh
# Pulse Agent installer — user-initiated, monitoring only.
# Supports systemd (Debian/Ubuntu/RHEL/KVM/LXC) and OpenRC (Alpine Linux / LXC / NAT).
# Short form:  curl -fsSL https://host/enroll.sh | sh -s -- https://host <TOKEN> [--reinstall]
# Legacy form: sh install-agent.sh --url https://host [--reinstall] < token
set -eu
umask 077

origin_arg=""
token=""
reinstall=0

while [ "$#" -gt 0 ]; do
    case "$1" in
        --url)
            [ "$#" -ge 2 ] || { echo 'Missing value for --url' >&2; exit 2; }
            origin_arg="$2"
            shift 2
            ;;
        --reinstall|--force)
            reinstall=1
            shift
            ;;
        -h|--help)
            echo 'Usage: curl -fsSL https://host/enroll.sh | sh -s -- https://host <TOKEN> [--reinstall]' >&2
            exit 0
            ;;
        *)
            if [ -z "$origin_arg" ]; then
                origin_arg="$1"
            elif [ -z "$token" ]; then
                token="$1"
            else
                echo "Unexpected argument: $1" >&2
                exit 2
            fi
            shift
            ;;
    esac
done

[ -n "$origin_arg" ] || { echo 'Usage: curl -fsSL https://host/enroll.sh | sh -s -- https://host <TOKEN> [--reinstall]' >&2; exit 2; }
[ "$(uname -s)" = Linux ] || { echo 'A Linux VPS is required.' >&2; exit 1; }

init_sys=""
if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
    init_sys="systemd"
elif [ -x /sbin/openrc-run ] && command -v rc-service >/dev/null 2>&1 && command -v rc-update >/dev/null 2>&1; then
    init_sys="openrc"
else
    echo 'A Linux VPS running systemd or OpenRC (Alpine) is required.' >&2
    exit 1
fi

origin_trimmed=${origin_arg%/}
case "$origin_trimmed" in
    https://*[!A-Za-z0-9._:\[\]-]*|https://|*[[:space:]]*)
        echo 'Expected the HTTPS management origin.' >&2
        exit 1
        ;;
    https://*) ;;
    *)
        echo 'Expected the HTTPS management origin.' >&2
        exit 1
        ;;
esac

if [ -z "$token" ]; then
    IFS= read -r token || { echo 'Provide the one-time token as argument or on stdin.' >&2; exit 1; }
fi
case "$token" in *[!A-Za-z0-9_-]*) echo 'Invalid enrollment token.' >&2; exit 1 ;; esac
[ "${#token}" -eq 43 ] || { echo 'Invalid enrollment token.' >&2; exit 1; }

if [ "$(id -u)" -ne 0 ]; then
    command -v sudo >/dev/null 2>&1 || { echo 'Run as root or install sudo.' >&2; exit 1; }
    command -v curl >/dev/null 2>&1 || { echo 'Missing prerequisite: curl' >&2; exit 1; }
    tmp_self=$(mktemp) || exit 1
    trap 'rm -f -- "$tmp_self"' EXIT
    curl --proto '=https' -fsS --connect-timeout 8 --max-time 25 "$origin_trimmed/enroll.sh" -o "$tmp_self"
    if [ "$reinstall" -eq 1 ]; then
        printf '%s\n' "$token" | sudo sh "$tmp_self" --url "$origin_trimmed" --reinstall
    else
        printf '%s\n' "$token" | sudo sh "$tmp_self" --url "$origin_trimmed"
    fi
    exit $?
fi

detect_mem_limit_mb() {
    lim_mb=0
    if [ -r /sys/fs/cgroup/memory.max ]; then
        raw=$(cat /sys/fs/cgroup/memory.max 2>/dev/null || true)
        case "$raw" in
            ''|max|*[!0-9]*) ;;
            *)
                if [ "${#raw}" -le 12 ]; then
                    lim_mb=$((raw / 1048576))
                fi
                ;;
        esac
    elif [ -r /sys/fs/cgroup/memory/memory.limit_in_bytes ]; then
        raw=$(cat /sys/fs/cgroup/memory/memory.limit_in_bytes 2>/dev/null || true)
        case "$raw" in
            ''|*[!0-9]*) ;;
            *)
                if [ "${#raw}" -le 12 ]; then
                    lim_mb=$((raw / 1048576))
                fi
                ;;
        esac
    fi
    if [ "$lim_mb" -le 0 ] && [ -r /proc/meminfo ]; then
        kb=$(awk '/^MemTotal:/ {print $2; exit}' /proc/meminfo 2>/dev/null || echo 0)
        case "$kb" in ''|*[!0-9]*) kb=0 ;; esac
        if [ "$kb" -gt 0 ]; then lim_mb=$((kb / 1024)); fi
    fi
    printf '%s\n' "$lim_mb"
}

python_stdlib_ok() {
    command -v python3 >/dev/null 2>&1 || return 1
    python3 -B -c '
import argparse,ast,base64,concurrent.futures,gc,grp,hashlib,http.client,ipaddress,json,os,pathlib,pwd,select,shutil,socket,ssl,subprocess,sys,tempfile,threading,urllib.parse,urllib.request
for base in sys.path:
    if base and base.startswith("/usr/lib/python") and os.path.isdir(base):
        for p in pathlib.Path(base).rglob("*.py"):
            if 0 in p.read_bytes():
                raise SystemExit(1)
' >/dev/null 2>&1
}

fsync_tree() {
    if command -v fsync >/dev/null 2>&1; then
        find "$1" -type f -exec fsync {} + 2>/dev/null || true
    elif command -v python3 >/dev/null 2>&1; then
        python3 -S -B -c '
import os, sys
for root, _, files in os.walk(sys.argv[1]):
    for fn in files:
        p = os.path.join(root, fn)
        try:
            fd = os.open(p, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass
' "$1" 2>/dev/null || true
    fi
    sync
}

extract_alpine_apk_data() {
    apk_file="$1"
    out_dir="$2"
    # Alpine .apk concatenates 2-3 independent gzip streams (signature + .PKGINFO in first <16 KiB, then DATA.tar.gz).
    # BusyBox tar/gzip stops after stream #1; scan the first 32 KiB via POSIX od+awk and try offsets in reverse.
    offsets=$(od -An -tx1 -v -N 32768 "$apk_file" 2>/dev/null | awk '
        {
            for (i = 1; i <= NF; i++) {
                b[n++] = tolower($i)
            }
        }
        END {
            for (j = n - 4; j >= 0; j--) {
                if (b[j] == "1f" && b[j+1] == "8b" && b[j+2] == "08" && (b[j+3] == "00" || b[j+3] == "08")) {
                    print j
                }
            }
        }
    ' || true)
    for off in $offsets; do
        skip_one=$((off + 1))
        tail -c +"$skip_one" "$apk_file" 2>/dev/null | tar -xzf - -C "$out_dir" 2>/dev/null || true
        if [ -d "$out_dir/usr" ]; then
            return 0
        fi
    done
    tar -xzf "$apk_file" -C "$out_dir" 2>/dev/null || true
}

repair_alpine_apk_pkg() {
    pkg_name="$1"
    td=/var/tmp/pulse-apk.$$
    rm -rf -- "$td"
    mkdir -p "$td/ext" || return 1
    if apk fetch --no-cache -o "$td" "$pkg_name" >/dev/null 2>&1; then
        for apk_f in "$td"/"$pkg_name"-*.apk; do
            [ -f "$apk_f" ] || continue
            extract_alpine_apk_data "$apk_f" "$td/ext"
            rm -f -- "$apk_f"
        done
        if [ -d "$td/ext/usr" ]; then
            rm -rf -- "$td/ext/usr/lib/python"*/ensurepip \
                      "$td/ext/usr/lib/python"*/tkinter \
                      "$td/ext/usr/lib/python"*/idlelib \
                      "$td/ext/usr/lib/python"*/turtledemo \
                      "$td/ext/usr/lib/python"*/test 2>/dev/null || true
            find "$td/ext/usr" -name '*.pyc' -delete 2>/dev/null || true
            (
                cd "$td/ext"
                find usr -type d | while read -r d; do mkdir -p "/$d"; done
                find usr -type l | while read -r l; do rm -f "/$l"; cp -P "$l" "/$l"; done
                find usr -type f | while read -r f; do
                    tmp_f="/$f.pulse-tmp.$$"
                    rm -f -- "$tmp_f"
                    cp -f "$f" "$tmp_f"
                    if command -v fsync >/dev/null 2>&1; then
                        fsync "$tmp_f" 2>/dev/null || true
                    fi
                    if [ -x "$f" ]; then chmod 0755 "$tmp_f"; else chmod 0644 "$tmp_f"; fi
                    mv -f "$tmp_f" "/$f"
                    rm -f -- "$f"
                done
            )
            for py_d in /usr/lib/python3*; do
                [ -d "$py_d" ] && fsync_tree "$py_d"
            done
            sync
        fi
    fi
    rm -rf -- "$td"
}

ensure_base_packages() {
    need_py=0
    need_curl=0
    mem_mb=$(detect_mem_limit_mb)
    python_stdlib_ok || need_py=1
    command -v curl >/dev/null 2>&1 || need_curl=1
    [ "$need_py" -eq 0 ] && [ "$need_curl" -eq 0 ] && return 0
    if command -v apk >/dev/null 2>&1; then
        apk add --no-cache python3 ca-certificates curl >/dev/null 2>&1 || apk add --no-cache python3 ca-certificates curl || true
        if [ "$mem_mb" -gt 0 ] && [ "$mem_mb" -lt 384 ]; then
            # Strip ~35 MB of optional .pyc / bundled wheel bloat on low-RAM overlayfs containers and force physical fsync
            apk del --no-cache python3-pyc python3-pycache-pyc0 pyc >/dev/null 2>&1 || true
            rm -rf -- /usr/lib/python3*/ensurepip /usr/lib/python3*/tkinter /usr/lib/python3*/idlelib /usr/lib/python3*/turtledemo 2>/dev/null || true
            find /usr/lib/python3* -name '*.pyc' -delete 2>/dev/null || true
            for d in /usr/lib/python3*; do
                [ -d "$d" ] && fsync_tree "$d"
            done
        fi
        if ! python_stdlib_ok; then
            # Work around apk-tools 3.x / low-RAM overlayfs null-byte corruption using stream extraction + per-file fsync
            apk del --no-cache python3-pyc python3-pycache-pyc0 pyc >/dev/null 2>&1 || true
            rm -rf -- /usr/lib/python3*/ensurepip /usr/lib/python3*/tkinter /usr/lib/python3*/idlelib /usr/lib/python3*/turtledemo 2>/dev/null || true
            find /usr/lib/python3* -name '*.pyc' -delete 2>/dev/null || true
            repair_alpine_apk_pkg python3 || true
            find /usr/lib/python3* -name '*.pyc' -delete 2>/dev/null || true
        fi
    elif command -v apt-get >/dev/null 2>&1; then
        DEBIAN_FRONTEND=noninteractive apt-get update -qq >/dev/null 2>&1 || true
        if [ "$need_py" -eq 1 ] && command -v python3 >/dev/null 2>&1; then
            DEBIAN_FRONTEND=noninteractive apt-get install --reinstall -y -qq python3 python3-minimal libpython3-stdlib ca-certificates curl >/dev/null 2>&1 || true
        else
            DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3 ca-certificates curl >/dev/null 2>&1 || DEBIAN_FRONTEND=noninteractive apt-get install -y python3 ca-certificates curl
        fi
    elif command -v dnf >/dev/null 2>&1; then
        dnf install -y -q python3 ca-certificates curl >/dev/null 2>&1 || dnf install -y python3 ca-certificates curl
    elif command -v yum >/dev/null 2>&1; then
        yum install -y -q python3 ca-certificates curl >/dev/null 2>&1 || yum install -y python3 ca-certificates curl
    fi
}

ensure_mtr() {
    if command -v mtr >/dev/null 2>&1 && mtr --version >/dev/null 2>&1; then
        return 0
    fi
    if command -v apt-get >/dev/null 2>&1; then
        DEBIAN_FRONTEND=noninteractive apt-get update -qq >/dev/null 2>&1 || true
        DEBIAN_FRONTEND=noninteractive apt-get install -y -qq mtr-tiny >/dev/null 2>&1 || DEBIAN_FRONTEND=noninteractive apt-get install -y -qq mtr >/dev/null 2>&1 || true
    elif command -v dnf >/dev/null 2>&1; then
        dnf install -y -q mtr >/dev/null 2>&1 || true
    elif command -v yum >/dev/null 2>&1; then
        yum install -y -q mtr >/dev/null 2>&1 || true
    elif command -v apk >/dev/null 2>&1; then
        apk add --no-cache mtr >/dev/null 2>&1 || true
        if command -v mtr >/dev/null 2>&1 && ! mtr --version >/dev/null 2>&1; then
            repair_alpine_apk_pkg mtr || true
        fi
    fi
}

ensure_nexttrace() {
    case "$(uname -m)" in
        x86_64|amd64) nt_arch=amd64; nt_sum=9f219ba91318a3e1534bd28c661ef8019da42825ed48257035c508962d007271 ;;
        aarch64|arm64) nt_arch=arm64; nt_sum=aeab456e2f8aebd62cd1dd2d6458d2ec57b38f5d707e196bab41f999ff898810 ;;
        *) return 0 ;;
    esac
    command -v sha256sum >/dev/null 2>&1 || return 0
    nt_dst="$1/nexttrace-1.7.6"
    if [ -f "$nt_dst" ] && [ "$(sha256sum "$nt_dst" | cut -d' ' -f1)" = "$nt_sum" ]; then return 0; fi
    nt_tmp=$(mktemp) || return 0
    if curl --proto '=https' -fsSL --connect-timeout 10 --max-time 120 "https://github.com/nxtrace/NTrace-core/releases/download/v1.7.6/nexttrace-tiny_linux_$nt_arch" -o "$nt_tmp" \
        && [ "$(sha256sum "$nt_tmp" | cut -d' ' -f1)" = "$nt_sum" ]; then
        install -m 0755 "$nt_tmp" "$nt_dst" || true
    fi
    rm -f -- "$nt_tmp"
}

ensure_base_packages
for cmd in python3 curl install; do
    command -v "$cmd" >/dev/null 2>&1 || { echo "Missing prerequisite: $cmd" >&2; exit 1; }
done
if ! command -v runuser >/dev/null 2>&1 && ! command -v su >/dev/null 2>&1; then
    echo 'Missing prerequisite: runuser or su' >&2
    exit 1
fi

py_bin=/usr/bin/python3
if [ ! -x "$py_bin" ]; then
    py_bin=$(command -v python3)
fi
case "$py_bin" in
    *[!A-Za-z0-9._/-]*|"")
        echo 'Unexpected python3 binary path.' >&2
        exit 1
        ;;
esac

origin=$("$py_bin" - "$origin_arg" <<'PY'
import sys, urllib.parse
if sys.version_info < (3, 10):
    raise SystemExit('Python 3.10+ required.')
v = sys.argv[1]
u = urllib.parse.urlsplit(v)
if u.scheme != 'https' or not u.hostname or u.username is not None or u.path not in ('', '/') or u.query or u.fragment or any(ord(c) < 33 for c in v) or '\\' in v or not u.netloc.isascii():
    raise SystemExit('Expected the HTTPS management origin.')
print('https://' + u.netloc)
PY
)

app=/opt/pulse-agent
state=/var/lib/pulse-agent
systemd_unit=/etc/systemd/system/pulse-agent.service
openrc_unit=/etc/init.d/pulse-agent

if [ "$reinstall" -eq 0 ]; then
    for p in "$app" "$state" "$systemd_unit" "$openrc_unit"; do
        if [ -e "$p" ] || [ -L "$p" ]; then
            echo "Existing installation: $p. Use --reinstall (or admin Reinstall command) to replace it." >&2
            exit 1
        fi
    done
else
    if [ "$init_sys" = "systemd" ]; then
        systemctl stop pulse-agent >/dev/null 2>&1 || true
    else
        rc-service pulse-agent stop >/dev/null 2>&1 || true
    fi
fi

reuse_user=0
acct_state=$("$py_bin" - "$state" <<'PY'
import grp, pwd, sys
user = None
group = None
try:
    user = pwd.getpwnam('pulseagent')
except KeyError:
    pass
try:
    group = grp.getgrnam('pulseagent')
except KeyError:
    pass
if user is None and group is None:
    print('missing')
elif (
    user is not None
    and group is not None
    and 0 < user.pw_uid < 1000
    and user.pw_gid == group.gr_gid
    and user.pw_dir == sys.argv[1]
    and user.pw_shell in ('/usr/sbin/nologin', '/sbin/nologin', '/bin/false')
    and set(group.gr_mem) <= {'pulseagent'}
):
    print('reuse')
else:
    print('invalid')
PY
)
case "$acct_state" in
    reuse) reuse_user=1 ;;
    missing) reuse_user=0 ;;
    *)
        echo 'The existing pulseagent account does not match the dedicated service account.' >&2
        exit 1
        ;;
esac

work=$(mktemp -d)
cleanup() {
    if [ -f "$work/agent.py" ]; then rm -f -- "$work/agent.py"; fi
    if [ -f "$work/agent.json" ]; then
        if [ -f "$state/agent.json" ]; then
            rm -f -- "$work/agent.json"
        else
            echo "Enrollment saved in protected file $work/agent.json; complete installation before generating a replacement token." >&2
            return
        fi
    fi
    rmdir "$work" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

curl --proto '=https' -fsS --connect-timeout 8 --max-time 35 --max-filesize 262144 "$origin/agent.py" -o "$work/agent.py"
"$py_bin" -c 'import pathlib,sys; p=pathlib.Path(sys.argv[1]); compile(p.read_bytes(),str(p),"exec")' "$work/agent.py"
printf '%s\n' "$token" | "$py_bin" "$work/agent.py" enroll --url "$origin" --state "$work/agent.json" --token-stdin
unset token

if [ "$reuse_user" -eq 0 ]; then
    nologin_shell=/usr/sbin/nologin
    [ -x "$nologin_shell" ] || nologin_shell=/sbin/nologin
    [ -x "$nologin_shell" ] || nologin_shell=/bin/false
    if command -v useradd >/dev/null 2>&1; then
        useradd --system --user-group --home-dir "$state" --shell "$nologin_shell" pulseagent
    elif command -v addgroup >/dev/null 2>&1 && command -v adduser >/dev/null 2>&1; then
        addgroup -S pulseagent 2>/dev/null || true
        adduser -S -D -H -h "$state" -s "$nologin_shell" -G pulseagent pulseagent
    else
        echo 'Missing prerequisite: useradd or adduser/addgroup' >&2
        exit 1
    fi
fi

cap_info=$("$py_bin" - <<'PY'
from pathlib import Path
has_raw = True
try:
    for line in Path('/proc/self/status').read_text(encoding='ascii', errors='ignore').splitlines():
        if line.startswith('CapBnd:'):
            has_raw = bool(int(line.split()[1], 16) & (1 << 13))
            break
except Exception:
    has_raw = True
use_gid0 = False
if not has_raw:
    try:
        parts = Path('/proc/sys/net/ipv4/ping_group_range').read_text(encoding='ascii').split()
        if len(parts) >= 2 and int(parts[0]) <= 0 <= int(parts[1]):
            use_gid0 = True
    except Exception:
        pass
print(('1' if has_raw else '0') + ':' + ('1' if use_gid0 else '0'))
PY
)
has_cap_raw=${cap_info%:*}
use_ping_gid0=${cap_info#*:}
svc_group=pulseagent
if [ "$has_cap_raw" = "0" ] && [ "$use_ping_gid0" = "1" ]; then
    svc_group=root
fi

install -d -m 0755 -o pulseagent -g pulseagent "$app"
install -d -m 0700 -o pulseagent -g pulseagent "$state"
install -m 0644 -o pulseagent -g pulseagent "$work/agent.py" "$app/agent.py"
install -m 0600 -o pulseagent -g pulseagent "$work/agent.json" "$state/agent.json"
sync
host_mem_mb=$(detect_mem_limit_mb)
if [ "$has_cap_raw" = "1" ]; then
    ensure_mtr
    if [ "$host_mem_mb" -eq 0 ] || [ "$host_mem_mb" -gt 200 ]; then
        ensure_nexttrace "$app"
    fi
else
    rm -f -- "$app/nexttrace-1.7.6" "$state/nexttrace-1.7.6" 2>/dev/null || true
fi

run_agent_once() {
    if command -v runuser >/dev/null 2>&1; then
        runuser -u pulseagent -- "$py_bin" -B /opt/pulse-agent/agent.py run --state /var/lib/pulse-agent/agent.json --once
    else
        su -s /bin/sh pulseagent -c "\"$py_bin\" -B /opt/pulse-agent/agent.py run --state /var/lib/pulse-agent/agent.json --once"
    fi
}

is_container=0
if [ -f /.dockerenv ] || [ -f /run/.containerenv ] || [ -f /run/systemd/container ]; then
    is_container=1
elif tr '\0' '\n' < /proc/1/environ 2>/dev/null | grep -q '^container='; then
    is_container=1
elif command -v systemd-detect-virt >/dev/null 2>&1 && systemd-detect-virt --container --quiet 2>/dev/null; then
    is_container=1
fi

if [ "$init_sys" = "systemd" ]; then
    {
        cat <<EOF
[Unit]
Description=Pulse VPS heartbeat and hardware inventory
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
User=pulseagent
Group=${svc_group}
ExecStart=${py_bin} -B /opt/pulse-agent/agent.py run --state /var/lib/pulse-agent/agent.json
UMask=0077
Restart=always
RestartSec=5
NoNewPrivileges=yes
EOF
        if [ "$has_cap_raw" = "1" ]; then
            cat <<'EOF'
AmbientCapabilities=CAP_NET_RAW
CapabilityBoundingSet=CAP_NET_RAW
EOF
        fi
        if [ "$is_container" -eq 0 ]; then
            cat <<'EOF'
PrivateTmp=yes
ProtectSystem=strict
ReadWritePaths=/opt/pulse-agent /var/lib/pulse-agent
ProtectHome=yes
EOF
        fi
        cat <<'EOF'

[Install]
WantedBy=multi-user.target
EOF
    } > "$systemd_unit"
    chmod 0644 "$systemd_unit"
    systemctl daemon-reload
    systemctl enable --now pulse-agent
    run_agent_once
    systemctl is-active pulse-agent
else
    {
        cat <<EOF
#!/sbin/openrc-run
# Pulse Agent OpenRC service

name="pulse-agent"
description="Pulse VPS heartbeat and hardware inventory"
supervisor=supervise-daemon
command="${py_bin}"
command_args="-B /opt/pulse-agent/agent.py run --state /var/lib/pulse-agent/agent.json"
command_user="pulseagent:${svc_group}"
EOF
        if [ "$has_cap_raw" = "1" ]; then
            cat <<'EOF'
capabilities="^cap_net_raw"
EOF
        fi
        cat <<'EOF'
umask=0077
respawn_delay=15
respawn_max=0

depend() {
    need net
    after firewall
}
EOF
    } > "$openrc_unit"
    chmod 0755 "$openrc_unit"
    rm -f -- /run/pulse-agent.pid 2>/dev/null || true
    rc-update add pulse-agent default >/dev/null
    rc-service pulse-agent restart
    run_agent_once
    rc-service pulse-agent status >/dev/null
fi

printf '%s\n' 'Pulse Agent is running and online. Check your dashboard.'
