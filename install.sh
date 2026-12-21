#!/bin/sh
# Pulse Observatory (Hop) — One-line Linux Host Installer / Upgrader / Uninstaller
# Repository: https://github.com/kukumi1/pulse-observatory
# License: Apache-2.0
set -eu

REPO="kukumi1/pulse-observatory"
FORWARDER_REPO="kukumi1/fluxlite"
APP_DIR="/opt/pulse-observatory"
CONF_DIR="/etc/pulse-observatory"
DATA_DIR="/var/lib/pulse-observatory"
ENV_FILE="${CONF_DIR}/pulse.env"
SERVICE_NAME="pulse-observatory"
FWD_SERVICE_NAME="pulse-forwarder"

LISTEN="127.0.0.1:18080"
DOMAIN=""
ADMIN_DOMAIN=""
VERSION="latest"
WITH_FORWARDER=1
ACTION="install"
PURGE=0

log()  { printf '\033[1;32m[Pulse]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[WARN]\033[0m %s\n' "$*" >&2; }
fail() { printf '\033[1;31m[ERROR]\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'EOF'
Pulse Observatory (Hop) One-Line Installer

Usage:
  curl -fsSL https://raw.githubusercontent.com/kukumi1/pulse-observatory/main/install.sh | sudo sh
  curl -fsSL https://raw.githubusercontent.com/kukumi1/pulse-observatory/main/install.sh | sudo sh -s -- [options]

Options:
  --domain <fqdn>         Public domain; automatically configures Caddy HTTPS reverse proxy
  --admin-domain <fqdn>   Optional separate admin domain (blocks /admin on public domain with 404)
  --listen <host:port>    Backend listen address (default: 127.0.0.1:18080)
  --with-forwarder        Enable built-in forwarding engine: Realm + sing-box + Web SSH (default: on)
  --without-forwarder     Disable built-in forwarding engine (pure probe-only mode)
  --version <tag>         Install a specific release tag (default: latest)
  --status                Show service status and listening address
  --reset-password        Generate a fresh random admin password
  --uninstall             Stop and remove services/binaries (preserves data in /var/lib/pulse-observatory)
  --purge                 Used with --uninstall to also delete all databases and configuration
  -h, --help              Show this help message
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --domain)        [ $# -ge 2 ] || fail "Missing value for --domain"; DOMAIN="$2"; shift 2 ;;
    --admin-domain)  [ $# -ge 2 ] || fail "Missing value for --admin-domain"; ADMIN_DOMAIN="$2"; shift 2 ;;
    --listen)        [ $# -ge 2 ] || fail "Missing value for --listen"; LISTEN="$2"; shift 2 ;;
    --with-forwarder) WITH_FORWARDER=1; shift ;;
    --without-forwarder) WITH_FORWARDER=0; shift ;;
    --version)       [ $# -ge 2 ] || fail "Missing value for --version"; VERSION="$2"; shift 2 ;;
    --status)        ACTION="status"; shift ;;
    --reset-password) ACTION="reset-password"; shift ;;
    --uninstall)     ACTION="uninstall"; shift ;;
    --purge)         PURGE=1; shift ;;
    -h|--help)       usage; exit 0 ;;
    *)               fail "Unknown argument: $1 (use --help)" ;;
  esac
done

[ "$(uname -s)" = "Linux" ] || fail "This installer supports Linux hosts only."
[ "$(id -u)" -eq 0 ] || fail "Please run as root (e.g. via sudo)."
command -v systemctl >/dev/null 2>&1 || fail "systemd is required for host service management (or use Docker instead)."

validate_domain() {
  python3 - "$1" <<'PY'
import re, sys
d = sys.argv[1].strip()
ok = len(d) <= 253 and bool(re.fullmatch(r'(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}', d))
if not ok:
    sys.exit(1)
PY
}

sha256_verify() {
  target_file="$1"
  expected_sum="$2"
  if command -v sha256sum >/dev/null 2>&1; then
    actual_sum="$(sha256sum "$target_file" | awk '{print $1}')"
  elif command -v shasum >/dev/null 2>&1; then
    actual_sum="$(shasum -a 256 "$target_file" | awk '{print $1}')"
  else
    actual_sum="$(python3 -c 'import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$target_file")"
  fi
  [ "$actual_sum" = "$expected_sum" ] || fail "SHA-256 checksum mismatch for $(basename "$target_file")"
}

