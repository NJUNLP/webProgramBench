#!/bin/sh
# One-shot database migration. The API, worker and beat wait for this service
# to complete successfully (service_completed_successfully).
set -eu

cd /code
python manage.py migrate --noinput
