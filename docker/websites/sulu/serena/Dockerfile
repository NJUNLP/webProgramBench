# syntax=docker/dockerfile:1
#
# Sulu is a PHP/Symfony CMS whose administration is a Flow-annotated
# React/MobX single-page app. Source analysis therefore needs two language
# servers: Intelephense for the PHP/Symfony backend and the TypeScript
# language server for the administration JavaScript. The analysis runtime is
# independent of the web image: it does not carry the PHP application stack
# (no vendor/, no php-cli), only Node for the TypeScript server and a Python
# virtualenv running Serena 1.7.0.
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
    && rm -rf /var/lib/apt/lists/*

# Node is required by the TypeScript language server that Serena installs.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

RUN python3.12 -m venv /opt/serena \
    && /opt/serena/bin/pip install --no-cache-dir 'serena-agent==1.7.0'

# Serena user configuration lives outside /source. It disables the text
# search and memory tools through the native excluded_tools option; text
# search belongs to grep in Ground.
COPY serena/serena_config.yml /root/.serena/serena_config.yml

WORKDIR /source

COPY --from=serena-tools /probe.py /opt/wcs/probe-serena.py
COPY serena/project.yml /var/lib/wcs/serena/project.yml

# Online warm-up: download Intelephense and the TypeScript language server,
# index the complete source tree and persist the language server caches under
# /var/lib/wcs/serena. Then restart with the network disabled and resolve the
# same real symbol again, proving the warmed cache is self-sufficient. The
# probes cover both declared languages; the last receipt in
# /opt/wcs/serena-probe.json describes the final (JavaScript, offline) query.
RUN --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source src/Sulu/Bundle/SecurityBundle/Entity/User.php User
RUN --network=none --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source src/Sulu/Bundle/SecurityBundle/Entity/User.php User
RUN --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source src/Sulu/Bundle/AdminBundle/Resources/js/containers/Login/Login.js Login
RUN --network=none --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source src/Sulu/Bundle/AdminBundle/Resources/js/containers/Login/Login.js Login

EXPOSE 9121

CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
