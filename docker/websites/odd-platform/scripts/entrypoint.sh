#!/bin/sh
# ODD Platform has no user database: the native LOGIN_FORM provider builds its in-memory accounts
# from one comma-separated "username:password" string. Derive that string from the adapter's
# provided resource values instead of duplicating credentials in Compose, then hand over to the
# application (whose Flyway startup performs the schema migration).
set -eu

VALUES_FILE=/opt/wcs/input/provided_resource_values.json

if [ ! -s "$VALUES_FILE" ]; then
    echo "ERROR: $VALUES_FILE is missing or empty; refusing to start without the initial administrator." >&2
    exit 1
fi

AUTH_LOGINFORMCREDENTIALS=$(python3 - "$VALUES_FILE" <<'PY'
import json
import sys

path = sys.argv[1]
try:
    with open(path, encoding="utf-8") as handle:
        resources = json.load(handle).get("resources", {})
except Exception as exc:  # noqa: BLE001 - any parse failure must abort startup
    raise SystemExit(f"ERROR: cannot read {path}: {exc}")

account = resources.get("InitialAdministratorAccount") or {}
username = str(account.get("INITIAL_ADMIN_USERNAME") or "").strip()
password = str(account.get("INITIAL_ADMIN_PASSWORD") or "")

if not username or not password:
    raise SystemExit("ERROR: InitialAdministratorAccount username/password is missing")

# The native provider splits accounts on ',' and username/password on ':'. Reject separators and
# line breaks instead of silently creating a different account.
for value, name in ((username, "username"), (password, "password")):
    if any(separator in value for separator in (":", ",", "\r", "\n")):
        raise SystemExit(f"ERROR: LOGIN_FORM {name} must not contain ':', ',' or line breaks")

sys.stdout.write(f"{username}:{password}")
PY
)

export AUTH_LOGINFORMCREDENTIALS

# PostgreSQL caches the publication set when a logical replication slot starts with
# publication_names. The application creates the slot first and the publication second, so on
# a brand-new database the slot is permanently stuck with an empty publication set and every
# stream start fails with 'publication "odd_platform_publication_alert" does not exist', even
# after the publication appears. Recreate that stale slot once the schema and publication
# exist; the subscriber's normal retry loop then recreates it and starts streaming.
repair_notification_slot() {
    attempt=0
    until curl -fsS "http://127.0.0.1:${SERVER_PORT:-80}/actuator/health" >/dev/null 2>&1; do
        attempt=$((attempt + 1))
        [ "$attempt" -ge 300 ] && return 0
        sleep 1
    done
    attempt=0
    while [ "$attempt" -lt 30 ]; do
        published=$(psql -tAc "SELECT 1 FROM pg_publication WHERE pubname='odd_platform_publication_alert'" 2>/dev/null || true)
        active=$(psql -tAc "SELECT active FROM pg_replication_slots WHERE slot_name='odd_platform_replication_slot'" 2>/dev/null || true)
        if [ "$active" = "t" ]; then
            return 0
        fi
        if [ "$published" = "1" ] && [ -n "$active" ]; then
            echo "[wcs-entrypoint] recreating stale notification replication slot" >&2
            psql -c "SELECT pg_drop_replication_slot('odd_platform_replication_slot')" >/dev/null 2>&1 || true
            return 0
        fi
        attempt=$((attempt + 1))
        sleep 1
    done
}

repair_notification_slot &

exec java ${JAVA_OPTS:-} -jar /app/odd-platform.jar
