#!/bin/sh
set -eu

cd /var/www

mkdir -p \
    storage/app/public \
    storage/framework/cache/data \
    storage/framework/sessions \
    storage/framework/views \
    storage/logs \
    bootstrap/cache

if [ "$(id -u)" = "0" ]; then
    chown -R www-data:www-data storage bootstrap/cache
fi

if [ "$#" -gt 0 ] && [ "$1" = "php-fpm" ]; then
    # Entry order: native database migrations, idempotent initialization of the
    # declared initial resources, then the framework's own persistent process.
    runuser -u www-data -- php artisan migrate --force
    runuser -u www-data -- php /opt/wcs/initialize.php
    exec "$@"
fi

# The scheduler and any other one-shot command run unprivileged so that files
# written into the shared storage volume keep the www-data owner.
exec runuser -u www-data -- "$@"
