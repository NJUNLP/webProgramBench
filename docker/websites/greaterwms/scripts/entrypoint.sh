#!/bin/sh
# GreaterWMS runtime entrypoint.
#
# Order: apply the schema generated from the upstream models, run the idempotent
# zero-seed initializer, then replace the shell with the native ASGI server.
# The upstream repository commits no migrations, so Django generates
# 0001_initial on every fresh container before migrating. The container runs as
# root (as upstream expects) because importing the greaterwms package writes
# media templates and logs into the source tree, and makemigrations writes the
# generated migration modules into the application directories.
set -eu

APP_ROOT="${WCS_APP_ROOT:-/GreaterWMS}"
WCS_HOME="${WCS_HOME:-/opt/wcs}"
export WCS_APP_ROOT="$APP_ROOT"
export WCS_INPUT_DIR="${WCS_INPUT_DIR:-$WCS_HOME/input}"
export DJANGO_SETTINGS_MODULE="${DJANGO_SETTINGS_MODULE:-greaterwms.wcs_settings}"

cd "$APP_ROOT"

echo "greaterwms: generating migrations for the upstream models" >&2
python manage.py makemigrations --noinput

echo "greaterwms: applying migrations to PostgreSQL" >&2
python manage.py migrate --noinput

echo "greaterwms: running the zero-seed initializer" >&2
python "$WCS_HOME/initialize.py"

echo "greaterwms: starting daphne on 0.0.0.0:80" >&2
exec daphne -b 0.0.0.0 -p 80 greaterwms.asgi:application
