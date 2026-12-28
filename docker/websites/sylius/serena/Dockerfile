# syntax=docker/dockerfile:1
#
# Independent source-analysis image for the Sylius v2.3.1 snapshot.
#
# The website runtime is PHP 8.3 + nginx + php-fpm (see ../Dockerfile); this image
# deliberately does not install PHP or any Symfony runtime. Serena 1.7.0 runs on
# Python 3.12 and serves two languages:
#   * PHP symbols through Serena's default Intelephense (installed via npm; no PHP
#     binary is required by the language server);
#   * TypeScript/JavaScript symbols through Serena's typescript-language-server on
#     Node 24. The snapshot has no .ts/.tsx files and 35 .js asset files under
#     src/, so the source branch carries an analysis-only src/jsconfig.json with
#     allowJs=true. jsconfig.json is ignored by webpack/encore and never affects
#     the runtime build.
#
# Each language gets two real find_symbol probes of a symbol that exists in this
# snapshot: first with network access (downloads the LSP packages, indexes the
# sources and persists the cache under /var/lib/wcs/serena), then with
# --network=none after restarting the server from the image layers. Per-language
# receipts are kept at /opt/wcs/serena-probe-{php,ts}.json; the shared probe
# script's rolling receipt remains /opt/wcs/serena-probe.json.
#
# Coverage is the whole snapshot (4949 PHP files and the JS assets). Dependencies,
# build output and runtime state are never present in the snapshot; ignored_paths
# in project.yml only guards against local leftovers and is not used to drop
# source files from the /source analysis mount.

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

ENV PATH="/opt/serena/bin:${PATH}"

# Global Serena configuration: the three text/read tools are excluded through the
# native excluded_tools setting and never appear in MCP tools/list. Project
# configuration and every writable cache live outside /source.
COPY serena/serena_config.yml /root/.serena/serena_config.yml

WORKDIR /source
COPY --from=serena-tools /probe.py /opt/wcs/probe-serena.py
COPY serena/project.yml /var/lib/wcs/serena/project.yml

# PHP: warm Intelephense (downloaded via npm on the first network-enabled run),
# index all PHP sources and persist the symbol cache, then prove the same symbol
# resolves offline.
RUN --mount=type=bind,source=src,target=/source,readonly=true \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        src/Sylius/Component/Core/Model/Customer.php Customer \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-php-warm.json
RUN --network=none --mount=type=bind,source=src,target=/source,readonly=true \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        src/Sylius/Component/Core/Model/Customer.php Customer \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-php.json

# TypeScript/JavaScript: warm typescript-language-server and the JS project index
# from src/jsconfig.json (allowJs=true), then repeat the same query offline.
RUN --mount=type=bind,source=src,target=/source,readonly=true \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        src/Sylius/Bundle/AdminBundle/Resources/assets/scripts/bulk-delete.js syliusBulkDelete \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-ts-warm.json
RUN --network=none --mount=type=bind,source=src,target=/source,readonly=true \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source \
        src/Sylius/Bundle/AdminBundle/Resources/assets/scripts/bulk-delete.js syliusBulkDelete \
    && cp /opt/wcs/serena-probe.json /opt/wcs/serena-probe-ts.json

EXPOSE 9121
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
