#!/bin/sh
# Produce the complete AutoTestSuite input bundle for Docspell.
#
# Run inside the running website entry container (selector website/target):
#   wcs-exp exec <workspace> website/target -- sh /opt/wcs/export.sh
#
# Every artifact is generated into a fresh staging batch and validated there.
# Only a complete, validated batch becomes visible through /exports, which is a
# symlink to /var/lib/wcs-exports/current. Replacing that symlink is the single
# publication step: a failure before it leaves the previous batch consumable,
# and a failure while generating never exposes new endpoints with an old schema.
#
# Bundle (/exports):
#   endpoints.json                  filtered native route inventory
#   endpoints.raw.json              unfiltered inventory for audit
#   endpoint-exclusions-report.json per-rule match/removal counts
#   schema.json                     PostgreSQL catalog document
#   initial_rsg.json                byte-identical copy of input/
#   initial_variables.json          byte-identical copy of input/
#   provided_resource_values.json   byte-identical copy of input/
#   openapi.native.yml              untouched OpenAPI document from the server
#   native-coverage.json            native vs runtime route reconciliation
#   native-generation.log           export diagnostics
#   verified-routes.json            runtime route facts used for the corrections
#   bundle.json                     batch id and sha256/byte size of every file
#
# Failure injection for acceptance:
#   WCS_EXPORT_FAIL_AFTER_ROUTES=1   fail after route filtering, before schema
#   WCS_EXPORT_FAIL_BEFORE_PUBLISH=1 fail after validation, before any pointer
#   WCS_EXPORT_FAIL_DURING_PUBLISH=1 fail after the new pointer is created but
#                                    before rename(2) activates it
# These precommit failures leave the previous batch consumable.
#   WCS_EXPORT_INTERRUPT_AFTER_PUBLISH=TERM (also HUP/INT): signal the shell
#     immediately after replacement, before the child returns. The new batch
#     must remain readable even though the caller receives an interruption.
#
# stdout contains only the final one-line JSON status; all diagnostics go to
# stderr.
set -eu

STAGE_ROOT="${WCS_EXPORT_STAGE_ROOT:-/var/lib/wcs-exports}"
EXPORT_ROOT="${WCS_EXPORT_DIR:-/exports}"
INPUT_DIR="${WCS_INPUT_DIR:-/opt/wcs/input}"
EXCLUSIONS="${WCS_EXCLUSIONS:-/opt/wcs/endpoint-exclusions.json}"
ENDPOINTS_EXPORTER="${WCS_EXPORT_ENDPOINTS:-/opt/wcs/export-endpoints.py}"
VERIFIED_ROUTES="${WCS_VERIFIED_ROUTES:-/opt/wcs/verified-routes.json}"
VALIDATOR="${WCS_EXPORT_VALIDATOR:-/opt/wcs/validate-export.py}"
TOOLS_DIR="${WCS_TOOLS_DIR:-/opt/wcs/tools}"
export WCS_WEBSITE_ID="${WCS_WEBSITE_ID:-docspell}"

log() { printf '%s\n' "[wcs-export] $*" >&2; }
fail() { log "ERROR: $*"; exit 1; }

[ -f "$EXCLUSIONS" ] || fail "missing exclusion rules at $EXCLUSIONS"
[ -f "$ENDPOINTS_EXPORTER" ] || fail "missing endpoint exporter at $ENDPOINTS_EXPORTER"
[ -f "$VERIFIED_ROUTES" ] || fail "missing verified route facts at $VERIFIED_ROUTES"
[ -f "$VALIDATOR" ] || fail "missing bundle validator at $VALIDATOR"
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
    [ -f "$INPUT_DIR/$name" ] || fail "missing $INPUT_DIR/$name"
done

