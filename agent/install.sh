#!/bin/sh
# Hop Agent installer — user-initiated. Also turns on forwarding when the panel asks for it.
# Supports systemd (Debian/Ubuntu/RHEL/KVM/LXC) and OpenRC (Alpine Linux / LXC / NAT).
# Usage: curl -fsSL https://host/enroll.sh | sh -s -- https://host <TOKEN> [--reinstall]
set -eu
umask 077

origin_arg=""
token=""
reinstall=0

while [ "$#" -gt 0 ]; do
    case "$1" in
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

origin=${origin_arg%/}
case "$origin" in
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
    curl --proto '=https' -fsS --connect-timeout 8 --max-time 25 "$origin/enroll.sh" -o "$tmp_self"
    set -- "$origin"
    [ "$reinstall" -eq 0 ] || set -- "$@" --reinstall
    printf '%s\n' "$token" | sudo sh "$tmp_self" "$@"
    exit $?
fi

# Megabytes of memory, as far as a container's limit allows; 0 when unknown.
detect_mem_limit_mb() {
    limit=$(cat /sys/fs/cgroup/memory.max 2>/dev/null || cat /sys/fs/cgroup/memory/memory.limit_in_bytes 2>/dev/null || true)
    case "$limit" in
        ''|*[!0-9]*|?????????????*) awk '/^MemTotal:/ {mb = int($2 / 1024)} END {print mb + 0}' /proc/meminfo 2>/dev/null || echo 0 ;;
        *) echo $((limit / 1048576)) ;;
    esac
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
    td=/var/tmp/hop-apk.$$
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
                    tmp_f="/$f.hop-tmp.$$"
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

# Remove about 35 MB of optional .pyc files and bundled wheels.
strip_alpine_python() {
    apk del --no-cache python3-pyc python3-pycache-pyc0 pyc >/dev/null 2>&1 || true
    rm -rf -- /usr/lib/python3*/ensurepip /usr/lib/python3*/tkinter /usr/lib/python3*/idlelib /usr/lib/python3*/turtledemo 2>/dev/null || true
    find /usr/lib/python3* -name '*.pyc' -delete 2>/dev/null || true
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
            # Low-RAM containers on overlayfs need an explicit fsync
            strip_alpine_python
            for d in /usr/lib/python3*; do
                [ -d "$d" ] && fsync_tree "$d"
            done
        fi
        if ! python_stdlib_ok; then
            # Work around apk-tools 3.x / low-RAM overlayfs null-byte corruption using stream extraction + per-file fsync
            strip_alpine_python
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

"$py_bin" -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo 'Python 3.10+ required.' >&2; exit 1; }

app=/opt/hop-agent
state=/var/lib/hop-agent
systemd_unit=/etc/systemd/system/hop-agent.service
openrc_unit=/etc/init.d/hop-agent

if [ "$reinstall" -eq 0 ]; then
    for p in "$app" "$state" "$systemd_unit" "$openrc_unit"; do
        if [ -e "$p" ] || [ -L "$p" ]; then
            echo "Existing installation: $p. Use --reinstall (or admin Reinstall command) to replace it." >&2
            exit 1
        fi
    done
else
    if [ "$init_sys" = "systemd" ]; then
        systemctl stop hop-agent >/dev/null 2>&1 || true
    else
        rc-service hop-agent stop >/dev/null 2>&1 || true
    fi
fi

