# syntax=docker/dockerfile:1
#
# Independent analysis image for TaskView Community 1.56.0.
#
# The application runtime is node:24.12.0-alpine (see ../Dockerfile); this image
# uses Ubuntu 24.04 + Python 3.12 with the Node.js 24 toolchain copied in, because
# Serena's TypeScript language server is started through npm. Analysis tooling is
# never installed into the website images.
#
# The repository contains one pnpm workspace with two TypeScript projects
# (api/ and web/). Both are covered by build-time find_symbol probes: the API is
# plain .ts, and web/src is TypeScript with Vue SFCs. Vue SFC contents are not
# part of the TypeScript program, so .vue component symbols are not indexed; the
# probes therefore use .ts symbols from each project.
#
# Probe order: network-enabled warm-up first (installs the language server,
# indexes sources and saves the cache under /var/lib/wcs/serena), then the same
# query with --network=none. The API probe runs last so the build receipt in
# /opt/wcs/serena-probe.json matches serena/probe.json used by runtime tests.

FROM node:24-bookworm-slim AS node
FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git python3.12 python3.12-venv build-essential unzip libncurses6 libsctp1 && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
RUN python3.12 -m venv /opt/serena && /opt/serena/bin/pip install --no-cache-dir 'serena-agent==1.7.0' 'uv==0.10.9'
ENV PATH="/opt/serena/bin:$PATH"
COPY serena/serena_config.yml /root/.serena/serena_config.yml
WORKDIR /source
COPY --from=serena-tools /probe.py /opt/wcs/probe-serena.py
COPY serena/project.yml /var/lib/wcs/serena/project.yml
RUN --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source web/src/composables/useTaskViewMainUrl.ts useTaskViewMainUrl
RUN --network=none --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source web/src/composables/useTaskViewMainUrl.ts useTaskViewMainUrl
RUN --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source api/src/tv-modules/auth/AuthController.ts AuthController
RUN --network=none --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source api/src/tv-modules/auth/AuthController.ts AuthController
EXPOSE 9121
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
