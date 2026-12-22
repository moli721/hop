#!/usr/bin/env bash
set -eu
root=$(mktemp -d)
cleanup(){ local resolved; resolved=$(cd -- "$root" && pwd -P); [[ "$resolved" = "$root" && "$root" != / ]] && rm -rf -- "$resolved"; }
trap cleanup EXIT
export HOME="$root/home"
export MOCK_SYSTEMD_LOG="$root/actions"
mkdir -p "$HOME/.pulse" "$HOME/.config/systemd/user" "$root/bin"
cp pulse-server/pulse-agent.service "$HOME/.config/systemd/user/"
printf '%s\n' '{"id":42,"url":"https://pulse.example.com","token":"fixture-only"}' > "$HOME/.pulse/agent.json"
printf 'unrelated\n' > "$HOME/keep.txt"
cat > "$root/bin/systemctl" <<'SH'
#!/bin/sh
[ "$1" = --user ] || exit 9
shift
case "$1" in
    show) printf '%s\n' "$HOME/.config/systemd/user/pulse-agent.service";;
    *) printf '%s\n' "$*" >> "$MOCK_SYSTEMD_LOG";;
esac
SH
chmod 700 "$root/bin/systemctl"
export PATH="$root/bin:$PATH"
if sh pulse-server/uninstall-agent.sh --user --node 43 https://pulse.example.com; then exit 1; fi
if sh pulse-server/uninstall-agent.sh --user --node 42 https://other.example.com; then exit 1; fi
test ! -e "$MOCK_SYSTEMD_LOG" && test -f "$HOME/.pulse/agent.json"
sh pulse-server/uninstall-agent.sh --user --node 42 https://pulse.example.com
test ! -e "$HOME/.pulse" && test ! -e "$HOME/.config/systemd/user/pulse-agent.service" && test -f "$HOME/keep.txt"
grep -Fx 'disable --now pulse-agent.service' "$MOCK_SYSTEMD_LOG"
sh pulse-server/uninstall-agent.sh --user --node 42 https://pulse.example.com
