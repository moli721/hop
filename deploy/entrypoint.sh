#!/bin/sh
# Pulse Observatory (Hop) — Unified All-in-One Container Entrypoint
# Runs both Pulse Server and the built-in forwarding engine under non-root UID 10001.
set -eu

run_as_pulse() {
  if [ "$(id -u)" -eq 0 ]; then
    setpriv --reuid=10001 --regid=10001 --clear-groups "$@"
  else
    "$@"
  fi
}

case "${1:-}" in
  reset-password|init-admin|upgrade-agents|issue-enrollment|flux-reconcile)
    exec_cmd="$1"
    shift
    if [ "$(id -u)" -eq 0 ]; then
      exec setpriv --reuid=10001 --regid=10001 --clear-groups python3 /app/server.py "$exec_cmd" "$@"
    else
      exec python3 /app/server.py "$exec_cmd" "$@"
    fi
    ;;
  python3|python|sh|/bin/sh|bash|/bin/bash)
    exec "$@"
    ;;
esac

DB_PATH="${PULSE_DB:-/data/pulse.sqlite3}"
DATA_DIR="$(dirname "$DB_PATH")"
FWD_DIR="${PULSE_FORWARDER_DATA_DIR:-${DATA_DIR}/forwarder}"

mkdir -p "$DATA_DIR" "$FWD_DIR" "${DATA_DIR}/backups"
if [ "$(id -u)" -eq 0 ]; then
  chown -R 10001:10001 "$DATA_DIR"
fi
chmod 0700 "$DATA_DIR" "$FWD_DIR" "${DATA_DIR}/backups" 2>/dev/null || true

ENABLE_FWD="${PULSE_ENABLE_FORWARDER:-true}"
case "$ENABLE_FWD" in
  0|false|FALSE|no|NO|off|OFF) ENABLE_FWD="0" ;;
  *) ENABLE_FWD="1" ;;
esac

FWD_PID=""

if [ "$ENABLE_FWD" = "1" ] && [ -x /usr/local/bin/pulse-forwarder ]; then
  BRIDGE_URL="${PULSE_FLUX_BRIDGE_URL:-http://127.0.0.1:7800}"
  export PULSE_FLUX_BRIDGE_URL="$BRIDGE_URL"

  if [ -z "${PULSE_FLUX_BRIDGE_SECRET:-}" ]; then
    SEC_FILE="${FWD_DIR}/bridge.secret"
    if [ ! -s "$SEC_FILE" ]; then
      (
        umask 077
        python3 -c 'import secrets; print(secrets.token_hex(32))' > "${SEC_FILE}.tmp.$$"
        mv "${SEC_FILE}.tmp.$$" "$SEC_FILE"
      )
      [ "$(id -u)" -eq 0 ] && chown 10001:10001 "$SEC_FILE"
    fi
    PULSE_FLUX_BRIDGE_SECRET="$(tr -d ' \t\r\n' < "$SEC_FILE")"
  fi
  export PULSE_FLUX_BRIDGE_SECRET
  export FLUXLITE_BRIDGE_SECRET="${FLUXLITE_BRIDGE_SECRET:-$PULSE_FLUX_BRIDGE_SECRET}"

  BASE_EXT="${PULSE_ADMIN_URL:-${PULSE_PUBLIC_URL:-http://127.0.0.1:18080}}"
  BASE_EXT="${BASE_EXT%/}"
  export PULSE_FLUX_PUBLIC_URL="${PULSE_FLUX_PUBLIC_URL:-${BASE_EXT}/fl}"
  export FLUXLITE_PUBLIC_URL="${FLUXLITE_PUBLIC_URL:-$PULSE_FLUX_PUBLIC_URL}"
  export PULSE_FORWARDER_DB="${PULSE_FORWARDER_DB:-${FWD_DIR}/fluxlite.db}"

  case "$BRIDGE_URL" in
    http://127.0.0.1:*|http://localhost:*|http://\[::1\]:*)
      if [ -z "${FLUXLITE_MASTER_KEY:-}" ]; then
        FLUXLITE_MASTER_KEY_FILE="${FLUXLITE_MASTER_KEY_FILE:-${FWD_DIR}/master.key}"
        export FLUXLITE_MASTER_KEY_FILE
        if [ ! -s "$FLUXLITE_MASTER_KEY_FILE" ]; then
          (
            umask 077
            /usr/local/bin/pulse-forwarder --genkey > "${FLUXLITE_MASTER_KEY_FILE}.tmp.$$"
            mv "${FLUXLITE_MASTER_KEY_FILE}.tmp.$$" "$FLUXLITE_MASTER_KEY_FILE"
          )
          [ "$(id -u)" -eq 0 ] && chown 10001:10001 "$FLUXLITE_MASTER_KEY_FILE"
          echo "[Pulse] Generated built-in forwarder master key at ${FLUXLITE_MASTER_KEY_FILE}"
        fi
      fi

      FWD_LISTEN="${BRIDGE_URL#http://}"
      FWD_LISTEN="${FWD_LISTEN%%/*}"
      set -- --listen "$FWD_LISTEN" --data "$FWD_DIR"
      case "$BASE_EXT" in
        http://*) set -- "$@" --insecure-cookies ;;
      esac

      run_as_pulse /usr/local/bin/pulse-forwarder "$@" &
      FWD_PID="$!"
      ;;
  esac
fi

if [ -z "$FWD_PID" ]; then
  if [ "$(id -u)" -eq 0 ]; then
    exec setpriv --reuid=10001 --regid=10001 --clear-groups python3 /app/server.py
  else
    exec python3 /app/server.py
  fi
fi

PULSE_PID=""
shutdown_all() {
  trap - INT TERM
  [ -n "$PULSE_PID" ] && kill -TERM "$PULSE_PID" 2>/dev/null || true
  [ -n "$FWD_PID" ] && kill -TERM "$FWD_PID" 2>/dev/null || true
  [ -n "$PULSE_PID" ] && wait "$PULSE_PID" 2>/dev/null || true
  [ -n "$FWD_PID" ] && wait "$FWD_PID" 2>/dev/null || true
  exit 0
}
trap shutdown_all INT TERM

run_as_pulse python3 /app/server.py &
PULSE_PID="$!"

while kill -0 "$PULSE_PID" 2>/dev/null && kill -0 "$FWD_PID" 2>/dev/null; do
  sleep 2
done

STATUS=0
if ! kill -0 "$PULSE_PID" 2>/dev/null; then
  wait "$PULSE_PID" || STATUS="$?"
  kill -TERM "$FWD_PID" 2>/dev/null || true
  wait "$FWD_PID" 2>/dev/null || true
else
  wait "$FWD_PID" || STATUS="$?"
  kill -TERM "$PULSE_PID" 2>/dev/null || true
  wait "$PULSE_PID" 2>/dev/null || true
fi
exit "$STATUS"