reuse_user=0
acct_state=$("$py_bin" - "$state" <<'PY'
import grp, pwd, sys
def find(lookup):
    try:
        return lookup('hopagent')
    except KeyError:
        return None

user, group = find(pwd.getpwnam), find(grp.getgrnam)
if not user and not group:
    print('missing')
elif (
    user and group
    and 0 < user.pw_uid < 1000
    and user.pw_gid == group.gr_gid
    and user.pw_dir == sys.argv[1]
    and user.pw_shell in ('/usr/sbin/nologin', '/sbin/nologin', '/bin/false')
    and set(group.gr_mem) <= {'hopagent'}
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
        echo 'The existing hopagent account does not match the dedicated service account.' >&2
        exit 1
        ;;
esac

work=$(mktemp -d)
cleanup() {
    rm -f -- "$work/agent.py" "$work/forwarding.sh"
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
forward_token=$(printf '%s\n' "$token" | "$py_bin" "$work/agent.py" enroll --url "$origin" --state "$work/agent.json" --token-stdin)
unset token

if [ "$reuse_user" -eq 0 ]; then
    nologin_shell=/usr/sbin/nologin
    [ -x "$nologin_shell" ] || nologin_shell=/sbin/nologin
    [ -x "$nologin_shell" ] || nologin_shell=/bin/false
    if command -v useradd >/dev/null 2>&1; then
        useradd --system --user-group --home-dir "$state" --shell "$nologin_shell" hopagent
    elif command -v addgroup >/dev/null 2>&1 && command -v adduser >/dev/null 2>&1; then
        addgroup -S hopagent 2>/dev/null || true
        adduser -S -D -H -h "$state" -s "$nologin_shell" -G hopagent hopagent
    else
        echo 'Missing prerequisite: useradd or adduser/addgroup' >&2
        exit 1
    fi
fi

# Route tracing and ping need raw sockets; a container may be barred from them.
bounding=$(awk '/^CapBnd:/ {print $2}' /proc/self/status 2>/dev/null || true)
has_cap_raw=$((0x${bounding:-2000} >> 13 & 1))
svc_group=hopagent
if [ "$has_cap_raw" = "0" ] && grep -q '^0[[:space:]]' /proc/sys/net/ipv4/ping_group_range 2>/dev/null; then
    svc_group=root  # the kernel lets this group ping without them
fi

install -d -m 0755 -o hopagent -g hopagent "$app"
install -d -m 0700 -o hopagent -g hopagent "$state"
install -m 0644 -o hopagent -g hopagent "$work/agent.py" "$app/agent.py"
install -m 0600 -o hopagent -g hopagent "$work/agent.json" "$state/agent.json"
sync
if [ "$has_cap_raw" = "1" ]; then
    ensure_mtr
fi

run_agent_once() {
    if command -v runuser >/dev/null 2>&1; then
        runuser -u hopagent -- "$py_bin" -B /opt/hop-agent/agent.py run --state /var/lib/hop-agent/agent.json --once
    else
        su -s /bin/sh hopagent -c "\"$py_bin\" -B /opt/hop-agent/agent.py run --state /var/lib/hop-agent/agent.json --once"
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
Description=Hop VPS heartbeat and hardware inventory
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
User=hopagent
Group=${svc_group}
ExecStart=${py_bin} -B /opt/hop-agent/agent.py run --state /var/lib/hop-agent/agent.json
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
ReadWritePaths=/opt/hop-agent /var/lib/hop-agent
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
    systemctl enable --now hop-agent
    run_agent_once
    systemctl is-active hop-agent
else
    {
        cat <<EOF
#!/sbin/openrc-run
# Hop Agent OpenRC service

name="hop-agent"
description="Hop VPS heartbeat and hardware inventory"
supervisor=supervise-daemon
command="${py_bin}"
command_args="-B /opt/hop-agent/agent.py run --state /var/lib/hop-agent/agent.json"
command_user="hopagent:${svc_group}"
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
    rm -f -- /run/hop-agent.pid 2>/dev/null || true
    rc-update add hop-agent default >/dev/null
    rc-service hop-agent restart
    run_agent_once
    rc-service hop-agent status >/dev/null
fi

printf '%s\n' 'Hop Agent is running and online. Check your dashboard.'

if [ -n "$forward_token" ]; then
    # The probe is up either way: forwarding can be turned on again from the panel.
    curl --proto '=https' -fsS --connect-timeout 8 --max-time 35 --max-filesize 262144 "$origin/forwarding.sh" -o "$work/forwarding.sh" \
        && (umask 022 && sh "$work/forwarding.sh" "$origin" "$forward_token" < /dev/null) \
        || printf '%s\n' '监控已接入，但转发没有装成。请到 Hop 后台对这台机器点「开启转发」重试。' >&2
fi
