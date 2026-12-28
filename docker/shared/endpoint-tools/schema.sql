-- Shared PostgreSQL schema exporter. psql must provide :website_id.
-- The session is made read-only by the export-schema wrapper.
WITH user_tables AS (
    SELECT
        table_class.oid AS table_oid,
        table_namespace.nspname AS schema_name,
        table_class.relname AS table_name
    FROM pg_catalog.pg_class AS table_class
    JOIN pg_catalog.pg_namespace AS table_namespace
      ON table_namespace.oid = table_class.relnamespace
    WHERE table_class.relkind IN ('r', 'p')
      AND table_namespace.nspname NOT IN ('pg_catalog', 'information_schema')
      AND table_namespace.nspname NOT LIKE 'pg_toast%'
      AND table_namespace.nspname NOT LIKE 'pg_temp_%'
),
table_documents AS (
    SELECT
        user_table.schema_name,
        user_table.table_name,
        jsonb_build_object(
            'schema', user_table.schema_name,
            'name', user_table.table_name,
            'columns', COALESCE((
                SELECT jsonb_agg(
                    jsonb_build_object(
                        'name', attribute.attname,
                        'type', pg_catalog.format_type(
                            attribute.atttypid,
                            attribute.atttypmod
                        ),
                        'nullable', NOT attribute.attnotnull,
                        'default', pg_catalog.pg_get_expr(
                            default_value.adbin,
                            default_value.adrelid
                        )
                    )
                    ORDER BY attribute.attnum
                )
                FROM pg_catalog.pg_attribute AS attribute
                LEFT JOIN pg_catalog.pg_attrdef AS default_value
                  ON default_value.adrelid = attribute.attrelid
                 AND default_value.adnum = attribute.attnum
                WHERE attribute.attrelid = user_table.table_oid
                  AND attribute.attnum > 0
                  AND NOT attribute.attisdropped
            ), '[]'::jsonb),
            'primary_key', COALESCE((
                SELECT jsonb_agg(attribute.attname ORDER BY key_column.ordinal)
                FROM pg_catalog.pg_constraint AS constraint_data
                JOIN LATERAL unnest(constraint_data.conkey) WITH ORDINALITY
                  AS key_column(attnum, ordinal) ON true
                JOIN pg_catalog.pg_attribute AS attribute
                  ON attribute.attrelid = constraint_data.conrelid
                 AND attribute.attnum = key_column.attnum
                WHERE constraint_data.conrelid = user_table.table_oid
                  AND constraint_data.contype = 'p'
            ), '[]'::jsonb),
            'foreign_keys', COALESCE((
                SELECT jsonb_agg(
                    jsonb_build_object(
                        'columns', (
                            SELECT jsonb_agg(
                                source_attribute.attname
                                ORDER BY key_pair.ordinal
                            )
                            FROM unnest(
                                constraint_data.conkey,
                                constraint_data.confkey
                            ) WITH ORDINALITY
                              AS key_pair(source_attnum, target_attnum, ordinal)
                            JOIN pg_catalog.pg_attribute AS source_attribute
                              ON source_attribute.attrelid = constraint_data.conrelid
                             AND source_attribute.attnum = key_pair.source_attnum
                        ),
                        'references_table', target_table.relname,
                        'references_columns', (
                            SELECT jsonb_agg(
                                target_attribute.attname
                                ORDER BY key_pair.ordinal
                            )
                            FROM unnest(
                                constraint_data.conkey,
                                constraint_data.confkey
                            ) WITH ORDINALITY
                              AS key_pair(source_attnum, target_attnum, ordinal)
                            JOIN pg_catalog.pg_attribute AS target_attribute
                              ON target_attribute.attrelid = constraint_data.confrelid
                             AND target_attribute.attnum = key_pair.target_attnum
                        ),
                        'on_delete', CASE constraint_data.confdeltype
                            WHEN 'a' THEN 'no_action'
                            WHEN 'r' THEN 'restrict'
                            WHEN 'c' THEN 'cascade'
                            WHEN 'n' THEN 'set_null'
                            ELSE 'unknown'
                        END,
                        'on_update', CASE constraint_data.confupdtype
                            WHEN 'a' THEN 'no_action'
                            WHEN 'r' THEN 'restrict'
                            WHEN 'c' THEN 'cascade'
                            WHEN 'n' THEN 'set_null'
                            ELSE 'unknown'
                        END
                    )
                    ORDER BY constraint_data.conname
                )
                FROM pg_catalog.pg_constraint AS constraint_data
                JOIN pg_catalog.pg_class AS target_table
                  ON target_table.oid = constraint_data.confrelid
                WHERE constraint_data.conrelid = user_table.table_oid
                  AND constraint_data.contype = 'f'
            ), '[]'::jsonb),
            'checks', COALESCE((
                SELECT jsonb_agg(
                    jsonb_build_object(
                        'name', constraint_data.conname,
                        'expression', pg_catalog.pg_get_constraintdef(
                            constraint_data.oid,
                            true
                        )
                    )
                    ORDER BY constraint_data.conname
                )
                FROM pg_catalog.pg_constraint AS constraint_data
                WHERE constraint_data.conrelid = user_table.table_oid
                  AND constraint_data.contype = 'c'
            ), '[]'::jsonb),
            'indexes', COALESCE((
                SELECT jsonb_agg(
                    jsonb_build_object(
                        'name', index_class.relname,
                        'columns', COALESCE((
                            SELECT jsonb_agg(
                                pg_catalog.pg_get_indexdef(
                                    index_data.indexrelid,
                                    position,
                                    true
                                )
                                ORDER BY position
                            )
                            FROM generate_series(
                                1,
                                index_data.indnkeyatts
                            ) AS position
                        ), '[]'::jsonb),
                        'unique', index_data.indisunique
                    )
                    ORDER BY index_class.relname
                )
                FROM pg_catalog.pg_index AS index_data
                JOIN pg_catalog.pg_class AS index_class
                  ON index_class.oid = index_data.indexrelid
                WHERE index_data.indrelid = user_table.table_oid
            ), '[]'::jsonb)
        ) AS document
    FROM user_tables AS user_table
)
SELECT jsonb_build_object(
    'version', 1,
    'created', to_char(
        clock_timestamp() AT TIME ZONE 'UTC',
        'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'
    ),
    'website', :'website_id',
    'database', jsonb_build_object(
        'engine', 'postgresql',
        'name', current_database()
    ),
    'tables', COALESCE(
        jsonb_agg(
            table_documents.document
            ORDER BY table_documents.schema_name, table_documents.table_name
        ),
        '[]'::jsonb
    )
)::text
FROM table_documents;
