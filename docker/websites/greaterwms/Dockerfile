# syntax=docker/dockerfile:1
#
# GreaterWMS runtime image.
#
# Upstream is Django 4.1.2 + DRF + daphne (ASGI). The same process serves the
# committed Quasar SPA from templates/dist/spa and every business API route, so
# this image runs a single target service on internal port 80. The upstream
# front stage is a Quasar development server that is not part of the deployed
# shape and is not built here.
#
# The source snapshot (src/) already carries the adaptation changes on the
# website/greaterwms branch: greaterwms/wcs_settings.py (native Django
# PostgreSQL backend + fixed SECRET_KEY), the asgihandler telemetry removal and
# the website.test base URL. This Dockerfile only prepares the runtime and the
# WCS entrypoints; it never clones or fetches upstream sources.

FROM python:3.8.10-slim AS target

# python:3.8.10-slim is Debian buster, whose packages moved to
# archive.debian.org. curl is required by the compose healthcheck; psql by the
# shared PostgreSQL schema exporter; the compiler and libpq headers keep a
# psycopg2 source build possible when no matching wheel is available.
# tzdata keeps the TZ=Asia/Shanghai runtime setting effective for the naive
# timestamps produced with USE_TZ=False.
RUN printf 'deb http://archive.debian.org/debian buster main\ndeb http://archive.debian.org/debian-security buster/updates main\n' > /etc/apt/sources.list \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Check-Valid-Until=false update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        curl \
        libpq-dev \
        postgresql-client \
        tzdata \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=greaterwms.wcs_settings \
    TZ=Asia/Shanghai

WORKDIR /GreaterWMS

COPY src/requirements.txt ./
# psycopg2-binary is not in the upstream requirements, which target SQLite; the
# adaptation adds the native Django PostgreSQL driver explicitly.
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install -r requirements.txt 'psycopg2-binary==2.9.10'

COPY src/ ./

# Shared framework-independent export helpers (filter.py, schema.sh/schema.sql,
# native-openapi.py) plus this website's entrypoint/initializer/export scripts.
COPY --from=endpoint-tools / /opt/wcs/tools/
COPY scripts/ /opt/wcs/
COPY input/ /opt/wcs/input/
RUN chmod +x /opt/wcs/*.sh \
    && mkdir -p /var/lib/wcs-exports

EXPOSE 80
ENTRYPOINT ["/opt/wcs/entrypoint.sh"]
