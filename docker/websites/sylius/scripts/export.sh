#!/bin/sh
# Build the complete Sylius AutoTestSuite input bundle inside the running
# website target service (the service carrying the
# io.webclonesuite.export-inputs="true" label).
#
# All work happens in a per-run staging directory next to /exports. Only after
# publish-exports.py has validated the whole batch (native route inventory,
# filtered endpoints, PostgreSQL schema plus two independent audits, and the
# byte-identical initial JSON files) is the staging directory swapped with
# /exports. A failure leaves the previous package untouched.
#
# Failure injection for acceptance:
#   WCS_EXPORT_FAIL_AFTER_STAGE=1|2|3|4  exit non-zero after that stage
#   WCS_EXPORT_PAUSE_BEFORE_PUBLISH=1    block at the publication boundary
set -eu

export WCS_WEBSITE_ID="${WCS_WEBSITE_ID:-sylius}"
input_dir="${WCS_INPUT_DIR:-/opt/wcs/input}"
output_target="${WCS_EXPORTS_DIR:-/exports}"
exclusions="${WCS_ENDPOINT_EXCLUSIONS:-/opt/wcs/endpoint-exclusions.json}"

cd /app
umask 022

# Remove staging directories left behind by killed runs whose PID is gone.
for stale in "${output_target}.staging."*; do
    [ -d "$stale" ] || continue
    stale_pid="${stale##*.}"
    case "$stale_pid" in
        ''|*[!0-9]*) continue ;;
    esac
    if ! kill -0 "$stale_pid" 2>/dev/null; then
        rm -rf -- "$stale"
    fi
done

# Clear a pause marker left by a killed acceptance run; publisher creates it
# again only after the next batch has been validated.
rm -f -- "${output_target}.paused"

staging="${output_target}.staging.$$"
mkdir -p "$staging"

cleanup() {
    if [ -d "$staging" ]; then
        rm -rf -- "$staging"
    fi
}
trap cleanup EXIT HUP INT TERM

fail_after="${WCS_EXPORT_FAIL_AFTER_STAGE:-0}"
stage_is() {
    if [ "$fail_after" = "$1" ]; then
        echo "export: injected failure after stage $1" >&2
        exit 1
    fi
}

echo "export: collecting native route registry (debug:router + OpenAPI)" >&2
php /opt/wcs/export-endpoints.php "$staging"
stage_is 1

echo "export: applying endpoint exclusions" >&2
python3 /opt/wcs/tools/filter.py "$exclusions" \
    < "$staging/endpoints.raw.json" > "$staging/endpoints.json"
stage_is 2

echo "export: exporting PostgreSQL schema (pg_catalog + information_schema + pg_dump)" >&2
sh /opt/wcs/export-schema.sh "$staging"
stage_is 3

echo "export: collecting the three initial JSON files" >&2
for name in initial_rsg.json initial_variables.json provided_resource_values.json; do
    cp "$input_dir/$name" "$staging/$name"
done
stage_is 4

# Match the collector's readable JSON before recording the bundle hashes.
for name in endpoints.json schema.json; do
    python3 -m json.tool --no-ensure-ascii --indent 2 "$staging/$name" "$staging/$name.formatted"
    mv "$staging/$name.formatted" "$staging/$name"
done

echo "export: validating and atomically publishing the bundle" >&2
python3 /opt/wcs/publish-exports.py "$staging" "$output_target" \
    --input-dir "$input_dir" \
    --exclusions "$exclusions" \
    --website "$WCS_WEBSITE_ID"

echo "export: published $output_target" >&2
