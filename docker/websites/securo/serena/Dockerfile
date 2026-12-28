# syntax=docker/dockerfile:1
#
# Independent source-analysis image for Securo.
#
# The application runs on python:3.14-slim / node:22 (see ../Dockerfile); this
# image is deliberately independent and uses Ubuntu 24.04's Python 3.12 plus
# Node 24, which is what Serena 1.7.0's pyright and TypeScript language
# servers need. Nothing from the application image is reused here.
#
# Securo is a Python (FastAPI) + TypeScript (React) site, so both language
# servers are started and warmed. The build probes a real symbol per language
# with the network available, then a second build step with --network=none
# re-runs the same probe so that a cache-only (offline) language server is
# proven to work.

FROM node:24-bookworm-slim AS node
FROM ubuntu:24.04

# Retries keep the layer from failing on a transient proxy 502 while the
# build host reaches archive.ubuntu.com through the configured proxy.
RUN apt-get -o Acquire::Retries=5 -o Acquire::http::Timeout=60 update \
    && apt-get -o Acquire::Retries=5 -o Acquire::http::Timeout=60 install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
        python3.12 \
        python3.12-venv \
        build-essential \
        unzip \
        libncurses6 \
        libsctp1 \
    && rm -rf /var/lib/apt/lists/*

# Node/npm are required by the TypeScript language server (Serena installs
# typescript + typescript-language-server into /root/.solidlsp at probe time).
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

# Serena plus uv, which the pyright dependency provider invokes as `uvx`.
RUN python3.12 -m venv /opt/serena \
    && /opt/serena/bin/pip install --no-cache-dir 'serena-agent==1.7.0' 'uv==0.10.9'
ENV PATH="/opt/serena/bin:$PATH"

# Configuration and project metadata live outside /source; the source tree is
# mounted read-only and must never grow a writable .serena directory.
COPY serena/serena_config.yml /root/.serena/serena_config.yml

WORKDIR /source
COPY --from=serena-tools /probe.py /opt/wcs/probe-serena.py
COPY serena/project.yml /var/lib/wcs/serena/project.yml

# Online warm-up: downloads pyright (uv) and the TypeScript language server
# (npm), indexes every non-ignored file with both servers and writes the
# symbol/cache state under /var/lib/wcs/serena. The symbols are real:
#   - create_personal_workspace_for_user (backend/app/services/workspace_service.py:31)
#   - useAutoUpdateCheck (frontend/src/hooks/use-auto-update-check.ts:21)
RUN --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source backend/app/services/workspace_service.py create_personal_workspace_for_user
RUN --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source frontend/src/hooks/use-auto-update-check.ts useAutoUpdateCheck

# Offline restart: no network is allowed, so both language servers must come
# from the caches baked above, and the same symbols must resolve again. The
# Python probe runs last so the receipt at /opt/wcs/serena-probe.json matches
# serena/probe.json, the symbol consumed by the shared test helper.
ENV UV_OFFLINE=1
RUN --network=none --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source frontend/src/hooks/use-auto-update-check.ts useAutoUpdateCheck
RUN --network=none --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source backend/app/services/workspace_service.py create_personal_workspace_for_user

EXPOSE 9121
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
