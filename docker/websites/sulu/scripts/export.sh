#!/bin/sh
# Export the AutoTestSuite input bundle for Sulu.
#
# The complete batch is generated in a private temporary directory first and
# validated before it replaces /exports. A failure at any point (including the
# WCS_EXPORT_FAIL_AFTER_ROUTES=1 injection used by the acceptance tests) leaves
# the previous valid package untouched, so no consumer can read a half-written
# batch. stdout carries no diagnostics; every native command writes only its
# JSON document to stdout, while messages go to stderr.
set -eu

EXPORTS=/exports
INPUT=/opt/wcs/input
RULES=/opt/wcs/endpoint-exclusions.json

# Used by both the endpoint document and the shared PostgreSQL schema
# exporter; the running Compose service sets it, the default keeps a manual
# `docker exec` in the same container consistent.
export WCS_WEBSITE_ID="${WCS_WEBSITE_ID:-sulu}"

# The two renames below are only atomic on one filesystem. /exports lives on
# the container root filesystem, so the staging area must too; fail loudly
# instead of silently degrading to a copy if that assumption ever changes.
if [ "$(stat -c %d /tmp)" != "$(stat -c %d /)" ]; then
    echo "export staging (/tmp) and /exports are on different filesystems" >&2
    exit 1
fi

STAGE=$(mktemp -d /tmp/wcs-export.XXXXXX)
OLD=$(mktemp -d /tmp/wcs-export-previous.XXXXXX)
PUBLISHED=0

restore() {
    status=$?
    if [ "$PUBLISHED" -ne 1 ]; then
        # Restore the previous package if the publish rename was interrupted
        # after the old directory had been moved aside.
        if [ -d "$OLD/exports" ] && [ ! -e "$EXPORTS" ]; then
            mv "$OLD/exports" "$EXPORTS" || true
        fi
    fi
    rm -rf "$STAGE" "$OLD"
    exit "$status"
}
trap restore EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Both native context dumps plus the merged endpoint inventory. The exporter
# keeps routes.admin.native.json and routes.website.native.json in the stage
# directory for audit.
php /opt/wcs/export-endpoints.php "$STAGE" > "$STAGE/endpoints.raw.json"

if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-}" = "1" ]; then
    echo "WCS_EXPORT_FAIL_AFTER_ROUTES=1: aborting after route export; /exports was not replaced" >&2
    exit 1
fi

python3 /opt/wcs/tools/filter.py "$RULES" < "$STAGE/endpoints.raw.json" > "$STAGE/endpoints.json"
sh /opt/wcs/tools/schema.sh > "$STAGE/schema.json"

cp "$INPUT/initial_rsg.json" "$STAGE/initial_rsg.json"
cp "$INPUT/initial_variables.json" "$STAGE/initial_variables.json"
cp "$INPUT/provided_resource_values.json" "$STAGE/provided_resource_values.json"

python3 /opt/wcs/validate-export.py --stage "$STAGE" --input "$INPUT" --rules "$RULES"

# Publish the validated batch as a whole: move the previous directory aside,
# then rename the new one into place. On the same filesystem both are renames,
# so consumers never see a mix of new endpoints with an old schema.
if [ -e "$EXPORTS" ]; then
    mv "$EXPORTS" "$OLD/exports"
fi
mv "$STAGE" "$EXPORTS"
PUBLISHED=1
