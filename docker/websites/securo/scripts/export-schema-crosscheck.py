#!/usr/bin/env python3
"""Second-source schema cross-check for a staged Securo export.

``schema.json`` is produced from ``pg_catalog`` (see the shared schema.sql).
This script reads the same live database through different official catalog
views -- ``information_schema.tables``/``columns`` and ``pg_indexes`` -- and
records the table, column and index names in ``schema-crosscheck.json``.
``validate-export.py`` then compares the two documents. A missing/extra table,
column or index fails the batch instead of being hidden by a count check.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

QUERY = r"""
WITH user_tables AS (
    SELECT table_schema, table_name
    FROM information_schema.tables
    WHERE table_type = 'BASE TABLE'
      AND table_schema NOT IN ('pg_catalog', 'information_schema')
      AND table_schema NOT LIKE 'pg_toast%'
      AND table_schema NOT LIKE 'pg_temp%'
),
table_columns AS (
    SELECT
        user_table.table_schema,
        user_table.table_name,
        COALESCE(
            jsonb_agg(column_data.column_name ORDER BY column_data.ordinal_position),
            '[]'::jsonb
        ) AS columns
    FROM user_tables AS user_table
    LEFT JOIN information_schema.columns AS column_data
      ON column_data.table_schema = user_table.table_schema
     AND column_data.table_name = user_table.table_name
    GROUP BY user_table.table_schema, user_table.table_name
),
table_indexes AS (
    SELECT
        index_data.schemaname,
        index_data.tablename,
        COALESCE(
            jsonb_agg(index_data.indexname ORDER BY index_data.indexname),
            '[]'::jsonb
        ) AS indexes
    FROM pg_indexes AS index_data
    JOIN user_tables AS user_table
      ON user_table.table_schema = index_data.schemaname
     AND user_table.table_name = index_data.tablename
    GROUP BY index_data.schemaname, index_data.tablename
),
primary_keys AS (
    SELECT
        constraint_data.table_schema || '.' || constraint_data.table_name AS table_name,
        jsonb_agg(key_data.column_name ORDER BY key_data.ordinal_position) AS columns
    FROM information_schema.table_constraints AS constraint_data
    JOIN information_schema.key_column_usage AS key_data
      ON key_data.constraint_schema = constraint_data.constraint_schema
     AND key_data.constraint_name = constraint_data.constraint_name
    WHERE constraint_data.constraint_type = 'PRIMARY KEY'
      AND constraint_data.table_schema NOT IN ('pg_catalog', 'information_schema')
    GROUP BY constraint_data.table_schema, constraint_data.table_name
),
foreign_key_columns AS (
    SELECT
        fk_map.source_schema,
        fk_map.source_table,
        fk_map.constraint_name,
        fk_map.source_column,
        fk_map.source_position,
        fk_map.target_table,
        fk_map.target_column
    FROM (
        SELECT
            local_key.table_schema AS source_schema,
            local_key.table_name AS source_table,
            reference.constraint_name,
            local_key.column_name AS source_column,
            local_key.ordinal_position AS source_position,
            target_key.table_name AS target_table,
            target_key.column_name AS target_column
        FROM information_schema.referential_constraints AS reference
        JOIN information_schema.key_column_usage AS local_key
          ON local_key.constraint_schema = reference.constraint_schema
         AND local_key.constraint_name = reference.constraint_name
        JOIN information_schema.key_column_usage AS target_key
          ON target_key.constraint_schema = reference.unique_constraint_schema
         AND target_key.constraint_name = reference.unique_constraint_name
         AND target_key.ordinal_position = local_key.position_in_unique_constraint
    ) AS fk_map
    WHERE fk_map.source_schema NOT IN ('pg_catalog', 'information_schema')
),
foreign_keys AS (
    SELECT
        source_schema || '.' || source_table AS table_name,
        constraint_name,
        jsonb_agg(source_column ORDER BY source_position) AS columns,
        target_table AS references_table,
        jsonb_agg(target_column ORDER BY source_position) AS references_columns
    FROM foreign_key_columns
    GROUP BY source_schema, source_table, constraint_name, target_table
)
SELECT jsonb_build_object(
    'tables', (
        SELECT COALESCE(
            jsonb_object_agg(
                table_schema || '.' || table_name,
                columns
            ),
            '{}'::jsonb
        )
        FROM table_columns
    ),
    'indexes', (
        SELECT COALESCE(
            jsonb_object_agg(
                schemaname || '.' || tablename,
                indexes
            ),
            '{}'::jsonb
        )
        FROM table_indexes
    ),
    'primary_keys', (
        SELECT COALESCE(
            jsonb_object_agg(table_name, columns),
            '{}'::jsonb
        )
        FROM primary_keys
    ),
    'foreign_keys', (
        SELECT COALESCE(
            jsonb_agg(
                jsonb_build_object(
                    'table', table_name,
                    'columns', columns,
                    'references_table', references_table,
                    'references_columns', references_columns
                )
                ORDER BY table_name, constraint_name
            ),
            '[]'::jsonb
        )
        FROM foreign_keys
    )
)::text;
"""


def main():
    stage = Path(sys.argv[1])
    environment = os.environ.copy()
    read_only = "-c default_transaction_read_only=on"
    environment["PGOPTIONS"] = (
        f"{environment['PGOPTIONS']} {read_only}".strip()
        if environment.get("PGOPTIONS")
        else read_only
    )

    completed = subprocess.run(
        [
            "psql",
            "-XAtq",
            "--set=ON_ERROR_STOP=1",
            "--command",
            QUERY,
        ],
        capture_output=True,
        text=True,
        env=environment,
    )
    if completed.returncode != 0:
        sys.stderr.write(completed.stderr)
        raise SystemExit(
            f"schema cross-check query failed with status {completed.returncode}"
        )

    document = json.loads(completed.stdout)
    document["source"] = (
        "PostgreSQL information_schema.tables/columns and pg_indexes "
        "(independent catalog views)"
    )
    document["website"] = "securo"
    (stage / "schema-crosscheck.json").write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