if [ "$ACTION" = "status" ]; then
  systemctl status "${SERVICE_NAME}.service" --no-pager || true
  if systemctl list-unit-files | grep -q "^${FWD_SERVICE_NAME}\.service"; then
    systemctl status "${FWD_SERVICE_NAME}.service" --no-pager || true
  fi
  exit 0
fi

if [ "$ACTION" = "reset-password" ]; then
  [ -f "${APP_DIR}/app/server.py" ] || fail "Pulse Observatory is not installed in ${APP_DIR}."
  set -a
  [ -f "$ENV_FILE" ] && . "$ENV_FILE"
  set +a
  su -s /bin/sh pulse -c "python3 ${APP_DIR}/app/server.py reset-password"
  exit 0
fi

if [ "$ACTION" = "uninstall" ]; then
  log "Stopping and removing Pulse Observatory services..."
  systemctl disable --now "${SERVICE_NAME}.service" 2>/dev/null || true
  systemctl disable --now "${FWD_SERVICE_NAME}.service" 2>/dev/null || true
  rm -f "/etc/systemd/system/${SERVICE_NAME}.service" "/etc/systemd/system/${FWD_SERVICE_NAME}.service"
  systemctl daemon-reload
  if [ -f /etc/caddy/conf.d/pulse-observatory.caddy ]; then
    rm -f /etc/caddy/conf.d/pulse-observatory.caddy
    systemctl reload caddy 2>/dev/null || systemctl restart caddy 2>/dev/null || true
  fi
  rm -rf "$APP_DIR"
  if [ "$PURGE" -eq 1 ]; then
    rm -rf "$DATA_DIR" "$CONF_DIR"
    log "Uninstalled Pulse Observatory and purged ${DATA_DIR} & ${CONF_DIR}."
  else
    log "Uninstalled Pulse Observatory binaries. Data preserved in ${DATA_DIR} (pass --purge to remove)."
  fi
  exit 0
fi

for cmd in curl tar python3; do
  command -v "$cmd" >/dev/null 2>&1 || {
    if command -v apt-get >/dev/null 2>&1; then
      apt-get update -qq && apt-get install -y -qq curl tar python3 ca-certificates
    elif command -v dnf >/dev/null 2>&1; then
      dnf install -y -q curl tar python3 ca-certificates
    elif command -v yum >/dev/null 2>&1; then
      yum install -y -q curl tar python3 ca-certificates
    else
      fail "Missing required command: $cmd"
    fi
  }
done

if [ -n "$DOMAIN" ]; then
  validate_domain "$DOMAIN" || fail "Invalid domain format: $DOMAIN"
fi
if [ -n "$ADMIN_DOMAIN" ]; then
  [ -n "$DOMAIN" ] || fail "--admin-domain requires --domain to be specified as well."
  validate_domain "$ADMIN_DOMAIN" || fail "Invalid admin domain format: $ADMIN_DOMAIN"
  [ "$ADMIN_DOMAIN" != "$DOMAIN" ] || fail "--admin-domain must be different from --domain."
fi

ARCH_RAW="$(uname -m)"
case "$ARCH_RAW" in
  x86_64|amd64)  GO_ARCH="amd64" ;;
  aarch64|arm64) GO_ARCH="arm64" ;;
  *)             GO_ARCH="" ;;
esac

if [ "$WITH_FORWARDER" -eq 1 ] && [ -z "$GO_ARCH" ]; then
  warn "Built-in forwarder supports x86_64 (amd64) and aarch64 (arm64) only; falling back to probe-only mode."
  WITH_FORWARDER=0
fi

if ! id -u pulse >/dev/null 2>&1; then
  useradd --system --no-create-home --home-dir "$DATA_DIR" --shell /usr/sbin/nologin pulse
fi

install -d -m 0755 -o root -g root "$APP_DIR"
install -d -m 0750 -o root -g pulse "$CONF_DIR"
install -d -m 0700 -o pulse -g pulse "$DATA_DIR"

TMP_DIR="$(mktemp -d)"
cleanup() { rm -rf "$TMP_DIR"; }
trap cleanup EXIT INT TERM

if [ "$VERSION" = "latest" ]; then
  BASE_DL="https://github.com/${REPO}/releases/latest/download"
else
  BASE_DL="https://github.com/${REPO}/releases/download/${VERSION}"
fi

