# syntax=docker/dockerfile:1
# Sylius v2.3.1 runtime image: nginx + php-fpm supervised in a single target
# container listening on the internal port 80. PostgreSQL is the only business
# database; the database itself runs as a native postgres service in compose.yaml.
ARG PHP_VERSION=8.3
ARG NODE_VERSION=24

FROM composer:2 AS composer

FROM php:${PHP_VERSION}-fpm-bookworm AS php-base

ENV COMPOSER_ALLOW_SUPERUSER=1 \
    COMPOSER_HOME=/tmp/composer \
    COMPOSER_MEMORY_LIMIT=-1 \
    COMPOSER_NO_INTERACTION=1 \
    PATH=/usr/local/bin:${PATH}

# Runtime extensions required by src/composer.json plus the tooling that the
# entrypoint and the export service need. postgresql-client-16 comes from the
# official PGDG repository so pg_dump matches the PostgreSQL 16 server (the
# Debian bookworm default client is 15 and refuses a 16 server). python3 runs
# the export publisher.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
        gnupg \
        nginx \
        python3 \
        supervisor \
        unzip \
        libfreetype6-dev \
        libicu-dev \
        libjpeg62-turbo-dev \
        libpng-dev \
        libpq-dev \
        libwebp-dev \
        libzip-dev \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
        -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
    && printf '%s\n' \
        'deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main' \
        > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client-16 \
    && docker-php-ext-configure gd --with-freetype --with-jpeg --with-webp \
    && docker-php-ext-install -j"$(nproc)" exif gd intl opcache pdo_pgsql zip \
    && rm -rf /var/lib/apt/lists/*

COPY --from=composer /usr/bin/composer /usr/local/bin/composer

# Production PHP settings (upstream .bunnyshell/docker/php/prod values).
RUN printf '%s\n' \
        'memory_limit=1G' \
        'post_max_size=6M' \
        'upload_max_filesize=5M' \
        'realpath_cache_size=4096K' \
        'realpath_cache_ttl=600' \
        'date.timezone=UTC' \
        > /usr/local/etc/php/conf.d/zz-wcs.ini \
    && printf '%s\n' \
        '[opcache]' \
        'opcache.enable=1' \
        'opcache.enable_cli=1' \
        'opcache.memory_consumption=256' \
        'opcache.max_accelerated_files=20000' \
        'opcache.validate_timestamps=0' \
        'opcache.interned_strings_buffer=16' \
        > /usr/local/etc/php/conf.d/zz-wcs-opcache.ini

# php-fpm stays on loopback only; nginx (same container) is the single entry.
RUN printf '%s\n' \
        '[www]' \
        'listen = 127.0.0.1:9000' \
        'clear_env = no' \
        > /usr/local/etc/php-fpm.d/zz-wcs.conf

# nginx serves /app/public and forwards the front controller to php-fpm, keeping
# the upstream try_files/fastcgi semantics and the 6m upload limit.
RUN rm -f /etc/nginx/sites-enabled/default \
    && printf '%s\n' \
        'server {' \
        '    listen 80 default_server;' \
        '    server_name _;' \
        '' \
        '    root /app/public;' \
        '    index index.php;' \
        '' \
        '    client_max_body_size 6m;' \
        '' \
        '    location / {' \
        '        try_files $uri /index.php$is_args$args;' \
        '    }' \
        '' \
        '    location ~ ^/index\.php(/|$) {' \
        '        fastcgi_pass 127.0.0.1:9000;' \
        '        fastcgi_split_path_info ^(.+\.php)(/.*)$;' \
        '        include fastcgi_params;' \
        '        fastcgi_param SCRIPT_FILENAME $realpath_root$fastcgi_script_name;' \
        '        fastcgi_param DOCUMENT_ROOT $realpath_root;' \
        '        internal;' \
        '    }' \
        '' \
        '    location ~ \.php$ {' \
        '        return 404;' \
        '    }' \
        '}' \
        > /etc/nginx/conf.d/wcs.conf \
    && ln -sf /dev/stdout /var/log/nginx/access.log \
    && ln -sf /dev/stderr /var/log/nginx/error.log

# supervisor is the native long-running process started by the entrypoint.
RUN printf '%s\n' \
        '[supervisord]' \
        'nodaemon=true' \
        'user=root' \
        'logfile=/dev/null' \
        'logfile_maxbytes=0' \
        'pidfile=/run/supervisord.pid' \
        '' \
        '[program:php-fpm]' \
        'command=/usr/local/sbin/php-fpm --nodaemonize' \
        'priority=10' \
        'autostart=true' \
        'autorestart=true' \
        'stdout_logfile=/dev/stdout' \
        'stdout_logfile_maxbytes=0' \
        'stderr_logfile=/dev/stderr' \
        'stderr_logfile_maxbytes=0' \
        '' \
        '[program:nginx]' \
        'command=/usr/sbin/nginx -g "daemon off;"' \
        'priority=20' \
        'autostart=true' \
        'autorestart=true' \
        'stdout_logfile=/dev/stdout' \
        'stdout_logfile_maxbytes=0' \
        'stderr_logfile=/dev/stderr' \
        'stderr_logfile_maxbytes=0' \
        > /etc/supervisor/conf.d/wcs.conf \
    && mkdir -p /run/php /var/log/nginx /exports

# ---------------------------------------------------------------------------
# PHP dependencies (production only). composer.lock is committed by the source
# adaptation so rebuilds resolve exactly the same versions.
# ---------------------------------------------------------------------------
FROM php-base AS vendor
WORKDIR /app
COPY src/composer.json src/composer.lock src/symfony.lock ./
RUN composer install \
        --no-dev \
        --no-scripts \
        --no-autoloader \
        --prefer-dist \
        --no-interaction \
        --no-progress

# ---------------------------------------------------------------------------
# Frontend assets. node 24 matches package.json engines
# ("^22.13.0 || >=24.0"); admin/shop webpack configs resolve their assets from
# the file: dependencies below.
# ---------------------------------------------------------------------------
FROM node:${NODE_VERSION}-bookworm AS assets
ENV NPM_CONFIG_UPDATE_NOTIFIER=false \
    NPM_CONFIG_FUND=false
WORKDIR /app
COPY src/package.json src/package-lock.json ./
COPY src/webpack.config.js ./
COPY src/src/Sylius/Bundle/AdminBundle/Resources ./src/Sylius/Bundle/AdminBundle/Resources
COPY src/src/Sylius/Bundle/ShopBundle/Resources ./src/Sylius/Bundle/ShopBundle/Resources
COPY --from=vendor /app/vendor/symfony/ux-autocomplete/assets ./vendor/symfony/ux-autocomplete/assets
COPY --from=vendor /app/vendor/symfony/ux-live-component/assets ./vendor/symfony/ux-live-component/assets
RUN npm ci --no-audit --no-fund \
    && npm run build:prod \
    && mkdir -p public/build/app/admin public/build/app/shop \
    && printf '%s\n' '{"entrypoints":{},"files":{}}' > public/build/app/admin/manifest.json \
    && printf '%s\n' '{"entrypoints":{},"files":{}}' > public/build/app/shop/manifest.json \
    && rm -rf node_modules

# ---------------------------------------------------------------------------
# Final website image.
# ---------------------------------------------------------------------------
FROM php-base AS target
WORKDIR /app

COPY --from=vendor /app/vendor ./vendor
COPY src/ ./
COPY --from=assets /app/public/build ./public/build

RUN composer dump-autoload --no-dev --classmap-authoritative --no-scripts \
    && mkdir -p var/cache var/log var/sessions public/media public/bundles config/jwt config/encryption \
    && chown -R www-data:www-data var public/media config/jwt config/encryption

# Runtime configuration overrides (telemetry/hub/iconify/mail sender), the
# idempotent initializer, the export entrypoint and the initial input files.
COPY config/packages/zz_wcs.yaml /app/config/packages/zz_wcs.yaml
COPY scripts/ /opt/wcs/
COPY input/ /opt/wcs/input/
# Shared, framework-independent endpoint filtering and PostgreSQL catalog
# exporter (docker/shared/endpoint-tools; not copied into website sources).
COPY --from=endpoint-tools / /opt/wcs/tools/
RUN chmod +x /opt/wcs/*.sh

EXPOSE 80
ENTRYPOINT ["/opt/wcs/entrypoint.sh"]
CMD ["/usr/bin/supervisord", "-n", "-c", "/etc/supervisor/supervisord.conf"]
