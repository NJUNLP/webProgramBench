#!/bin/sh
# Website entrypoint: prepare the native provisioning document, run the
# framework migration (which also performs the one-time provisioning), then
# hand control to the native resident server process.
#
# Order matters: Kolibri's initialize() only calls provision_from_file() when
# the device is not provisioned yet (kolibri/utils/main.py:242-252), and the
# provisioning document must already exist at that point. Re-running this
# script on an existing device rewrites the document, but Kolibri ignores it
# because the device is already provisioned; business data is never overwritten.
set -eu

python3 /opt/wcs/initialize.py

# initialize() runs the database migration for every configured alias and then
# calls provision_from_file() with KOLIBRI_AUTOMATIC_PROVISION_FILE. The
# explicit migrate command is idempotent and applies anything the version
# upgrade path did not cover.
kolibri manage migrate --noinput

exec "$@"
