#!/bin/sh
# Build one complete AutoTestSuite input batch for Securo.
#
# Every artifact is written to a fresh staging directory. Only after the whole
# batch validates is the stable /exports symlink switched atomically to it, so
# a failed run leaves the previous valid batch untouched. Diagnostics stay on
# stderr; the deliverable JSON files stay pure.
#
# WCS_EXPORT_FAIL_AFTER_ROUTES=1 is the acceptance failure-injection point: it
# exits after routes/exclusions are generated and before schema collection.
set -eu

EXPORT_ROOT=${WCS_EXPORT_ROOT:-/var/lib/wcs-exports}
WCS_WEBSITE_ID=${WCS_WEBSITE_ID:-securo}
export WCS_WEBSITE_ID
mkdir -p "$EXPORT_ROOT"

# /exports is a stable symlink; the actual batch lives in EXPORT_ROOT/current.
if [ -e /exports ] && [ ! -L /exports ]; then
    echo "export: /exports exists and is not a symlink" >&2
    exit 1
fi
ln -sfn "$EXPORT_ROOT/current" /exports

stage=$(mktemp -d "$EXPORT_ROOT/batch.XXXXXX")
trap 'rm -rf "$stage"' EXIT HUP INT TERM

# Native framework facts: OpenAPI document + runtime route registry. The
# generators' own stderr is preserved next to the JSON artifacts.
python3 /opt/wcs/export-native.py "$stage" 2>> "$stage/native-generation.log"
python3 /opt/wcs/export-endpoints.py > "$stage/endpoints.registry.json" \
    2> "$stage/endpoints.registry.log"

# Reconcile the native OpenAPI operations with the runtime registry. This
# writes endpoints.raw.json (all runtime operations, native metadata kept) and
# native-coverage.json (recovered/undocumented operations and diagnostics).
python3 /opt/wcs/tools/native-openapi.py "$stage"

# Apply the adapter's explicit exclusions to path/method pairs only.
python3 /opt/wcs/tools/filter.py /opt/wcs/endpoint-exclusions.json \
    < "$stage/endpoints.raw.json" > "$stage/endpoints.json"

# Failure-protection acceptance hook: keep the old batch instead of switching.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = 1 ]; then
    echo "export: injected failure after routes (WCS_EXPORT_FAIL_AFTER_ROUTES=1)" >&2
    exit 23
fi

# Schema from PostgreSQL's own system catalogs, cross-checked through the
# independent information_schema/pg_indexes views, then the exact initial files.
sh /opt/wcs/tools/schema.sh > "$stage/schema.json"
python3 /opt/wcs/export-schema-crosscheck.py "$stage"
cp /opt/wcs/input/*.json "$stage/"

python3 /opt/wcs/validate-export.py "$stage" /opt/wcs/endpoint-exclusions.json

ln -sfn "$stage" "$EXPORT_ROOT/next"
mv -Tf "$EXPORT_ROOT/next" "$EXPORT_ROOT/current"
trap - EXIT HUP INT TERM

echo "export: batch delivered from $stage" >&2
