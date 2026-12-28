#!/bin/sh
# Export the live PostgreSQL schema for the Sylius input bundle.
#
# Output (all inside $1):
#   schema.json       primary exporter: shared pg_catalog query
#   schema.audit.json second source: information_schema table/column inventory
#   schema.native.sql third source/audit: native pg_dump plain SQL
#
# The publisher compares the primary document with both audits before the
# bundle is allowed to replace the delivered package.
set -eu

output_directory="${1:?usage: export-schema.sh <output-directory>}"
export WCS_WEBSITE_ID="${WCS_WEBSITE_ID:-sylius}"

mkdir -p "$output_directory"

# Primary exporter shared by every WCS website (docker/shared/endpoint-tools).
sh /opt/wcs/tools/schema.sh > "$output_directory/schema.json"

# Independent catalog query: information_schema instead of pg_catalog.
PGOPTIONS="${PGOPTIONS:+$PGOPTIONS }-c default_transaction_read_only=on" \
psql -XAtq --set=ON_ERROR_STOP=1 > "$output_directory/schema.audit.json" <<'SQL'
SELECT json_build_object(
    'version', 1,
    'source', 'information_schema',
    'tables', COALESCE(
        json_agg(table_row ORDER BY table_row->>'schema', table_row->>'name'),
        '[]'::json
    )
)::text
FROM (
    SELECT json_build_object(
        'schema', columns_data.table_schema,
        'name', columns_data.table_name,
        'columns', json_agg(
            json_build_object('name', columns_data.column_name)
            ORDER BY columns_data.ordinal_position
        )
    ) AS table_row
    FROM information_schema.columns AS columns_data
    JOIN information_schema.tables AS tables_data
      ON tables_data.table_schema = columns_data.table_schema
     AND tables_data.table_name = columns_data.table_name
    WHERE tables_data.table_type = 'BASE TABLE'
      AND columns_data.table_schema NOT IN ('pg_catalog', 'information_schema')
      AND columns_data.table_schema NOT LIKE 'pg_toast%'
      AND columns_data.table_schema NOT LIKE 'pg_temp_%'
    GROUP BY columns_data.table_schema, columns_data.table_name
) AS table_documents;
SQL

# Native PostgreSQL 16 dump, kept as the human-auditable third source.
pg_dump \
    --schema-only \
    --no-owner \
    --no-privileges \
    --no-comments \
    --format=plain \
    --file="$output_directory/schema.native.sql" \
    "${PGDATABASE:-website}"
