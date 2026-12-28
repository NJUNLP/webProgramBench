# syntax=docker/dockerfile:1
#
# Independent source-analysis image for Plane v1.3.1.
#
# The application runtime is not reused here: the Django API runs on its own
# Python image and the React frontends on Node images (see ../Dockerfile and
# ../compose.build.yaml). Serena 1.7.0 itself runs on Python 3.12, while Node 24
# is required because pyright (Python LSP) is started through uvx and the
# TypeScript language server is installed through npm. Analysis tooling is never
# installed into the website images.
#
# Both source languages are covered by real build-time symbol probes:
#   - Python:     apps/api/plane/db/models/user.py -> User
#   - TypeScript: apps/web/core/services/auth.service.ts -> AuthService
# Each language is probed twice. The first run has network access so the
# language server is downloaded, the whole /source tree is indexed and the
# parse cache is written under /var/lib/wcs/serena. The second run restarts the
# language server with --network=none and UV_OFFLINE=1 and must resolve the same
# symbol from the image layers alone.
#
# Receipts: /opt/wcs/serena-probe-python.json and /opt/wcs/serena-probe-ts.json
# plus the shared probe's last receipt at /opt/wcs/serena-probe.json.

FROM node:24-bookworm-slim AS node

FROM ubuntu:24.04

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl git python3.12 python3.12-venv build-essential unzip \
    && rm -rf /var/lib/apt/lists/*

# Node is only needed by the language servers (pyright via uvx, and
# typescript-language-server via npm); it is not the application runtime here.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

RUN python3.12 -m venv /opt/serena \
    && /opt/serena/bin/pip install --no-cache-dir \
        'serena-agent==1.7.0' \
        'uv==0.10.9'

ENV PATH=/opt/serena/bin:$PATH

# Configuration and caches live outside /source; the source bind mount stays
# read-only both here and at runtime.
COPY serena/serena_config.yml /root/.serena/serena_config.yml
WORKDIR /source
COPY --from=serena-tools /probe.py /opt/wcs/probe-serena.py
COPY serena/project.yml /var/lib/wcs/serena/project.yml

# Python (Django): warm pyright, index the tree and query the User model.
RUN --mount=type=bind,source=src,target=/source,readonly=true \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        apps/api/plane/db/models/user.py User \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-python-warm.json

# Offline restart must answer the same Python query from the warmed cache.
ENV UV_OFFLINE=1
RUN --network=none --mount=type=bind,source=src,target=/source,readonly=true \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        apps/api/plane/db/models/user.py User \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-python.json

# TypeScript (React): warm typescript-language-server and the workspace index,
# then repeat the same AuthService query without network access.
RUN --mount=type=bind,source=src,target=/source,readonly=true \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        apps/web/core/services/auth.service.ts AuthService \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-ts-warm.json

# This run also leaves /opt/wcs/serena-probe.json as the final build receipt.
RUN --network=none --mount=type=bind,source=src,target=/source,readonly=true \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        apps/web/core/services/auth.service.ts AuthService \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-ts.json

EXPOSE 9121
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
