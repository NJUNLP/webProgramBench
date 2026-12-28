#!/bin/sh
# CKAN 2.11.5 container entrypoint.
#
# Order (SOP §3, §11.2): native database migration -> idempotent initial state
# and DataPusher token -> DataStore permissions -> exec the native uWSGI
# process. Compose healthchecks gate database/Solr/Redis/DataPusher, so this
# script does not add a second, site-specific wait mechanism.
#
# ckanext-envvars is deliberately not installed. The core
# CONFIG_FROM_ENV_VARS whitelist covers connections, site_url, Solr, Redis,
# SMTP and the upload limit; every other option is written into the image's
# ini at build time (see Dockerfile). SECRET_KEY is generated once by
# `ckan generate config` at build time.
#
# The image carries a placeholder ckan.datapusher.api_token because
# DatapusherPlugin.configure() rejects an empty value while any `ckan`
# command loads the app. initialize.py replaces it with a token created once
# through the native action API and cached on the storage volume, so a
# container recreation keeps the same token and a volume reset regenerates the
# account and token together.
set -eu

CKAN_INI="${CKAN_INI:-/srv/app/ckan.ini}"
INPUT_DIR="${WCS_INPUT_DIR:-/opt/wcs/input}"

log() { printf '%s\n' "[ckan-entrypoint] $*" >&2; }
fail() { log "ERROR: $*"; exit 1; }

[ -f "$CKAN_INI" ] || fail "missing CKAN config at $CKAN_INI"
[ -f "$INPUT_DIR/provided_resource_values.json" ] \
  || fail "missing $INPUT_DIR/provided_resource_values.json"

# Defensive: the Dockerfile always writes this key, but a custom ini without it
# would otherwise make every `ckan` command fail during plugin configuration.
if ! grep -Eq '^[[:space:]]*ckan\.datapusher\.api_token[[:space:]]*[:=][[:space:]]*[^[:space:]]' "$CKAN_INI"; then
  ckan config-tool "$CKAN_INI" "ckan.datapusher.api_token = pending-token"
fi

log "applying core and plugin migrations"
ckan -c "$CKAN_INI" db upgrade

log "creating the initial administrator and DataPusher token"
python3 /opt/wcs/initialize.py

log "applying DataStore permissions"
# set-permissions emits SQL on stdout. Write it to a file first so a failing
# `ckan` command cannot be hidden by a successful empty psql run; the SQL must
# run with a role that owns both the main and the DataStore databases.
permissions_sql=$(mktemp)
trap 'rm -f "$permissions_sql"' EXIT HUP INT TERM
ckan -c "$CKAN_INI" datastore set-permissions > "$permissions_sql"
psql "$CKAN_DATASTORE_WRITE_URL" -v ON_ERROR_STOP=1 -q -f "$permissions_sql" 1>&2
rm -f "$permissions_sql"
trap - EXIT HUP INT TERM

log "starting uWSGI on 0.0.0.0:80"
exec uwsgi \
  --http 0.0.0.0:80 \
  --wsgi-file /srv/app/wsgi.py \
  --module wsgi:application \
  --chdir /srv/app \
  --master \
  --enable-threads \
  --lazy-apps \
  -p 2 \
  -L \
  -b 32768 \
  --vacuum \
  --harakiri "${UWSGI_HARAKIRI:-50}" \
  --die-on-term
