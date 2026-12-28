"""Offline transfer of Prefect state between its native database schemas."""

import asyncio
from contextlib import closing
import csv
from datetime import datetime, timedelta
from graphlib import TopologicalSorter
import io
import json
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from time import monotonic
from uuid import UUID

from prefect.cli import _server_utils
from prefect.server.database.dependencies import provide_database_interface
from prefect.settings import PREFECT_SERVER_DATABASE_TIMEOUT, temporary_settings
from sqlalchemy.engine import make_url
from wcs_cli import SettingsError, emit

from .prefect_config import prefect_context
from .prefect_server import _api_listening, _process_state
from .workflow_events import NUL_ESCAPE


BATCH_SIZE = 1024
COPY_CHUNK_CHARS = 1_000_000
LARGE_TABLES = {"log", "events", "event_resources"}
# Nullable references that close cycles in Prefect's schema.
LATE_REFERENCES = {
    "work_pool": {"default_queue_id"},
    "flow_run": {"state_id", "parent_task_run_id"},
}
JSON_NUL = re.compile(r"(?<!\\)(?:\\\\)*\\u0000")
EPOCH = datetime(1970, 1, 1)


def _ident(value):
    return '"' + value.replace('"', '""') + '"'


def _convert(value, kind):
    if value is None:
        return None
    if kind == "interval":
        if value in (0, "0"):
            return "0 microseconds"
        delta = datetime.fromisoformat(value) - EPOCH
        return f"{delta // timedelta(microseconds=1)} microseconds"
    if kind == "bytea":
        return "\\x" + value.hex()
    return value


async def _csv_rows(source, table, columns, types, late, archive, counts):
    selection = ", ".join(map(_ident, columns))
    cursor = source.execute(f"SELECT {selection} FROM {_ident(table)}")
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, quoting=csv.QUOTE_NOTNULL)
    json_fields = {index for index, kind in enumerate(types) if kind in {"json", "jsonb"}}
    conversions = {index: kind for index, kind in enumerate(types)
                   if kind in {"interval", "bytea"}}
    deferred = {columns.index(column) for column in late}
    primary_key = columns.index("id")
    rows = 0
    last_report = monotonic()
    for original in cursor:
        row = list(original)
        for index, value in enumerate(original):
            if not isinstance(value, str):
                continue
            replacement = value.replace("\0", NUL_ESCAPE)
            if index in json_fields and NUL_ESCAPE in replacement:
                # Preserve already-literal escapes in the SQLite JSON.
                replacement = JSON_NUL.sub(lambda match: "\\" + match[0], replacement)
            if replacement != value:
                archive.write(json.dumps(
                    {"table": table, "id": original[primary_key],
                     "column": columns[index], "original": value}
                ) + "\n")
                counts["escaped_fields"] += 1
                row[index] = replacement
        for index, kind in conversions.items():
            row[index] = _convert(row[index], kind)
        for index in deferred:
            row[index] = None
        writer.writerow(row)
        rows += 1
        if buffer.tell() < COPY_CHUNK_CHARS:
            continue
        yield buffer.getvalue().encode("utf-8")
        buffer.seek(0)
        buffer.truncate()
        if monotonic() - last_report >= 20:
            emit("progress", phase="copy_prefect_rows", table=table, rows=rows)
            last_report = monotonic()
    if buffer.tell():
        yield buffer.getvalue().encode("utf-8")


async def _target_columns(pg, schema):
    tables = {}
    for row in await pg.fetch("""
        SELECT c.table_name, c.column_name, c.udt_name, c.is_nullable
        FROM information_schema.columns c
        JOIN information_schema.tables t USING (table_catalog, table_schema, table_name)
        WHERE c.table_schema = $1 AND t.table_type = 'BASE TABLE'
          AND c.table_name <> 'alembic_version'
        ORDER BY c.table_name, c.ordinal_position
    """, schema):
        tables.setdefault(row["table_name"], {})[row["column_name"]] = (
            row["udt_name"], row["is_nullable"] == "YES"
        )
    return tables


