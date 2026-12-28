#!/bin/sh
# Build the complete AutoTestSuite input bundle for CKAN.
#
# Run inside the running target container (selector website/target):
#   wcs-exp exec <workspace> website/target -- sh /opt/wcs/export.sh
#   wcs-exp copy out <workspace> website/target /exports/. exports
#
# Every artifact is generated into a fresh staging directory and validated
# there. Only a complete, validated batch replaces the previous one (the
# /exports symlink points at /var/lib/wcs-exports/current, which the
# unprivileged ckan user can replace). A failed run exits non-zero and leaves
# the previous bundle untouched; a first run that fails leaves nothing
# consumable.
#
# Output:
#   endpoints.json                  filtered native route/action inventory
#   endpoints.raw.json              unfiltered inventory for audit
#   endpoint-exclusions-report.json per-rule match and removal counts
#   schema.json                     PostgreSQL catalog document
#   initial_rsg.json                byte-identical copy of input/
#   initial_variables.json          byte-identical copy of input/
#   provided_resource_values.json   byte-identical copy of input/
#
# stdout carries no data; all diagnostics go to stderr.
set -eu

STAGE_ROOT="${WCS_EXPORT_STAGE_ROOT:-/var/lib/wcs-exports}"
INPUT_DIR="${WCS_INPUT_DIR:-/opt/wcs/input}"
EXCLUSIONS="${WCS_EXCLUSIONS:-/opt/wcs/endpoint-exclusions.json}"
VALIDATOR="${WCS_EXPORT_VALIDATOR:-/opt/wcs/validate-export.py}"
export WCS_WEBSITE_ID="${WCS_WEBSITE_ID:-ckan}"

log() { printf '%s\n' "[wcs-export] $*" >&2; }
fail() { log "ERROR: $*"; exit 1; }

[ -f "$EXCLUSIONS" ] || fail "missing exclusion rules at $EXCLUSIONS"
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
  [ -f "$INPUT_DIR/$name" ] || fail "missing $INPUT_DIR/$name"
done

mkdir -p "$STAGE_ROOT"
stage=$(mktemp -d "$STAGE_ROOT/batch.XXXXXX")
next="$STAGE_ROOT/next.$$"
cleanup() { rm -rf "$stage" "$next"; }
trap cleanup EXIT HUP INT TERM

log "exporting endpoints from the CKAN Flask route registry and action registry"
python3 /opt/wcs/export-endpoints.py > "$stage/endpoints.raw.json" \
  || fail "endpoint export failed"
python3 /opt/wcs/tools/filter.py "$EXCLUSIONS" \
  < "$stage/endpoints.raw.json" > "$stage/endpoints.json" \
  || fail "endpoint filtering failed"

# Failure-injection point used by the acceptance suite to prove that a partial
# export never replaces the previous validated batch.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = "1" ]; then
  fail "injected failure after route generation (WCS_EXPORT_FAIL_AFTER_ROUTES=1)"
fi

log "exporting schema from PostgreSQL catalogs"
sh /opt/wcs/tools/schema.sh > "$stage/schema.json" \
  || fail "schema export failed"

for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
  cp "$INPUT_DIR/$name" "$stage/$name"
  cmp -s "$INPUT_DIR/$name" "$stage/$name" \
    || fail "$name is not byte-identical after copy"
done

log "validating the staged batch"
python3 "$VALIDATOR" "$stage" || fail "staged batch validation failed"

# Activate the complete directory in one rename of the symlink inside the
# ckan-owned staging root. A crash before this point leaves the previous
# bundle in place; /exports itself never has to be replaced.
previous=$(readlink "$STAGE_ROOT/current" 2>/dev/null || true)
ln -sfn "$stage" "$next"
mv -Tf "$next" "$STAGE_ROOT/current" \
  || fail "could not activate the staged batch"
trap - EXIT HUP INT TERM

# Drop the superseded batch so repeated exports do not fill the container.
case "$previous" in
  "$STAGE_ROOT"/batch.*)
    [ "$previous" = "$stage" ] || rm -rf "$previous" ;;
esac

log "export batch ready under $STAGE_ROOT/current (entry point /exports)"
