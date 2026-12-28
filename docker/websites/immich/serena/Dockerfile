# syntax=docker/dockerfile:1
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
RUN --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source server/src/services/auth.service.ts AuthService
RUN --network=none --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source server/src/services/auth.service.ts AuthService
RUN --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source machine-learning/immich_ml/config.py Settings
RUN --network=none --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source machine-learning/immich_ml/config.py Settings
RUN --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source web/src/lib/utils/auth.ts authenticate
RUN --network=none --mount=type=bind,source=src,target=/source /opt/serena/bin/python /opt/wcs/probe-serena.py /source web/src/lib/utils/auth.ts authenticate
EXPOSE 9121
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
