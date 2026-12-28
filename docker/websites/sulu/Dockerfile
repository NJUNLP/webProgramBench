# syntax=docker/dockerfile:1
#
# Sulu is a PHP/Symfony CMS. This image runs the test application that ships
# with the sulu/sulu core snapshot (public/index.php + tests/Kernel.php +
# config/ + templates/), so App\Kernel, symfony/runtime, scheb/2fa-* and the
# Loupe search adapter are installed from autoload-dev / require-dev.
ARG NODE_VERSION=24

FROM node:${NODE_VERSION}-bookworm-slim AS node

FROM php:8.3-cli-bookworm AS target

ENV COMPOSER_ALLOW_SUPERUSER=1 \
    COMPOSER_NO_INTERACTION=1 \
    COMPOSER_MEMORY_LIMIT=-1 \
    COMPOSER_ROOT_VERSION=3.x-dev \
    APP_ENV=prod \
    APP_DEBUG=0

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        $PHPIZE_DEPS \
        ca-certificates \
        curl \
        git \
        unzip \
        python3 \
        postgresql-client \
        libstdc++6 \
        libfreetype6-dev \
        libjpeg62-turbo-dev \
        libpng-dev \
        libwebp-dev \
        libicu-dev \
        libonig-dev \
        libxml2-dev \
        libzip-dev \
        libpq-dev \
    && docker-php-ext-configure gd --with-freetype --with-jpeg --with-webp \
    && docker-php-ext-install -j"$(nproc)" \
        bcmath \
        exif \
        gd \
        intl \
        mbstring \
        opcache \
        pdo_pgsql \
        pgsql \
        sysvsem \
        zip \
    && rm -rf /var/lib/apt/lists/*

RUN { \
        echo 'memory_limit=512M'; \
        echo 'upload_max_filesize=64M'; \
        echo 'post_max_size=64M'; \
        echo 'max_execution_time=120'; \
        echo 'opcache.enable_cli=1'; \
        echo 'opcache.memory_consumption=256'; \
    } > "$PHP_INI_DIR/conf.d/zz-sulu.ini"

COPY --from=composer:2 /usr/bin/composer /usr/local/bin/composer

WORKDIR /app

# composer.lock is committed on website/sulu (generated from this snapshot on
# PHP 8.3); `composer install` installs the exact resolved versions. Dev
# dependencies are mandatory (App\Kernel, symfony/runtime, scheb/2fa-*,
# cmsig/seal-loupe-adapter). rokka/imagine-vips is an optional media adapter
# that needs PHP's vips or ffi extension; neither is installed because SuluMediaExtension falls back to its GD adapter (the image
# builds gd). Ignore only those two platform requirements instead of dropping
# the dev dependency (the vips classes are autoloaded only when both the
# extension and ffi.enable=1 are present).
COPY src/ ./
RUN composer install --no-progress --prefer-dist --no-interaction \
        --ignore-platform-req=ext-vips \
        --ignore-platform-req=ext-ffi \
    && composer clear-cache

# Admin SPA assets are not part of the snapshot and there is no release tag,
# so the administration build is produced here with npm/webpack. The webpack
# config imports fos-jsrouting from vendor/, therefore Composer must run first.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && npm install --no-audit --no-fund \
    && NODE_OPTIONS=--max-old-space-size=4096 npm run build \
    && npm cache clean --force \
    && rm -rf node_modules /root/.npm /usr/local/lib/node_modules /usr/local/bin/node /usr/local/bin/npm /usr/local/bin/npx

RUN mkdir -p var/cache var/log var/share var/indexes var/uploads public/uploads/media

COPY --from=endpoint-tools / /opt/wcs/tools/
COPY scripts/ /opt/wcs/
COPY input/ /opt/wcs/input/
RUN chmod +x /opt/wcs/*.sh

EXPOSE 80

ENTRYPOINT ["/opt/wcs/entrypoint.sh"]
CMD ["php", "-S", "0.0.0.0:80", "-t", "public", "config/router.php"]
