#!/bin/sh
# File writes and ALTER ROLE are deliberately performed by the workflow.
set -eu
umask 077
root=/run/secrets/hivekit
changed=false
if ! cmp -s "$1" "$root/application-password"; then
    install -m 400 "$1" "$root/application-password"
    changed=true
fi
if cmp -s "$root/administrator-password" /opt/wcs/defaults/administrator-password; then
    od -An -N48 -tx1 /dev/urandom | tr -d ' \n' > "$root/administrator-password"
    chmod 400 "$root/administrator-password"
    changed=true
fi
for name in administrator application; do
    install -m 400 -o postgres -g postgres "$root/$name-password" "/run/hivekit-postgres/$name-password"
done
# Read the files on the server side: no passwords in argv, logs or task results.
psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 \
    --set application_user="$HIVEKIT_DATABASE_USER" >/dev/null <<'SQL'
BEGIN;
SELECT format('ALTER ROLE %I PASSWORD %L', :'application_user', pg_read_file('/run/hivekit-postgres/application-password')) \gexec
SELECT format('ALTER ROLE %I PASSWORD %L', current_user, pg_read_file('/run/hivekit-postgres/administrator-password')) \gexec
COMMIT;
SQL
printf '{"changed":%s}\n' "$changed"
