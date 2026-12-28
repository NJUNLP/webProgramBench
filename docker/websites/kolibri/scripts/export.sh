#!/bin/sh
# Produce the complete AutoTestSuite input bundle for Kolibri.
#
# Run inside the running target container (the service carrying the
# io.webclonesuite.export-inputs label):
#   sh /opt/wcs/export.sh
#
# Every artifact is generated into a staging directory first and validated
# there; only a complete, validated bundle replaces the previous one. A failure
# exits non-zero and leaves the previous bundle untouched.
#
# Output directory (/exports):
#   endpoints.json                 filtered native route inventory
#   endpoints.raw.json             unfiltered audit inventory
#   schema.json                    PostgreSQL catalog document
#   initial_rsg.json               byte-identical copy of input/
#   initial_variables.json         byte-identical copy of input/
#   provided_resource_values.json  byte-identical copy of input/
set -eu

EXPORT_ROOT="${WCS_EXPORT_DIR:-/exports}"
INPUT_DIR="${WCS_INPUT_DIR:-/opt/wcs/input}"
ENDPOINTS_EXPORTER="${WCS_EXPORT_ENDPOINTS:-/opt/wcs/export-endpoints.py}"
FILTER="${WCS_FILTER:-/opt/wcs/tools/filter.py}"
SCHEMA_EXPORTER="${WCS_EXPORT_SCHEMA:-/opt/wcs/tools/schema.sh}"
VALIDATOR="${WCS_EXPORT_VALIDATOR:-/opt/wcs/validate-export.py}"
EXCLUSIONS="${WCS_EXCLUSIONS:-/opt/wcs/endpoint-exclusions.json}"

log() { printf '%s\n' "[wcs-export] $*" >&2; }
fail() { log "ERROR: $*"; exit 1; }

[ -f "$ENDPOINTS_EXPORTER" ] || fail "missing endpoint exporter at $ENDPOINTS_EXPORTER"
[ -f "$FILTER" ] || fail "missing endpoint filter at $FILTER"
[ -f "$SCHEMA_EXPORTER" ] || fail "missing schema exporter at $SCHEMA_EXPORTER"
[ -f "$VALIDATOR" ] || fail "missing validator at $VALIDATOR"
[ -f "$EXCLUSIONS" ] || fail "missing exclusion rules at $EXCLUSIONS"
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
  [ -f "$INPUT_DIR/$name" ] || fail "missing $INPUT_DIR/$name"
done

# Staging and backup directories live on the same filesystem as the export
# root so the final directory rename is atomic.
STAGE="${EXPORT_ROOT}.staging.$$"
PREVIOUS="${EXPORT_ROOT}.previous.$$"
rm -rf "$STAGE" "$PREVIOUS"
mkdir -p "$STAGE"
cleanup() { rm -rf "$STAGE"; }
trap cleanup EXIT HUP INT TERM

# 1. Native Django resolver, including dynamically registered plugin routes.
log "generating endpoints from the Django URL resolver"
if ! python3 "$ENDPOINTS_EXPORTER" > "$STAGE/endpoints.raw.json"; then
  fail "endpoint generation failed"
fi

# Failure-injection point used by the acceptance suite to prove that a partial
# export never replaces the previous validated bundle.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = "1" ]; then
  fail "injected failure after route generation (WCS_EXPORT_FAIL_AFTER_ROUTES=1)"
fi

# 2. Apply the adapter exclusions; unfiltered data stays in endpoints.raw.json.
log "applying endpoint exclusions"
if ! python3 "$FILTER" "$EXCLUSIONS" \
      < "$STAGE/endpoints.raw.json" > "$STAGE/endpoints.json"; then
  fail "endpoint filtering failed"
fi

# 3. PostgreSQL system catalogs (shared read-only exporter).
log "generating schema from PostgreSQL catalogs"
if ! sh "$SCHEMA_EXPORTER" > "$STAGE/schema.json"; then
  fail "schema generation failed"
fi

# 4. Initial-state files are copied byte for byte from the adapter input.
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
  cp "$INPUT_DIR/$name" "$STAGE/$name"
  cmp -s "$INPUT_DIR/$name" "$STAGE/$name" || fail "$name is not byte-identical after copy"
done

# 5. Validate the complete staged bundle before it can be consumed.
log "validating the staged bundle"
if ! python3 "$VALIDATOR" "$STAGE"; then
  fail "staged bundle validation failed"
fi

# 6. Activate the bundle. Renaming a complete directory is atomic on the same
#    filesystem; a failure before this point leaves the previous bundle intact.
if [ -e "$EXPORT_ROOT" ]; then
  mv "$EXPORT_ROOT" "$PREVIOUS" || fail "could not move the previous bundle aside"
fi
if ! mv "$STAGE" "$EXPORT_ROOT"; then
  if [ -e "$PREVIOUS" ]; then
    mv "$PREVIOUS" "$EXPORT_ROOT"
  fi
  fail "could not activate the staged bundle"
fi
rm -rf "$PREVIOUS" || log "warning: could not remove the previous bundle at $PREVIOUS"
trap - EXIT HUP INT TERM

log "export bundle ready in $EXPORT_ROOT"
