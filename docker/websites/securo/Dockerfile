# syntax=docker/dockerfile:1

# Securo runtime image set.
#
# Upstream ships two images (frontend serving nginx on 8080 and a backend on
# 8000). V3 keeps that split but renames the entry service to `target` and
# makes it listen on the internal port 80. The backend image is built from the
# same Dockerfile as stage `api` so the Celery worker/beat can reuse it.

FROM node:22-slim AS frontend

WORKDIR /app

# v0.16.4 is the imported upstream snapshot. Setting the version explicitly
# skips build/version.ts probing GitHub and the local Git checkout (the build
# context has no .git), which keeps the build deterministic and offline-safe.
ARG VITE_APP_VERSION=0.16.4
ENV VITE_APP_VERSION=$VITE_APP_VERSION

COPY src/frontend/package.json src/frontend/package-lock.json src/frontend/.npmrc ./
RUN npm ci

COPY src/frontend/ ./
# `npm run build` runs @typescript/native's tsc -b (type checking) and then
# vite build, matching the upstream lock file and preserving type checking.
RUN npm run build


FROM nginx:1.27-alpine AS target

RUN apk add --no-cache curl

COPY --from=frontend /app/dist /usr/share/nginx/html
COPY scripts/nginx.conf /etc/nginx/conf.d/default.conf

EXPOSE 80


FROM python:3.14-slim AS api

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# gcc/libpq-dev are needed when a dependency has no cp314 wheel; curl backs
# the health check and postgresql-client backs the native schema export
# (`psql` against the real database system catalogs).
# Retries keep the layer from failing on a transient proxy 502 while the
# build host reaches deb.debian.org through the configured proxy.
RUN apt-get -o Acquire::Retries=5 -o Acquire::http::Timeout=60 update \
    && apt-get -o Acquire::Retries=5 -o Acquire::http::Timeout=60 install -y --no-install-recommends \
        gcc \
        libpq-dev \
        curl \
        postgresql-client \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependencies come from uv.lock (the source of truth); uv exports the frozen
# lock and pip installs it with hash checking, exactly as upstream does.
COPY src/backend/pyproject.toml src/backend/uv.lock ./
RUN pip install --no-cache-dir uv==0.13.0 \
    && uv export --frozen --no-emit-project -o /tmp/requirements.txt \
    && pip install --no-cache-dir --require-hashes -r /tmp/requirements.txt \
    && pip uninstall -y uv \
    && rm /tmp/requirements.txt

COPY src/backend/ ./
# Dependencies are already installed, so --no-deps keeps this layer from
# re-resolving anything outside the lock.
RUN pip install --no-cache-dir --no-deps -e .

COPY --from=endpoint-tools / /opt/wcs/tools/
COPY scripts/ /opt/wcs/
COPY input/ /opt/wcs/input/
RUN chmod +x /opt/wcs/*.sh

EXPOSE 8000

ENTRYPOINT ["/opt/wcs/entrypoint.sh"]