log "Downloading Pulse Observatory release (${VERSION})..."
curl --proto '=https' -fsSL "${BASE_DL}/pulse-observatory-linux.tar.gz" -o "${TMP_DIR}/pulse.tar.gz"
curl --proto '=https' -fsSL "${BASE_DL}/checksums.txt" -o "${TMP_DIR}/checksums.txt"

EXPECTED_TAR_SHA="$(awk '/pulse-observatory-linux\.tar\.gz$/ {print $1; exit}' "${TMP_DIR}/checksums.txt")"
[ -n "$EXPECTED_TAR_SHA" ] || fail "Could not parse checksum for pulse-observatory-linux.tar.gz"
sha256_verify "${TMP_DIR}/pulse.tar.gz" "$EXPECTED_TAR_SHA"
log "SHA-256 checksum verified."

if [ -f "${DATA_DIR}/pulse.sqlite3" ]; then
  STAMP="$(date +%Y%m%d-%H%M%S)"
  install -d -m 0700 -o pulse -g pulse "${DATA_DIR}/backups"
  log "Backing up existing SQLite database before upgrade..."
  su -s /bin/sh pulse -c "python3 -c \"import sqlite3; c=sqlite3.connect('${DATA_DIR}/pulse.sqlite3', timeout=20); c.execute('VACUUM INTO \\'${DATA_DIR}/backups/pre-upgrade-${STAMP}.sqlite3\\''); c.close()\"" || warn "Pre-upgrade backup skipped."
fi

mkdir -p "${TMP_DIR}/extracted"
tar -xzf "${TMP_DIR}/pulse.tar.gz" -C "${TMP_DIR}/extracted"
rm -rf "${APP_DIR}/app.new" "${APP_DIR}/public.new"
cp -a "${TMP_DIR}/extracted/app" "${APP_DIR}/app.new"
cp -a "${TMP_DIR}/extracted/public" "${APP_DIR}/public.new"
chown -R root:root "${APP_DIR}/app.new" "${APP_DIR}/public.new"
find "${APP_DIR}/app.new" "${APP_DIR}/public.new" -type d -exec chmod 0755 {} +
find "${APP_DIR}/app.new" "${APP_DIR}/public.new" -type f -exec chmod 0644 {} +

rm -rf "${APP_DIR}/app" "${APP_DIR}/public"
mv "${APP_DIR}/app.new" "${APP_DIR}/app"
mv "${APP_DIR}/public.new" "${APP_DIR}/public"

BIND_HOST="$(printf '%s' "$LISTEN" | sed 's/:[^:]*$//')"
BIND_PORT="$(printf '%s' "$LISTEN" | sed 's/^.*://')"

if [ ! -f "$ENV_FILE" ]; then
  PUB_URL="http://${LISTEN}"
  [ -n "$DOMAIN" ] && PUB_URL="https://${DOMAIN}"
  ADM_URL=""
  [ -n "$ADMIN_DOMAIN" ] && ADM_URL="https://${ADMIN_DOMAIN}"
  umask 027
  cat > "$ENV_FILE" <<EOF
PULSE_PUBLIC_URL=${PUB_URL}
PULSE_ADMIN_URL=${ADM_URL}
PULSE_BIND=${BIND_HOST}
PULSE_PORT=${BIND_PORT}
PULSE_DB=${DATA_DIR}/pulse.sqlite3
PULSE_SERVE_PUBLIC_DIR=${APP_DIR}/public
EOF
  chown root:pulse "$ENV_FILE"
  chmod 0640 "$ENV_FILE"
fi

