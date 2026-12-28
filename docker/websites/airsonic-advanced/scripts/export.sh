#!/bin/sh
# Produce the complete AutoTestSuite input bundle for Airsonic-Advanced.
#
# Run inside the running target container (the service that declares
# io.webclonesuite.export-inputs=true):
#   wcs-exp exec <workspace> website/target -- sh /opt/wcs/export.sh
#
# Object files are generated into a staging directory on the same filesystem
# as /exports and validated there. Only a complete, validated bundle replaces
# the previous one; a failed run exits non-zero and leaves the previous bundle
# untouched. stdout is reserved for JSON producers; diagnostics go to stderr.
#
# Delivered files (/exports):
#   endpoints.json                 annotated endpoints after exclusions
#   endpoints.raw.json             full native Actuator mapping inventory
#   schema.json                    PostgreSQL catalog document
#   initial_rsg.json               byte-identical copy of /opt/wcs/input
#   initial_variables.json         byte-identical copy of /opt/wcs/input
#   provided_resource_values.json  byte-identical copy of /opt/wcs/input
set -eu

EXPORT_ROOT="${WCS_EXPORT_DIR:-/exports}"
INPUT_DIR="${WCS_INPUT_DIR:-/opt/wcs/input}"
EXCLUSIONS="${WCS_EXCLUSIONS:-/opt/wcs/endpoint-exclusions.json}"
WEBSITE_ID="${WCS_WEBSITE_ID:-airsonic-advanced}"
ENDPOINTS_EXPORTER="${WCS_EXPORT_ENDPOINTS:-/opt/wcs/export-endpoints.py}"
VALIDATOR="${WCS_EXPORT_VALIDATOR:-/opt/wcs/validate-export.py}"
TOOLS_DIR="/opt/wcs/tools"

log() { printf '%s\n' "[wcs-export] $*" >&2; }
fail() { log "ERROR: $*"; exit 1; }

[ -f "$EXCLUSIONS" ] || fail "missing exclusion rules at $EXCLUSIONS"
[ -f "$ENDPOINTS_EXPORTER" ] || fail "missing endpoint exporter at $ENDPOINTS_EXPORTER"
[ -f "$VALIDATOR" ] || fail "missing bundle validator at $VALIDATOR"
[ -f "$TOOLS_DIR/filter.py" ] || fail "missing shared filter at $TOOLS_DIR/filter.py"
[ -f "$TOOLS_DIR/schema.sh" ] || fail "missing shared schema exporter at $TOOLS_DIR/schema.sh"
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
  [ -f "$INPUT_DIR/$name" ] || fail "missing $INPUT_DIR/$name"
done

# Staging and backup directories share the parent filesystem with the export
# root so that the final rename of a complete directory is atomic.
STAGE="${EXPORT_ROOT}.staging.$$"
PREVIOUS="${EXPORT_ROOT}.previous.$$"
rm -rf "$STAGE" "$PREVIOUS"
mkdir -p "$STAGE"
cleanup() { rm -rf "$STAGE"; }
trap cleanup EXIT HUP INT TERM

# 1. Native Actuator mapping registry: complete inventory for audit.
log "generating endpoints from the Spring Boot Actuator mappings registry"
python3 "$ENDPOINTS_EXPORTER" > "$STAGE/endpoints.raw.json" \
  || fail "endpoint generation failed"

# Failure-injection point used by the acceptance suite: the previous bundle
# must survive an aborted export untouched.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = "1" ]; then
  fail "injected failure after route generation (WCS_EXPORT_FAIL_AFTER_ROUTES=1)"
fi

# 2. Shared exclusion filter; keeps native metadata and only narrows methods.
log "applying endpoint exclusions"
python3 "$TOOLS_DIR/filter.py" "$EXCLUSIONS" \
  < "$STAGE/endpoints.raw.json" > "$STAGE/endpoints.json" \
  || fail "endpoint filtering failed"

# 3. PostgreSQL system catalogs (shared schema exporter).
log "generating schema from PostgreSQL catalogs"
WCS_WEBSITE_ID="$WEBSITE_ID" sh "$TOOLS_DIR/schema.sh" > "$STAGE/schema.json" \
  || fail "schema generation failed"

# 4. Initial-state files copied byte for byte, including legal empty files.
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
  cp "$INPUT_DIR/$name" "$STAGE/$name"
  cmp -s "$INPUT_DIR/$name" "$STAGE/$name" || fail "$name is not byte-identical after copy"
done

# 5. Validate structure, every exclusion rule, schema and initial files.
log "validating the staged bundle"
python3 "$VALIDATOR" "$STAGE" "$EXCLUSIONS" "$INPUT_DIR" "$WEBSITE_ID" \
  || fail "staged bundle validation failed"

# 6. Activate the bundle. A directory rename is atomic on the same filesystem;
#    any failure before this point leaves the previous bundle in place.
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
