#!/bin/sh
# Starts Hop's main service and its forwarding service in one container, both as UID 10001.
set -eu

as_hop() {
  if [ "$(id -u)" -eq 0 ]; then
    setpriv --reuid=10001 --regid=10001 --clear-groups "$@"
  else
    "$@"
  fi
}

cd /app/backend/server

case "${1:-}" in
  reset-password|init-admin|upgrade-agents|issue-enrollment|forwarder-reconcile)
    as_hop python3 -m hop "$@"
    exit
    ;;
  python3|python|sh|/bin/sh|bash|/bin/bash)
    exec "$@"
    ;;
esac

DB_PATH="${HOP_DB:-/data/hop.sqlite3}"
DATA_DIR="$(dirname "$DB_PATH")"
FWD_DIR="${HOP_FORWARDER_DATA_DIR:-${DATA_DIR}/forwarder}"

# Hop 1.x kept its data under other names. Starting on them would look like an empty new install.
if [ ! -e "$DB_PATH" ] && [ -e "${DATA_DIR}/pulse.sqlite3" ]; then
  echo "这里是 Hop 1.x 的数据，2.0 改过名字，需要先运行一次升级脚本：https://github.com/moli721/hop/blob/main/deploy/upgrade-from-v1.sh" >&2
  echo "This is Hop 1.x data. Run deploy/upgrade-from-v1.sh once before starting 2.0." >&2
  exit 1
fi

mkdir -p "$DATA_DIR" "$FWD_DIR" "${DATA_DIR}/backups"
if [ "$(id -u)" -eq 0 ]; then
  chown -R 10001:10001 "$DATA_DIR"
fi
chmod 0700 "$DATA_DIR" "$FWD_DIR" "${DATA_DIR}/backups" 2>/dev/null || true

FWD_PID=""

start_forwarder() {
  export HOP_FORWARDER_BRIDGE_URL="${HOP_FORWARDER_BRIDGE_URL:-http://127.0.0.1:7800}"

  if [ -z "${HOP_FORWARDER_BRIDGE_SECRET:-}" ]; then
    SEC_FILE="${FWD_DIR}/bridge.secret"
    if [ ! -s "$SEC_FILE" ]; then
      (
        umask 077
        python3 -c 'import secrets; print(secrets.token_hex(32))' > "${SEC_FILE}.tmp.$$"
        mv "${SEC_FILE}.tmp.$$" "$SEC_FILE"
      )
      if [ "$(id -u)" -eq 0 ]; then chown 10001:10001 "$SEC_FILE"; fi
    fi
    HOP_FORWARDER_BRIDGE_SECRET="$(tr -d ' \t\r\n' < "$SEC_FILE")"
  fi
  export HOP_FORWARDER_BRIDGE_SECRET

  BASE_EXT="${HOP_ADMIN_URL:-${HOP_PUBLIC_URL:-http://127.0.0.1:18080}}"
  BASE_EXT="${BASE_EXT%/}"
  export HOP_FORWARDER_PUBLIC_URL="${HOP_FORWARDER_PUBLIC_URL:-${BASE_EXT}/fl}"
  export HOP_FORWARDER_DB="${HOP_FORWARDER_DB:-${FWD_DIR}/forwarder.db}"

  case "$HOP_FORWARDER_BRIDGE_URL" in
    http://127.0.0.1:*|http://localhost:*|http://\[::1\]:*) ;;
    *) return 0 ;;  # the forwarding service runs elsewhere
  esac

  if [ -z "${HOP_FORWARDER_MASTER_KEY:-}" ]; then
    export HOP_FORWARDER_MASTER_KEY_FILE="${HOP_FORWARDER_MASTER_KEY_FILE:-${FWD_DIR}/master.key}"
    if [ ! -s "$HOP_FORWARDER_MASTER_KEY_FILE" ]; then
      (
        umask 077
        /usr/local/bin/hop-forwarder --genkey > "${HOP_FORWARDER_MASTER_KEY_FILE}.tmp.$$"
        mv "${HOP_FORWARDER_MASTER_KEY_FILE}.tmp.$$" "$HOP_FORWARDER_MASTER_KEY_FILE"
      )
      if [ "$(id -u)" -eq 0 ]; then chown 10001:10001 "$HOP_FORWARDER_MASTER_KEY_FILE"; fi
      echo "[Hop] Generated the forwarding service's master key at ${HOP_FORWARDER_MASTER_KEY_FILE}"
    fi
  fi

  FWD_LISTEN="${HOP_FORWARDER_BRIDGE_URL#http://}"
  FWD_LISTEN="${FWD_LISTEN%%/*}"
  set -- --listen "$FWD_LISTEN" --data "$FWD_DIR"
  case "$BASE_EXT" in
    http://*) set -- "$@" --insecure-cookies ;;
  esac
  as_hop /usr/local/bin/hop-forwarder "$@" &
  FWD_PID="$!"
}

case "${HOP_ENABLE_FORWARDER:-true}" in
  0|false|FALSE|no|NO|off|OFF) ;;
  *) start_forwarder ;;
esac

if [ -z "$FWD_PID" ]; then
  if [ "$(id -u)" -eq 0 ]; then
    exec setpriv --reuid=10001 --regid=10001 --clear-groups python3 -m hop
  fi
  exec python3 -m hop
fi

SERVER_PID=""
shutdown_all() {
  trap - INT TERM
  [ -n "$SERVER_PID" ] && kill -TERM "$SERVER_PID" 2>/dev/null || true
  [ -n "$FWD_PID" ] && kill -TERM "$FWD_PID" 2>/dev/null || true
  [ -n "$SERVER_PID" ] && wait "$SERVER_PID" 2>/dev/null || true
  [ -n "$FWD_PID" ] && wait "$FWD_PID" 2>/dev/null || true
  exit 0
}
trap shutdown_all INT TERM

as_hop python3 -m hop &
SERVER_PID="$!"

while kill -0 "$SERVER_PID" 2>/dev/null && kill -0 "$FWD_PID" 2>/dev/null; do
  sleep 2
done

STATUS=0
if ! kill -0 "$SERVER_PID" 2>/dev/null; then
  wait "$SERVER_PID" || STATUS="$?"
  kill -TERM "$FWD_PID" 2>/dev/null || true
  wait "$FWD_PID" 2>/dev/null || true
else
  wait "$FWD_PID" || STATUS="$?"
  kill -TERM "$SERVER_PID" 2>/dev/null || true
  wait "$SERVER_PID" 2>/dev/null || true
fi
exit "$STATUS"
