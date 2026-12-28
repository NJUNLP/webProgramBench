#!/bin/sh
# Container entrypoint for the Airsonic-Advanced target.
#
# The upstream launcher (run.sh) starts a single Spring Boot process that also
# runs the Liquibase migration, so migrations cannot be executed before it.
# This entrypoint therefore:
#   1. prepares the named volumes for the fixed non-root application user and
#      seeds never-initialized volumes with the offline test library,
#   2. starts the idempotent initializer in the background (it waits for the
#      application to answer, then uses only native HTTP APIs),
#   3. execs the native launcher in the foreground.
# The compose health check requires the initializer's completion marker, so
# `wcs-exp up` only reports healthy after the initial state exists.
set -eu

AIRSONIC_USER="airsonic"
AIRSONIC_UID="${AIRSONIC_UID:-12345}"
AIRSONIC_GID="${AIRSONIC_GID:-12345}"
AIRSONIC_HOME="${AIRSONIC_DIR:-/var}"
INIT_LOG="${AIRSONIC_HOME}/airsonic/init.log"
MARKER="${AIRSONIC_HOME}/airsonic/.wcs-initialized"
SEED_LIBRARY="/opt/wcs/seed-library"

seed_library() {
  # Only volumes that were never initialized receive the test library. The
  # files are in place before the application starts, like a media collection
  # on a real server; copying them in later races the playlist import.
  [ -e "${MARKER}" ] && return 0
  for name in music music-extra playlists; do
    cp -R -P "${SEED_LIBRARY}/${name}/." "${AIRSONIC_HOME}/${name}/"
  done
}

start_initializer() {
  mkdir -p "${AIRSONIC_HOME}/airsonic"
  # The initializer reads provided_resource_values.json and talks to the
  # application over loopback; it never writes SQL directly.
  "$@" python3 /opt/wcs/initialize.py >> "${INIT_LOG}" 2>&1 &
}

if [ "$(id -u)" = "0" ]; then
  mkdir -p \
    "${AIRSONIC_HOME}/airsonic" \
    "${AIRSONIC_HOME}/music" \
    "${AIRSONIC_HOME}/music-extra" \
    "${AIRSONIC_HOME}/playlists" \
    "${AIRSONIC_HOME}/podcasts"
  seed_library
  chown -R "${AIRSONIC_UID}:${AIRSONIC_GID}" \
    "${AIRSONIC_HOME}/airsonic" \
    "${AIRSONIC_HOME}/music" \
    "${AIRSONIC_HOME}/music-extra" \
    "${AIRSONIC_HOME}/playlists" \
    "${AIRSONIC_HOME}/podcasts"
  start_initializer gosu "${AIRSONIC_USER}"
  exec gosu "${AIRSONIC_USER}" "$@"
fi

# Tests may run the container as the already-unprivileged application user;
# the volumes are then expected to be writable without a chown.
seed_library
start_initializer
exec "$@"
