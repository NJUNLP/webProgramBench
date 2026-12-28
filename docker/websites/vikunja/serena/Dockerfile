# syntax=docker/dockerfile:1
# Source analysis is independent of the application runtime: the website image
# runs the Go binary on Debian bookworm, while this image uses Ubuntu 24.04 for
# Serena plus a Go SDK that matches src/go.mod (go 1.27.0). Nothing from this
# analysis stack is installed into the website image.

FROM node:24-bookworm-slim AS node
FROM golang:1.27-bookworm AS sdk

FROM ubuntu:24.04

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git python3.12 python3.12-venv build-essential \
    unzip libncurses6 libsctp1 \
    && rm -rf /var/lib/apt/lists/*

# Both gopls and Serena's TypeScript language server need Node/npm. The
# TypeScript server is downloaded and installed by Serena on first use into
# /root/.serena (outside /source), so the offline probe reuses it.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

RUN python3.12 -m venv /opt/serena \
    && /opt/serena/bin/pip install --no-cache-dir 'serena-agent==1.7.0'

# Go caches stay outside /source: the source mount is read-only and must not
# receive build artifacts. gopls v0.24.0 matches the go 1.27.0 directive.
COPY --from=sdk /usr/local/go /usr/local/go
ENV PATH=/usr/local/go/bin:$PATH \
    GOCACHE=/var/lib/wcs/serena/go-build \
    GOMODCACHE=/var/lib/wcs/serena/go-mod
RUN GOBIN=/usr/local/bin go install golang.org/x/tools/gopls@v0.24.0

# Populate the module cache that gopls needs during the offline probe.
RUN --mount=type=bind,source=src,target=/source \
    cd /source && go mod download

COPY serena/serena_config.yml /root/.serena/serena_config.yml

WORKDIR /source
COPY --from=serena-tools /probe.py /opt/wcs/probe-serena.py
COPY serena/project.yml /var/lib/wcs/serena/project.yml

# Real symbol probes: warm each language server with network access, then
# restart it with --network=none and resolve the same symbol from saved caches.
# Go: RegisterRoutes in pkg/routes/routes.go
# TypeScript: getApiBaseUrl in frontend/src/helpers/apiUrl.ts
RUN --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source pkg/routes/routes.go RegisterRoutes
RUN --network=none --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source pkg/routes/routes.go RegisterRoutes
RUN --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source frontend/src/helpers/apiUrl.ts getApiBaseUrl
RUN --network=none --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source frontend/src/helpers/apiUrl.ts getApiBaseUrl

EXPOSE 9121
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
