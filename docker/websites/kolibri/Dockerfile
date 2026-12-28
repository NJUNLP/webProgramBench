# syntax=docker/dockerfile:1

# Kolibri's wheel ships webpack build output, but the source snapshot only
# contains frontend sources. Build assets with the Node/pnpm versions declared
# in package.json before assembling the Python wheel.
FROM node:20.19.3-bookworm-slim AS node

# webpack_json.py enumerates plugins by importing the Kolibri plugin packages,
# and those imports pull in Django and the runtime dependencies. The asset
# stage therefore needs the same Python environment as the wheel build; use the
# Python base and copy Node in so both toolchains are available in one stage.
FROM python:3.12-slim-bookworm AS assets

# kolibri.utils.conf reads KOLIBRI_HOME at import time; point it at a
# throwaway directory for the build-time plugin enumeration.
ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0 \
    NODE_OPTIONS=--max-old-space-size=8192 \
    KOLIBRI_HOME=/tmp/kolibri-build-home

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/corepack/dist/corepack.js /usr/local/bin/corepack \
    && ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

# deasync and node-sass rebuild through node-gyp during pnpm install.
RUN apt-get update \
    && apt-get install -y --no-install-recommends make g++ \
    && rm -rf /var/lib/apt/lists/*

RUN corepack enable && corepack prepare pnpm@10.19.0 --activate

WORKDIR /build
COPY src/ ./

RUN python -m venv /venv \
    && /venv/bin/pip install --no-cache-dir --upgrade pip \
    && /venv/bin/pip install --no-cache-dir -r requirements.txt
ENV PATH=/venv/bin:$PATH

RUN pnpm install --frozen-lockfile \
    && pnpm run build \
    && pnpm run compress \
    && rm -rf kolibri/core/node_modules kolibri/plugins/*/node_modules

# Python build stage: install runtime dependencies into a venv and build the
# wheel from the same source tree plus the generated frontend assets.
FROM python:3.12-slim-bookworm AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN python -m venv /venv
ENV PATH=/venv/bin:$PATH

WORKDIR /build
COPY src/ /build/
COPY --from=assets /build/kolibri /build/kolibri

# The snapshot carries no git tag, so get_version() would report a dev version.
# Verify the release tuple and pin kolibri/VERSION explicitly.
RUN python -c "import kolibri; assert kolibri.VERSION == (0, 19, 5), kolibri.VERSION" \
    && printf '0.19.5\n' > kolibri/VERSION

RUN python -m pip install --no-cache-dir --upgrade pip setuptools wheel \
    && python -m pip install --no-cache-dir \
        -r requirements.txt \
        -r requirements/postgres.txt \
        cryptography==40.0.2 \
    && python setup.py bdist_wheel \
    && python -m pip install --no-cache-dir --no-deps dist/kolibri-*.whl

# Runtime image. Runs as root only to bind the internal port 80; no host port
# is published by the website compose fragment.
FROM python:3.12-slim-bookworm AS target

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KOLIBRI_HOME=/kolibri

# curl powers the compose healthcheck; psql is used by the export schema step.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl postgresql-client \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /venv /venv
ENV PATH=/venv/bin:$PATH

COPY --from=endpoint-tools / /opt/wcs/tools/
COPY scripts/ /opt/wcs/
COPY input/ /opt/wcs/input/
RUN chmod +x /opt/wcs/*.sh && mkdir -p /exports

WORKDIR /kolibri
EXPOSE 80 8081
ENTRYPOINT ["/opt/wcs/entrypoint.sh"]
CMD ["kolibri", "start", "--foreground"]
