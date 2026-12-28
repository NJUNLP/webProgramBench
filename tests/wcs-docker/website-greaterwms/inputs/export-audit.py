"""Independent audit of the exported GreaterWMS input bundle.

Runs inside the target container (Django + psycopg2 available) against a
directory that already contains the exported bundle and the exclusion rules.

The audit deliberately re-derives facts instead of trusting the exporter:

* DRF ``EndpointEnumerator`` is run again and every enumerated path/method must
  exist in ``endpoints.raw.json``; the filtered bundle must contain exactly the
  pairs that survive the exclusion rules;
* the native OpenAPI document is counted again and must agree with
  ``native-coverage.json`` (no unmatched native operation);
* ``schema.json`` is compared with the live PostgreSQL catalogs for table sets,
  columns/types/nullability, primary keys, foreign keys and indexes.

It only writes ``audit.json`` next to the inputs; it never publishes anything.
"""

import fnmatch
import json
import os
import sys
from pathlib import Path

import psycopg2

BUNDLE = Path(sys.argv[1])
APP_ROOT = os.environ.get("WCS_APP_ROOT", "/GreaterWMS")
sys.path.insert(0, APP_ROOT)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "greaterwms.wcs_settings")
HTTP = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}


def load(name):
    return json.loads((BUNDLE / name).read_text())


def database():
    return psycopg2.connect(
        host=os.environ.get("PGHOST", "database"),
        port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ.get("PGDATABASE", "website"),
        user=os.environ.get("PGUSER", "website"),
        password=os.environ.get("PGPASSWORD", "website"),
    )


def live_schema(connection):
    tables = {}
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT c.relname FROM pg_class c "
            "JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='public' AND c.relkind IN ('r','p')"
        )
        for (name,) in cursor.fetchall():
            tables[name] = {"columns": set(), "primary_key": [], "foreign_keys": set(), "indexes": set()}
        cursor.execute(
            "SELECT c.relname, a.attname, pg_catalog.format_type(a.atttypid,a.atttypmod), NOT a.attnotnull "
            "FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid "
            "JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='public' AND c.relkind IN ('r','p') "
            "AND a.attnum>0 AND NOT a.attisdropped"
        )
        for table, column, kind, nullable in cursor.fetchall():
            tables[table]["columns"].add((column, kind, bool(nullable)))
        cursor.execute(
            "SELECT c.relname, a.attname, k.ordinality "
            "FROM pg_constraint con JOIN pg_class c ON c.oid=con.conrelid "
            "JOIN pg_namespace n ON n.oid=c.relnamespace "
            "JOIN LATERAL unnest(con.conkey) WITH ORDINALITY k(attnum,ordinality) ON true "
            "JOIN pg_attribute a ON a.attrelid=con.conrelid AND a.attnum=k.attnum "
            "WHERE n.nspname='public' AND con.contype='p'"
        )
        primary = {}
        for table, column, ordinal in cursor.fetchall():
            primary.setdefault(table, []).append((ordinal, column))
        for table, values in primary.items():
            tables[table]["primary_key"] = [column for _, column in sorted(values)]
        cursor.execute(
            "SELECT c.relname, "
            "  (SELECT array_agg(sa.attname ORDER BY k.ordinality) "
            "   FROM unnest(con.conkey) WITH ORDINALITY k(attnum,ordinality) "
            "   JOIN pg_attribute sa ON sa.attrelid=con.conrelid AND sa.attnum=k.attnum), "
            "  tc.relname, "
            "  (SELECT array_agg(ta.attname ORDER BY k.ordinality) "
            "   FROM unnest(con.confkey) WITH ORDINALITY k(attnum,ordinality) "
            "   JOIN pg_attribute ta ON ta.attrelid=con.confrelid AND ta.attnum=k.attnum) "
            "FROM pg_constraint con JOIN pg_class c ON c.oid=con.conrelid "
            "JOIN pg_class tc ON tc.oid=con.confrelid "
            "JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='public' AND con.contype='f'"
        )
        for table, columns, target, target_columns in cursor.fetchall():
            tables[table]["foreign_keys"].add(
                (tuple(columns), target, tuple(target_columns))
            )
        cursor.execute(
            "SELECT c.relname, ic.relname, i.indisunique "
            "FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid "
            "JOIN pg_class ic ON ic.oid=i.indexrelid "
            "JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='public'"
        )
        for table, index, unique in cursor.fetchall():
            tables[table]["indexes"].add((index, bool(unique)))
    return tables


