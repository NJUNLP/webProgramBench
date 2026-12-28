FROM php:8.3-apache-bookworm AS target

ENV APACHE_DOCUMENT_ROOT=/var/www/html/public
ENV TZ=UTC

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl \
        procps \
        python3 \
        postgresql-client \
        libpq-dev \
        libfreetype6-dev \
        libjpeg62-turbo-dev \
        libpng-dev \
        libonig-dev \
        libzip-dev \
        libicu-dev \
        libxml2-dev \
    && rm -rf /var/lib/apt/lists/*

RUN docker-php-ext-configure gd --with-freetype --with-jpeg \
    && docker-php-ext-install -j"$(nproc)" \
        pdo_pgsql \
        mbstring \
        gd \
        zip \
        intl \
        exif \
        pcntl \
        bcmath

RUN a2enmod rewrite \
    && sed -ri -e 's!/var/www/html!${APACHE_DOCUMENT_ROOT}!g' /etc/apache2/sites-available/*.conf \
    && sed -ri -e 's!/var/www/!${APACHE_DOCUMENT_ROOT}!g' /etc/apache2/apache2.conf /etc/apache2/conf-available/*.conf \
    && sed -ri -e 's/AllowOverride None/AllowOverride All/g' /etc/apache2/apache2.conf

WORKDIR /var/www/html

# The upstream repository ships its composer vendor directory, so the running
# image does not need composer or network access during the build.
COPY src/ .

RUN mkdir -p \
        storage/app/public/js \
        storage/framework/cache/data \
        storage/framework/sessions \
        storage/framework/views \
        storage/logs \
        bootstrap/cache \
        public/css/builds \
        public/js/builds \
        public/modules \
        Modules \
    && ln -sfn ../storage/app/public public/storage \
    && chown -R www-data:www-data \
        storage \
        bootstrap/cache \
        public/js \
        public/css/builds \
        public/modules \
        Modules

COPY --from=endpoint-tools /filter.py /opt/wcs/tools/filter.py
COPY --from=endpoint-tools /schema.sh /opt/wcs/tools/schema.sh
COPY --from=endpoint-tools /schema.sql /opt/wcs/tools/schema.sql
COPY scripts/ /opt/wcs/
COPY input/ /opt/wcs/input/
RUN chmod +x /opt/wcs/*.sh

EXPOSE 80

ENTRYPOINT ["/opt/wcs/entrypoint.sh"]
