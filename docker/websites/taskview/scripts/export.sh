#!/bin/sh
# Produce the complete AutoTestSuite input bundle for TaskView.
#
# Run inside the running api container (Express routes exist only in the API
# process):
#   wcs-exp exec <workspace> website/api -- sh /opt/wcs/export.sh
#
# Everything is generated into a fresh staging directory first and validated
# there. Only a complete, validated bundle replaces the previous one; any
# failure exits non-zero and leaves the previous bundle untouched, so consumers
# never see a mixed batch (new endpoints with an old schema).
#
# Bundle contents (/exports):
#   endpoints.json                 filtered native Express route inventory
#   endpoints.raw.json             unfiltered audit inventory
#   schema.json                    PostgreSQL catalog document
#   initial_rsg.json               byte-identical copy of input/
#   initial_variables.json         byte-identical copy of input/
#   provided_resource_values.json  byte-identical copy of input/
set -eu

EXPORT_ROOT="${WCS_EXPORT_DIR:-/exports}"
INPUT_DIR="${WCS_INPUT_DIR:-/opt/wcs/input}"
STAGING_PARENT="${WCS_EXPORT_STAGING_DIR:-/var/lib/wcs-exports}"
EXCLUSIONS="${WCS_EXCLUSIONS:-/opt/wcs/endpoint-exclusions.json}"

log() { printf '%s\n' "[wcs-export] $*" >&2; }
fail() { log "ERROR: $*"; exit 1; }

mkdir -p "$STAGING_PARENT"
stage=$(mktemp -d "$STAGING_PARENT/batch.XXXXXX")
trap 'rm -rf "$stage"' EXIT HUP INT TERM

# 1. Native Express route registry -> raw audit inventory, then adapter rules.
log "enumerating Express router stacks"
node /opt/wcs/export-endpoints.js > "$stage/endpoints.raw.json" 2>"$stage/endpoint-generation.log" \
    || { cat "$stage/endpoint-generation.log" >&2; fail "endpoint enumeration failed"; }

grep -q '"endpoints"' "$stage/endpoints.raw.json" || fail "endpoint enumeration produced no endpoints array"

log "applying adapter exclusion rules"
python3 /opt/wcs/tools/filter.py "$EXCLUSIONS" < "$stage/endpoints.raw.json" > "$stage/endpoints.json" \
    || fail "endpoint filtering failed"

# Failure-injection point for the acceptance suite: proves a partial batch never
# replaces the previous validated bundle.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = "1" ]; then
    fail "injected failure after route generation (WCS_EXPORT_FAIL_AFTER_ROUTES=1)"
fi

# 2. PostgreSQL system catalogs (read-only session inside schema.sh).
log "exporting schema from PostgreSQL catalogs"
sh /opt/wcs/tools/schema.sh > "$stage/schema.json" || fail "schema export failed"

# 3. Initial-state files are copied byte for byte, including empty ones.
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
    cp "$INPUT_DIR/$name" "$stage/$name" || fail "cannot copy $INPUT_DIR/$name"
    cmp -s "$INPUT_DIR/$name" "$stage/$name" || fail "$name is not byte-identical after copy"
done

# 4. Validate the complete staged bundle before it becomes consumable.
log "validating staged bundle"
python3 /opt/wcs/validate-export.py "$stage" "$EXCLUSIONS" "$INPUT_DIR" 1>&2 \
    || fail "staged bundle validation failed"

# 5. Activate. os.replace() is rename(2): the /exports entry flips from the
#    previous batch to the staged one atomically, and the old batch is removed
#    only afterwards. Do not use `mv` for the symlink swap: GNU and BusyBox mv
#    treat a destination that is a symlink to a directory as that directory and
#    move the source *inside* it, so /exports kept pointing at the old batch
#    while the new one was left unlinked and the old batch was then deleted.
old_batch=""
if [ -L "$EXPORT_ROOT" ]; then
    old_batch=$(readlink -f "$EXPORT_ROOT" 2>/dev/null || true)
elif [ -e "$EXPORT_ROOT" ]; then
    previous="${EXPORT_ROOT}.previous.$$"
    rm -rf "$previous"
    mv "$EXPORT_ROOT" "$previous" || fail "cannot move the previous bundle aside"
    old_batch="$previous"
fi
if ! python3 - "$stage" "$EXPORT_ROOT" <<'PY'
import os
import sys

stage, destination = sys.argv[1], sys.argv[2]
temporary = destination + '.next'
try:
    os.unlink(temporary)
except FileNotFoundError:
    pass
os.symlink(stage, temporary)
os.replace(temporary, destination)
PY
then
    fail "cannot activate staged bundle"
fi
for name in endpoints.json schema.json initial_rsg.json initial_variables.json \
    provided_resource_values.json; do
    [ -r "$EXPORT_ROOT/$name" ] || fail "activated bundle is missing $name"
done
if [ -n "$old_batch" ] && [ "$old_batch" != "$stage" ]; then
    rm -rf "$old_batch" || log "warning: could not remove the previous batch at $old_batch"
fi
trap - EXIT HUP INT TERM

log "export bundle ready in $EXPORT_ROOT"
