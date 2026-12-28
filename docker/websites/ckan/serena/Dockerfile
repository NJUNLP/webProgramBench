# syntax=docker/dockerfile:1
#
# Independent analysis runtime for CKAN. The application image uses Python
# 3.10; Serena gets a current Python 3.12 because the language server does
# not need the application's runtime. Only Python is indexed: the frontend is
# vendored jQuery/HTMX/Bootstrap with SCSS, so there is no TypeScript source
# that needs a second language server.
#
# Node is present because Serena installs and runs pyright through npm.
# Two real probes run during the build: the first has network access so pyright
# can be downloaded and the source tree indexed; the second restarts the
# project with UV_OFFLINE=1 and --network=none and must answer the same symbol
# query. The shared probe writes the build receipt to /opt/wcs/serena-probe.json.

FROM node:24-bookworm-slim AS node
FROM ubuntu:24.04

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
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

# pyright is an npm package; Serena's Python language server installs it on
# first use. Keep npm out of the application image and only in this one.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

RUN python3.12 -m venv /opt/serena \
    && /opt/serena/bin/pip install --no-cache-dir \
        'serena-agent==1.7.0' \
        'uv==0.9.5'

ENV PATH=/opt/serena/bin:$PATH

# Configuration and caches live outside /source; the bind mount stays read-only.
COPY serena/serena_config.yml /root/.serena/serena_config.yml
WORKDIR /source
COPY --from=serena-tools /probe.py /opt/wcs/probe-serena.py
COPY serena/project.yml /var/lib/wcs/serena/project.yml

# Warm-up with network: install pyright, index the tree and query the real
# User model class.
RUN --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source ckan/model/user.py User

# Offline restart with the warmed cache and the same symbol query.
ENV UV_OFFLINE=1
RUN --network=none --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source ckan/model/user.py User

EXPOSE 9121
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
