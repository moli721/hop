FROM --platform=$BUILDPLATFORM node:24-alpine AS frontend
WORKDIR /src
COPY pulse-server/frontend-live ./pulse-server/frontend-live
RUN node pulse-server/frontend-live/build-release.cjs

# The forwarding engine (FluxLite v0.32.1, Apache-2.0) is built from the source in fluxlite/.
FROM --platform=$BUILDPLATFORM node:22-alpine AS forwarder-web
WORKDIR /src/web
COPY fluxlite/web/package.json fluxlite/web/package-lock.json ./
RUN npm ci
COPY fluxlite/web/ ./
RUN npm run build

FROM --platform=$BUILDPLATFORM golang:1.25-alpine AS forwarder
ARG TARGETARCH
ARG FORWARDER_VERSION=0.32.1
WORKDIR /src
COPY fluxlite/go.mod fluxlite/go.sum ./
RUN go mod download
COPY fluxlite/cmd/ ./cmd/
COPY fluxlite/internal/ ./internal/
COPY fluxlite/web/embed.go ./web/embed.go
COPY --from=forwarder-web /src/web/dist ./web/dist
RUN set -eux; \
    for arch in amd64 arm64; do \
      GOOS=linux GOARCH="$arch" CGO_ENABLED=0 go build -trimpath \
        -ldflags="-s -w -X main.version=${FORWARDER_VERSION}" \
        -o "internal/agentbin/dist/fluxlite-agent-linux-${arch}" ./cmd/fluxlite-agent; \
    done; \
    GOOS=linux GOARCH="${TARGETARCH}" CGO_ENABLED=0 go build -trimpath \
      -ldflags="-s -w -X main.version=${FORWARDER_VERSION}" \
      -o /out/fluxlited ./cmd/fluxlited

FROM caddy:2-alpine AS gateway
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY --from=frontend /src/pulse-server/frontend-live/public /srv/pulse

FROM python:3.13-slim AS app
LABEL org.opencontainers.image.title="Hop" \
      org.opencontainers.image.description="Hop: self-hosted VPS monitoring, multi-carrier latency and forwarding console (based on kukumi1/pulse-observatory)" \
      org.opencontainers.image.source="https://github.com/moli721/hop" \
      org.opencontainers.image.licenses="Apache-2.0"
WORKDIR /app
RUN groupadd -g 10001 pulse \
    && useradd -u 10001 -g pulse -M -s /usr/sbin/nologin pulse \
    && install -d -o pulse -g pulse -m 0700 /data
COPY --from=forwarder --chmod=0755 /out/fluxlited /usr/local/bin/pulse-forwarder
COPY --chmod=0755 docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
COPY --chmod=0644 pulse-server/*.py pulse-server/*.html pulse-server/*.js pulse-server/*.css \
     pulse-server/favicon.svg pulse-server/favicon.ico pulse-server/pulse-agent.service \
     pulse-server/install-agent.sh pulse-server/uninstall-agent.sh pulse-server/update-agent.sh ./
RUN rm -f /app/test_*.py /app/test_*.cjs
COPY --from=frontend --chmod=0644 /src/pulse-server/frontend-live/public /app/public
ENV PULSE_BIND=0.0.0.0 \
    PULSE_PORT=8080 \
    PULSE_DB=/data/pulse.sqlite3 \
    PULSE_SERVE_PUBLIC_DIR=/app/public \
    PULSE_ENABLE_FORWARDER=true \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --retries=4 \
  CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3).close()"]
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
