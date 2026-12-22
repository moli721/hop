#!/bin/sh
# Run explicitly on the VPS. No server-side execution or API credentials.
# Supports systemd (--system / --user) and OpenRC (--system).
set -eu
fail(){ printf '%s\n' "$*" >&2; exit 1; }
[ "$#" -eq 4 ] && [ "$2" = --node ] || fail 'Usage: uninstall-agent.sh --system|--user --node ID HTTPS_ORIGIN'
mode=$1; node=$3; origin=$4
case "$node" in ''|*[!0-9]*|0) fail 'Invalid node ID.';; esac
[ "$(uname -s)" = Linux ] || fail 'Run on the original Linux VPS.'
command -v python3 >/dev/null 2>&1 || fail 'Missing tool: python3'

canon_path() {
    [ -e "$1" ] || return 1
    python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$1"
}

service=pulse-agent.service
init_sys="systemd"
openrc_unit=/etc/init.d/pulse-agent

case "$mode" in
    --system)
        [ "$(id -u)" = 0 ] || fail 'Run the system service command as root or with sudo.'
        app=/opt/pulse-agent; state=/var/lib/pulse-agent
        unit=/etc/systemd/system/pulse-agent.service
        start_marker='/opt/pulse-agent/agent.py run --state /var/lib/pulse-agent/agent.json'
        if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
            init_sys="systemd"
            svc(){ systemctl "$@"; }
        elif [ -x /sbin/openrc-run ] && command -v rc-service >/dev/null 2>&1; then
            init_sys="openrc"
            unit="$openrc_unit"
        else
            fail 'Missing tool: systemctl or rc-service'
        fi
        ;;
    --user)
        command -v systemctl >/dev/null 2>&1 || fail 'Missing tool: systemctl'
        home=$(canon_path "${HOME:?}") || fail 'Unexpected home directory.'
        [ "$home" != / ] || fail 'Unexpected home directory.'
        app="$home/.pulse"; state=$app
        unit="$home/.config/systemd/user/pulse-agent.service"
        start_marker='ExecStart=/usr/bin/python3 %h/.pulse/agent.py run --state %h/.pulse/agent.json'
        svc(){ systemctl --user "$@"; }
        ;;
    *) fail 'Choose --system or --user.';;
esac

if [ ! -e "$app" ] && [ ! -L "$app" ] && [ ! -e "$state" ] && [ ! -L "$state" ] && [ ! -e "$unit" ] && [ ! -L "$unit" ] && { [ "$mode" != "--system" ] || { [ ! -e "$openrc_unit" ] && [ ! -L "$openrc_unit" ]; }; }; then
    printf '%s\n' 'No Pulse Agent found for this installation mode. Nothing changed.'; exit 0
fi

# Preflight: compare exact endpoint AND ID without displaying the local token.
for d in "$app" "$state"; do
    [ -d "$d" ] && [ ! -L "$d" ] && [ "$(canon_path "$d")" = "$d" ] || fail "Unexpected Agent path: $d"
done
python3 - "$state/agent.json" "$node" "$origin" <<'PY'
import json, pathlib, re, sys
p, node, origin=sys.argv[1:]
if not re.fullmatch(r'https://[A-Za-z0-9.\-:\[\]]+',origin): raise SystemExit('Expected management HTTPS origin.')
try:
    f=pathlib.Path(p)
    if f.is_symlink() or not f.is_file() or f.stat().st_size>16384: raise ValueError()
    cfg=json.loads(f.read_text())
    valid=type(cfg.get('id')) in (int,str) and str(cfg['id'])==node and cfg.get('url','').rstrip('/')==origin
except (OSError,ValueError,AttributeError):
    valid=False
if not valid: raise SystemExit('Agent node ID or management origin does not match. No changes made.')
PY

if [ "$init_sys" = "systemd" ]; then
    fragment=$(svc show -p FragmentPath --value "$service") || fail 'Could not verify systemd service.'
    [ -z "$fragment" ] || [ "$fragment" = "$unit" ] || fail "Unexpected active service file: $fragment"
    if [ -e "$unit" ] || [ -L "$unit" ]; then
        if [ "$mode" = "--user" ]; then
            [ -f "$unit" ] && [ ! -L "$unit" ] && [ "$(canon_path "$unit")" = "$unit" ] && grep -Fxq "$start_marker" "$unit" || fail 'Service configuration differs from Pulse. No changes made.'
        else
            [ -f "$unit" ] && [ ! -L "$unit" ] && [ "$(canon_path "$unit")" = "$unit" ] && grep -Fq "$start_marker" "$unit" || fail 'Service configuration differs from Pulse. No changes made.'
        fi
        svc disable --now "$service"
        rm -f -- "$unit"
        svc daemon-reload
        svc reset-failed "$service" 2>/dev/null || true
    elif [ -n "$fragment" ] || svc is-active --quiet "$service"; then
        fail 'A Pulse service is still active without its expected configuration.'
    fi
else
    if [ -e "$unit" ] || [ -L "$unit" ]; then
        [ -f "$unit" ] && [ ! -L "$unit" ] && [ "$(canon_path "$unit")" = "$unit" ] && grep -Fq "$start_marker" "$unit" || fail 'OpenRC service configuration differs from Pulse. No changes made.'
        rc-service pulse-agent stop >/dev/null 2>&1 || true
        rc-update del pulse-agent default >/dev/null 2>&1 || true
        rm -f -- "$unit"
    elif rc-service pulse-agent status >/dev/null 2>&1; then
        fail 'A Pulse OpenRC service is still active without its expected configuration.'
    fi
fi

rm -rf -- "$app"
[ "$state" = "$app" ] || rm -rf -- "$state"
printf '%s\n' 'Pulse Agent service, local files and credentials removed. System logs and accounts retained.'
