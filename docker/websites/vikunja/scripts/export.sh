#!/bin/sh
# Export the complete WCS input package from a running Vikunja target.
#
# Everything is built in a private staging directory next to the active batch.
# Only after route reconciliation, schema export, initial-file collection and
# validation succeed is the *directory* published:
#
#   /exports -> /var/lib/wcs-exports/current   (permanent symlink, never swapped)
#   current <-> batch.XXXXXX                   (one renameat2 RENAME_EXCHANGE)
#
# The symlink itself never changes; the exchange is atomic, so a consumer
# resolving /exports sees either the previous validated package or the complete
# new one - never a mix of the two.  There is no multi-step fallback: if the
# exchange syscall is unavailable or fails, the export fails and the previous
# package is untouched.  The superseded batch is retained after the exchange;
# it is not deleted while a consumer archive could still be reading it.
#
# Endpoint facts:
#   * runtime Echo registry (official router) -> routes.native.json +
#     endpoints.raw.json, enriched with live Huma operations;
#   * live /api/v2/openapi.json -> openapi.native.json, reconciled strictly;
#   * live /api/v1/docs.json -> swagger.native.json, cross-check only.
#
# Failure injection used by the regression tests:
#   WCS_EXPORT_FAIL_AFTER_ROUTES=1     mid generation (existing)
#   WCS_EXPORT_FAIL_DURING_STAGING=1   midway through publication staging
#   WCS_EXPORT_FAIL_BEFORE_COMMIT=1    staged+validated, immediately before
#                                      the atomic exchange
#   WCS_EXPORT_FAIL_BEFORE_DELIVERY=1  legacy alias for BEFORE_COMMIT
#   WCS_EXPORT_FAIL_AFTER_COMMIT=1     immediately after the exchange
#   WCS_EXPORT_PAUSE_BEFORE_COMMIT=N   sleep N seconds before the exchange
#   WCS_EXPORT_PAUSE_AFTER_COMMIT=N    sleep N seconds after the exchange
#                                      (interruption tests kill the process)
#
# stdout carries a single JSON batch summary (export_root is the public
# /exports path; hashes come from the resolved, final directory); all progress
# and diagnostics go to stderr (framework stderr is preserved in
# native-generation.log).
set -eu

PUBLIC_ROOT="${WCS_EXPORT_ROOT:-/exports}"
INPUT_DIR="${WCS_EXPORT_INPUT_DIR:-/opt/wcs/input}"
ROUTES_EXPORT="${WCS_VIKUNJA_ROUTES_EXPORT:-/usr/local/bin/vikunja-routes-export}"
ENDPOINT_TOOLS="${WCS_ENDPOINT_TOOLS:-/opt/wcs/tools}"
EXCLUSIONS="${WCS_ENDPOINT_EXCLUSIONS:-/opt/wcs/endpoint-exclusions.json}"
RECONCILE_SCRIPT="${WCS_RECONCILE_SCRIPT:-/opt/wcs/reconcile-swagger.py}"
VALIDATE_SCRIPT="${WCS_VALIDATE_SCRIPT:-/opt/wcs/validate-export.py}"
PUBLISH_SCRIPT="${WCS_EXPORT_PUBLISH_SCRIPT:-/opt/wcs/export-publish.py}"
BASE_URL="${WCS_EXPORT_BASE_URL:-http://127.0.0.1}"
WEBSITE_ID="${WCS_WEBSITE_ID:-vikunja}"

DELIVERABLES="endpoints.json schema.json initial_rsg.json initial_variables.json provided_resource_values.json endpoints.raw.json native-coverage.json routes.native.json openapi.native.json swagger.native.json native-generation.log"

log() { printf '[export] %s\n' "$*" >&2; }
fail() { log "ERROR: $*"; exit 1; }

if [ ! -x "$ROUTES_EXPORT" ]; then
    fail "route exporter is missing or not executable: $ROUTES_EXPORT"
fi
if [ ! -r "$EXCLUSIONS" ]; then
    fail "endpoint exclusions file is missing: $EXCLUSIONS"
fi
if [ ! -d "$INPUT_DIR" ]; then
    fail "input directory is missing: $INPUT_DIR"
fi
if [ ! -r "$PUBLISH_SCRIPT" ]; then
    fail "publication helper is missing: $PUBLISH_SCRIPT"
fi

# Resolve the configured public root once.  In the image /exports is a
# permanent symlink to /var/lib/wcs-exports/current; CURRENT is the real
# directory that gets exchanged.  A real directory is also accepted for local
# tests and for configuring another writable layout.
if [ -L "$PUBLIC_ROOT" ]; then
    CURRENT=$(readlink -f "$PUBLIC_ROOT") \
        || fail "cannot resolve the export root symlink: $PUBLIC_ROOT"
