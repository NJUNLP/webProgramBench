#!/bin/sh
# Plane API entrypoint: freeze instance configuration, seed the initial state
# through native Django mechanisms, prepare storage/static assets and then
# exec the upstream ASGI server.
set -eu

cd /code

# InstanceConfiguration rows are immutable after the first run (SKIP_ENV_VAR=1
# keeps environment values authoritative only while they do not exist), so the
# SMTP/authentication switches from the Compose fragment are fixed here.
python manage.py configure_instance

# Drop stale cache entries before reading configuration through the cache.
python manage.py clear_cache

# Provision the two users before serving requests.
python /opt/wcs/initialize.py

# Idempotent bucket creation (initialize.py already verified the bucket and its
# CORS policy; this keeps the upstream command in the startup sequence).
python manage.py create_bucket

python manage.py collectstatic --noinput

exec gunicorn \
    -w "${GUNICORN_WORKERS:-2}" \
    -k uvicorn.workers.UvicornWorker \
    plane.asgi:application \
    --bind "0.0.0.0:${PORT:-8000}" \
    --max-requests 1200 \
    --max-requests-jitter 1000 \
    --access-logfile -
