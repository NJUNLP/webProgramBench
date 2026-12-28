#!/usr/bin/env python3
"""Validate a staged Sulu export batch before it replaces /exports.

Checks run against the staged files only; the previous package is never read
or modified. Diagnostics go to stderr so the export command's stdout stays
free of log output.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import sys
from pathlib import Path

REQUIRED_FILES = (
    "endpoints.json",
    "endpoints.raw.json",
    "routes.admin.native.json",
    "routes.website.native.json",
    "schema.json",
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)

INITIAL_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)

# The startup seed is created by the native security commands; these tables
# prove that sulu:build created the ORM schema and that the seed rows have a
# realistic home.
REQUIRED_TABLES = ("se_users", "se_roles", "se_user_roles", "co_contacts")


def fail(message: str) -> None:
    print(f"export validation failed: {message}", file=sys.stderr)
    raise SystemExit(1)


def read_json(path: Path, label: str):
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        fail(f"cannot read {label} ({path}): {exc}")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        fail(f"{label} ({path}) is not valid JSON: {exc}")


def endpoint_list(document, label: str):
    if not isinstance(document, dict):
        fail(f"{label} is not a JSON object")
    endpoints = document.get("endpoints")
    if not isinstance(endpoints, list) or not endpoints:
        fail(f"{label} has no endpoints")
    for index, endpoint in enumerate(endpoints):
        if not isinstance(endpoint, dict):
            fail(f"{label} endpoint #{index} is not an object")
        path = endpoint.get("path")
        methods = endpoint.get("methods")
        if not isinstance(path, str) or not path.startswith("/"):
            fail(f"{label} endpoint #{index} has no absolute path")
        if not isinstance(methods, list) or not methods:
            fail(f"{label} endpoint {path} has no methods")
        for method in methods:
            if not isinstance(method, str) or not method:
                fail(f"{label} endpoint {path} has an invalid method")
        # The consumer expands the singular "method" and the plural "methods"
        # together, so a top-level "method" (Symfony reports "ANY"/"GET|POST")
        # would create bogus verb entries. The native verb lives in native_route.
        if "method" in endpoint:
            fail(f"{label} endpoint {path} carries a top-level method field")
        if "native_route" in endpoint and not isinstance(endpoint["native_route"], dict):
            fail(f"{label} endpoint {path} has a non-object native_route")
    return endpoints


def removed_methods(rule, methods):
    if "methods" not in rule:
        return set(methods)
    return {str(method).upper() for method in rule["methods"]}


def check_exclusions(raw_endpoints, filtered_endpoints, rules):
    if not isinstance(rules, list):
        fail("endpoint-exclusions.json is not a JSON array")

    for index, rule in enumerate(rules):
        if not isinstance(rule, dict) or not isinstance(rule.get("path"), str):
            fail(f"exclusion rule #{index} has no path")
        pattern = rule["path"]
        matches = [
            endpoint for endpoint in raw_endpoints
            if fnmatch.fnmatchcase(endpoint["path"], pattern)
        ]
        if not matches:
            fail(f"exclusion rule {pattern!r} does not match any native route")

        hit = False
        for endpoint in matches:
            methods = {method.upper() for method in endpoint["methods"]}
            removed = removed_methods(rule, endpoint["methods"])
            if removed & methods:
                hit = True

            # The filtered document may still carry a different route with the
            # same path (other methods); compare method sets per path.
            available = {
                method.upper()
                for candidate in filtered_endpoints
                if candidate["path"] == endpoint["path"]
                for method in candidate["methods"]
            }

            kept = methods - removed
            missing = kept - available
            if missing:
                fail(
                    f"exclusion rule {pattern!r} removed methods it should keep "
                    f"from {endpoint['path']}: {sorted(missing)}"
                )

            still_exposed = (removed & methods) & available
            if still_exposed:
                fail(
                    f"exclusion rule {pattern!r} left removed methods on "
                    f"{endpoint['path']}: {sorted(still_exposed)}"
                )

        if not hit:
            fail(f"exclusion rule {pattern!r} matches routes but removes no methods")


def check_schema(stage: Path):
    schema = read_json(stage / "schema.json", "schema.json")
    if not isinstance(schema, dict):
        fail("schema.json is not a JSON object")
    if schema.get("website") != "sulu":
        fail("schema.json does not declare website=sulu")
    tables = schema.get("tables")
    if not isinstance(tables, list) or not tables:
        fail("schema.json contains no tables")

    names = set()
    for table in tables:
        if not isinstance(table, dict) or not isinstance(table.get("name"), str):
            fail("schema.json contains a table without a name")
        names.add(table["name"])
        columns = table.get("columns")
        if not isinstance(columns, list) or not columns:
            fail(f"schema.json table {table['name']} has no columns")

    missing = [name for name in REQUIRED_TABLES if name not in names]
    if missing:
        fail(f"schema.json is missing expected tables: {missing}")


def check_initial_files(stage: Path, input_directory: Path):
    for name in INITIAL_FILES:
        source = input_directory / name
        staged = stage / name
        if not source.is_file():
            fail(f"input file {source} does not exist")
        if not staged.is_file():
            fail(f"staged file {staged} does not exist")
        if source.read_bytes() != staged.read_bytes():
            fail(f"{name} is not byte-identical to {source}")
        # Zero-byte files are a valid representation of "no initial data" and
        # must not be parsed or rewritten into "{}".
        if source.stat().st_size > 0:
            read_json(source, name)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True, type=Path)
    parser.add_argument("--input", required=True, type=Path, dest="input_directory")
    parser.add_argument("--rules", required=True, type=Path)
    arguments = parser.parse_args()

    stage = arguments.stage
    if not stage.is_dir():
        fail(f"stage directory {stage} does not exist")

    for name in REQUIRED_FILES:
        if not (stage / name).is_file():
            fail(f"required export file {name} is missing")

    raw_document = read_json(stage / "endpoints.raw.json", "endpoints.raw.json")
    endpoints = read_json(stage / "endpoints.json", "endpoints.json")
    if endpoints.get("website") != "sulu":
        fail("endpoints.json does not declare website=sulu")

    raw_endpoints = endpoint_list(raw_document, "endpoints.raw.json")
    filtered_endpoints = endpoint_list(endpoints, "endpoints.json")

    # The two native context dumps are audit artifacts; they must be readable
    # JSON produced by debug:router.
    read_json(stage / "routes.admin.native.json", "routes.admin.native.json")
    read_json(stage / "routes.website.native.json", "routes.website.native.json")

    rules = read_json(arguments.rules, "endpoint-exclusions.json")
    check_exclusions(raw_endpoints, filtered_endpoints, rules)
    check_schema(stage)
    check_initial_files(stage, arguments.input_directory)

    print(
        f"export validation passed: {len(raw_endpoints)} native endpoints, "
        f"{len(filtered_endpoints)} exported endpoints",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
