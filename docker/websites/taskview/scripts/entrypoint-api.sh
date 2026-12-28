#!/bin/sh
# API container entry point.
#
# Compose guarantees the one-shot migration container exited 0 before this
# service starts, so no migration runs here (the TaskView migration terminates
# other backends, which must not hit a running API). The order is:
#
#   database healthy -> migration exit 0 -> initialize (native models) -> pm2
#
# initialize.js is built from scripts/initialize.ts and calls AuthModel, not
# raw SQL. It is idempotent and leaves an already-provisioned account alone.
set -eu

cd /usr/src/app
mkdir -p logs

node /opt/wcs/initialize.js

exec pm2-runtime start ecosystem.config.js --env production
