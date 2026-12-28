# syntax=docker/dockerfile:1
# Analysis runtime, independent of the application runtime: the website runs
# Python 3.12 with Node 20, while this image uses Ubuntu 24.04's Python 3.12
# and Node 24 for the two language servers. The site's own runtime (venv,
# pnpm workspace) is never installed or loaded here.
FROM node:24-bookworm-slim AS node
FROM ubuntu:24.04

RUN apt-get update && apt-get install -y --no-install-recommends \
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

# Node and npm are prerequisites for both language servers: pyright and
# typescript-language-server are installed as npm packages on first use.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

RUN python3.12 -m venv /opt/serena \
    && /opt/serena/bin/pip install --no-cache-dir 'serena-agent==1.7.0'
RUN /opt/serena/bin/pip install --no-cache-dir 'uv==0.9.5'
ENV PATH=/opt/serena/bin:$PATH

# Serena configuration lives outside the source tree. The project index and
# language-server caches are written under /var/lib/wcs/serena at build time
# and backed by the serena-state volume at runtime.
COPY serena/serena_config.yml /root/.serena/serena_config.yml

WORKDIR /source
COPY --from=serena-tools /probe.py /opt/wcs/probe-serena.py
COPY serena/project.yml /var/lib/wcs/serena/project.yml

# Warm both language services over the real source snapshot with the network
# available. The Python probe resolves FacilityUser in kolibri/core/auth/models.py;
# the JavaScript probe resolves the default-exported useDevices composable,
# proving the TypeScript service indexes this project's JS/Vue code as well.
RUN --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source kolibri/core/auth/models.py FacilityUser
RUN --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source kolibri/plugins/learn/frontend/composables/useDevices.js useDevices

# Freeze the warm uv/pyright state, then repeat both queries with no network:
# the language server packages and index caches must already be in the image.
ENV UV_OFFLINE=1
RUN --network=none --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source kolibri/core/auth/models.py FacilityUser
RUN --network=none --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source kolibri/plugins/learn/frontend/composables/useDevices.js useDevices

EXPOSE 9121
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
