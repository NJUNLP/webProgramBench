#!/bin/sh
# Sylius experiment entrypoint.
#
# Order required by the WCS contract: database migrations -> idempotent
# baseline initialisation -> exec the native long-running process. Static
# bundle assets and the production cache are prepared in between; neither
# touches business data.
set -eu

cd /app

export APP_ENV="${APP_ENV:-prod}"
export APP_DEBUG="${APP_DEBUG:-0}"
export WCS_WEBSITE_ID="${WCS_WEBSITE_ID:-sylius}"

# Named volumes are mounted as root-owned empty directories on first use.
mkdir -p var/cache var/log var/sessions public/media public/bundles \
    config/jwt config/encryption
chown -R www-data:www-data var public/media
chown -R www-data:www-data config/jwt config/encryption

# Per-instance JWT keypair. Both keys live in the jwt named volume, so a
# stop/up keeps them and down -v regenerates them.
if [ ! -s config/jwt/private.pem ] || [ ! -s config/jwt/public.pem ]; then
    rm -f config/jwt/private.pem config/jwt/public.pem
    php bin/console lexik:jwt:generate-keypair --no-interaction --no-ansi
fi

# Per-instance payment-encryption key. The command is idempotent: with
# --no-interaction it keeps an existing key, so only a missing key is created.
payment_key_path="${SYLIUS_PAYMENT_ENCRYPTION_KEY_PATH:-/app/config/encryption/prod.key}"
if [ ! -s "$payment_key_path" ]; then
    php bin/console sylius:payment:generate-key --no-interaction --no-ansi
fi
chown -R www-data:www-data config/jwt config/encryption

# Native schema migrations (PostgreSQL; MySQL variants self-skip).
php bin/console doctrine:migrations:migrate --no-interaction --no-ansi --allow-no-migration

# Idempotent baseline: locale/currency/country/zone/taxonomy/channel/
# payment/shipping plus the administrator declared by the input RSG.
php /opt/wcs/initialize.php

# Bundle and theme assets plus the production container cache.
php bin/console assets:install public --no-interaction --no-ansi
php bin/console sylius:theme:assets:install public --no-interaction --no-ansi
php bin/console cache:warmup --no-interaction --no-ansi

# The console runs as root; hand the writable runtime tree back to php-fpm.
chown -R www-data:www-data var public/media config/jwt config/encryption

# Hand over to supervisor (nginx + php-fpm); never exit on business commands.
exec "$@"
