#!/bin/sh
# Entry point for the Homeland app role (Puma).
#
# Order required by the adapter contract:
#   native database migration -> idempotent initialization -> native server.
# The target (Nginx) and worker (Sidekiq) roles never run this script.
set -eu

cd /home/app/homeland

# A stale pid file from a killed container would make Puma refuse to start.
rm -f tmp/pids/server.pid tmp/pids/puma.pid

bundle exec rails db:migrate
bundle exec rails runner /opt/wcs/initialize.rb

exec "$@"