async def _require_empty(pg, schema, tables, *, lock=False):
    names = [f"{_ident(schema)}.{_ident(table)}" for table in tables]
    if names and lock:
        await pg.execute(f"LOCK TABLE {', '.join(names)} IN SHARE ROW EXCLUSIVE MODE")
    for table in names:
        if await pg.fetchval(f"SELECT EXISTS (SELECT 1 FROM {table})"):
            raise SettingsError(f"PostgreSQL target already contains data in {table}; use an empty Prefect database")


async def _copy_order(pg, schema, tables):
    dependencies = {name: set() for name in tables}
    late = {name: set() for name in tables}
    for table, referenced, column in await pg.fetch("""
        SELECT src.relname, dst.relname, a.attname
        FROM pg_constraint fk
        JOIN pg_class src ON src.oid = fk.conrelid
        JOIN pg_class dst ON dst.oid = fk.confrelid
        JOIN pg_namespace ns ON ns.oid = src.relnamespace
        JOIN pg_attribute a ON a.attrelid = src.oid AND a.attnum = ANY(fk.conkey)
        WHERE fk.contype = 'f' AND ns.nspname = $1
        ORDER BY src.relname, a.attname
    """, schema):
        if table not in tables:
            continue
        if column in LATE_REFERENCES.get(table, ()) and tables[table][column][1]:
            late[table].add(column)
        else:
            dependencies[table].add(referenced)
    return list(TopologicalSorter(dependencies).static_order()), late


async def _indexes(pg, table):
    return await pg.fetch("""
        SELECT irel.relname, pg_get_indexdef(idx.indexrelid) AS ddl
        FROM pg_index idx JOIN pg_class irel ON idx.indexrelid = irel.oid
        WHERE idx.indrelid = $1::regclass AND NOT idx.indisunique AND NOT idx.indisexclusion
        ORDER BY irel.relname
    """, table)


async def _restore_references(pg, source, schema, late):
    for table, fields in late.items():
        if not fields:
            continue
        fields = sorted(fields)
        selection = ", ".join(map(_ident, fields))
        cursor = source.execute(f"SELECT id, {selection} FROM {_ident(table)}")
        assignments = ", ".join("%s=$%s" % (_ident(col), index) for index, col in enumerate(fields, 2))
        while batch := cursor.fetchmany(BATCH_SIZE):
            await pg.executemany(
                f"UPDATE {_ident(schema)}.{_ident(table)} SET {assignments} WHERE id=$1",
                (tuple(UUID(value) if value is not None else None for value in row)
                 for row in batch if any(value is not None for value in row[1:])),
            )


async def _copy_database(pg, source, schema, target, archive):
    source_tables = {
        name for name, in source.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'"
        )
    } - {"alembic_version"}
    if source_tables != target.keys():
        difference = ", ".join(sorted(source_tables ^ target.keys()))
        raise SettingsError(
            f"Prefect schemas differ (tables: {difference}). Upgrade the SQLite source "
            "with this workspace's Prefect version before migrating."
        )
    columns = {
        table: [row[1] for row in source.execute(f"PRAGMA table_info({_ident(table)})")]
        for table in source_tables
    }
    for table, names in columns.items():
        if set(names) != target[table].keys():
            raise SettingsError(f"Prefect schemas differ in {table}; upgrade the SQLite source before migrating")

    order, late = await _copy_order(pg, schema, target)
    counts = {"table_counts": {}, "escaped_fields": 0}
    for table in order:
        name = f"{_ident(schema)}.{_ident(table)}"
        expected = source.execute(f"SELECT count(*) FROM {_ident(table)}").fetchone()[0]
        counts["table_counts"][table] = expected
        if not expected:
            continue
        emit("progress", phase="copy_prefect_table", table=table, rows=expected)
        indexes = await _indexes(pg, name) if table in LARGE_TABLES else []
        for index in indexes:
            await pg.execute(f"DROP INDEX {_ident(schema)}.{_ident(index['relname'])}")
        names = columns[table]
        try:
            state = await pg.copy_to_table(
                table, schema_name=schema, columns=names, format="csv",
                source=_csv_rows(source, table, names, [target[table][col][0] for col in names],
                                 late[table], archive, counts),
            )
        except Exception as exc:
            # PostgreSQL COPY errors can include raw log lines or secret values.
            reason = getattr(exc, "sqlstate", None) or type(exc).__name__
            raise SettingsError(f"PostgreSQL COPY failed for {table} ({reason})") from exc
        if state != f"COPY {expected}":
            raise SettingsError(f"Incomplete PostgreSQL COPY for {table}; expected {expected} rows")
        for index in indexes:
            await pg.execute(index["ddl"])
    await _restore_references(pg, source, schema, late)
    for table, expected in counts["table_counts"].items():
        name = f"{_ident(schema)}.{_ident(table)}"
        if await pg.fetchval(f"SELECT count(*) FROM {name}") != expected:
            raise SettingsError(f"PostgreSQL row count does not match SQLite in {table}")
        if expected and table in LARGE_TABLES:
            await pg.execute(f"ANALYZE {name}")
    return counts


