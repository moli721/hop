#!/bin/sh
# Update the installed Hop collector without enrolling again. On the machine, as root:
#   (umask 077; t=$(mktemp) || exit; trap 'rm -f "$t"' EXIT; curl --proto '=https' -fsS https://hop.example.com/update-agent.sh -o "$t" && sh "$t" --system)
# Supports systemd (--system / --user) and OpenRC (--system).
set -eu
umask 077
fail(){ printf '%s\n' "$*" >&2; exit 1; }
[ "$#" -eq 1 ] || fail 'Usage: sh update-agent.sh --system|--user'
[ "$(uname -s)" = Linux ] || fail 'Linux required.'
command -v python3 >/dev/null 2>&1 || fail 'Missing tool: python3'
command -v curl >/dev/null 2>&1 || fail 'Missing tool: curl'

canon_path() {
    [ -e "$1" ] || return 1
    python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$1"
}

init_sys="systemd"
case "$1" in
 --system)
  [ "$(id -u)" = 0 ] || fail 'Run this command with sudo or as root.'
  dir=/opt/hop-agent; cfg=/var/lib/hop-agent/agent.json
  if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1 && [ -f /etc/systemd/system/hop-agent.service ]; then
      init_sys="systemd"
      unit=/etc/systemd/system/hop-agent.service
      svc_restart(){ systemctl restart hop-agent.service; }
      svc_active(){ systemctl is-active --quiet hop-agent.service; }
  elif [ -x /sbin/openrc-run ] && command -v rc-service >/dev/null 2>&1 && [ -f /etc/init.d/hop-agent ]; then
      init_sys="openrc"
      unit=/etc/init.d/hop-agent
      svc_restart(){ rc-service hop-agent restart; }
      svc_active(){ rc-service hop-agent status >/dev/null 2>&1; }
  else
      fail 'Existing system service (systemd or OpenRC) not found.'
  fi
  run_once() {
      if command -v runuser >/dev/null 2>&1; then
          runuser -u hopagent -- "$1" -B "$dir/agent.py" run --state "$cfg" --once
      else
          su -s /bin/sh hopagent -c "\"$1\" -B \"$dir/agent.py\" run --state \"$cfg\" --once"
      fi
  }
  ;;
 --user)
  command -v systemctl >/dev/null 2>&1 || fail 'User mode requires systemd.'
  home=$(canon_path "${HOME:?}") || fail 'Unexpected home path.'
  [ "$home" != / ] || fail 'Unexpected home path.'
  dir="$home/.hop"; cfg="$dir/agent.json"; unit="$home/.config/systemd/user/hop-agent.service"
  exec_line='ExecStart=/usr/bin/python3 %h/.hop/agent.py run --state %h/.hop/agent.json'
  svc_restart(){ systemctl --user restart hop-agent.service; }
  svc_active(){ systemctl --user is-active --quiet hop-agent.service; }
  run_once(){ "$1" "$dir/agent.py" run --state "$cfg" --once; }
  ;;
 *) fail 'Choose --system or --user.';;
esac

py_bin=/usr/bin/python3
[ -x "$py_bin" ] || py_bin=$(command -v python3)

[ -f "$dir/agent.py" ] && [ ! -L "$dir/agent.py" ] && [ "$(canon_path "$dir/agent.py")" = "$dir/agent.py" ] || fail 'Original collector not found.'
if [ "$1" = '--user' ]; then
    [ "$(systemctl --user show -p FragmentPath --value hop-agent.service)" = "$unit" ] && [ "$(canon_path "$unit")" = "$unit" ] && grep -Fxq "$exec_line" "$unit" || fail 'Existing service does not match the selected mode.'
elif [ "$init_sys" = "systemd" ]; then
    [ "$(systemctl show -p FragmentPath --value hop-agent.service)" = "$unit" ] && [ "$(canon_path "$unit")" = "$unit" ] && grep -Fq '/opt/hop-agent/agent.py run --state /var/lib/hop-agent/agent.json' "$unit" || fail 'Existing service does not match the selected mode.'
else
    [ ! -L "$unit" ] && [ "$(canon_path "$unit")" = "$unit" ] && grep -Fq '/opt/hop-agent/agent.py run --state /var/lib/hop-agent/agent.json' "$unit" || fail 'Existing OpenRC service does not match the selected mode.'
fi

origin=$("$py_bin" - "$cfg" <<'PY'
import json,re,sys
from pathlib import Path
p=Path(sys.argv[1]); assert p.is_file() and p.resolve()==p and p.stat().st_size<=16384
with p.open() as f: origin=json.load(f)['url'].rstrip('/')
if not re.fullmatch(r'https://[A-Za-z0-9.\-:\[\]]+',origin): raise SystemExit('Expected the enrolled HTTPS origin.')
print(origin)
PY
)
tmp=$(mktemp "$dir/agent.py.update.XXXXXX")
cleanup(){ [ ! -f "$tmp" ] || rm -f -- "$tmp"; }
trap cleanup EXIT
curl --proto '=https' -fsS --connect-timeout 8 --max-time 30 --max-filesize 262144 "$origin/agent.py" -o "$tmp"
version=$("$py_bin" - "$dir/agent.py" "$tmp" <<'PY'
import ast,pathlib,re,sys
def read(f):
    p=pathlib.Path(f); data=p.read_bytes(); compile(data,str(p),'exec'); tree=ast.parse(data)
    for line in tree.body:
        if isinstance(line,ast.Assign) and any(isinstance(x,ast.Name) and x.id=='VERSION' for x in line.targets):
            v=ast.literal_eval(line.value)
            if isinstance(v,str) and re.fullmatch(r'[0-9]{1,4}(?:\.[0-9]{1,4}){2}',v): return v
    raise SystemExit('Agent version not found')
old,new=map(read,sys.argv[1:]); n=lambda x:tuple(map(int,x.split('.')))
if n(new)<max(n(old),(1,2,0)): raise SystemExit('Source version is older than the installed or required Agent.')
print(new)
PY
)
backup=$(mktemp "$dir/agent.py.previous.XXXXXX")
cp -p "$dir/agent.py" "$backup"
chmod 0644 "$tmp"
mv -f "$tmp" "$dir/agent.py"
if [ "$1" = '--system' ]; then
  chown hopagent:hopagent "$dir" "$dir/agent.py" "$backup" 2>/dev/null || true
  chmod 0755 "$dir" 2>/dev/null || true
