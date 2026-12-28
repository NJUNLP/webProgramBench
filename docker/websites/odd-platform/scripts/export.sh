#!/bin/sh
# Produce the complete AutoTestSuite input bundle for ODD Platform.
#
# Run inside the running website container (selector website/target):
#   wcs-exp exec <workspace> website/target -- sh /opt/wcs/export.sh
#
# Every artifact is generated into a staging batch first and validated there;
# only a complete, validated batch becomes the active bundle. /exports is a
# symlink to the active batch, so a failed run exits non-zero and leaves the
# previous bundle untouched.
#
# Bundle (/exports):
#   endpoints.json                 filtered native route inventory
#   endpoints.raw.json             unfiltered audit inventory
#   endpoint-filter-report.json    per-rule match/removal counts
#   schema.json                    PostgreSQL catalog document
#   initial_rsg.json               byte-identical copy of input/
#   initial_variables.json         byte-identical copy of input/
#   provided_resource_values.json  byte-identical copy of input/
#   openapi.swagger-config.native.json   springdoc group discovery document
#   openapi.platform-api.native.json     untouched grouped OpenAPI document
#   openapi.ingestion-api.native.json    untouched grouped OpenAPI document
#   native-coverage.json           static contract vs live document comparison
#   native-generation.log          generator diagnostics
set -eu

EXPORT_ROOT="${WCS_EXPORT_DIR:-/exports}"
BATCH_ROOT="${WCS_EXPORT_BATCH_ROOT:-/var/lib/wcs-exports}"
INPUT_DIR="${WCS_INPUT_DIR:-/opt/wcs/input}"
TOOLS_DIR="${WCS_TOOLS_DIR:-/opt/wcs/tools}"
ENDPOINTS_EXPORTER="${WCS_EXPORT_ENDPOINTS:-/opt/wcs/export-endpoints.py}"
STATIC_CONTRACT="${WCS_STATIC_CONTRACT:-/opt/wcs/specification/openapi.yaml}"
VALIDATOR="${WCS_EXPORT_VALIDATOR:-/opt/wcs/validate-export.py}"
EXCLUSIONS="${WCS_EXCLUSIONS:-/opt/wcs/endpoint-exclusions.json}"
WEBSITE_ID="${WCS_WEBSITE_ID:-odd-platform}"
PORT="${SERVER_PORT:-80}"
BASE_URL="http://127.0.0.1:${PORT}"
export WCS_WEBSITE_ID="$WEBSITE_ID"

log() { printf '%s\n' "[wcs-export] $*" >&2; }
fail() { log "ERROR: $*"; exit 1; }

[ -f "$EXCLUSIONS" ] || fail "missing exclusion rules at $EXCLUSIONS"
[ -f "$STATIC_CONTRACT" ] || fail "missing static OpenAPI contract at $STATIC_CONTRACT"
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
    [ -f "$INPUT_DIR/$name" ] || fail "missing $INPUT_DIR/$name"
done

# The application is the source of the route inventory, so wait for its health
# endpoint instead of scraping a half-started process. This is application
# readiness only; database readiness belongs to the Compose health check.
log "waiting for the application on ${BASE_URL}/actuator/health"
attempt=0
until curl -fsS "${BASE_URL}/actuator/health" >/dev/null 2>&1; do
    attempt=$((attempt + 1))
    [ "$attempt" -ge 180 ] && fail "the application did not become healthy within 180s"
    sleep 1
done

# Batches and the active pointer live on the same filesystem, so publishing a
# validated batch is one atomic rename of a symlink.
mkdir -p "$BATCH_ROOT"
STAGE=$(mktemp -d "$BATCH_ROOT/batch.XXXXXX")
cleanup() { rm -rf "$STAGE"; }
trap cleanup EXIT HUP INT TERM

# 1. Native route inventory from the live springdoc documents. All diagnostic
#    output, including anything the generator writes to stdout, stays in the
#    log file so no log line can end up inside the JSON artifacts.
log "generating endpoints from the live OpenAPI documents"
if ! python3 "$ENDPOINTS_EXPORTER" \
        "$STAGE" "$EXCLUSIONS" "$STATIC_CONTRACT" \
        "$INPUT_DIR/provided_resource_values.json" "$BASE_URL" \
        >"$STAGE/native-generation.log" 2>&1; then
    sed -n '1,80p' "$STAGE/native-generation.log" >&2 || true
    fail "endpoint generation failed"
fi
cat "$STAGE/native-generation.log" >&2

# Failure-injection point used by the acceptance suite to prove that a partial
# export never replaces the previous validated bundle.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = "1" ]; then
    fail "injected failure after route generation (WCS_EXPORT_FAIL_AFTER_ROUTES=1)"
fi

# 2. PostgreSQL system catalogs through the shared read-only exporter.
log "generating schema from PostgreSQL catalogs"
if ! sh "$TOOLS_DIR/schema.sh" > "$STAGE/schema.json"; then
    fail "schema generation failed"
fi
[ -s "$STAGE/schema.json" ] || fail "schema export produced no document"

# 3. Initial-state files are copied byte for byte from the adapter input.
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
    cp "$INPUT_DIR/$name" "$STAGE/$name"
    cmp -s "$INPUT_DIR/$name" "$STAGE/$name" || fail "$name is not byte-identical after copy"
done

# 4. Validate the complete staged batch before it can be consumed.
log "validating the staged batch"
if ! python3 "$VALIDATOR" "$STAGE" "$EXCLUSIONS" "$INPUT_DIR" "$WEBSITE_ID" "$TOOLS_DIR" 1>&2; then
    fail "staged batch validation failed"
fi

# 5. Publish. The batch is complete and validated; replacing one symlink is the
#    only step that changes what consumers see.
trap - EXIT HUP INT TERM
rm -f "$BATCH_ROOT/next"
ln -s "$STAGE" "$BATCH_ROOT/next" || fail "could not stage the bundle pointer"
mv -Tf "$BATCH_ROOT/next" "$BATCH_ROOT/current" || fail "could not publish the staged batch"
[ -L "$EXPORT_ROOT" ] || fail "the export root $EXPORT_ROOT is not the expected symlink"

log "export bundle ready in $EXPORT_ROOT -> $(readlink "$EXPORT_ROOT")"
printf '%s\n' "{\"website\":\"${WEBSITE_ID}\",\"export_root\":\"${EXPORT_ROOT}\",\"status\":\"ready\"}"
