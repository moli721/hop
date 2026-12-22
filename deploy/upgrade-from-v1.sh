#!/usr/bin/env bash
# Move a machine from Hop 1.x to the names 2.0 uses. Data and settings stay.
#
#   The machine running Hop:   bash upgrade-from-v1.sh /path/to/the/folder/with/docker-compose.yml
#   Every other machine:       bash upgrade-from-v1.sh
#
# Run it as root, the machine running Hop first. Each run keeps a copy of what
# it is about to change. systemd only: on Alpine, uninstall and add the machine again.
set -euo pipefail

say()  { printf '\n==> %s\n' "$*"; }
fail() { printf '%s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || fail '请用 root 运行。'
command -v systemctl >/dev/null || fail '这个脚本只支持使用 systemd 的系统。'
SYSTEMD=/etc/systemd/system
stamp=$(date +%Y%m%d-%H%M%S)
umask 077

rename() { # rename OLD NEW: skip what is not there, never overwrite
  [ -e "$1" ] || return 0
  [ ! -e "$2" ] || fail "$2 已经存在，没有覆盖。请先确认它是什么。"
  mv "$1" "$2"
}

panel=${1:-}
if [ -n "$panel" ]; then
  panel=$(realpath "$panel")
  compose="$panel/docker-compose.yml"
  [ -f "$compose" ] || fail "$compose 不存在。"
  data=$(docker inspect pulse-observatory --format '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}') \
    || fail '没有找到正在使用的 Hop 1.x 容器（pulse-observatory）。'
  [ -f "$data/pulse.sqlite3" ] || fail "$data 里没有 pulse.sqlite3。"

  say '下载新版镜像'
  docker pull -q ghcr.io/moli721/hop:latest

  say '停下旧版并备份'
  docker stop pulse-observatory >/dev/null
  backup="$panel/before-v2-$stamp"
  mkdir "$backup"
  cp -a "$compose" "$backup/"
  if [ -f "$panel/.env" ]; then cp -a "$panel/.env" "$backup/"; fi
  cp -a "$data"/pulse.sqlite3* "$backup/"
  if [ -d "$data/forwarder" ]; then
    mkdir "$backup/forwarder"
    find "$data/forwarder" -maxdepth 1 -type f -exec cp -a {} "$backup/forwarder/" \;
  fi
  docker rm pulse-observatory >/dev/null
  echo "备份在 $backup"

  say '给数据文件换名'
  if [ "$data" = "$panel/pulse-data" ]; then
    rename "$data" "$panel/hop-data"
    data="$panel/hop-data"
  fi
  for tail in '' -wal -shm; do
    rename "$data/pulse.sqlite3$tail" "$data/hop.sqlite3$tail"
    rename "$data/forwarder/fluxlite.db$tail" "$data/forwarder/forwarder.db$tail"
  done
  for f in "$data"/backups/pulse-*; do
    [ -e "$f" ] || continue
    rename "$f" "$data/backups/hop-${f##*/pulse-}"
  done
  sed -i -E \
    -e 's/PULSE_FLUX_|FLUXLITE_/HOP_FORWARDER_/g' -e 's/PULSE_/HOP_/g' \
    -e 's/^  pulse:/  hop:/' -e 's/pulse-observatory/hop/g' \
    -e 's#docker-entrypoint\.sh#hop-entrypoint#g' -e 's#/data/pulse\.sqlite3#/data/hop.sqlite3#g' \
    -e 's#\./pulse-data:#./hop-data:#' \
    "$compose"
  if [ -f "$panel/.env" ]; then
    sed -i -E -e 's/^(PULSE_FLUX_|FLUXLITE_)/HOP_FORWARDER_/' -e 's/^PULSE_/HOP_/' "$panel/.env"
  fi
fi

# ---- forwarding: relays, proxy nodes, their agent and the traffic counters
shopt -s nullglob
units=("$SYSTEMD"/fluxlite-*.service)
if [ ${#units[@]} -gt 0 ] || [ -d /etc/fluxlite ]; then
  say '给转发服务换名（转发和代理会断开几秒）'
  tar -C / -czf "/root/hop-forwarder-before-v2-$stamp.tar.gz" --ignore-failed-read \
    etc/fluxlite $(cd / && ls -d etc/systemd/system/*fluxlite* var/lib/fluxlite-singbox 2>/dev/null)

  running=$(systemctl list-units --plain --no-legend --state=active 'fluxlite-*' | awk '{print $1}')
  enabled=$(find "$SYSTEMD"/*.wants -name 'fluxlite-*' -printf '%f\n' | sort -u)
  # shellcheck disable=SC2086
  if [ -n "$running" ]; then systemctl stop $running; fi
  # shellcheck disable=SC2086
  if [ -n "$enabled" ]; then systemctl disable -q $enabled; fi

  rename /etc/fluxlite /etc/hop-forwarder
  rename /var/lib/fluxlite-singbox /var/lib/hop-forwarder-singbox
  rename /var/log/fluxlite /var/log/hop-forwarder
  rename /usr/local/bin/fluxlite-agent /usr/local/bin/hop-forwarder-agent
  getent passwd | awk -F: '/^fluxlite-sb-/{print $1}' | while read -r user; do
    usermod -l "hop-forwarder-${user#fluxlite-}" -d "/home/hop-forwarder-${user#fluxlite-}" "$user"
    if getent group "$user" >/dev/null; then groupmod -n "hop-forwarder-${user#fluxlite-}" "$user"; fi
  done

  inside='s#/(etc|var/log)/fluxlite\b#/\1/hop-forwarder#g; s#/var/lib/fluxlite-singbox#/var/lib/hop-forwarder-singbox#g;
    s/"fluxlite-/"hop-forwarder-/g; s/^# Managed by fluxlite/# Managed by hop-forwarder/'
  find /etc/hop-forwarder -type f \( -name '*.toml' -o -name '*.json' \) -exec sed -i -E "$inside" {} +
  for f in "$SYSTEMD"/fluxlite-*.service.d; do
    rename "$f/10-fluxlite-user.conf" "$f/10-hop-forwarder-user.conf"
    sed -i 's/fluxlite/hop-forwarder/g' "$f"/*.conf
  done
  for f in "$SYSTEMD"/fluxlite-*; do
    if [ -f "$f" ]; then
      sed -i -E -e 's#https://github.com/kukumi1/fluxlite#https://github.com/moli721/hop#' -e 's/fluxlite/hop-forwarder/g' "$f"
    fi
    rename "$f" "$SYSTEMD/hop-forwarder-${f##*/fluxlite-}"
  done
  for f in /root/.ssh/authorized_keys /home/*/.ssh/authorized_keys; do
    if [ -f "$f" ]; then sed -i 's/ fluxlite-/ hop-forwarder-/' "$f"; fi
  done

  # Rename the counting chains in place, so the traffic counted so far stays.
  for ipt in iptables ip6tables; do
    command -v "$ipt" >/dev/null || continue
    for table in filter mangle; do
      for chain in $("$ipt" -t "$table" -S | awk '/^-N FLUXLITE_/{print $2}'); do
        new="HOP_FWD_${chain#FLUXLITE_}"
        "$ipt" -t "$table" -E "$chain" "$new"
        n=0
        "$ipt-save" -c -t "$table" | { grep -F -- "] -A $new " || true; } | while read -r counted _ _ rule; do
          n=$((n + 1))
          case "$rule" in *'"fluxlite'*) ;; *) continue ;; esac
          counted=${counted#[}; counted=${counted%]}
          rule=${rule//\"fluxlite-sb:/\"hop-forwarder-sb:}
          rule=${rule//\"fluxlite:/\"hop-forwarder:}
          printf '%s\n' "$rule" | xargs "$ipt" -t "$table" -R "$new" "$n" -c "${counted%:*}" "${counted#*:}"
        done
      done
    done
  done

  systemctl daemon-reload
  # shellcheck disable=SC2086
  if [ -n "$enabled" ]; then systemctl enable -q ${enabled//fluxlite-/hop-forwarder-}; fi
  # shellcheck disable=SC2086
  if [ -n "$running" ]; then systemctl start ${running//fluxlite-/hop-forwarder-}; fi
fi

# ---- monitoring agent
if [ -f "$SYSTEMD/pulse-agent.service" ]; then
  say '给监控探针换名'
  systemctl disable -q --now pulse-agent.service
  rename /opt/pulse-agent /opt/hop-agent
  rename /var/lib/pulse-agent /var/lib/hop-agent
  usermod -l hopagent -d /var/lib/hop-agent pulseagent
  if getent group pulseagent >/dev/null; then groupmod -n hopagent pulseagent; fi
  sed -i -e 's/pulse-agent/hop-agent/g' -e 's/pulseagent/hopagent/g' -e 's/Pulse VPS/Hop VPS/' "$SYSTEMD/pulse-agent.service"
  rename "$SYSTEMD/pulse-agent.service" "$SYSTEMD/hop-agent.service"
  systemctl daemon-reload
  systemctl enable -q --now hop-agent.service
fi

if [ -n "$panel" ]; then
  say '启动新版'
  (cd "$panel" && docker compose up -d)
  for _ in $(seq 60); do
    [ "$(docker inspect hop --format '{{.State.Health.Status}}' 2>/dev/null)" = healthy ] && break
    sleep 2
  done
  [ "$(docker inspect hop --format '{{.State.Health.Status}}')" = healthy ] || fail "新版没有正常启动，请看 docker logs hop。旧数据在 $backup。"
fi

say '完成'
systemctl list-units --plain --no-legend 'hop-*' | awk '{print $1, $3, $4}'
if [ -n "$panel" ]; then
  echo '其他装过 Hop 的机器，请各运行一次这个脚本（不带文件夹参数）。'
fi
