# syntax=docker/dockerfile:1

# The analysis runtime is deliberately independent of the site runtime. The
# application runs PHP 8.4 behind nginx (serversideup/php); Serena only needs a
# modern Python, a Node runtime for the TypeScript language server, and the
# language servers themselves. Nothing from this image is added to the site
# image.
FROM node:24-bookworm-slim AS node
FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git python3.12 python3.12-venv build-essential unzip libncurses6 libsctp1 && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
RUN python3.12 -m venv /opt/serena && /opt/serena/bin/pip install --no-cache-dir 'serena-agent==1.7.0'
COPY serena/serena_config.yml /root/.serena/serena_config.yml
WORKDIR /source
COPY --from=serena-tools /probe.py /opt/wcs/probe-serena.py
COPY serena/project.yml /var/lib/wcs/serena/project.yml

# Warm-up with network: the first probe downloads the Intelephense and
# TypeScript language servers, indexes every non-ignored source file in
# /source, stores the symbol cache under /var/lib/wcs/serena (outside the
# source tree) and performs a real MCP find_symbol for the PHP symbol. Because
# the probe walks every source file, this pass also installs and warms the
# TypeScript language server used by the second pair of runs below.
RUN --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source app/Domains/Accounts/Models/User.php User

# Same PHP symbol with no network at all: proves the language server restarts
# and answers from the cache baked into the image.
RUN --network=none --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source app/Domains/Accounts/Models/User.php User

# Second language: the Vue 3 SPA is TypeScript. A real exported symbol from
# the API endpoint table, queried first online and then offline.
RUN --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source resources/scripts/api/endpoints.ts API
RUN --network=none --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source resources/scripts/api/endpoints.ts API

EXPOSE 9121
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
