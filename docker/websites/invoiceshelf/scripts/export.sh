#!/bin/sh
# Produce the complete AutoTestSuite input bundle for InvoiceShelf.
#
# Run inside the running target container (selector website/target):
#   wcs-exp exec <workspace> website/target -- sh /opt/wcs/export.sh
#
# Every artifact is generated into a staging directory first and validated
# there; only a complete, validated bundle becomes visible at /exports. A
# failed run exits non-zero and leaves the previous bundle untouched.
#
# /exports is a stable symlink to /var/lib/wcs-exports/current. The bundle is
# switched by renaming that symlink inside its writable parent, which is an
# atomic directory swap performed as www-data (the container user). Writing
# the bundle directly under /exports is not possible because its parent / is
# not writable by the application user.
#
# Output (/exports):
#   endpoints.json                 filtered native route inventory
#   endpoints.raw.json             unfiltered audit inventory
#   schema.json                    PostgreSQL catalog document
#   initial_rsg.json               byte-identical copy of input/
#   initial_variables.json         byte-identical copy of input/
#   provided_resource_values.json  byte-identical copy of input/
# Audit and diagnostics:
#   routes.native.json             exact route:list --json output
#   routes.crosscheck.json         Route::getRoutes() second source
#   native-generation.log          stderr of route:list
#   diagnostics/endpoint-filter-report.json
#   diagnostics/openapi-legacy.json (when public/openapi.json exists)
set -eu

EXPORT_ROOT="${WCS_EXPORT_DIR:-/exports}"
EXPORT_BASE="${WCS_EXPORT_BASE:-/var/lib/wcs-exports}"
INPUT_DIR="${WCS_INPUT_DIR:-/opt/wcs/input}"
EXCLUSIONS="${WCS_EXCLUSIONS:-/opt/wcs/endpoint-exclusions.json}"
ENDPOINTS_EXPORTER="${WCS_EXPORT_ENDPOINTS:-/opt/wcs/export-endpoints.php}"
CROSSCHECK_EXPORTER="${WCS_EXPORT_CROSSCHECK:-/opt/wcs/export-routes-crosscheck.php}"
VALIDATOR="${WCS_EXPORT_VALIDATOR:-/opt/wcs/validate-export.py}"
SCHEMA_EXPORTER="${WCS_EXPORT_SCHEMA:-/opt/wcs/tools/schema.sh}"
FILTER="${WCS_EXPORT_FILTER:-/opt/wcs/tools/filter.py}"
WEBSITE_ID="${WCS_WEBSITE_ID:-invoiceshelf}"

log() { printf '%s\n' "[wcs-export] $*" >&2; }
fail() { log "ERROR: $*"; exit 1; }

[ -f "$EXCLUSIONS" ] || fail "missing exclusion rules at $EXCLUSIONS"
[ -f "$ENDPOINTS_EXPORTER" ] || fail "missing endpoint exporter at $ENDPOINTS_EXPORTER"
[ -f "$CROSSCHECK_EXPORTER" ] || fail "missing route crosscheck at $CROSSCHECK_EXPORTER"
[ -f "$VALIDATOR" ] || fail "missing validator at $VALIDATOR"
[ -f "$FILTER" ] || fail "missing endpoint filter at $FILTER"
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
    [ -f "$INPUT_DIR/$name" ] || fail "missing $INPUT_DIR/$name"
done

# The shared schema exporter calls psql, which reads the PG* variables. The
# application is configured through Laravel's DB_* names, so derive the psql
# connection from them when the image does not provide PG* directly.
export PGHOST="${PGHOST:-${DB_HOST:-database}}"
export PGPORT="${PGPORT:-${DB_PORT:-5432}}"
export PGDATABASE="${PGDATABASE:-${DB_DATABASE:-website}}"
export PGUSER="${PGUSER:-${DB_USERNAME:-website}}"
export PGPASSWORD="${PGPASSWORD:-${DB_PASSWORD:-website}}"

[ -d "$EXPORT_BASE" ] || fail "missing export base directory $EXPORT_BASE"
resolved_root="$(readlink -f "$EXPORT_ROOT")" || fail "cannot resolve $EXPORT_ROOT"
resolved_current="$(readlink -f "$EXPORT_BASE/current")" || fail "cannot resolve $EXPORT_BASE/current"
[ "$resolved_root" = "$resolved_current" ] || fail \
    "$EXPORT_ROOT resolves to $resolved_root, not to $EXPORT_BASE/current ($resolved_current)"

STAGE="$(mktemp -d "$EXPORT_BASE/batch.XXXXXX")" || fail "cannot create a staging directory"
cleanup() { rm -rf "$STAGE"; }
trap cleanup EXIT HUP INT TERM

cd /var/www/html

# 1. Native route inventory (official route:list command, preserved verbatim).
log "generating endpoints from php artisan route:list --json"
if ! php "$ENDPOINTS_EXPORTER" "$STAGE" > "$STAGE/endpoints.raw.json"; then
    fail "endpoint generation failed"
fi

# 2. Apply the adapter exclusions with the shared filter implementation.
if ! python3 "$FILTER" "$EXCLUSIONS" \
        < "$STAGE/endpoints.raw.json" > "$STAGE/endpoints.json"; then
    fail "endpoint filtering failed"
fi

# Failure-injection point used by the acceptance suite to prove that a partial
# export never replaces the previous validated bundle.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = "1" ]; then
    fail "injected failure after route generation (WCS_EXPORT_FAIL_AFTER_ROUTES=1)"
fi

# 3. Independent second route source (Route::getRoutes()).
log "generating the Route::getRoutes() crosscheck inventory"
if ! php "$CROSSCHECK_EXPORTER" > "$STAGE/routes.crosscheck.json"; then
    fail "route crosscheck generation failed"
fi

# 4. PostgreSQL system catalogs.
log "generating schema from PostgreSQL catalogs"
if ! sh "$SCHEMA_EXPORTER" > "$STAGE/schema.json"; then
    fail "schema generation failed"
fi

# 5. Initial-state files are copied byte for byte from the adapter input.
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
    cp "$INPUT_DIR/$name" "$STAGE/$name"
    cmp -s "$INPUT_DIR/$name" "$STAGE/$name" || fail "$name is not byte-identical after copy"
done

# 6. Validate the complete staged bundle before it can be consumed.
log "validating the staged bundle"
if ! python3 "$VALIDATOR" "$STAGE" "$EXCLUSIONS" "$WEBSITE_ID" "$INPUT_DIR"; then
    fail "staged bundle validation failed"
fi

# 7. Activate the bundle by atomically replacing the bundle symlink.
PREVIOUS="$(readlink -f "$EXPORT_BASE/current")"
ln -sfn "$STAGE" "$EXPORT_BASE/current.next" || fail "could not prepare the bundle switch"
if ! mv -Tf "$EXPORT_BASE/current.next" "$EXPORT_BASE/current"; then
    fail "could not activate the staged bundle"
fi
trap - EXIT HUP INT TERM

# Remove the superseded batch after the switch; the initial empty directory is
# kept as documentation of a fresh container.
case "$PREVIOUS" in
    "$EXPORT_BASE"/batch.*)
        rm -rf "$PREVIOUS" || log "warning: could not remove the previous bundle at $PREVIOUS"
        ;;
esac

log "export bundle ready at $EXPORT_ROOT ($(readlink -f "$EXPORT_ROOT"))"
