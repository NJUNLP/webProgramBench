#!/bin/sh
# Sulu (test application shipped with the sulu/sulu core snapshot) entrypoint.
#
# Order: native schema/fixtures/system data -> idempotent seed of the
# Administrator account declared in input/provided_resource_values.json ->
# native application process. Both steps are safe to repeat: `sulu:build prod`
# uses doctrine:schema:update, append-only idempotent fixtures, existing-index
# detection and an existing-homepage check, and initialize.php never overwrites
# an existing user.
set -eu

# The compiled Symfony container is cached in the runtime volume, which
# survives image updates. Clear it (and the cache pools) so a rebuilt image
# never reuses a container compiled from different source files.
rm -rf /app/var/cache /app/var/share
mkdir -p /app/var/cache /app/var/log /app/var/share /app/var/indexes /app/var/uploads \
    /app/public/uploads/media

# Native schema update, fixtures, media system collections, anonymous roles,
# search indexes and webspace homepages (target "prod" of the build bundle).
php /app/bin/adminconsole sulu:build prod --no-interaction

# Seed the startup administrator with the native security commands. The script
# reads the same provided_resource_values.json that is shipped in input/.
php /opt/wcs/initialize.php

exec "$@"
