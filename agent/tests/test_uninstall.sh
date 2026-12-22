#!/usr/bin/env bash
set -eu
root=$(mktemp -d)
cleanup(){ local resolved; resolved=$(cd -- "$root" && pwd -P); [[ "$resolved" = "$root" && "$root" != / ]] && rm -rf -- "$resolved"; }
trap cleanup EXIT
export HOME="$root/home"
export MOCK_SYSTEMD_LOG="$root/actions"
mkdir -p "$HOME/.hop" "$HOME/.config/systemd/user" "$root/bin"
cp hop-server/hop-agent.service "$HOME/.config/systemd/user/"
printf '%s\n' '{"id":42,"url":"https://hop.example.com","token":"fixture-only"}' > "$HOME/.hop/agent.json"
printf 'unrelated\n' > "$HOME/keep.txt"
cat > "$root/bin/systemctl" <<'SH'
#!/bin/sh
[ "$1" = --user ] || exit 9
shift
case "$1" in
    show) printf '%s\n' "$HOME/.config/systemd/user/hop-agent.service";;
    *) printf '%s\n' "$*" >> "$MOCK_SYSTEMD_LOG";;
esac
SH
chmod 700 "$root/bin/systemctl"
export PATH="$root/bin:$PATH"
if sh hop-server/uninstall-agent.sh --user --node 43 https://hop.example.com; then exit 1; fi
if sh hop-server/uninstall-agent.sh --user --node 42 https://other.example.com; then exit 1; fi
test ! -e "$MOCK_SYSTEMD_LOG" && test -f "$HOME/.hop/agent.json"
sh hop-server/uninstall-agent.sh --user --node 42 https://hop.example.com
test ! -e "$HOME/.hop" && test ! -e "$HOME/.config/systemd/user/hop-agent.service" && test -f "$HOME/keep.txt"
grep -Fx 'disable --now hop-agent.service' "$MOCK_SYSTEMD_LOG"
sh hop-server/uninstall-agent.sh --user --node 42 https://hop.example.com
