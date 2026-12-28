#!/bin/sh
# Produce the complete AutoTestSuite input bundle for Plane inside the api
# container (the Django URL registry exists only in the Django process).
#
# Bundle contents (/exports):
#   endpoints.json                    filtered native Django+Live inventory
#   endpoints.raw.json                unfiltered audit inventory
#   endpoints.native-generation.log   raw stderr of the native enumeration
#   live-routes.manifest.json         native Live router manifest (audit)
#   schema.json                       PostgreSQL catalog document
#   initial_rsg.json                  byte-identical copy of input/
#   initial_variables.json            byte-identical copy of input/
#   provided_resource_values.json     byte-identical copy of input/
#
# Everything is written to a fresh staging directory and validated there.
# Only a complete, validated batch is published, via a single atomic rename of
# the /exports symlink. A failure at any point before the rename leaves the
# previous coherent batch in place; the first export has no consumable package
# at all. A failure or signal after the rename must leave the new batch
# readable, so the cleanup trap only removes an unpublished stage.
set -eu

EXPORTS_ROOT="${WCS_EXPORTS_ROOT:-/var/lib/wcs-exports}"
INPUT_DIR="${WCS_INPUT_DIR:-/opt/wcs/input}"
EXCLUSIONS="${WCS_EXCLUSIONS:-/opt/wcs/endpoint-exclusions.json}"
EXPORTS_LINK="${WCS_EXPORTS_LINK:-/exports}"

log() { printf '%s\n' "export: $*" >&2; }
fail() { log "ERROR: $*"; exit 1; }

mkdir -p "$EXPORTS_ROOT"
stage=$(mktemp -d "$EXPORTS_ROOT/batch.XXXXXX")
generation_log="$stage/endpoints.native-generation.log"

# ``published`` becomes 1 immediately before the rename(2) that makes the
# stage live. The EXIT trap must never delete the directory /exports points
# at, so only an unpublished stage is removed. Keeping an unpublished stage on
# a signal that races the rename is deliberate: a leaked batch is harmless,
# a dangling /exports is not.
published=0
cleanup() {
    status=$?
    if [ "$published" != 1 ]; then
        if [ -s "$generation_log" ]; then
            log "native endpoint generation diagnostics:"
            cat "$generation_log" >&2 || true
        fi
        rm -f "$EXPORTS_LINK.next" || true
        rm -rf "$stage" || true
    fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' HUP INT TERM

# 1. Native Django resolver registry + native Live compiled-router manifest ->
#    raw audit inventory, then exclusions.  The Live manifest is copied into the
#    same staging batch and the exporter reads that staged copy, so the audit
#    artifact and the exported operations come from one immutable snapshot.  The
#    native stderr is preserved inside the batch and replayed on failure.
LIVE_MANIFEST="${WCS_LIVE_ROUTES_MANIFEST:-/var/lib/wcs/live-routes/live-routes.json}"
if [ ! -r "$LIVE_MANIFEST" ]; then
    fail "live route manifest missing: $LIVE_MANIFEST"
fi
cp "$LIVE_MANIFEST" "$stage/live-routes.manifest.json" \
    || fail "cannot copy live route manifest"
if ! WCS_LIVE_ROUTES_MANIFEST="$stage/live-routes.manifest.json" \
    python3 /opt/wcs/export-endpoints.py > "$stage/endpoints.raw.json" 2> "$generation_log"; then
    fail "endpoint enumeration failed"
fi

python3 /opt/wcs/tools/filter.py "$EXCLUSIONS" < "$stage/endpoints.raw.json" > "$stage/endpoints.json" \
    || fail "endpoint filtering failed"

# Failure-injection point for the acceptance suite: abort after routes and
# before schema, so the previous validated batch must survive untouched.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = "1" ]; then
    log "injected failure after route generation (WCS_EXPORT_FAIL_AFTER_ROUTES=1)"
    exit 23
fi

# 2. PostgreSQL system catalogs, read-only session.
sh /opt/wcs/tools/schema.sh > "$stage/schema.json" || fail "schema export failed"

# 3. Initial documents are copied byte for byte, including empty files.
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
    cp "$INPUT_DIR/$name" "$stage/$name" || fail "cannot copy $INPUT_DIR/$name"
    cmp -s "$INPUT_DIR/$name" "$stage/$name" || fail "$name is not byte-identical after copy"
done

# 4. Validate the complete staged batch before it becomes consumable.
# Match the collector's readable JSON before recording the bundle hashes.
for name in endpoints.json schema.json; do
    python3 -m json.tool --no-ensure-ascii --indent 2 "$stage/$name" "$stage/$name.formatted"
    mv "$stage/$name.formatted" "$stage/$name"
done

python3 /opt/wcs/validate-export.py "$stage" "$EXCLUSIONS" "$INPUT_DIR" >&2 \
    || fail "staged batch validation failed"

# Failure-injection point at the delivery boundary: generation and validation
# succeeded, but the batch must not be published.
if [ "${WCS_EXPORT_FAIL_BEFORE_PUBLISH:-0}" = "1" ]; then
    log "injected failure before publish (WCS_EXPORT_FAIL_BEFORE_PUBLISH=1)"
    exit 24
fi

# 5. Activate with rename(2) through os.replace(): /exports flips from the
#    previous batch to the staged batch atomically. Do not use `mv` here: a
#    destination that is a symlink to a directory can be treated as that
#    directory, which would move the new batch inside the old one.
#
#    `published` is raised before the call because a signal may be delivered
#    immediately after the rename inside the Python process; in that window
#    deleting the stage would leave a dangling /exports. If the call fails the
#    flag is lowered again and the staged batch is discarded.
published=1
if ! python3 - "$stage" "$EXPORTS_LINK" <<'PY'
import os
import sys

stage, destination = sys.argv[1], sys.argv[2]
temporary = destination + ".next"
try:
    os.unlink(temporary)
except FileNotFoundError:
    pass
os.symlink(stage, temporary)
os.replace(temporary, destination)
PY
then
    published=0
    fail "cannot activate staged batch"
fi

for name in endpoints.json schema.json initial_rsg.json initial_variables.json \
    provided_resource_values.json; do
    [ -r "$EXPORTS_LINK/$name" ] || fail "activated batch is missing $name"
done

# Failure-injection point immediately after the pointer switch: the new batch
# is already live and must remain complete and readable even though the export
# reports failure.
if [ "${WCS_EXPORT_FAIL_AFTER_PUBLISH:-0}" = "1" ]; then
    log "injected failure after publish (WCS_EXPORT_FAIL_AFTER_PUBLISH=1)"
    exit 25
fi

log "export batch ready in $EXPORTS_LINK"
