#!/usr/bin/env python3
"""Validate a staged GreaterWMS input bundle before it is published.

The checks are deliberately independent of the generation commands: the
filtered endpoint list is recomputed from the raw audit file and the exclusion
rules, every exclusion rule must actually match and remove something, the
native OpenAPI reconciliation must have no unmatched operations, and the
PostgreSQL schema document must describe the migrated application tables.
Initial JSON files are compared byte for byte, including legitimate empty files.

Diagnostics go to stderr; this script never writes to stdout and never
publishes anything itself.
"""

import fnmatch
import json
import os
import sys
from pathlib import Path

INITIAL_INPUTS = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
ALLOWED_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}


def main():
    if len(sys.argv) != 2:
        print("validate-export: usage: validate-export.py <staging-directory>", file=sys.stderr)
        raise SystemExit(2)
    stage = Path(sys.argv[1])
    input_dir = Path(os.environ.get("WCS_INPUT_DIR", "/opt/wcs/input"))
    exclusions_path = Path(
        os.environ.get("WCS_EXCLUSIONS", "/opt/wcs/endpoint-exclusions.json")
    )
    errors = []

    def check(condition, message):
        if not condition:
            errors.append(message)

    def load(name):
        path = stage / name
        if not path.is_file():
            errors.append("missing required bundle file: " + str(path))
            return None
        try:
            return json.loads(path.read_text())
        except ValueError as exc:
            errors.append("invalid JSON in {0}: {1}".format(path, exc))
            return None

    endpoints = load("endpoints.json")
    raw = load("endpoints.raw.json")
    registry = load("endpoints.registry.json")
    coverage = load("native-coverage.json")
    schema = load("schema.json")

    if not exclusions_path.is_file():
        errors.append("missing exclusion rules: " + str(exclusions_path))
        rules = []
    else:
        rules = json.loads(exclusions_path.read_text())

    if endpoints is not None:
        rows = endpoints.get("endpoints") or []
        check(bool(rows), "endpoints.json contains no endpoints")
        seen = set()
        for row in rows:
            path = row.get("path")
            methods = row.get("methods") or []
            check(isinstance(path, str) and path.startswith("/"), "bad endpoint path: {0!r}".format(path))
            check(bool(methods), "endpoint has no methods: {0!r}".format(path))
            for method in methods:
                upper = method.upper()
                check(upper in ALLOWED_METHODS, "disallowed method {0} on {1}".format(method, path))
                key = (path, upper)
                check(key not in seen, "duplicate endpoint method: {0} {1}".format(upper, path))
                seen.add(key)

    if raw is not None and rules and endpoints is not None:
        source_rows = raw.get("endpoints") or []
        check(bool(source_rows), "endpoints.raw.json contains no endpoints")
        check(raw.get("native_artifact") == "openapi.native.json",
              "endpoints.raw.json is missing the native OpenAPI audit reference")

        # Recompute the shared filter exactly as endpoint-tools/filter.py does.
        expected = []
        for endpoint in source_rows:
            row = dict(endpoint)
            methods = list(row["methods"])
            for rule in rules:
                if fnmatch.fnmatchcase(row["path"], rule["path"]):
                    removed = {m.upper() for m in rule.get("methods", methods)}
                    methods = [m for m in methods if m.upper() not in removed]
            if methods:
                row["methods"] = methods
                expected.append(row)
        check(expected == endpoints.get("endpoints"),
              "endpoints.json is not the exclusion-filtered raw registry")

        # Every exclusion rule must be effective: it must match a real route and
        # actually remove at least one method. Rules that match nothing would
        # silently misdescribe the deployed surface.
        for rule in rules:
            check(isinstance(rule.get("path"), str) and rule["path"].startswith("/"),
                  "exclusion rule has an invalid path: {0!r}".format(rule.get("path")))
            check(bool(rule.get("reason")), "exclusion rule has no reason: {0!r}".format(rule.get("path")))
            matched = [
                endpoint for endpoint in source_rows
                if fnmatch.fnmatchcase(endpoint["path"], rule["path"])
            ]
            check(bool(matched), "exclusion rule matched no route: {0}".format(rule["path"]))
            removed = 0
            for endpoint in matched:
                if "methods" in rule:
                    wanted = {m.upper() for m in rule["methods"]}
                    removed += len([m for m in endpoint["methods"] if m.upper() in wanted])
                else:
                    removed += len(endpoint["methods"])
            check(removed > 0, "exclusion rule removed no method: {0}".format(rule["path"]))

    if registry is not None:
        reconciliation = registry.get("reconciliation") or {}
        registry_rows = registry.get("endpoints") or []
        check(bool(registry_rows), "endpoints.registry.json contains no endpoints")
        check(
            isinstance(reconciliation.get("registry_rows"), int)
            and reconciliation.get("registry_rows") == len(registry_rows),
            "registry reconciliation row count does not match its endpoints",
        )
        check(
            isinstance(reconciliation.get("drf_paths_matched"), int)
            and reconciliation.get("drf_paths_matched") > 0,
            "registry reconciliation reports no matched DRF paths",
        )

    if coverage is not None:
        check(coverage.get("unmatched_native_operations") == [],
              "native OpenAPI operations without a runtime route: {0}".format(
                  coverage.get("unmatched_native_operations")))
        check(coverage.get("native_operations", 0) > 0,
              "native OpenAPI document contains no operations")

    if schema is not None:
        database = schema.get("database") or {}
        check(database.get("engine") == "postgresql", "schema.json is not a PostgreSQL export")
        tables = schema.get("tables") or []
        check(bool(tables), "schema.json contains no tables")
        names = {table.get("name") for table in tables}
        check("django_migrations" in names, "schema.json does not contain django_migrations")
        check("auth_user" in names, "schema.json does not contain auth_user")
        for table in tables:
            check(bool(table.get("name")), "schema table without a name")
            check(isinstance(table.get("columns"), list) and bool(table.get("columns")),
                  "schema table {0} has no columns".format(table.get("name")))
            for field in ("primary_key", "foreign_keys", "indexes"):
                check(isinstance(table.get(field), list),
                      "schema table {0} has no {1} list".format(table.get("name"), field))

    for name in INITIAL_INPUTS:
        staged = stage / name
        original = input_dir / name
        if not staged.is_file():
            errors.append("missing staged initial file: " + str(staged))
        elif not original.is_file():
            errors.append("missing adapter input file: " + str(original))
        elif staged.read_bytes() != original.read_bytes():
            errors.append(
                "{0} is not byte-identical to {1}".format(staged, original)
            )

    if errors:
        for message in errors:
            print("validate-export: ERROR: " + message, file=sys.stderr)
        raise SystemExit(1)

    print(
        "validate-export: bundle OK (endpoints={0}, raw={1}, rules={2}, tables={3}, "
        "initial files byte-identical)".format(
            len(endpoints["endpoints"]),
            len(raw["endpoints"]),
            len(rules),
            len(schema["tables"]),
        ),
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
