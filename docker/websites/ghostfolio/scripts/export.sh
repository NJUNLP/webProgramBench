#!/bin/sh
# Build the WCS input package inside the running Ghostfolio image.
#
# The endpoint inventory comes from the NestJS controller metadata of the real
# AppModule: the image's main.ts calls the export hook when
# WCS_EXPORT_ENDPOINTS is set, writes the raw inventory plus the Express router
# audit file, and exits without starting the HTTP listener or the cron jobs.
# The hook fails when a metadata route is missing from the Express router.
#
# Everything is written into a per-run batch directory; /exports (a symlink
# created at image build time) only points at a batch after validation
# succeeds. A failed run leaves the previous batch untouched.
set -eu

mkdir -p /var/lib/wcs-exports
stage=$(mktemp -d /var/lib/wcs-exports/batch.XXXXXX)
trap 'rm -rf "$stage"' EXIT HUP INT TERM

cd /ghostfolio/apps/api
# The native log is kept outside the batch so a failed run still has its
# diagnostics; a copy is published with a successful batch. stdout stays free
# of log lines because the hook writes the JSON documents into the stage.
native_log=/var/lib/wcs-exports/native-generation.log
if ENABLE_FEATURE_CRON=false \
  WCS_EXPORT_ENDPOINTS="$stage" \
  node main >"$native_log" 2>&1; then
  cp "$native_log" "$stage/native-generation.log"
else
  status=$?
  cat "$native_log" >&2
  exit "$status"
fi

python3 /opt/wcs/tools/filter.py /opt/wcs/endpoint-exclusions.json \
  <"$stage/endpoints.raw.json" >"$stage/endpoints.json"
# Used by the failure-protection acceptance check, after routes and before
# the schema so a failed batch never contains a schema from another run.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = 1 ]; then exit 23; fi

sh /opt/wcs/tools/schema.sh >"$stage/schema.json"
cp /opt/wcs/input/*.json "$stage/"
python3 /opt/wcs/validate-export.py "$stage"

# A batch directory is only published after every file passed validation.
rm -f /var/lib/wcs-exports/next
ln -s "$stage" /var/lib/wcs-exports/next
mv -Tf /var/lib/wcs-exports/next /var/lib/wcs-exports/current
trap - EXIT HUP INT TERM
