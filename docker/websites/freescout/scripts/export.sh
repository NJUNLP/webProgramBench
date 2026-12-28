#!/bin/sh
set -eu

# Export runs as root only to perform the atomic package swap in "/". Every
# PHP process that boots Laravel is executed as www-data, the same user as the
# web server and queue worker, so it can read/write the application's cache,
# logs and generated assets.

AS="runuser -u www-data --"

mkdir -p /var/lib/wcs-exports
stage=$(mktemp -d /var/lib/wcs-exports/batch.XXXXXX)
trap 'rm -rf "$stage"' EXIT HUP INT TERM

$AS php /opt/wcs/export-endpoints.php > "$stage/endpoints.raw.json"
python3 /opt/wcs/tools/filter.py /opt/wcs/endpoint-exclusions.json \
    < "$stage/endpoints.raw.json" > "$stage/endpoints.json"

# Failure-protection hook used by the acceptance check: fail after routes and
# before schema, leaving the previous delivered package untouched.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = 1 ]; then
    exit 23
fi

$AS env PGHOST="$DB_HOST" PGPORT="$DB_PORT" PGDATABASE="$DB_DATABASE" \
    PGUSER="$DB_USERNAME" PGPASSWORD="$DB_PASSWORD" \
    sh /opt/wcs/tools/schema.sh > "$stage/schema.json"
cp /opt/wcs/input/*.json "$stage/"
python3 /opt/wcs/validate-export.py "$stage"

ln -s "$stage" /exports.next
mv -Tf /exports.next /exports
trap - EXIT HUP INT TERM