elif [ -e "$PUBLIC_ROOT" ] && [ ! -d "$PUBLIC_ROOT" ]; then
    fail "$PUBLIC_ROOT is not a directory"
else
    CURRENT="$PUBLIC_ROOT"
fi
if [ -z "$CURRENT" ]; then
    fail "cannot resolve the export root: $PUBLIC_ROOT"
fi
STAGE_ROOT="${WCS_EXPORT_STAGE_ROOT:-$(dirname "$CURRENT")}"

mkdir -p "$CURRENT" "$STAGE_ROOT" || fail "cannot create export directories"
if [ -L "$CURRENT" ] || [ ! -d "$CURRENT" ]; then
    fail "resolved export root is not a real directory: $CURRENT"
fi

# Serialise exports.  The staging directory and the active batch share one
# writable parent, which is also where the atomic exchange happens.
if command -v flock >/dev/null 2>&1; then
    exec 9>"$STAGE_ROOT/.publish.lock"
    if ! flock -n 9; then
        fail "another export is already publishing"
    fi
fi

STAGE=$(mktemp -d "$STAGE_ROOT/batch.XXXXXX")
LOG="$STAGE/native-generation.log"
: > "$LOG"
COMMITTED=0
WORK=""

cleanup() {
    status=$?
    if [ "$COMMITTED" = "1" ]; then
        log "export committed; $PUBLIC_ROOT resolves to the complete new batch"
    else
        # This staging directory was never published; no consumer can refer to
        # it.  A committed run never reaches this branch, so superseded batches
        # are not deleted while a reader could still hold them.
        if [ "${WCS_KEEP_EXPORT_STAGING:-0}" = "1" ] && [ -d "$STAGE" ]; then
            log "keeping failed staging directory: $STAGE"
        else
            rm -rf "$STAGE" 2>/dev/null || true
        fi
        if [ "$status" -ne 0 ]; then
            log "export failed (status $status); no new batch was published"
        fi
    fi
    [ -n "$WORK" ] && rm -rf "$WORK" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

WORK=$(mktemp -d "${TMPDIR:-/tmp}/wcs-vikunja-export.XXXXXX")

log "exporting runtime Echo route registry"
# Vikunja's logger defaults to stdout; force it to stderr so endpoints.raw.json
# contains JSON only.  Framework diagnostics are preserved in the export log.
VIKUNJA_LOG_STANDARD=stderr VIKUNJA_LOG_LEVEL=WARNING \
    "$ROUTES_EXPORT" --native "$STAGE/routes.native.json" \
    > "$WORK/routes.contract.json" 2>> "$LOG"

# Failure injection point for the verification scenario: after route export but
# before any other artefact is produced.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = "1" ]; then
    fail "injected failure after route generation (WCS_EXPORT_FAIL_AFTER_ROUTES=1)"
fi

log "fetching live Huma OpenAPI and static Swagger documents"
curl --noproxy '*' -fsS "$BASE_URL/api/v2/openapi.json" \
    -o "$STAGE/openapi.native.json" 2>> "$LOG"
curl --noproxy '*' -fsS "$BASE_URL/api/v1/docs.json" \
    -o "$STAGE/swagger.native.json" 2>> "$LOG"

log "reconciling runtime registry with native API documents"
python3 "$RECONCILE_SCRIPT" \
    --registry "$WORK/routes.contract.json" \
    --openapi "$STAGE/openapi.native.json" \
    --swagger "$STAGE/swagger.native.json" \
    --endpoints-output "$STAGE/endpoints.raw.json" \
    --coverage-output "$STAGE/native-coverage.json" \
    --website "$WEBSITE_ID" 2>> "$LOG"

log "applying endpoint exclusions"
python3 "$ENDPOINT_TOOLS/filter.py" "$EXCLUSIONS" \
    < "$STAGE/endpoints.raw.json" > "$STAGE/endpoints.json" 2>> "$LOG"

log "exporting PostgreSQL schema"
WCS_WEBSITE_ID="$WEBSITE_ID" sh "$ENDPOINT_TOOLS/schema.sh" \
    > "$STAGE/schema.json" 2>> "$LOG"

# Failure injection midway through the publication staging directory: only some
# deliverables exist at this point, so this proves the stage is never exposed.
if [ "${WCS_EXPORT_FAIL_DURING_STAGING:-0}" = "1" ]; then
    fail "injected failure during publication staging (WCS_EXPORT_FAIL_DURING_STAGING=1)"
fi

log "collecting initial JSON files byte-for-byte"
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
    if [ ! -f "$INPUT_DIR/$name" ]; then
        fail "input file is missing: $INPUT_DIR/$name"
    fi
    cp "$INPUT_DIR/$name" "$STAGE/$name"
    cmp -s "$INPUT_DIR/$name" "$STAGE/$name" \
        || fail "$name is not byte-identical after copy"
done

# Match the collector's readable JSON before recording the bundle hashes.
for name in endpoints.json schema.json; do
    python3 -m json.tool --no-ensure-ascii --indent 2 "$STAGE/$name" "$STAGE/$name.formatted"
    mv "$STAGE/$name.formatted" "$STAGE/$name"
done

log "validating staged bundle"
python3 "$VALIDATE_SCRIPT" \
    --work-dir "$STAGE" \
    --input-dir "$INPUT_DIR" \
    --exclusions "$EXCLUSIONS" \
    --website "$WEBSITE_ID" 2>> "$LOG"

for name in $DELIVERABLES; do
    if [ ! -f "$STAGE/$name" ]; then
        fail "staged deliverable is missing: $name"
    fi
done

# Stable consumer-facing modes: the whole directory is published as-is, so
# normalise it before the exchange.
chmod 0755 "$STAGE"
for name in $DELIVERABLES; do
    chmod 0644 "$STAGE/$name" 2>/dev/null || true
done

if [ "${WCS_EXPORT_FAIL_BEFORE_COMMIT:-0}" = "1" ] \
        || [ "${WCS_EXPORT_FAIL_BEFORE_DELIVERY:-0}" = "1" ]; then
    fail "injected failure before publication commit; previous package kept"
fi
if [ "${WCS_EXPORT_PAUSE_BEFORE_COMMIT:-0}" != "0" ]; then
    log "pausing before publication commit for ${WCS_EXPORT_PAUSE_BEFORE_COMMIT}s"
    sleep "$WCS_EXPORT_PAUSE_BEFORE_COMMIT"
fi

log "exchanging the staged batch with the active batch atomically"
if ! PUBLICATION=$(python3 "$PUBLISH_SCRIPT" \
        --stage "$STAGE" \
        --current "$CURRENT" 2>> "$LOG"); then
    tail -n 20 "$LOG" >&2 || true
    fail "publication failed; previous package kept"
fi
COMMITTED=1
# Post-swap diagnostics belong to the live batch, never to the superseded one.
LOG="$CURRENT/native-generation.log"

# Retain the superseded package.  It is no longer reachable through /exports,
# but a consumer archive that started before the exchange may still hold a
# directory descriptor or file handles into it; deleting it here could abort
# that archive.  The default workflow copies out only after a successful
# export, so retained batches can be pruned by the container lifecycle/reset.
RETIRED="$STAGE_ROOT/retired.$(date -u +%Y%m%dT%H%M%SZ).$$"
if mv -T "$STAGE" "$RETIRED" 2>/dev/null; then
    log "superseded batch retained at $RETIRED"
else
    log "superseded batch retained at $STAGE"
    RETIRED="$STAGE"
fi

if [ "${WCS_EXPORT_FAIL_AFTER_COMMIT:-0}" = "1" ]; then
    fail "injected failure immediately after publication commit (WCS_EXPORT_FAIL_AFTER_COMMIT=1)"
fi
if [ "${WCS_EXPORT_PAUSE_AFTER_COMMIT:-0}" != "0" ]; then
    log "pausing after publication commit for ${WCS_EXPORT_PAUSE_AFTER_COMMIT}s"
    sleep "$WCS_EXPORT_PAUSE_AFTER_COMMIT"
fi

if [ -L "$CURRENT" ] || [ ! -d "$CURRENT" ]; then
    fail "active export directory is not a real directory after commit: $CURRENT"
fi

log "export delivered to $PUBLIC_ROOT (active batch $CURRENT)"

# Single JSON document on stdout.  Hashes are read from the final resolved
# directory after the exchange; no diagnostics are written into it afterwards.
python3 - "$PUBLIC_ROOT" "$CURRENT" "$WEBSITE_ID" "$INPUT_DIR/provided_resource_values.json" "$PUBLICATION" "$RETIRED" <<'PY'
import hashlib
import json
import os
import sys

public_root, resolved_root, website, provided, publication, retired = sys.argv[1:7]
names = [
    "endpoints.json",
    "schema.json",
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
    "endpoints.raw.json",
    "native-coverage.json",
    "routes.native.json",
    "openapi.native.json",
    "swagger.native.json",
    "native-generation.log",
]

files = {}
for name in names:
    path = os.path.join(resolved_root, name)
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    files[name] = {"sha256": digest.hexdigest(), "bytes": os.path.getsize(path)}

initial_state = "zero_seed" if os.path.getsize(provided) == 0 else "provided_resources"
published = json.loads(publication)
print(
    json.dumps(
        {
            "website": website,
            "export_root": public_root,
            "resolved_export_root": resolved_root,
            "initial_state": initial_state,
            "publication": {
                "method": published.get("method"),
                "atomic": bool(published.get("atomic")),
            },
            "superseded_batch": retired,
            "files": files,
        },
        separators=(",", ":"),
    )
)
PY