async def _migrate(source, archive):
    db = provide_database_interface()
    engine = await db.engine()
    try:
        async with engine.connect() as conn:
            pg = (await conn.get_raw_connection()).driver_connection
            # Alembic needs an independent connection even with a pool of one.
            await conn.run_sync(lambda connection: connection.detach())
            schema = await pg.fetchval("SELECT current_schema()")
            # Serialize migrations across processes while Alembic uses its own
            # connection. Closing the detached connection releases the lock.
            await pg.execute(
                "SELECT pg_advisory_lock(hashtextextended($1, 0))", f"wcs-exp prefect migration {schema}"
            )
            await _require_empty(pg, schema, await _target_columns(pg, schema))
            emit("progress", phase="initialize_prefect_postgres_schema")
            await db.create_db()
            async with pg.transaction():
                await pg.execute("SET LOCAL TIME ZONE 'UTC'")
                target = await _target_columns(pg, schema)
                await _require_empty(pg, schema, target, lock=True)
                result = await _copy_database(pg, source, schema, target, archive)
                # Flush the exact originals before committing their transformed copies.
                archive.flush()
                return result
    finally:
        await engine.dispose()


def migrate_sqlite_to_postgres(settings):
    if not settings.values.get("PREFECT_SERVER_DATABASE_CONNECTION_URL"):
        raise SettingsError("Set PREFECT_SERVER_DATABASE_CONNECTION_URL in the workspace .env")
    with prefect_context(settings) as config:
        url = make_url(config.server.database.connection_url.get_secret_value())
        if url.drivername != "postgresql+asyncpg":
            raise SettingsError(
                "Set PREFECT_SERVER_DATABASE_CONNECTION_URL to a PostgreSQL asyncpg URL in .env"
            )
        home = config.home.resolve()
        pid = _server_utils._read_pid_file(home / _server_utils.SERVER_PID_FILE_NAME)
        if _process_state(pid) == "running" or _api_listening(config):
            raise SettingsError("Stop the Prefect Server before migrating SQLite")
        source = (
            settings.path("WCS_PREFECT_MIGRATION_SQLITE_PATH")
            if settings.values.get("WCS_PREFECT_MIGRATION_SQLITE_PATH")
            else home / "prefect.db"
        )
        if not source.is_file():
            raise SettingsError(f"Prefect SQLite database not found at {source}")
        home.mkdir(parents=True, exist_ok=True)
        path = None
        try:
            with (
                closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as sqlite,
                NamedTemporaryFile(mode="w", encoding="utf-8", dir=home, delete=False,
                                   prefix="sqlite-migration-nul-", suffix=".jsonl") as archive,
            ):
                path = Path(archive.name)
                sqlite.execute("BEGIN")
                if not sqlite.execute("SELECT 1 FROM sqlite_schema WHERE name='alembic_version'").fetchone():
                    raise SettingsError(f"Expected a Prefect database at {source}")
                # Use the same unbounded statement semantics as a native schema migration.
                with temporary_settings(updates={PREFECT_SERVER_DATABASE_TIMEOUT: None}):
                    result = asyncio.run(_migrate(sqlite, archive))
        except BaseException:
            if path is not None:
                path.unlink(missing_ok=True)
            raise
        if not result["escaped_fields"]:
            path.unlink()
        return {
            "source": str(source), "target_backend": "postgresql",
            "rows": sum(result["table_counts"].values()), **result,
            "nul_archive": str(path) if result["escaped_fields"] else None,
        }
