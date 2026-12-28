"""Independent cross-check of the Crater export package.

Runs inside website/api after export.sh. It compares the official
`artisan route:list --json` output with the framework route registry, the
published endpoint list with the declared exclusion rules, and schema.json with
PostgreSQL's information_schema. It then injects a mid-export failure and
proves that the previous batch survives and that the retry publishes one
complete batch.
"""

import fnmatch
import hashlib
import json
import os
import subprocess
from pathlib import Path

ROOT = Path("/exports")
INPUT_DIR = Path("/opt/wcs/input")
EXCLUSIONS = Path("/opt/wcs/endpoint-exclusions.json")
INPUT_NAMES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)


def key(row):
    # route:list --json normalizes a leading namespace backslash away, while
    # Route::getRoutes() keeps it (the only observed difference: one vendor
    # BroadcastController action). Strip it on both sides so this comparison
    # tests route identity, not the artisan formatter's string normalization.
    return (
        row["uri"],
        tuple(sorted({m.upper() for m in row["methods"]})),
        row["action"].lstrip("\\"),
    )


raw = json.loads((ROOT / "endpoints.raw.json").read_text())["endpoints"]
routes = json.loads((ROOT / "endpoints.json").read_text())["endpoints"]
registry = json.loads(subprocess.check_output(["php", "/tmp/audit.php"], text=True))
assert sorted(map(key, raw)) == sorted(map(key, registry)), (
    "route:list and the framework route registry disagree"
)

rules = json.loads(EXCLUSIONS.read_text())
hits = {}
for rule in rules:
    matched = [row for row in raw if fnmatch.fnmatchcase(row["path"], rule["path"])]
    assert matched, rule
    hits[rule["path"]] = len(matched)

# Every published row must be one native row with exactly the declared methods
# removed; no route may be dropped, added or rewritten elsewhere.
for original in raw:
    methods = set(original["methods"])
    for rule in rules:
        if fnmatch.fnmatchcase(original["path"], rule["path"]):
            methods -= {m.upper() for m in rule.get("methods", methods)}
    matches = [
        row
        for row in routes
        if row["uri"] == original["uri"]
        and row["action"] == original["action"]
        and row["path"] == "/" + original["uri"].lstrip("/")
    ]
    if methods:
        assert matches, ("native route disappeared", original["uri"])
        assert {m.upper() for row in matches for m in row["methods"]} == methods, (
            original["uri"],
            methods,
        )
        for row in matches:
            for name, value in original.items():
                if name in ("path", "methods"):
                    continue
                assert row[name] == value, (name, row["uri"])
    else:
        assert not matches, ("excluded route was published", original["uri"])

published = {(row["path"], method.upper()) for row in routes for method in row["methods"]}
for rule in rules:
    if rule.get("methods"):
        removed = {m.upper() for m in rule["methods"]}
        for row in raw:
            if not fnmatch.fnmatchcase(row["path"], rule["path"]):
                continue
            for method in row["methods"]:
                if method.upper() not in removed:
                    assert (row["path"], method.upper()) in published, (
                        "retained method disappeared",
                        row["path"],
                        method,
                    )


def sql(query):
    return subprocess.check_output(
        ["psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-c", query], text=True
    ).splitlines()


schema = json.loads((ROOT / "schema.json").read_text())["tables"]
assert schema
assert sorted(table["schema"] + "." + table["name"] for table in schema) == sorted(
    sql(
        "select table_schema||'.'||table_name from information_schema.tables "
        "where table_type='BASE TABLE' and table_schema not in "
        "('pg_catalog','information_schema')"
    )
)
for table in schema:
    name = table["name"]
    assert sorted(column["name"] for column in table["columns"]) == sorted(
        sql(
            "select column_name from information_schema.columns "
            "where table_schema='public' and table_name='" + name + "'"
        )
    )
    assert table["primary_key"] == sql(
        "select k.column_name from information_schema.table_constraints c "
        "join information_schema.key_column_usage k "
        "using (constraint_catalog,constraint_schema,constraint_name) "
        "where c.table_schema='public' and c.table_name='" + name + "' "
        "and c.constraint_type='PRIMARY KEY' order by k.ordinal_position"
    )
    assert len(table["foreign_keys"]) == int(
        sql(
            "select count(*) from information_schema.table_constraints "
            "where table_schema='public' and table_name='" + name + "' "
            "and constraint_type='FOREIGN KEY'"
        )[0]
    )
    fk_rows = sql(
        "select tc.constraint_name||'|'||k.column_name||'|'||u.table_name||'|'||u.column_name "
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
        "where tc.table_schema='public' and tc.table_name='" + name + "' "
        "and tc.constraint_type='FOREIGN KEY' "
        "order by tc.constraint_name,k.ordinal_position"
    )
    independent = {}
    for row in fk_rows:
        constraint, column, target, target_column = row.split("|")
        group = independent.setdefault(
            constraint,
            {
                "columns": [],
                "references_table": target,
                "references_columns": [],
            },
        )
        group["columns"].append(column)
        group["references_columns"].append(target_column)

    def fk_key(foreign):
        return (
            tuple(foreign["columns"]),
            foreign["references_table"],
            tuple(foreign["references_columns"]),
        )

    assert sorted(map(fk_key, table["foreign_keys"])) == sorted(
        map(fk_key, independent.values())
    )
    assert sorted(index["name"] for index in table["indexes"]) == sorted(
        sql(
            "select indexname from pg_indexes "
            "where schemaname='public' and tablename='" + name + "'"
        )
    )


def hashes():
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in ROOT.iterdir()
        if path.is_file()
    }


before = hashes()
previous = ROOT.resolve()
failure = subprocess.run(
    ["sh", "/opt/wcs/export.sh"],
    env={**os.environ, "WCS_EXPORT_FAIL_AFTER_ROUTES": "1"},
)
assert failure.returncode == 23, failure.returncode
assert hashes() == before, "failed export changed the published package"
assert ROOT.resolve() == previous, "failed export switched the pointer"

subprocess.run(["sh", "/opt/wcs/export.sh"], check=True)
assert ROOT.resolve() != previous
names = {path.name for path in ROOT.iterdir() if path.is_file()}
for name in (
    "endpoints.json",
    "endpoints.raw.json",
    "schema.json",
    "routes.native.json",
    "native-generation.log",
):
    assert name in names, name
assert len({path.resolve().parent for path in ROOT.iterdir() if path.is_file()}) == 1, (
    "published files do not come from one batch"
)
for name in INPUT_NAMES:
    assert (ROOT / name).read_bytes() == (INPUT_DIR / name).read_bytes()
    assert (ROOT / name).stat().st_size > 0, name

print(
    json.dumps(
        {
            "registry_routes": len(registry),
            "published_routes": len(routes),
            "tables": len(schema),
            "exclusion_hits": hits,
            "failed_export_preserved_previous_batch": True,
            "retry_success_one_batch": True,
            "inputs_match_and_non_empty": True,
            "columns_keys_foreign_keys_indexes_checked": True,
        },
        ensure_ascii=False,
    )
)