if [ "$WITH_FORWARDER" -eq 1 ]; then
  log "Installing built-in forwarding engine (${FORWARDER_REPO}, ${GO_ARCH})..."
  FWD_DL="https://github.com/${FORWARDER_REPO}/releases/latest/download"
  curl --proto '=https' -fsSL "${FWD_DL}/fluxlited-linux-${GO_ARCH}" -o "${TMP_DIR}/pulse-forwarder"
  curl --proto '=https' -fsSL "${FWD_DL}/checksums.txt" -o "${TMP_DIR}/fwd-checksums.txt"
  FWD_SHA="$(awk "/fluxlited-linux-${GO_ARCH}\$/ {print \$1; exit}" "${TMP_DIR}/fwd-checksums.txt")"
  [ -n "$FWD_SHA" ] || fail "Could not find checksum for fluxlited-linux-${GO_ARCH}"
  sha256_verify "${TMP_DIR}/pulse-forwarder" "$FWD_SHA"

  install -d -m 0755 -o root -g root "${APP_DIR}/bin"
  install -m 0755 -o root -g root "${TMP_DIR}/pulse-forwarder" "${APP_DIR}/bin/pulse-forwarder"
  install -d -m 0700 -o pulse -g pulse "${DATA_DIR}/forwarder"

  if [ ! -f "${CONF_DIR}/forwarder-master.key" ]; then
    "${APP_DIR}/bin/pulse-forwarder" --genkey > "${CONF_DIR}/forwarder-master.key"
    chown pulse:pulse "${CONF_DIR}/forwarder-master.key"
    chmod 0600 "${CONF_DIR}/forwarder-master.key"
  fi

  if ! grep -q '^PULSE_FLUX_BRIDGE_SECRET=' "$ENV_FILE" || [ -z "$(sed -n 's/^PULSE_FLUX_BRIDGE_SECRET=//p' "$ENV_FILE")" ]; then
    B_SEC="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
    FWD_BASE="$(sed -n 's/^PULSE_ADMIN_URL=//p' "$ENV_FILE")"
    [ -z "$FWD_BASE" ] && FWD_BASE="$(sed -n 's/^PULSE_PUBLIC_URL=//p' "$ENV_FILE")"
    FWD_BASE="${FWD_BASE%/}"
    FWD_PUB="${FWD_BASE}/fl"
    cat >> "$ENV_FILE" <<EOF
PULSE_FLUX_BRIDGE_URL=http://127.0.0.1:7800
PULSE_FLUX_BRIDGE_SECRET=${B_SEC}
FLUXLITE_BRIDGE_SECRET=${B_SEC}
PULSE_FLUX_PUBLIC_URL=${FWD_PUB}
FLUXLITE_PUBLIC_URL=${FWD_PUB}
PULSE_FORWARDER_DB=${DATA_DIR}/forwarder/fluxlite.db
EOF
  fi

  FWD_EXTRA_ARGS=""
  EFF_BASE="$(sed -n 's/^PULSE_ADMIN_URL=//p' "$ENV_FILE")"
  [ -z "$EFF_BASE" ] && EFF_BASE="$(sed -n 's/^PULSE_PUBLIC_URL=//p' "$ENV_FILE")"
  case "$EFF_BASE" in
    http://*) FWD_EXTRA_ARGS=" --insecure-cookies" ;;
  esac

  cat > "/etc/systemd/system/${FWD_SERVICE_NAME}.service" <<EOF
[Unit]
Description=Pulse Observatory built-in forwarding engine
After=network-online.target
Wants=network-online.target
PartOf=${SERVICE_NAME}.service

[Service]
Type=simple
User=pulse
Group=pulse
WorkingDirectory=${DATA_DIR}/forwarder
EnvironmentFile=${ENV_FILE}
Environment=FLUXLITE_MASTER_KEY_FILE=${CONF_DIR}/forwarder-master.key
ExecStart=${APP_DIR}/bin/pulse-forwarder --listen 127.0.0.1:7800 --data ${DATA_DIR}/forwarder${FWD_EXTRA_ARGS}
UMask=0077
Restart=always
RestartSec=3
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths=${DATA_DIR}/forwarder

[Install]
WantedBy=multi-user.target
EOF
fi

WANTS_LINE=""
if [ -f "/etc/systemd/system/${FWD_SERVICE_NAME}.service" ]; then
  WANTS_LINE="Wants=${FWD_SERVICE_NAME}.service"
fi

cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<EOF
[Unit]
Description=Pulse Observatory real-time server
After=network.target
${WANTS_LINE}

[Service]
Type=simple
User=pulse
Group=pulse
WorkingDirectory=${APP_DIR}/app
EnvironmentFile=${ENV_FILE}
ExecStart=/usr/bin/python3 ${APP_DIR}/app/server.py
UMask=0077
Restart=on-failure
RestartSec=3
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths=${DATA_DIR}

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
if [ -f "/etc/systemd/system/${FWD_SERVICE_NAME}.service" ]; then
  systemctl enable --now "${FWD_SERVICE_NAME}.service"
  systemctl restart "${FWD_SERVICE_NAME}.service"
fi
systemctl enable --now "${SERVICE_NAME}.service"
systemctl restart "${SERVICE_NAME}.service"

