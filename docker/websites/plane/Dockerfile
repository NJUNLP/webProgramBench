# syntax=docker/dockerfile:1

# ---------------------------------------------------------------------------
# Website entry proxy: Caddy on the internal container port 80.
# ---------------------------------------------------------------------------
FROM caddy:2.10.0-alpine AS target

RUN apk add --no-cache curl

COPY scripts/Caddyfile /etc/caddy/Caddyfile

EXPOSE 80

# ---------------------------------------------------------------------------
# Plane Django API/worker/beat/migrator image. Mirrors upstream
# src/apps/api/Dockerfile.api but builds from the site build context and adds
# the WCS entrypoints, export tooling and initial-resource inputs.
# ---------------------------------------------------------------------------
FROM python:3.12.10-alpine AS api

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    INSTANCE_CHANGELOG_URL=https://sites.plane.so/pages/691ef037bcfe416a902e48cb55f59891/

WORKDIR /code

# Runtime libraries. curl and postgresql-client are WCS requirements: health
# checks, export and database assertions run inside this image.
RUN apk update && apk upgrade && apk add --no-cache \
    libpq \
    libxslt \
    xmlsec \
    ca-certificates \
    openssl \
    libstdc++ \
    bash \
    curl \
    postgresql-client

COPY src/apps/api/requirements.txt ./
COPY src/apps/api/requirements ./requirements

RUN apk add --no-cache libffi-dev \
    && apk add --no-cache --virtual .build-deps \
        g++ \
        gcc \
        cargo \
        git \
        make \
        postgresql-dev \
        libc-dev \
        linux-headers \
    && pip install -r requirements.txt --compile --no-cache-dir \
    && apk del .build-deps \
    && rm -rf /var/cache/apk/*

COPY src/apps/api/manage.py manage.py
COPY src/apps/api/plane plane/
COPY src/apps/api/templates templates/
COPY src/apps/api/package.json package.json
COPY src/apps/api/bin ./bin/

RUN mkdir -p /code/plane/logs \
    && chmod +x ./bin/*

# WCS export tooling and adapter scripts (entrypoints, initialize.py and
# export.sh are maintained in scripts/; input/ holds the three initial JSON
# documents).
COPY --from=endpoint-tools / /opt/wcs/tools/
COPY scripts/ /opt/wcs/
COPY input/ /opt/wcs/input/
RUN find /opt/wcs -maxdepth 1 -name '*.sh' -exec chmod +x {} +
RUN find /opt/wcs/tools -maxdepth 1 -name '*.sh' -exec chmod +x {} +

EXPOSE 8000

ENTRYPOINT ["/opt/wcs/entrypoint-api.sh"]
