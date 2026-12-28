#!/bin/sh
# Vikunja target entrypoint: migrations -> idempotent initialization -> web.
#
# The order is part of the WCS runtime contract.  FullInit in the `web` command
# runs the migrations a second time; Vikunja's migration runner is idempotent,
# so the duplicate run is expected and harmless.
set -eu

BIN="${WCS_VIKUNJA_BIN:-/app/vikunja/vikunja}"
CONFIG="${WCS_VIKUNJA_CONFIG:-/etc/vikunja/config.yml}"

log() { printf '[entrypoint] %s\n' "$*" >&2; }

if [ ! -x "$BIN" ]; then
    log "Vikunja binary is missing or not executable: $BIN"
    exit 1
fi

if [ ! -r "$CONFIG" ]; then
    log "Vikunja config file is missing or not readable: $CONFIG"
    exit 1
fi

log "running database migrations"
"$BIN" --config "$CONFIG" migrate

log "running idempotent initialization"
/opt/wcs/initialize.sh

log "starting application: $*"
exec "$@"
