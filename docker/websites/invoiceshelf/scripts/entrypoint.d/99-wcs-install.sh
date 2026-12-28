#!/bin/sh
# WCS headless installation hook.
#
# The base image sources every /etc/entrypoint.d/*.sh in version order inside
# a subshell, so this file must stay POSIX sh and must not rely on bash. It is
# sourced after 00-setup.sh (storage, .env, APP_KEY) and after
# 50-laravel-automations.sh (config/view/event caches), and before the
# entrypoint execs /init (s6: nginx, php-fpm, scheduler).
#
# initialize.php reads /opt/wcs/input/provided_resource_values.json and calls
# the native `php artisan invoiceshelf:install`, which is idempotent: on an
# installed database it prints a notice and exits 0.
set -eu
cd /var/www/html
php /opt/wcs/initialize.php
