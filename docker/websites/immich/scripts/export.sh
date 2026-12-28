#!/bin/sh
set -eu
mkdir -p /var/lib/wcs-exports
stage=$(mktemp -d /var/lib/wcs-exports/batch.XXXXXX)
trap 'rm -rf "$stage"' EXIT HUP INT TERM
cd /usr/src/app/server
curl --noproxy '*' --fail --silent --show-error http://127.0.0.1:2283/api/spec.json > "$stage/openapi.native.json" 2> "$stage/native-generation.log"
node wcs-export.mjs "$stage/endpoints.registry.json"
python3 /opt/wcs/tools/native-openapi.py "$stage" immich
python3 /opt/wcs/tools/filter.py /opt/wcs/endpoint-exclusions.json < "$stage/endpoints.raw.json" > "$stage/endpoints.json"
# Used by the failure-protection acceptance check, after routes and before schema.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = 1 ]; then exit 23; fi
sh /opt/wcs/tools/schema.sh > "$stage/schema.json"
cp /opt/wcs/input/*.json "$stage/"
python3 /opt/wcs/validate-export.py "$stage"
ln -s "$stage" /exports.next
mv -Tf /exports.next /exports
trap - EXIT HUP INT TERM
