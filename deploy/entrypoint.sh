#!/bin/sh
# Hands the data directory to UID 10001 and runs Hop as that user.
set -eu

as_hop() {
  if [ "$(id -u)" -eq 0 ]; then
    exec setpriv --reuid=10001 --regid=10001 --clear-groups "$@"
  fi
  exec "$@"
}

cd /app/backend/server

case "${1:-}" in
  reset-password|init-admin|upgrade-agents|issue-enrollment) as_hop python3 -m hop "$@" ;;
  python3|python|sh|/bin/sh|bash|/bin/bash) exec "$@" ;;
esac

DATA_DIR="$(dirname "${HOP_DB:-/data/hop.sqlite3}")"
FWD_DIR="${HOP_FORWARDER_DATA_DIR:-${DATA_DIR}/forwarder}"
mkdir -p "$DATA_DIR" "$FWD_DIR"
if [ "$(id -u)" -eq 0 ]; then
  chown -R 10001:10001 "$DATA_DIR" "$FWD_DIR"
fi
chmod 0700 "$DATA_DIR" "$FWD_DIR" 2>/dev/null || true

as_hop python3 -m hop
