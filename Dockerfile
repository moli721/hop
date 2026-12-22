# The public pages.
FROM --platform=$BUILDPLATFORM node:24-alpine AS site
WORKDIR /src
COPY frontend/site ./
RUN node build.cjs

# The forwarding pages.
FROM --platform=$BUILDPLATFORM node:24-alpine AS forwarding-pages
WORKDIR /src/frontend/forwarding
COPY frontend/forwarding/package.json frontend/forwarding/package-lock.json ./
RUN npm ci
COPY frontend/forwarding/ ./
RUN npm run build

# The forwarding service, with its pages and node agents inside the binary.
FROM --platform=$BUILDPLATFORM golang:1.25-alpine AS forwarder
ARG TARGETARCH
ARG VERSION=dev
WORKDIR /src
COPY backend/forwarder/go.mod backend/forwarder/go.sum ./
RUN go mod download
COPY backend/forwarder/cmd/ ./cmd/
COPY backend/forwarder/internal/ ./internal/
COPY --from=forwarding-pages /src/backend/forwarder/internal/webui/dist ./internal/webui/dist
RUN set -eux; \
    for arch in amd64 arm64; do \
      GOOS=linux GOARCH="$arch" CGO_ENABLED=0 go build -trimpath \
        -ldflags="-s -w -X main.version=${VERSION#v}" \
        -o "internal/agentbin/dist/hop-forwarder-agent-linux-${arch}" ./cmd/agent; \
    done; \
    GOOS=linux GOARCH="${TARGETARCH}" CGO_ENABLED=0 go build -trimpath \
      -ldflags="-s -w -X main.version=${VERSION#v}" \
      -o /out/hop-forwarder ./cmd/forwarder

FROM caddy:2-alpine AS gateway
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY --from=site /src/public /srv/hop

FROM python:3.13-slim AS app
LABEL org.opencontainers.image.title="Hop" \
      org.opencontainers.image.description="Hop: self-hosted VPS monitoring, multi-carrier latency and forwarding console (based on kukumi1/pulse-observatory)" \
      org.opencontainers.image.source="https://github.com/moli721/hop" \
      org.opencontainers.image.licenses="Apache-2.0"
RUN groupadd -g 10001 hop \
    && useradd -u 10001 -g hop -M -s /usr/sbin/nologin hop \
    && install -d -o hop -g hop -m 0700 /data
# /app keeps the repository's layout: hop/paths.py finds everything from there.
COPY --chmod=0755 deploy/entrypoint.sh /usr/local/bin/hop-entrypoint
COPY --from=forwarder --chmod=0755 /out/hop-forwarder /usr/local/bin/hop-forwarder
COPY agent /app/agent
COPY backend/server/hop /app/backend/server/hop
COPY frontend/favicon.svg frontend/favicon.ico /app/frontend/
COPY frontend/admin /app/frontend/admin
COPY frontend/site/fallback /app/frontend/site/fallback
COPY --from=site /src/public /app/frontend/site/public
RUN chmod -R a+rX /app
WORKDIR /app/backend/server
ENV HOP_BIND=0.0.0.0 \
    HOP_PORT=8080 \
    HOP_DB=/data/hop.sqlite3 \
    HOP_SERVE_PUBLIC_DIR=/app/frontend/site/public \
    HOP_ENABLE_FORWARDER=true \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
EXPOSE 8080
# bash asks by itself: starting python here took over a second of CPU every time on a small server.
HEALTHCHECK --interval=15s --timeout=5s --retries=4 \
  CMD ["bash", "-c", "exec 3<>/dev/tcp/127.0.0.1/8080 && printf 'GET /healthz HTTP/1.0\\r\\n\\r\\n' >&3 && read -r _ status _ <&3 && [ \"$status\" = 200 ]"]
ENTRYPOINT ["/usr/local/bin/hop-entrypoint"]
