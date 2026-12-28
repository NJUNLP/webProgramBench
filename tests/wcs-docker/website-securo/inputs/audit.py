"""Independent in-container audit of the Securo export and auth rate limits.

Runs inside ``website/api`` after ``/opt/wcs/export.sh``. It deliberately uses
different code paths from the exporter:

* the runtime registry is re-enumerated from the live FastAPI app and compared
  with ``endpoints.registry.json`` and ``openapi.native.json``;
* the schema is re-read from PostgreSQL ``information_schema``/``pg_indexes``
  and compared column/primary-key/foreign-key/index by index;
* the documented exclusions are reapplied to ``endpoints.raw.json`` and the
  delivered ``endpoints.json`` must equal that remainder exactly;
* the native rate limiter is imported to prove the experiment's settings are
  applied, then a fresh ``Settings()`` (environment variables removed) proves
  the upstream defaults are unchanged;
* Redis rate-limit keys are cleared and a second burst of logins is accepted;
* ``WCS_EXPORT_FAIL_AFTER_ROUTES=1`` must fail without touching the previous
  batch, and a retry must deliver one internally consistent batch.

The result is written to ``/tmp/wcs-export-audit.json`` and printed to stdout.
"""

import fnmatch
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path("/exports")
HTTP_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
EMAIL = "owner@mail.test"
PASSWORD = "example-website-password-v2"
RATE_LIMIT_ENV = [
    "RATE_LIMIT_LOGIN_MAX_REQUESTS",
    "RATE_LIMIT_LOGIN_WINDOW_SECONDS",
    "RATE_LIMIT_REGISTER_MAX_REQUESTS",
    "RATE_LIMIT_REGISTER_WINDOW_SECONDS",
    "RATE_LIMIT_PASSWORD_RESET_MAX_REQUESTS",
    "RATE_LIMIT_PASSWORD_RESET_WINDOW_SECONDS",
]
REQUIRED_PAIRS = {
    ("/api/health", "GET"),
    ("/api/auth/login", "POST"),
    ("/api/invoices", "POST"),
    ("/api/invoices/{invoice_id}/pdf", "GET"),
    ("/api/public/invoices/{token}", "GET"),
    ("/api/connections/providers", "GET"),
}


def load(path):
    return json.loads(Path(path).read_text())


def pairs(document):
    return {
        (row["path"], method.upper())
        for row in document["endpoints"]
        for method in row["methods"]
    }


