#!/bin/sh
# Celery worker for e-mail delivery, notifications and background tasks.
set -eu

cd /code
python manage.py wait_for_db
python manage.py wait_for_migrations

exec celery -A plane worker -l info --concurrency "${CELERY_WORKER_CONCURRENCY:-2}"
