#!/bin/sh
# Idempotent startup initialization for the WCS Vikunja website.
#
# Create InitialUserAccount through Vikunja's native CLI. An existing
# account is left untouched on subsequent startups.
set -eu

VALUES_FILE="${WCS_PROVIDED_RESOURCE_VALUES:-/opt/wcs/input/provided_resource_values.json}"
BIN="${WCS_VIKUNJA_BIN:-/app/vikunja/vikunja}"
CONFIG="${WCS_VIKUNJA_CONFIG:-/etc/vikunja/config.yml}"

log() { printf '[initialize] %s\n' "$*" >&2; }

if [ ! -f "$VALUES_FILE" ]; then
    log "provided_resource_values.json is missing at $VALUES_FILE"
    exit 1
fi

# Zero seed is represented by a zero-byte file, not by "{}" or an empty array.
if [ ! -s "$VALUES_FILE" ] || ! grep -q '[^[:space:]]' "$VALUES_FILE" 2>/dev/null; then
    log "zero seed: $VALUES_FILE is empty; no initial resources are created"
    exit 0
fi

if ! command -v python3 >/dev/null 2>&1; then
    log "python3 is required to parse $VALUES_FILE"
    exit 1
fi

# Emit the three native inputs on separate lines; absent values stay empty.
VALUES=$(python3 - "$VALUES_FILE" <<'PY'
import json
import sys

path = sys.argv[1]
with open(path, "r", encoding="utf-8") as handle:
    document = json.load(handle)

account = document["resources"]["InitialUserAccount"]

for key in (
    "INITIAL_USER_USERNAME",
    "INITIAL_USER_EMAIL",
    "INITIAL_USER_PASSWORD",
):
    value = account.get(key)
    if not isinstance(value, str) or not value.strip() or "\r" in value or "\n" in value:
        sys.exit(f"Missing or invalid InitialUserAccount field: {key}")
    print(value)
PY
) || {
    log "could not parse $VALUES_FILE as the V2 provided_resource_values format"
    exit 1
}

USERNAME=$(printf '%s\n' "$VALUES" | sed -n '1p')
EMAIL=$(printf '%s\n' "$VALUES" | sed -n '2p')
PASSWORD=$(printf '%s\n' "$VALUES" | sed -n '3p')

if "$BIN" --config "$CONFIG" user list --email "$EMAIL" >/dev/null 2>&1; then
    log "InitialUserAccount $EMAIL already exists; leaving it unchanged"
    exit 0
fi

log "creating InitialUserAccount through the native CLI"
# With the mailer enabled, `user create` leaves the account in
# EmailConfirmationRequired.  A seeded account must be Active as declared by
# the RSG, so create it in a child process with mail sending disabled; the web
# process keeps the configured mailer.
VIKUNJA_MAILER_ENABLED=false "$BIN" --config "$CONFIG" user create \
    --username "$USERNAME" \
    --email "$EMAIL" \
    --password "$PASSWORD"

log "InitialUserAccount $EMAIL created"