def main():
    endpoints = load("endpoints.json")["endpoints"]
    raw = load("endpoints.raw.json")["endpoints"]
    registry = load("endpoints.registry.json")
    coverage = load("native-coverage.json")
    native = load("openapi.native.json")
    schema = load("schema.json")
    rules = load("endpoint-exclusions.json")
    # The bundle keeps one row per path/method (the native document and the
    # recovery step are emitted that way), so methods must be unioned per path.
    # A plain dict comprehension would keep only the last method of each path
    # and report multi-verb resources as missing.
    filtered = {}
    for row in endpoints:
        filtered.setdefault(row["path"], set()).update(row["methods"])
    raw_index = {}
    for row in raw:
        raw_index.setdefault(row["path"], set()).update(row["methods"])

    import django

    django.setup()
    from django.urls import URLPattern, URLResolver, get_resolver
    from rest_framework.schemas.generators import EndpointEnumerator, is_api_view

    leaves = 0

    def walk(patterns):
        nonlocal leaves
        for pattern in patterns:
            if isinstance(pattern, URLResolver):
                walk(pattern.url_patterns)
            elif isinstance(pattern, URLPattern):
                leaves += 1

    walk(get_resolver().url_patterns)
    enumerator = EndpointEnumerator()
    drf_pairs = set()
    for path, method, callback in enumerator.get_api_endpoints():
        if path.endswith(".{format}") or path.endswith(".{format}/"):
            continue
        assert is_api_view(callback)
        drf_pairs.add((path, method.upper()))

    def excluded(path, method):
        for rule in rules:
            if not fnmatch.fnmatchcase(path, rule["path"]):
                continue
            if "methods" not in rule:
                return True
            if method.upper() in {item.upper() for item in rule["methods"]}:
                return True
        return False

    for path, method in drf_pairs:
        assert path in raw_index, ("DRF path missing from raw registry", path)
        assert method in raw_index[path], (path, method, raw_index[path])
        present = path in filtered and method in filtered[path]
        assert present == (not excluded(path, method)), (
            "filtered/raw mismatch",
            path,
            method,
            present,
            excluded(path, method),
        )
    for rule in rules:
        matched = [
            row for row in raw
            if fnmatch.fnmatchcase(row["path"], rule["path"])
        ]
        assert matched, ("exclusion matched no route", rule["path"])
        removed = 0
        for row in matched:
            removed += len(
                [
                    method for method in row["methods"]
                    if "methods" not in rule
                    or method.upper()
                    in {item.upper() for item in rule["methods"]}
                ]
            )
        assert removed > 0, ("exclusion removed nothing", rule["path"])

    native_operations = 0
    for item in native.get("paths", {}).values():
        native_operations += len([key for key in item if key in HTTP])
    assert native_operations == coverage["native_operations"], (
        native_operations,
        coverage["native_operations"],
    )
    assert coverage["unmatched_native_operations"] == []
    assert registry["reconciliation"]["registry_rows"] == len(registry["endpoints"])
    assert registry["reconciliation"]["drf_paths_matched"] > 0

    connection = database()
    try:
        live = live_schema(connection)
    finally:
        connection.close()
    exported = {table["name"]: table for table in schema["tables"]}
    assert set(exported) == set(live), (
        sorted(set(exported) - set(live)),
        sorted(set(live) - set(exported)),
    )
    columns_checked = 0
    pk_checked = 0
    fk_checked = 0
    indexes_checked = 0
    for name, table in exported.items():
        live_table = live[name]
        exported_columns = {
            (column["name"], column["type"], bool(column["nullable"]))
            for column in table["columns"]
        }
        assert exported_columns == live_table["columns"], (
            name,
            sorted(exported_columns ^ live_table["columns"])[:10],
        )
        columns_checked += len(exported_columns)
        assert list(table["primary_key"]) == live_table["primary_key"], name
        pk_checked += len(table["primary_key"])
        exported_fk = {
            (
                tuple(item["columns"]),
                item["references_table"],
                tuple(item["references_columns"]),
            )
            for item in table["foreign_keys"]
        }
        assert exported_fk == live_table["foreign_keys"], (
            name,
            sorted(exported_fk ^ live_table["foreign_keys"])[:10],
        )
        fk_checked += len(exported_fk)
        exported_indexes = {
            (index["name"], bool(index["unique"])) for index in table["indexes"]
        }
        assert exported_indexes == live_table["indexes"], (
            name,
            sorted(exported_indexes ^ live_table["indexes"])[:10],
        )
        indexes_checked += len(exported_indexes)
    assert schema["database"]["engine"] == "postgresql"
    assert exported, "schema has no tables"

    result = {
        "ok": True,
        "resolver_leaves": leaves,
        "drf_pairs": len(drf_pairs),
        "raw_endpoints": len(raw),
        "filtered_endpoints": len(endpoints),
        "exclusion_rules": len(rules),
        "native_operations": native_operations,
        "unmatched_native_operations": coverage["unmatched_native_operations"],
        "tables": len(exported),
        "columns_checked": columns_checked,
        "pk_checked": pk_checked,
        "fk_checked": fk_checked,
        "indexes_checked": indexes_checked,
    }
    (BUNDLE / "audit.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
