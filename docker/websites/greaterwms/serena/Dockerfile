# syntax=docker/dockerfile:1
#
# Independent source-analysis image for GreaterWMS.
#
# The application runtime is python:3.8.10-slim (see ../Dockerfile) plus daphne;
# Serena 1.7.0 runs on its own modern interpreter, so this image carries Python
# 3.12 and the Node.js 24 toolchain copied from node:24-bookworm-slim. Analysis
# dependencies are never installed into the website image.
#
# Languages:
#   python     - the Django/DRF backend (utils/, userprofile/, asn/, dn/, ...).
#   typescript - the JavaScript sources of the committed Vue 2 SPA
#                (templates/src/**/*.js) and the mobile Quasar sources
#                (app/src/**/*.js). .vue single-file components are not part of
#                the TypeScript program, so component symbols are a documented
#                coverage gap. Cordova platform vendor files (app/src-cordova)
#                and the prebuilt SPA bundle (templates/dist) are ignored.
#
# Probe order: a network-enabled warm-up installs the language server, indexes
# the sources and saves the cache under /var/lib/wcs/serena; the same query is
# then repeated with --network=none, using only what the image layers contain.
#   python     -> utils/auth.py :: Authtication       (class)
#   JavaScript -> templates/src/boot/axios_request.js :: getBaseUrl (function)
# The JavaScript probe runs last so the last-query receipt kept at
# /opt/wcs/serena-probe.json corresponds to a non-Python symbol; the scenario
# check queries both languages over MCP anyway.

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

# Python: warm uv/pyright and the Python index with network access, then prove
# the same query resolves from the cached packages only.
RUN --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source utils/auth.py Authtication
ENV UV_OFFLINE=1
RUN --network=none --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source utils/auth.py Authtication

# JavaScript: warm the npm-installed TypeScript language server and the JS
# index with network access, then repeat the same query offline. This final run
# leaves the build receipt in /opt/wcs/serena-probe.json.
RUN --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source templates/src/boot/axios_request.js getBaseUrl
RUN --network=none --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source templates/src/boot/axios_request.js getBaseUrl

EXPOSE 9121
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
