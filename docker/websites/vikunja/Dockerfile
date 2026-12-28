# syntax=docker/dockerfile:1

# Vikunja serves the Vue SPA and the API from one binary: frontend/embed.go uses
# //go:embed all:dist, so a real frontend build has to happen before the Go
# compile step (the upstream scratch image is replaced by a Debian slim runtime
# that listens on port 80 and ships curl for health checks and the export tools).

FROM node:24.21.0-alpine AS frontend

WORKDIR /build

ENV NODE_USE_ENV_PROXY=1 \
    PNPM_CACHE_FOLDER=.cache/pnpm/ \
    PUPPETEER_SKIP_DOWNLOAD=true \
    CYPRESS_INSTALL_BINARY=0 \
    COREPACK_ENABLE_DOWNLOAD_PROMPT=0

COPY src/frontend/pnpm-lock.yaml src/frontend/package.json src/frontend/pnpm-workspace.yaml ./
RUN npm install -g corepack \
    && corepack enable \
    && pnpm install --frozen-lockfile

COPY src/frontend/ ./

ARG RELEASE_VERSION=v2.7.1
RUN printf '{"VERSION": "%s"}\n' "$RELEASE_VERSION" > src/version.json \
    && pnpm run build

FROM golang:1.27-bookworm AS backend

# The official golang image is based on the -scm buildpack-deps variant, which
# does not guarantee a C toolchain; install one explicitly for the CGO build.
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build

COPY src/go.mod src/go.sum ./
RUN go mod download

COPY src/ ./
COPY --from=frontend /build/dist ./frontend/dist

# Route export helper: it must live inside the module to import the app packages
# and enumerate the runtime Echo registry (see scripts/export-routes.go).
COPY scripts/export-routes.go ./cmd/wcs-routes-export/main.go

ARG RELEASE_VERSION=v2.7.1

# CGO stays enabled because sqlite3 is linked into the db package even when the
# experiment runs on PostgreSQL.
RUN CGO_ENABLED=1 go build -tags osusergo -trimpath \
        -ldflags "-s -w -X code.vikunja.io/api/pkg/version.Version=${RELEASE_VERSION}" \
        -o /out/vikunja . \
    && CGO_ENABLED=1 go build -trimpath -o /out/routes-export ./cmd/wcs-routes-export

FROM debian:bookworm-slim AS target

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        libcap2-bin \
        postgresql-client \
        python3 \
        tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1000 vikunja \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/sh vikunja

WORKDIR /app/vikunja

COPY --from=backend /out/vikunja ./vikunja
COPY --from=backend /out/routes-export /usr/local/bin/vikunja-routes-export

COPY scripts/ /opt/wcs/
COPY scripts/config.yml /etc/vikunja/config.yml
COPY input/ /opt/wcs/input/
COPY --from=endpoint-tools / /opt/wcs/tools/

# /exports is a permanent symlink; the exchange happens between the real
# current/ and batch.* directories in the runtime-user-writable parent.  The
# symlink target is created on first export, so it does not inherit an
# image-layer source directory that overlayfs refuses to exchange.
RUN mkdir -p /app/vikunja/files /app/vikunja/logs /app/vikunja/plugins \
        /var/lib/wcs-exports \
    && chown -R 1000:1000 /app/vikunja /var/lib/wcs-exports \
    && chmod 0755 /opt/wcs/entrypoint.sh /opt/wcs/initialize.sh /opt/wcs/export.sh \
        /opt/wcs/export-publish.py \
    && chmod 0755 /app/vikunja/vikunja /usr/local/bin/vikunja-routes-export \
    && ln -s /var/lib/wcs-exports/current /exports \
    && setcap cap_net_bind_service=+ep /app/vikunja/vikunja

# Contract for /opt/wcs/entrypoint.sh: migrate -> initialize -> exec "$@" (web).
# Prefix is WCS_ on purpose: every VIKUNJA_* variable is merged into the app
# config by setConfigFromEnv().
ENV WCS_VIKUNJA_BIN=/app/vikunja/vikunja \
    WCS_VIKUNJA_CONFIG=/etc/vikunja/config.yml

USER 1000:1000

EXPOSE 80

ENTRYPOINT ["/opt/wcs/entrypoint.sh"]
CMD ["/app/vikunja/vikunja", "--config", "/etc/vikunja/config.yml", "web"]
