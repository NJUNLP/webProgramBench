# syntax=docker/dockerfile:1
#
# CKAN 2.11.5 runtime image. The source snapshot is copied from ./src (the
# website/ckan branch); nothing is cloned or fetched from the network.
#
# The container runs the application as the unprivileged "ckan" user and
# listens on port 80 with uWSGI directly (the original deployment's nginx layer
# is removed). The compose file grants the port through
# net.ipv4.ip_unprivileged_port_start=0; hosts that cannot set that sysctl
# need the nginx-front fallback described in docs/wcs-docker/websites/ckan.md.
#
# scripts/ and input/ are provided by the initialization/export stage of the
# adaptation; this Dockerfile only defines the runtime image.

FROM python:3.10.20-slim-bookworm AS target

ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY
ARG http_proxy
ARG https_proxy
ARG no_proxy

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    APP_DIR=/srv/app \
    CKAN_INI=/srv/app/ckan.ini \
    CKAN_STORAGE_PATH=/var/lib/ckan \
    UWSGI_HARAKIRI=50 \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8

# python-magic needs libmagic1 (CKAN upload MIME detection); psycopg2 and uwsgi
# are compiled from the pinned requirements, hence the build toolchain.
# curl is required by the compose healthcheck and the WCS tooling.
RUN sed -i 's#http://deb.debian.org#https://deb.debian.org#g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        curl \
        libmagic1 \
        libpq-dev \
        libpcre3-dev \
        libxml2-dev \
        libxslt1-dev \
        postgresql-client \
        zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/app

# .dockerignore excludes VCS metadata and local build artifacts from this
# context; templates and static assets must stay in.
COPY src/ /srv/app/src/ckan/
COPY src/wsgi.py /srv/app/wsgi.py

# requirements.txt is the authoritative dependency lock. uWSGI is not part of
# it, so it is installed explicitly with the version verified for this source.
#
# Configuration that has no core environment-variable mapping is written into
# the ini here (ckanext-envvars is deliberately not installed):
#   ckan.plugins                      - same set as the original deployment
#   ckan.uploads_enabled              - resource/profile uploads in the UI
#   ckan.gravatar_default=disabled    - no third-party avatar requests
#   ckan.datapusher.callback_url_base - DataPusher must call back over the
#                                       private network as http://target:80;
#                                       ckan.site_url is the public browser URL
#   ckan.datapusher.api_token         - build-time placeholder only. The
#                                       DatapusherPlugin.configure() raises
#                                       when this key is empty, and every
#                                       `ckan` CLI command (including
#                                       `ckan db upgrade`) loads the app, so
#                                       the key must exist before the database
#                                       is even initialized. scripts/
#                                       initialize.py creates a real token
#                                       once through the native API-token
#                                       actions, caches it on the storage
#                                       volume and writes it back on later
#                                       starts, so the placeholder
#                                       authenticates nothing.
RUN pip install --no-cache-dir -U "pip==26.1" "setuptools==81.0.0" \
    && pip install --no-cache-dir "uwsgi==2.0.31" \
    && cd /srv/app/src/ckan \
    && pip install --no-cache-dir --no-build-isolation -e . \
    && pip install --no-cache-dir --no-binary markdown -r requirements.txt \
    && ckan generate config /srv/app/ckan.ini \
    && ckan config-tool /srv/app/ckan.ini \
        "ckan.plugins = image_view text_view datatables_view datastore datapusher" \
        "ckan.uploads_enabled = true" \
        "ckan.gravatar_default = disabled" \
        "ckan.datapusher.callback_url_base = http://target:80" \
        "ckan.datapusher.api_token = xxx"

# /exports is a symlink into a directory the unprivileged ckan user owns: the
# export script stages a complete batch there and switches the symlink only
# after validation (see scripts/export.sh).
RUN groupadd --gid 502 ckan-sys \
    && useradd --uid 503 --gid ckan-sys --home-dir /srv/app \
        --shell /usr/sbin/nologin ckan \
    && mkdir -p /var/lib/ckan/storage /var/lib/wcs-exports \
    && chown -R ckan:ckan-sys /srv/app /var/lib/ckan /var/lib/wcs-exports \
    && ln -s /var/lib/wcs-exports/current /exports

COPY --from=endpoint-tools / /opt/wcs/tools/
COPY scripts/ /opt/wcs/
COPY input/ /opt/wcs/input/
RUN chmod 755 /opt/wcs/*.sh

USER ckan

EXPOSE 80

ENTRYPOINT ["/opt/wcs/entrypoint.sh"]