mkdir -p "$STAGE_ROOT"
stage=$(mktemp -d "$STAGE_ROOT/batch.XXXXXX")
current="$STAGE_ROOT/current"
cleanup() {
    # The child can commit before the shell observes its result (including a
    # deferred signal while waiting). The pointer, not a shell acknowledgement
    # flag, is the authoritative commit record. Never remove its active batch.
    active=$(readlink "$current" 2>/dev/null || true)
    if [ "$active" != "$stage" ]; then
        rm -rf "$stage"
    fi
    rm -f "$current.next" "$STAGE_ROOT/next.$$"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# 1. Native route inventory: the OpenAPI document served by the application
#    plus the runtime-only corrections in verified-routes.json.
log "exporting the native OpenAPI inventory and verified runtime routes"
if ! python3 "$ENDPOINTS_EXPORTER" "$stage" > "$stage/endpoints.raw.json"; then
    fail "endpoint export failed"
fi
grep -q '"endpoints"' "$stage/endpoints.raw.json" || fail "endpoint export produced no endpoints array"

log "applying adapter exclusion rules"
if ! python3 "$TOOLS_DIR/filter.py" "$EXCLUSIONS" \
        < "$stage/endpoints.raw.json" > "$stage/endpoints.json"; then
    fail "endpoint filtering failed"
fi

# Failure-injection point used by the acceptance suite to prove that a partial
# export never becomes visible.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = "1" ]; then
    fail "injected failure after route generation (WCS_EXPORT_FAIL_AFTER_ROUTES=1)"
fi

# 2. PostgreSQL full-text-search migrations are executed by joex as its first
#    queued job, so they may still be running when the restserver is healthy.
#    Wait for their tables rather than publishing a schema that only looks
#    complete.
log "waiting for the PostgreSQL full-text-search schema"
attempt=0
while [ "$attempt" -lt 300 ]; do
    if psql -XAtq -v ON_ERROR_STOP=1 \
            -c "select (to_regclass('public.ftspsql_search') is not null and to_regclass('public.flyway_fts_history') is not null)" \
            2>/dev/null | grep -qx t; then
        break
    fi
    attempt=$((attempt + 1))
    sleep 1
done
if [ "$attempt" -ge 300 ]; then
    fail "PostgreSQL FTS tables were not created within 300s; joex full-text-index migration did not complete"
fi
log "full-text-search schema is present after ${attempt}s"

# 3. PostgreSQL system catalogs through the shared read-only exporter.
log "exporting schema from PostgreSQL catalogs"
if ! sh "$TOOLS_DIR/schema.sh" > "$stage/schema.json"; then
    fail "schema export failed"
fi
[ -s "$stage/schema.json" ] || fail "schema export produced no document"

# 4. Initial-state files are copied byte for byte, including zero-byte files.
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
    cp "$INPUT_DIR/$name" "$stage/$name" || fail "cannot copy $INPUT_DIR/$name"
    cmp -s "$INPUT_DIR/$name" "$stage/$name" || fail "$name is not byte-identical after copy"
done

cp "$VERIFIED_ROUTES" "$stage/verified-routes.json"

# 5. Validate the complete staged batch before it may be consumed.
# Match the collector's readable JSON before recording the bundle hashes.
for name in endpoints.json schema.json; do
    python3 -m json.tool --no-ensure-ascii --indent 2 "$stage/$name" "$stage/$name.formatted"
    mv "$stage/$name.formatted" "$stage/$name"
done

log "validating the staged batch"
if ! python3 "$VALIDATOR" "$stage" "$EXCLUSIONS" "$INPUT_DIR"; then
    fail "staged batch validation failed"
fi

# 5b. Record the batch identity and the hashes of every delivered artifact so
#     consumers can prove that a copy contains one coherent batch and that a
#     failed copy-out did not mix files from different runs.
if ! python3 - "$stage" "$WCS_WEBSITE_ID" <<'PY'
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

stage = Path(sys.argv[1])
website = sys.argv[2]
names = (
    "endpoints.json",
    "endpoints.raw.json",
    "endpoint-exclusions-report.json",
    "schema.json",
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
    "openapi.native.yml",
    "native-coverage.json",
    "native-generation.log",
    "verified-routes.json",
)
files = {}
for name in names:
    data = (stage / name).read_bytes()
    files[name] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
receipt = {
    "version": 1,
    "website": website,
    "batch": stage.name,
    "created": datetime.now(timezone.utc).isoformat(),
    "files": files,
}
(stage / "bundle.json").write_text(json.dumps(receipt, indent=2) + "\n")
PY
then
    fail "could not write the batch receipt"
fi

# Failure-injection point around the publication boundary: everything below
# this line only makes the already validated batch visible.
if [ "${WCS_EXPORT_FAIL_BEFORE_PUBLISH:-0}" = "1" ]; then
    fail "injected failure before publication (WCS_EXPORT_FAIL_BEFORE_PUBLISH=1)"
fi

# 6. Publish. /exports is a stable symlink to $current; replacing the $current
#    symlink with rename(2) swaps the whole batch atomically. Do not use mv
#    here: with a symlink-to-directory destination, mv may move the source
#    inside the destination.
moved_root=""
if [ ! -L "$EXPORT_ROOT" ]; then
    if [ -e "$EXPORT_ROOT" ]; then
        moved_root="${EXPORT_ROOT}.previous.$$"
        rm -rf "$moved_root"
        mv "$EXPORT_ROOT" "$moved_root" || fail "cannot move the previous export root aside"
        old_batch="$moved_root"
    fi
    ln -s "$current" "$EXPORT_ROOT" || fail "cannot create the export symlink"
fi
if [ -z "${old_batch:-}" ]; then
    old_batch=$(readlink -f "$current" 2>/dev/null || true)
fi

if ! python3 - "$stage" "$current" <<'PY'
import os
import signal
import sys

stage, pointer = sys.argv[1], sys.argv[2]
interrupt = os.environ.get("WCS_EXPORT_INTERRUPT_AFTER_PUBLISH")
if interrupt not in (None, "", "HUP", "INT", "TERM"):
    raise SystemExit("invalid WCS_EXPORT_INTERRUPT_AFTER_PUBLISH signal")
temporary = pointer + ".next"
try:
    os.unlink(temporary)
except FileNotFoundError:
    pass
os.symlink(stage, temporary)
# Failure-injection point at the publication boundary: the new pointer exists
# but has not been swapped in. The previous batch must remain active.
if os.environ.get("WCS_EXPORT_FAIL_DURING_PUBLISH") == "1":
    raise SystemExit(25)
os.replace(temporary, pointer)
# Deterministic regression for a signal deferred until the shell's wait ends:
# commit has happened, but no parent-shell success flag/trap disarm has run.
if interrupt:
    print("injected post-replacement interruption: " + interrupt, file=sys.stderr)
    os.kill(os.getppid(), getattr(signal, "SIG" + interrupt))
    raise SystemExit(26)
PY
then
    if [ -n "$moved_root" ] && [ ! -e "$EXPORT_ROOT" ]; then
        mv "$moved_root" "$EXPORT_ROOT" || log "warning: could not restore $EXPORT_ROOT"
    fi
    fail "cannot activate the staged batch"
fi
[ -L "$EXPORT_ROOT" ] || fail "the export root $EXPORT_ROOT is not the expected symlink"
trap - EXIT HUP INT TERM

for name in endpoints.json schema.json initial_rsg.json initial_variables.json \
    provided_resource_values.json endpoints.raw.json native-coverage.json bundle.json; do
    [ -r "$EXPORT_ROOT/$name" ] || fail "activated batch is missing $name"
done

# Drop only this site's superseded batch directory.
case "$old_batch" in
    "$STAGE_ROOT"/batch.*)
        [ "$old_batch" = "$stage" ] || rm -rf "$old_batch" ;;
esac
case "$old_batch" in
    "$EXPORT_ROOT".previous.*)
        rm -rf "$old_batch" ;;
esac

log "export bundle ready at $EXPORT_ROOT -> $(readlink "$EXPORT_ROOT")"
printf '%s\n' "{\"website\":\"${WCS_WEBSITE_ID}\",\"status\":\"ready\",\"export_root\":\"${EXPORT_ROOT}\"}"