fi
cap_and_mem=$("$py_bin" - <<'PY'
from pathlib import Path
ok = True
try:
    for line in Path('/proc/self/status').read_text(encoding='ascii', errors='ignore').splitlines():
        if line.startswith('CapBnd:'):
            ok = bool(int(line.split()[1], 16) & (1 << 13))
            break
except Exception:
    ok = True
tiny = False
for p in ('/sys/fs/cgroup/memory.max', '/sys/fs/cgroup/memory/memory.limit_in_bytes'):
    try:
        raw = Path(p).read_text(encoding='ascii').strip()
        if raw.isdigit() and 0 < int(raw) <= 200 * 1024 * 1024:
            tiny = True
            break
    except Exception:
        pass
print(('1' if ok else '0') + ':' + ('1' if tiny else '0'))
PY
)
has_cap_raw=${cap_and_mem%:*}
is_tiny_mem=${cap_and_mem#*:}
if [ "$1" = '--system' ] && [ "$has_cap_raw" = "1" ] && ! command -v mtr >/dev/null 2>&1; then
  if command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get update -qq >/dev/null 2>&1 || true
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq mtr-tiny >/dev/null 2>&1 || DEBIAN_FRONTEND=noninteractive apt-get install -y -qq mtr >/dev/null 2>&1 || true
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y -q mtr >/dev/null 2>&1 || true
  elif command -v yum >/dev/null 2>&1; then
    yum install -y -q mtr >/dev/null 2>&1 || true
  elif command -v apk >/dev/null 2>&1; then
    apk add --no-cache mtr >/dev/null 2>&1 || true
  fi
fi
if [ "$1" = '--system' ] && [ "$has_cap_raw" = "1" ] && [ "$is_tiny_mem" = "0" ]; then
  case "$(uname -m)" in
    x86_64|amd64) nt_arch=amd64; nt_sum=9f219ba91318a3e1534bd28c661ef8019da42825ed48257035c508962d007271 ;;
    aarch64|arm64) nt_arch=arm64; nt_sum=aeab456e2f8aebd62cd1dd2d6458d2ec57b38f5d707e196bab41f999ff898810 ;;
    *) nt_arch= ;;
  esac
  nt_dst="$dir/nexttrace-1.7.6"
  if [ -n "$nt_arch" ] && command -v sha256sum >/dev/null 2>&1 \
     && ! { [ -f "$nt_dst" ] && [ "$(sha256sum "$nt_dst" | cut -d' ' -f1)" = "$nt_sum" ]; }; then
    nt_tmp=$(mktemp) || nt_tmp=
    if [ -n "$nt_tmp" ]; then
      if curl --proto '=https' -fsSL --connect-timeout 10 --max-time 120 "https://github.com/nxtrace/NTrace-core/releases/download/v1.7.6/nexttrace-tiny_linux_$nt_arch" -o "$nt_tmp" \
         && [ "$(sha256sum "$nt_tmp" | cut -d' ' -f1)" = "$nt_sum" ]; then
        install -m 0755 "$nt_tmp" "$nt_dst" || true
      fi
      rm -f -- "$nt_tmp"
    fi
  fi
elif [ "$1" = '--system' ]; then
  rm -f -- "$dir/nexttrace-1.7.6" /var/lib/hop-agent/nexttrace-1.7.6 2>/dev/null || true
fi
if [ "$1" = '--system' ] && [ "$init_sys" = "systemd" ]; then
  unit_changed=0
  if [ "$has_cap_raw" = "1" ] && ! grep -Fxq 'AmbientCapabilities=CAP_NET_RAW' "$unit"; then
    sed -i '/^NoNewPrivileges=yes$/a AmbientCapabilities=CAP_NET_RAW\nCapabilityBoundingSet=CAP_NET_RAW' "$unit"
    unit_changed=1
  fi
  if grep -Fxq 'ProtectSystem=strict' "$unit" && ! grep -Fq 'ReadWritePaths=/opt/hop-agent' "$unit"; then
    sed -i '/^ProtectSystem=strict$/a ReadWritePaths=/opt/hop-agent /var/lib/hop-agent' "$unit"
    unit_changed=1
  fi
  if grep -Fxq 'Restart=on-failure' "$unit" || grep -Fxq 'RestartSec=30' "$unit"; then
    sed -i -e 's/^Restart=on-failure$/Restart=always/' -e 's/^RestartSec=30$/RestartSec=5/' "$unit"
    unit_changed=1
  fi
  if [ "$unit_changed" -eq 1 ]; then
    systemctl daemon-reload
  fi
fi
if ! svc_restart || ! run_once "$py_bin" || ! svc_active; then
  mv -f "$backup" "$dir/agent.py"
  svc_restart || true
  fail 'Update rolled back; enrolled state unchanged.'
fi
printf 'Agent %s. Heartbeat validated. Backup: %s\n' "$version" "$backup"
