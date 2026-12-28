#!/bin/sh
# Celery beat scheduler (DatabaseScheduler).
set -eu

cd /code
python manage.py wait_for_db
python manage.py wait_for_migrations

exec celery -A plane beat -l info