def sql(query):
    completed = subprocess.run(
        ["psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-c", query],
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.splitlines()


def records(query):
    return [
        json.loads(line)
        for line in sql("select row_to_json(q) from (" + query + ") q")
    ]


def audit_endpoints():
    registry_document = load(ROOT / "endpoints.registry.json")
    raw_document = load(ROOT / "endpoints.raw.json")
    final_document = load(ROOT / "endpoints.json")
    coverage = load(ROOT / "native-coverage.json")
    openapi = load(ROOT / "openapi.native.json")
    rules = load("/opt/wcs/endpoint-exclusions.json")

    sys.path.insert(0, "/app")
    os.chdir("/app")
    from fastapi.routing import APIRoute, iter_route_contexts

    from app.main import app

    live = {
        (context.path, method.upper())
        for context in iter_route_contexts(app.routes)
        if isinstance(context.route, APIRoute)
        for method in (context.methods or [])
    }
    registry_pairs = pairs(registry_document)
    assert registry_pairs == live, (
        "endpoints.registry.json differs from the live route registry",
        sorted(registry_pairs ^ live)[:20],
    )
    native_pairs = {
        (path, method.upper())
        for path, item in openapi["paths"].items()
        for method in item
        if method.lower() in HTTP_METHODS
    }
    assert native_pairs == registry_pairs, (
        "native OpenAPI differs from the runtime registry",
        sorted(native_pairs ^ registry_pairs)[:20],
    )
    assert coverage["recovered_operations"] == [], coverage["recovered_operations"]
    assert coverage["unmatched_native_operations"] == []
    assert coverage["native_operations"] == len(native_pairs)
    assert coverage["runtime_operations"] == len(registry_pairs)

    raw = raw_document["endpoints"]
    final = final_document["endpoints"]
    hits = {}
    for rule in rules:
        hits[rule["path"]] = sum(
            1
            for row in raw
            for method in row["methods"]
            if fnmatch.fnmatchcase(row["path"], rule["path"])
            and method.upper()
            in {
                item.upper()
                for item in rule.get("methods", row["methods"])
            }
        )
        assert hits[rule["path"]] > 0, rule["path"]

    def excluded(row, method, rule):
        return fnmatch.fnmatchcase(row["path"], rule["path"]) and method.upper() in {
            item.upper() for item in rule.get("methods", row["methods"])
        }

    expected = []
    for row in raw:
        remaining = [
            method
            for method in row["methods"]
            if not any(excluded(row, method, rule) for rule in rules)
        ]
        if remaining:
            expected.append({**row, "methods": remaining})
    assert final == expected, "delivered endpoints differ from the documented exclusions"
    assert REQUIRED_PAIRS <= pairs(final_document)

    print(
        json.dumps(
            {
                "live_registry_routes": len(live),
                "openapi_routes": len(native_pairs),
                "published_routes": len(pairs(final_document)),
                "exclusion_hits": hits,
            }
        ),
        flush=True,
    )
    return hits


def audit_schema():
    schema = load(ROOT / "schema.json")["tables"]
    crosscheck = load(ROOT / "schema-crosscheck.json")
    tables = {f"{table['schema']}.{table['name']}": table for table in schema}
    live_tables = set(
        sql(
            "select table_schema||'.'||table_name from information_schema.tables "
            "where table_type='BASE TABLE' and table_schema not in "
            "('pg_catalog','information_schema') and table_schema not like 'pg_toast%' "
            "and table_schema not like 'pg_temp%'"
        )
    )
    assert set(tables) == live_tables, (
        sorted(set(tables) - live_tables),
        sorted(live_tables - set(tables)),
    )
    assert set(crosscheck["tables"]) == set(tables)

    columns = {}
    for row in records(
        "select table_schema||'.'||table_name as table_name, column_name "
        "from information_schema.columns where table_schema not in "
        "('pg_catalog','information_schema')"
    ):
        columns.setdefault(row["table_name"], []).append(row["column_name"])
    primary_keys = {}
    for row in records(
        "select c.table_schema||'.'||c.table_name as table_name, k.column_name "
        "from information_schema.table_constraints c "
        "join information_schema.key_column_usage k "
        "using (constraint_catalog,constraint_schema,constraint_name) "
        "where c.constraint_type='PRIMARY KEY' and c.table_schema not in "
        "('pg_catalog','information_schema') order by c.table_schema,c.table_name,k.ordinal_position"
    ):
        primary_keys.setdefault(row["table_name"], []).append(row["column_name"])
    foreign_keys = {}
    for row in records(
        "select tc.table_schema||'.'||tc.table_name as table_name, tc.constraint_name, "
        "k.column_name, u.table_name as target, u.column_name as target_column "
        "from information_schema.table_constraints tc "
        "join information_schema.key_column_usage k "
        "using (constraint_catalog,constraint_schema,constraint_name) "
        "join information_schema.referential_constraints rc "
        "using (constraint_catalog,constraint_schema,constraint_name) "
        "join information_schema.key_column_usage u "
        "on u.constraint_catalog=rc.unique_constraint_catalog "
        "and u.constraint_schema=rc.unique_constraint_schema "
        "and u.constraint_name=rc.unique_constraint_name "
        "and u.ordinal_position=k.position_in_unique_constraint "
        "where tc.constraint_type='FOREIGN KEY' and tc.table_schema not in "
        "('pg_catalog','information_schema') "
        "order by tc.table_schema,tc.table_name,tc.constraint_name,k.ordinal_position"
    ):
        group = foreign_keys.setdefault(row["table_name"], {}).setdefault(
            row["constraint_name"],
            {
                "columns": [],
                "references_table": row["target"],
                "references_columns": [],
            },
        )
        group["columns"].append(row["column_name"])
        group["references_columns"].append(row["target_column"])
    indexes = {}
    for row in records(
        "select schemaname||'.'||tablename as table_name, indexname from pg_indexes "
        "where schemaname not in ('pg_catalog','information_schema')"
    ):
        indexes.setdefault(row["table_name"], []).append(row["indexname"])

    for name, table in tables.items():
        assert sorted(column["name"] for column in table["columns"]) == sorted(
            columns[name]
        ), name
        assert table["primary_key"] == primary_keys.get(name, []), name
        assert sorted(index["name"] for index in table["indexes"]) == sorted(
            indexes.get(name, [])
        ), name

        def key(foreign_key):
            return (
                tuple(foreign_key["columns"]),
                foreign_key["references_table"],
                tuple(foreign_key["references_columns"]),
            )

        assert sorted(map(key, table["foreign_keys"])) == sorted(
            map(key, foreign_keys.get(name, {}).values())
        ), name
        assert sorted(
            column["name"] for column in table["columns"]
        ) == sorted(crosscheck["tables"][name]), name
    print(
        json.dumps({"tables": len(tables), "columns_keys_indexes_checked": True}),
        flush=True,
    )


def audit_rate_limits():
    import httpx
    import redis

    from app.core.rate_limit import (
        login_rate_limit,
        password_reset_rate_limit,
        register_rate_limit,
    )

    assert login_rate_limit.max_requests == int(
        os.environ["RATE_LIMIT_LOGIN_MAX_REQUESTS"]
    )
    assert register_rate_limit.max_requests == int(
        os.environ["RATE_LIMIT_REGISTER_MAX_REQUESTS"]
    )
    assert password_reset_rate_limit.max_requests == int(
        os.environ["RATE_LIMIT_PASSWORD_RESET_MAX_REQUESTS"]
    )
    saved = {key: os.environ.pop(key) for key in RATE_LIMIT_ENV if key in os.environ}
    try:
        from app.core.config import Settings

        defaults = Settings()
        assert (
            defaults.rate_limit_login_max_requests,
            defaults.rate_limit_login_window_seconds,
        ) == (5, 60)
        assert (
            defaults.rate_limit_register_max_requests,
            defaults.rate_limit_register_window_seconds,
        ) == (3, 3600)
        assert (
            defaults.rate_limit_password_reset_max_requests,
            defaults.rate_limit_password_reset_window_seconds,
        ) == (3, 3600)
    finally:
        os.environ.update(saved)

    def attempt(password):
        return httpx.post(
            "http://api:8000/api/auth/login",
            data={"username": EMAIL, "password": password},
            trust_env=False,
            timeout=30,
        )

    for _ in range(6):
        assert attempt("wrong-password").status_code == 400
    client = redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    keys = client.keys("rate_limit:*")
    assert any("login" in key for key in keys), keys
    client.delete(*keys)
    assert client.keys("rate_limit:*") == []
    for _ in range(6):
        assert attempt("wrong-password").status_code == 400
    accepted = attempt(PASSWORD)
    assert accepted.status_code == 200 and accepted.json().get("access_token")
    print(
        json.dumps(
            {
                "configured": {
                    "login": login_rate_limit.max_requests,
                    "register": register_rate_limit.max_requests,
                    "password_reset": password_reset_rate_limit.max_requests,
                },
                "defaults_unchanged": True,
                "redis_keys_cleared": True,
            }
        ),
        flush=True,
    )


def audit_failure_protection():
    def hashes():
        return {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in ROOT.iterdir()
        }

    def batches():
        return {
            path.name
            for path in Path("/var/lib/wcs-exports").iterdir()
            if path.is_dir() and path.name.startswith("batch.")
        }

    before = hashes()
    previous_batch = ROOT.resolve()
    previous_batches = batches()
    failure = subprocess.run(
        ["sh", "/opt/wcs/export.sh"],
        env={**os.environ, "WCS_EXPORT_FAIL_AFTER_ROUTES": "1"},
        capture_output=True,
        text=True,
    )
    assert failure.returncode == 23, (failure.returncode, failure.stderr[-2000:])
    assert "injected failure after routes" in failure.stderr, failure.stderr[-2000:]
    assert hashes() == before, "a failed export changed the previous batch"
    assert ROOT.resolve() == previous_batch
    assert batches() == previous_batches, "a failed export left a staging batch behind"

    subprocess.run(["sh", "/opt/wcs/export.sh"], check=True)
    assert ROOT.resolve() != previous_batch
    assert len(batches() - previous_batches) == 1

    registry = load(ROOT / "endpoints.registry.json")
    raw = load(ROOT / "endpoints.raw.json")
    final = load(ROOT / "endpoints.json")
    assert (
        registry["created"] == raw["created"] == final["created"]
    ), "the retried batch mixes artifacts from different runs"
    for name in (
        "initial_rsg.json",
        "initial_variables.json",
        "provided_resource_values.json",
    ):
        assert (ROOT / name).read_bytes() == (Path("/opt/wcs/input") / name).read_bytes()
    print(
        json.dumps(
            {
                "failed_export_preserved_previous_batch": True,
                "retry_success": True,
                "retried_batch_internally_consistent": True,
                "initial_files_byte_identical": True,
            }
        ),
        flush=True,
    )


def main():
    hits = audit_endpoints()
    audit_schema()
    audit_rate_limits()
    audit_failure_protection()
    result = {
        "failed_export_preserved_previous_batch": True,
        "retry_success": True,
        "initial_files_byte_identical": True,
        "rate_limit": {
            "defaults_unchanged": True,
            "configured_limits_applied": True,
            "redis_keys_cleared_and_login_recovered": True,
        },
        "exclusion_hits": hits,
    }
    Path("/tmp/wcs-export-audit.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
