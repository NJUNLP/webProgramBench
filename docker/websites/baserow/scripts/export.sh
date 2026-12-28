#!/bin/sh
set -eu
mkdir -p /var/lib/wcs-exports
stage=$(mktemp -d /var/lib/wcs-exports/batch.XXXXXX)
trap 'rm -rf "$stage"' EXIT HUP INT TERM
python /opt/wcs/export-native.py "$stage"
python /opt/wcs/export-endpoints.py > "$stage/endpoints.registry.json"
python3 /opt/wcs/tools/native-openapi.py "$stage" baserow
python3 /opt/wcs/tools/filter.py /opt/wcs/endpoint-exclusions.json < "$stage/endpoints.raw.json" > "$stage/endpoints.json"
# Used by the failure-protection acceptance check, after routes and before schema.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = 1 ]; then exit 23; fi
sh /opt/wcs/tools/schema.sh > "$stage/schema.json"
cp /opt/wcs/input/*.json "$stage/"
python3 /opt/wcs/validate-export.py "$stage"
ln -s "$stage" /var/lib/wcs-exports/next
mv -Tf /var/lib/wcs-exports/next /var/lib/wcs-exports/current
trap - EXIT HUP INT TERM
