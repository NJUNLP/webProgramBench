# syntax=docker/dockerfile:1
# Independent TypeScript analysis image for Ghostfolio 3.91.0.
#
# The application runs on Node 22; the analysis runtime deliberately uses
# Node 24 because it only hosts Serena and the TypeScript language server and
# never loads the application. Serena provisions the pinned TypeScript
# language server (5.1.3) and TypeScript (5.9.3) into its own state directory
# during the networked warm-up probe below.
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

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
  && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

RUN python3.12 -m venv /opt/serena \
  && /opt/serena/bin/pip install --no-cache-dir 'serena-agent==1.7.0'
ENV PATH="/opt/serena/bin:$PATH"

COPY serena/serena_config.yml /root/.serena/serena_config.yml
WORKDIR /source
COPY --from=serena-tools /probe.py /opt/wcs/probe-serena.py
COPY serena/project.yml /var/lib/wcs/serena/project.yml

# Warm-up: with network access the probe installs the pinned TypeScript
# language server, indexes the source and saves the symbol caches. The
# following --network=none run restarts the language server and queries the
# same real symbol from the cached state. Client probe first so that the
# final build receipt (/opt/wcs/serena-probe.json) records the API symbol used
# by the scenario tests (serena/probe.json).
RUN --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source apps/client/src/app/components/header/header.component.ts GfHeaderComponent
RUN --network=none --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source apps/client/src/app/components/header/header.component.ts GfHeaderComponent
RUN --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source apps/api/src/app/user/user.service.ts UserService
RUN --network=none --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source apps/api/src/app/user/user.service.ts UserService

EXPOSE 9121
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
