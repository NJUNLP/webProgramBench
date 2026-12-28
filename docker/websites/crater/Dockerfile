# syntax=docker/dockerfile:1
# Crater 6.0.6: Vue 3 SPA assets + Laravel 8 / PHP 7.4 application.
#
# Stage map:
#   phpdeps -> PHP runtime, extensions and composer dependencies (shared)
#   assets  -> rebuilt public/build (yarn.lock); rendered on top of phpdeps so
#              laravel-vite can read config/vite.php through artisan
#   api     -> php-fpm runtime: migrations, initialization, exports, mail
#   target  -> nginx entry point on port 80, proxies PHP to api:9000

FROM php:7.4-fpm-bullseye AS phpdeps
ENV COMPOSER_ALLOW_SUPERUSER=1 \
    COMPOSER_NO_INTERACTION=1

# bullseye is archived: point apt at the official Debian archive over HTTPS and
# keep signature verification while tolerating the archived Release date.
RUN set -eux; \
    sed -i \
        -e 's|deb.debian.org/debian|archive.debian.org/debian|g' \
        -e 's|security.debian.org/debian-security|archive.debian.org/debian-security|g' \
        -e 's|http://archive.debian.org|https://archive.debian.org|g' \
        /etc/apt/sources.list; \
    sed -i '/bullseye-updates/d' /etc/apt/sources.list; \
    printf 'Acquire::Check-Valid-Until "false";\n' > /etc/apt/apt.conf.d/99archive; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
        libfreetype6-dev \
        libjpeg62-turbo-dev \
        libmagickwand-dev \
        libonig-dev \
        libpng-dev \
        libpq-dev \
        libxml2-dev \
        libzip-dev \
        poppler-utils \
        postgresql-client \
        python3 \
        unzip \
        zip; \
    docker-php-ext-configure gd --with-freetype --with-jpeg; \
    docker-php-ext-install -j"$(nproc)" \
        bcmath \
        exif \
        gd \
        mbstring \
        pcntl \
        pdo_mysql \
        pdo_pgsql \
        zip; \
    pear config-set http_proxy "${HTTP_PROXY:-${http_proxy:-}}" >/dev/null; \
    pecl install imagick-3.7.0; \
    pear config-set http_proxy "" >/dev/null; \
    docker-php-ext-enable imagick; \
    rm -rf /var/lib/apt/lists/* /tmp/pear

COPY --from=composer:2.2.30 /usr/bin/composer /usr/bin/composer
COPY src/docker-compose/php/uploads.ini /usr/local/etc/php/conf.d/zz-crater-uploads.ini

WORKDIR /var/www
COPY src/ ./

RUN mkdir -p \
        storage/app/public \
        storage/framework/cache/data \
        storage/framework/sessions \
        storage/framework/views \
        storage/logs \
        bootstrap/cache \
    && chown -R www-data:www-data storage bootstrap/cache

# config/app.php registers the ide-helper provider unconditionally, so the
# documented upstream install (composer.lock, dev dependencies included) is
# required; a --no-dev install leaves the application unable to boot.
RUN composer install --prefer-dist --no-interaction --no-progress --optimize-autoloader \
    && chown -R www-data:www-data storage bootstrap/cache

FROM phpdeps AS assets
# laravel-vite derives entrypoints, aliases and the /build base URL by running
# `php artisan vite:config`; it must run in the application tree. A Node-only
# stage cannot execute that command and builds with an empty rollup input.
COPY --from=node:16-bullseye /usr/local/bin/node /usr/local/bin/node
COPY --from=node:16-bullseye /usr/local/lib/node_modules /usr/local/lib/node_modules
COPY --from=node:16-bullseye /opt/yarn-v1.22.19 /opt/yarn-v1.22.19
# COPY dereferences the image's /usr/local/bin/yarn symlink into a stub whose
# relative lookup then fails; recreate the links explicitly instead.
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && ln -sf /opt/yarn-v1.22.19/bin/yarn /usr/local/bin/yarn \
    && ln -sf /opt/yarn-v1.22.19/bin/yarnpkg /usr/local/bin/yarnpkg

WORKDIR /var/www
RUN yarn install --frozen-lockfile --network-timeout 600000 \
    && yarn build

FROM phpdeps AS api
COPY --from=assets /var/www/public/build ./public/build
COPY --from=endpoint-tools / /opt/wcs/tools/
COPY scripts/ /opt/wcs/
COPY input/ /opt/wcs/input/
RUN chmod +x /opt/wcs/*.sh

EXPOSE 9000
ENTRYPOINT ["/opt/wcs/entrypoint.sh"]
CMD ["php-fpm", "-F"]

FROM nginx:1.27-alpine AS target
RUN apk add --no-cache curl
COPY scripts/nginx.conf /etc/nginx/conf.d/default.conf
COPY src/public /var/www/public
COPY --from=assets /var/www/public/build /var/www/public/build
EXPOSE 80
