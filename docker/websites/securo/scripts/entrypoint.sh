#!/bin/sh
# Securo API entry point order:
#   1. database migrations (native Alembic)
#   2. idempotent initial resources (native models/services)
#   3. exec the native long-running process
#
# The worker and beat reuse this image but are not entry points into the web
# API: compose gives them an explicit `command`, which is executed as-is.
# Only the API service (no command) runs migrations and initialization.
set -eu

if [ "$#" -gt 0 ]; then
    exec "$@"
fi

alembic upgrade head
python /opt/wcs/initialize.py
exec uvicorn app.main:app --host 0.0.0.0 --port 8000
