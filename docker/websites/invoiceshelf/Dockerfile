# syntax=docker/dockerfile:1

# The Vue frontend is built on the build host's platform with the Node and
# pnpm versions pinned by package.json (`packageManager: pnpm@11.6.0`). Its
# output is copied into the runtime image last, so a stale host build can
# never win.
FROM --platform=$BUILDPLATFORM node:24-bookworm AS static_builder
ENV NODE_USE_ENV_PROXY=1 \
    COREPACK_ENABLE_DOWNLOAD_PROMPT=0 \
    CI=1
WORKDIR /var/www/html
COPY src/ ./
RUN corepack enable \
    && pnpm install --frozen-lockfile \
    && pnpm build

# v4.5.3 is pinned by digest on purpose. InvoiceShelf 3.0.0-alpha.10 registers
# its scheduler under the s6 "user" bundle (/etc/s6-overlay/s6-rc.d/user/
# contents.d); v5 renamed that bundle to user-bundles.d, so the scheduler
# service silently disappears. Do not float this tag.
FROM serversideup/php:8.4.27-fpm-nginx-alpine-v4.5.3@sha256:925259fd12545f17d9bae68dd51ca9d5d8c997efd2ea6a66830ca4a11e6afdf5 AS target

# Packages needed by the WCS export/verification path and by composer when a
# dist download has to fall back to a git source. The base image has no curl
# binary, git or psql.
USER root
RUN apk add --no-cache \
        bash \
        curl \
        git \
        postgresql-client \
        python3
RUN install-php-extensions \
        bcmath \
        curl \
        exif \
        gd \
        imagick \
        intl \
        mbstring \
        pgsql \
        redis \
        sqlite3 \
        xml \
        zip

# The experiment is served over plain HTTP only. The base image's security
# headers include HSTS, which advertises a TLS origin this deployment never
# serves; drop that one directive and keep the rest.
RUN sed -i '/Strict-Transport-Security/d' /etc/nginx/server-opts.d/security.conf \
    && ! grep -q Strict-Transport-Security /etc/nginx/server-opts.d/security.conf

# Match the official production image: php-fpm serves as www-data.
RUN echo "" >> /usr/local/etc/php-fpm.d/docker-php-serversideup-pool.conf \
    && echo "user = www-data" >> /usr/local/etc/php-fpm.d/docker-php-serversideup-pool.conf \
    && echo "group = www-data" >> /usr/local/etc/php-fpm.d/docker-php-serversideup-pool.conf

# The container runs as www-data, so the export bundle and its switch point
# must be created before dropping privileges. /exports is a stable symlink to
# /var/lib/wcs-exports/current: the export writes a complete batch beside it
# and renames the `current` symlink, which is the only atomic whole-bundle
# switch available to an unprivileged user (the parent of /exports is /).
RUN mkdir -p /var/lib/wcs-exports/initial \
    && chown -R www-data:www-data /var/lib/wcs-exports \
    && ln -sfn /var/lib/wcs-exports/initial /var/lib/wcs-exports/current \
    && ln -sfn /var/lib/wcs-exports/current /exports

ENV PHP_OPCACHE_ENABLE=1 \
    CONTAINERIZED=true

USER www-data
WORKDIR /var/www/html
COPY --chown=www-data:www-data src/ /var/www/html
COPY --from=static_builder --chown=www-data:www-data \
     /var/www/html/public/build /var/www/html/public/build

# storage/ and bootstrap/cache are excluded from the build context and
# recreated here, owned by www-data. This is what lets Docker seed the
# `storage` named volume with an owner the unprivileged process can write to;
# a root-owned mount point would make every upload and session write fail.
RUN mkdir -p \
        storage/app/public \
        storage/app/templates/pdf \
        storage/fonts \
        storage/framework/cache/data \
        storage/framework/sessions \
        storage/framework/views \
        storage/logs \
        bootstrap/cache \
        Modules \
    && ln -sfn /var/www/html/storage/app/public /var/www/html/public/storage

# GitHub serves invoiceshelf/modules as a dist zip; the optional build secret
# raises the unauthenticated API rate limit. The step still works without it.
RUN --mount=type=secret,id=composer_auth,mode=0444 \
    COMPOSER_AUTH="$(cat /run/secrets/composer_auth 2>/dev/null || true)" \
    composer install --prefer-dist --no-dev --optimize-autoloader \
        --no-interaction --no-progress

# Native image mechanisms only: the base entrypoint sources
# /etc/entrypoint.d/*.sh in version order and then execs /init, which starts
# s6 (nginx, php-fpm and the scheduler this overlay registers).
COPY --chmod=755 src/docker/production/inject.sh /inject.sh
COPY --chmod=755 src/docker/production/entrypoint.d/ /etc/entrypoint.d/
# 99-wcs-install.sh merges into the same directory, so it runs after the
# upstream 00-setup.sh and 50-laravel-automations.sh and before exec /init.
COPY --chmod=755 scripts/entrypoint.d/ /etc/entrypoint.d/
COPY --chmod=755 src/docker/production/s6-overlay/ /etc/s6-overlay/

COPY --chmod=755 scripts/ /opt/wcs/
COPY input/ /opt/wcs/input/
COPY --from=endpoint-tools / /opt/wcs/tools/

EXPOSE 80
