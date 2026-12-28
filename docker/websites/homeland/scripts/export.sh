#!/bin/sh
# Produce the complete AutoTestSuite input bundle for Homeland.
#
# Run inside the running website app container (selector website/app):
#   wcs-exp exec <workspace> website/app -- sh /opt/wcs/export.sh
#
# Every artifact is generated into a staging directory first and validated
# there; only a complete, validated bundle replaces the previous one. A failed
# run exits non-zero and leaves the previous bundle untouched.
#
# Output directory (/exports):
#   endpoints.json                 filtered native route inventory
#   endpoints.raw.json             unfiltered audit inventory
#   endpoint-filter-report.json    per-rule match/removal counts
#   schema.json                    PostgreSQL catalog document
#   initial_rsg.json               byte-identical copy of input/
#   initial_variables.json         byte-identical copy of input/
#   provided_resource_values.json  byte-identical copy of input/
set -eu

EXPORT_ROOT="${WCS_EXPORT_DIR:-/exports}"
INPUT_DIR="${WCS_INPUT_DIR:-/opt/wcs/input}"
ENDPOINTS_EXPORTER="${WCS_EXPORT_ENDPOINTS:-/opt/wcs/export-endpoints.rb}"
SCHEMA_EXPORTER="${WCS_EXPORT_SCHEMA:-/opt/wcs/export-schema}"
VALIDATOR="${WCS_EXPORT_VALIDATOR:-/opt/wcs/validate-export.rb}"
EXCLUSIONS="${WCS_EXCLUSIONS:-/opt/wcs/endpoint-exclusions.json}"
WEBSITE_ID="${WCS_WEBSITE_ID:-homeland}"

log() { printf '%s\n' "[wcs-export] $*" >&2; }
fail() { log "ERROR: $*"; exit 1; }

[ -f "$EXCLUSIONS" ] || fail "missing exclusion rules at $EXCLUSIONS"
[ -f "$INPUT_DIR/initial_rsg.json" ] || fail "missing $INPUT_DIR/initial_rsg.json"
[ -f "$INPUT_DIR/initial_variables.json" ] || fail "missing $INPUT_DIR/initial_variables.json"
[ -f "$INPUT_DIR/provided_resource_values.json" ] || fail "missing $INPUT_DIR/provided_resource_values.json"

cd /home/app/homeland

# Staging and backup directories live on the same filesystem as the export
# root so the final rename is atomic.
STAGE="${EXPORT_ROOT}.staging.$$"
PREVIOUS="${EXPORT_ROOT}.previous.$$"
rm -rf "$STAGE" "$PREVIOUS"
mkdir -p "$STAGE"
cleanup() { rm -rf "$STAGE"; }
trap cleanup EXIT HUP INT TERM

# 1. Native Rails route registry: raw audit inventory plus filtered endpoints.
#    stdout is redirected to stderr so nothing but the files carries data.
log "generating endpoints from the Rails route registry"
if ! bundle exec rails runner "$ENDPOINTS_EXPORTER" \
      "$STAGE/endpoints.raw.json" \
      "$STAGE/endpoints.json" \
      "$EXCLUSIONS" \
      "$STAGE/endpoint-filter-report.json" 1>&2; then
  fail "endpoint generation failed"
fi

# Failure-injection point used by the acceptance suite to prove that a partial
# export never replaces the previous validated bundle.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = "1" ]; then
  fail "injected failure after route generation (WCS_EXPORT_FAIL_AFTER_ROUTES=1)"
fi

# 2. PostgreSQL system catalogs.
log "generating schema from PostgreSQL catalogs"
if ! sh "$SCHEMA_EXPORTER" > "$STAGE/schema.json"; then
  fail "schema generation failed"
fi

# 3. Initial-state files are copied byte for byte from the adapter input.
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
  cp "$INPUT_DIR/$name" "$STAGE/$name"
  cmp -s "$INPUT_DIR/$name" "$STAGE/$name" || fail "$name is not byte-identical after copy"
done

# 4. Validate the complete staged bundle before it can be consumed.
log "validating the staged bundle"
if ! ruby "$VALIDATOR" "$STAGE" "$EXCLUSIONS" "$WEBSITE_ID" "$INPUT_DIR" 1>&2; then
  fail "staged bundle validation failed"
fi

# 5. Activate the bundle. The rename of a complete directory is atomic; a
#    failure before this point leaves the previous bundle in place.
if [ -e "$EXPORT_ROOT" ]; then
  mv "$EXPORT_ROOT" "$PREVIOUS" || fail "could not move the previous bundle aside"
fi
if ! mv "$STAGE" "$EXPORT_ROOT"; then
  [ -e "$PREVIOUS" ] && mv "$PREVIOUS" "$EXPORT_ROOT"
  fail "could not activate the staged bundle"
fi
rm -rf "$PREVIOUS" || log "warning: could not remove the previous bundle at $PREVIOUS"
trap - EXIT HUP INT TERM

log "export bundle ready in $EXPORT_ROOT"
