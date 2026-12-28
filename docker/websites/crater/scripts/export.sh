#!/bin/sh
set -eu

# Build one complete export batch in a private staging directory, validate it,
# and only then publish it atomically as /exports. A failure at any point keeps
# the previous valid batch untouched; stdout stays free of logs.

mkdir -p /var/lib/wcs-exports

if [ "$(id -u)" = "0" ]; then
    # Export runs artisan as www-data; never leave root-owned framework files
    # behind for the web process.
    chown -R www-data:www-data /var/www/storage /var/www/bootstrap/cache 2>/dev/null || true
fi

stage=$(mktemp -d /var/lib/wcs-exports/batch.XXXXXX)

if [ "$(id -u)" = "0" ]; then
    chown www-data:www-data "$stage"
fi

trap 'rm -rf "$stage"' EXIT HUP INT TERM

if [ "$(id -u)" = "0" ]; then
    runuser -u www-data -- php /opt/wcs/export-endpoints.php "$stage" > "$stage/endpoints.raw.json"
else
    php /opt/wcs/export-endpoints.php "$stage" > "$stage/endpoints.raw.json"
fi

python3 /opt/wcs/tools/filter.py /opt/wcs/endpoint-exclusions.json < "$stage/endpoints.raw.json" > "$stage/endpoints.json"

# Failure-protection acceptance hook: abort after routes but before schema.
if [ "${WCS_EXPORT_FAIL_AFTER_ROUTES:-0}" = "1" ]; then
    exit 23
fi

sh /opt/wcs/tools/schema.sh > "$stage/schema.json"

cp /opt/wcs/input/*.json "$stage/"

python3 /opt/wcs/validate-export.py "$stage"

if [ -e /exports ] && [ ! -L /exports ]; then
    printf 'refusing to replace non-symlink /exports\n' >&2
    exit 1
fi

rm -f /exports.next
ln -s "$stage" /exports.next
mv -Tf /exports.next /exports

trap - EXIT HUP INT TERM

printf 'export batch published: %s\n' "$stage" >&2
