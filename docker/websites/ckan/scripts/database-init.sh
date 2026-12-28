#!/bin/sh
# PostgreSQL first-start initialization for CKAN.
#
# The official postgres image runs this file from
# /docker-entrypoint-initdb.d/ only while initializing an empty data
# directory. It creates the DataStore database and its read-only role in the
# same instance as the CKAN main database: `ckan datastore set-permissions`
# issues REVOKE/GRANT statements that reference both databases, so they must
# live on one server.
#
# Statements are idempotent and psql's :'var' quoting plus format(%I/%L) keep
# values from the environment out of the SQL text parsed by the shell.
set -eu

: "${POSTGRES_USER:?POSTGRES_USER is required}"
: "${POSTGRES_DB:?POSTGRES_DB is required}"
: "${DATASTORE_DB:?DATASTORE_DB is required}"
: "${DATASTORE_READONLY_USER:?DATASTORE_READONLY_USER is required}"
: "${DATASTORE_READONLY_PASSWORD:?DATASTORE_READONLY_PASSWORD is required}"

psql -v ON_ERROR_STOP=1 \
    --username "$POSTGRES_USER" \
    --dbname "$POSTGRES_DB" \
    --set=datastore_db="$DATASTORE_DB" \
    --set=readonly_user="$DATASTORE_READONLY_USER" \
    --set=readonly_password="$DATASTORE_READONLY_PASSWORD" \
    --set=owner="$POSTGRES_USER" <<'SQL'
SELECT format(
    'CREATE ROLE %I LOGIN PASSWORD %L',
    :'readonly_user',
    :'readonly_password'
)
WHERE NOT EXISTS (
    SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = :'readonly_user'
)\gexec

SELECT format('CREATE DATABASE %I OWNER %I', :'datastore_db', :'owner')
WHERE NOT EXISTS (
    SELECT 1 FROM pg_catalog.pg_database WHERE datname = :'datastore_db'
)\gexec
SQL
