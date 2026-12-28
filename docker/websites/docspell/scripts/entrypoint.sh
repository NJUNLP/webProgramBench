#!/bin/sh
# Shared entry point for the Docspell application image.
#
# target (WCS_ROLE=restserver) runs the native restserver launcher on port 80.
# worker (WCS_ROLE=joex) runs the native joex launcher on port 7878.
# Flyway migrations are executed by the native processes during startup, so
# there is no separate migrate step. The restserver becomes healthy after
# the native API has provisioned the declared account and mail settings.
set -eu

role="${WCS_ROLE:-restserver}"
case "$role" in
    restserver)
        ready=/tmp/wcs-docspell-initialized
        rm -f "$ready"
        (python3 /opt/wcs/initialize.py && touch "$ready") &
        exec /opt/docspell/restserver/bin/docspell-restserver "$@"
        ;;
    joex)
        exec /opt/docspell/joex/bin/docspell-joex "$@"
        ;;
    *)
        printf '%s\n' "[docspell] ERROR: unknown WCS_ROLE '$role' (expected restserver or joex)" >&2
        exit 64
        ;;
esac
