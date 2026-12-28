#!/bin/sh
# Produce the complete AutoTestSuite input bundle for Redmine.
#
# Run inside the running target container (the service carrying
# io.webclonesuite.export-inputs: "true"):
#   wcs-exp exec <workspace> website/target -- sh /opt/wcs/export.sh
#   wcs-exp copy out <workspace> website/target /exports/. exports
#
# Everything is generated into a fresh sibling of /exports, validated there,
# and only a complete batch replaces the live bundle. /exports is a real
# directory; publication is one renameat2(RENAME_EXCHANGE) call performed by
# publish-exports.py. A failure before that call leaves the previous bundle
# untouched, so consumers never see new endpoints with an old schema.
#
# Bundle (/exports):
#   endpoints.json                  filtered native Journey route inventory
#   endpoints.raw.json              unfiltered inventory for audit
#   endpoint-filter-report.json     per-rule match/removal counts
#   schema.json                     PostgreSQL system-catalog document
#   initial_rsg.json                byte-identical copy of input/
#   initial_variables.json          byte-identical copy of input/
#   provided_resource_values.json   byte-identical copy of input/
#   native-generation.log           Rails exporter diagnostics
#
# stdout carries exactly one JSON object (emitted by publish-exports.py); all
# logs go to stderr.
#
# Failure-injection hooks used by acceptance:
#   WCS_EXPORT_FAIL_AFTER_ROUTES=1   fail after routes, before schema
#   WCS_EXPORT_FAIL_BEFORE_PUBLISH=1 fail after validation, before exchange
set -eu

EXPORT_ROOT="${WCS_EXPORT_DIR:-/exports}"
STAGE_ROOT="${WCS_EXPORT_STAGE_ROOT:-/}"
INPUT_DIR="${WCS_INPUT_DIR:-/opt/wcs/input}"
EXCLUSIONS="${WCS_EXCLUSIONS:-/opt/wcs/endpoint-exclusions.json}"
WEBSITE_ID="${WCS_WEBSITE_ID:-redmine}"
export WCS_WEBSITE_ID

log() { printf '%s\n' "[wcs-export] $*" >&2; }
fail() { log "ERROR: $*"; exit 1; }

# The image does not pre-create /exports: on overlayfs an image-layer directory
# cannot be exchanged or renamed (redirect_dir is off, renameat2 returns EXDEV).
# Creating it here keeps the publication root in the writable upper layer.
if [ ! -d "$EXPORT_ROOT" ]; then
    log "creating export root $EXPORT_ROOT in the writable layer"
    mkdir -p "$EXPORT_ROOT" || fail "cannot create export root $EXPORT_ROOT"
fi
[ -f "$EXCLUSIONS" ] || fail "missing exclusion rules at $EXCLUSIONS"
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
    [ -f "$INPUT_DIR/$name" ] || fail "missing $INPUT_DIR/$name"
done

# The staging directory is a sibling of /exports, so both live on the same
# filesystem and the final exchange is a metadata-only operation.
stage=$(mktemp -d "${STAGE_ROOT%/}/exports.staging.XXXXXX")
cleanup() { rm -rf "$stage"; }
trap cleanup EXIT HUP INT TERM

# Rails runs as the unprivileged application user so its cache, log and tmp
# writes never become root-owned and break the running Puma process. The
# exporter writes all artifacts itself, so stdout is only the Rails log.
chown redmine:redmine "$stage"
chmod 755 "$stage"
cd /usr/src/redmine

log "generating endpoints from the native Rails Journey registry"
if ! gosu redmine bundle exec rails runner /opt/wcs/export-endpoints.rb \
        "$WEBSITE_ID" "$EXCLUSIONS" \
        "$stage/endpoints.raw.json" "$stage/endpoints.json" \
        "$stage/endpoint-filter-report.json" \
        >"$stage/native-generation.log" 2>&1; then
    tail -n 80 "$stage/native-generation.log" >&2 || true
    fail "endpoint generation failed"
fi
tail -n 20 "$stage/native-generation.log" >&2 || true
[ -s "$stage/endpoints.raw.json" ] || fail "endpoint export produced no raw inventory"
[ -s "$stage/endpoints.json" ] || fail "endpoint export produced no filtered inventory"

# Failure-injection point used by the acceptance suite to prove that a partial
# export never replaces the previous validated bundle.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = "1" ]; then
    fail "injected failure after route generation (WCS_EXPORT_FAIL_AFTER_ROUTES=1)"
fi

log "exporting schema from PostgreSQL system catalogs"
if ! sh /opt/wcs/export-schema > "$stage/schema.json"; then
    fail "schema export failed"
fi
[ -s "$stage/schema.json" ] || fail "schema export produced no document"

# Initial-state files are copied byte for byte, including empty ones.
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
    cp "$INPUT_DIR/$name" "$stage/$name"
    cmp -s "$INPUT_DIR/$name" "$stage/$name" || fail "$name is not byte-identical after copy"
done

# Match the collector's readable JSON before recording the bundle hashes.
for name in endpoints.json schema.json; do
    python3 -m json.tool --no-ensure-ascii --indent 2 "$stage/$name" "$stage/$name.formatted"
    mv "$stage/$name.formatted" "$stage/$name"
done

# Step 5. Validate the complete staged batch and publish it with one atomic
# exchange. The script also honours WCS_EXPORT_FAIL_BEFORE_PUBLISH: its
# injected failure happens after validation and before the exchange, so the
# previous bundle stays intact.
log "validating and publishing the staged batch"
if ! python3 /opt/wcs/publish-exports.py "$stage" "$EXPORT_ROOT"; then
    fail "staged batch validation or publication failed"
fi
trap - EXIT HUP INT TERM

log "export bundle ready in $EXPORT_ROOT"