if [ -n "$DOMAIN" ]; then
  if ! command -v caddy >/dev/null 2>&1; then
    log "Installing Caddy for automatic HTTPS..."
    if command -v apt-get >/dev/null 2>&1; then
      apt-get update -qq && apt-get install -y -qq caddy
    elif command -v dnf >/dev/null 2>&1; then
      dnf install -y -q caddy
    else
      warn "Could not install Caddy automatically; please reverse-proxy ${DOMAIN} -> ${LISTEN}."
    fi
  fi
  if command -v caddy >/dev/null 2>&1; then
    install -d -m 0755 /etc/caddy/conf.d
    if [ -f /etc/caddy/Caddyfile ] && ! grep -q '/etc/caddy/conf.d/\*\.caddy' /etc/caddy/Caddyfile; then
      printf '\nimport /etc/caddy/conf.d/*.caddy\n' >> /etc/caddy/Caddyfile
    fi
    FWD_CADDY=""
    if [ -f "/etc/systemd/system/${FWD_SERVICE_NAME}.service" ]; then
      FWD_CADDY="
    @fluxBare path /fl
    redir @fluxBare /fl/ 308
    @fluxInternal path /fl/api/internal /fl/api/internal/* /api/internal /api/internal/*
    handle @fluxInternal {
        respond 404
    }
    @fluxSse path /fl/api/events
    handle @fluxSse {
        reverse_proxy ${LISTEN} {
            flush_interval -1
        }
    }
    @fluxRoutes path /fl/* /sub/* /uninstall.sh /api/enroll/key /api/enroll/realm /api/enroll/report /api/agent/ws /api/agent/binary /telegram /telegram/* /api/telegram/*
    handle @fluxRoutes {
        reverse_proxy ${LISTEN}
    }"
    fi
    if [ -n "$ADMIN_DOMAIN" ]; then
      cat > /etc/caddy/conf.d/pulse-observatory.caddy <<EOF
${DOMAIN} {
    encode zstd gzip
    @blockedAdmin path /admin /admin/* /admin.js /admin.css /api/admin /api/admin/* /fl /fl/* /api/internal /api/internal/*
    handle @blockedAdmin {
        respond 404
    }
    @sse path /api/nodes/stream
    handle @sse {
        reverse_proxy ${LISTEN} {
            flush_interval -1
        }
    }
    handle {
        reverse_proxy ${LISTEN}
    }
}

${ADMIN_DOMAIN} {
    encode zstd gzip
    @root path /
    rewrite @root /admin
    @adminSse path /api/admin/stream
    handle @adminSse {
        reverse_proxy ${LISTEN} {
            flush_interval -1
        }
    }${FWD_CADDY}
    @adminAllowed path /admin /admin.js /admin.css /favicon.svg /favicon.ico /api/admin/* /enroll.sh /api/agent/*
    handle @adminAllowed {
        reverse_proxy ${LISTEN}
    }
    handle {
        respond 404
    }
}
EOF
    else
      cat > /etc/caddy/conf.d/pulse-observatory.caddy <<EOF
${DOMAIN} {
    encode zstd gzip
    @sse path /api/nodes/stream /api/admin/stream
    handle @sse {
        reverse_proxy ${LISTEN} {
            flush_interval -1
        }
    }${FWD_CADDY}
    handle {
        reverse_proxy ${LISTEN}
    }
}
EOF
    fi
    caddy validate --config /etc/caddy/Caddyfile && systemctl restart caddy
  fi
fi

sleep 2
curl -fsS "http://${LISTEN}/healthz" >/dev/null || fail "Health check failed at http://${LISTEN}/healthz"

log "Pulse Observatory is running!"
if [ -n "$DOMAIN" ]; then
  log "Public Dashboard : https://${DOMAIN}/"
  if [ -n "$ADMIN_DOMAIN" ]; then
    log "Admin Console    : https://${ADMIN_DOMAIN}/"
  else
    log "Admin Console    : https://${DOMAIN}/admin"
  fi
else
  log "Local URL        : http://${LISTEN}/"
  log "Admin Console    : http://${LISTEN}/admin"
fi
journalctl -u "${SERVICE_NAME}.service" -n 30 --no-pager 2>/dev/null | grep -A 6 '首次启动已自动生成管理员账号' || true
log "Reset admin password anytime: sudo sh install.sh --reset-password"
