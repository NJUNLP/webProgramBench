#!/usr/bin/env python3
"""Validate a staged Airsonic-Advanced export bundle before it is published.

The checks mirror the consumer contract and the shared endpoint filter:

* endpoints.json is the exact result of applying endpoint-exclusions.json to
  the raw native inventory, with non-empty paths and methods.
* every exclusion rule matches at least one native endpoint, and every rule
  that names methods actually removes at least one method. An exclusion rule
  that matches nothing is a stale rule and fails the export.
* schema.json is a PostgreSQL catalog document with the expected core tables.
* the three initial-state files are byte-identical copies of input/.

Diagnostics go to stderr; successful validation writes a short JSON summary to
stderr as well so export.sh stdout stays reserved for JSON producers.
"""

import fnmatch
import json
import sys
from pathlib import Path

REQUIRED_TABLES = {
    "users",
    "user_credentials",
    "media_file",
    "playlist",
    "music_folder",
}
INITIAL_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)


def fail(message):
    print("[validate-export] ERROR: " + message, file=sys.stderr)
    raise SystemExit(1)


def load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        fail("cannot read {}: {}".format(path, error))


def matching_rule_indexes(row, rules):
    return [
        index
        for index, rule in enumerate(rules)
        if fnmatch.fnmatchcase(row["path"], rule["path"])
    ]


def apply_exclusions(rows, rules):
    kept = []
    for endpoint in rows:
        row = dict(endpoint)
        methods = list(row["methods"])
        for rule in rules:
            if fnmatch.fnmatchcase(row["path"], rule["path"]):
                if "methods" in rule:
                    removed = {method.upper() for method in rule["methods"]}
                else:
                    removed = {method.upper() for method in methods}
                methods = [method for method in methods if method.upper() not in removed]
        if methods:
            row["methods"] = methods
            kept.append(row)
    return kept


def main():
    if len(sys.argv) != 5:
        fail("usage: validate-export.py STAGE EXCLUSIONS INPUT_DIR WEBSITE_ID")
    stage = Path(sys.argv[1])
    exclusions_path = Path(sys.argv[2])
    input_dir = Path(sys.argv[3])
    website_id = sys.argv[4]

    rules = load_json(exclusions_path)
    if not isinstance(rules, list):
        fail("{} must be a JSON array".format(exclusions_path))
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict) or not isinstance(rule.get("path"), str):
            fail("exclusion rule #{} has no path".format(index))
        if "methods" in rule and not (
            isinstance(rule["methods"], list)
            and all(isinstance(method, str) for method in rule["methods"])
        ):
            fail("exclusion rule #{} has invalid methods".format(index))

    raw = load_json(stage / "endpoints.raw.json")
    endpoints = load_json(stage / "endpoints.json")
    if raw.get("version") != 1 or raw.get("website") != website_id:
        fail("endpoints.raw.json has an unexpected version/website")
    if endpoints.get("version") != 1 or endpoints.get("website") != website_id:
        fail("endpoints.json has an unexpected version/website")
    if not isinstance(raw.get("endpoints"), list) or not raw["endpoints"]:
        fail("endpoints.raw.json has no endpoints")
    if not isinstance(endpoints.get("endpoints"), list) or not endpoints["endpoints"]:
        fail("endpoints.json has no endpoints")

    for row in raw["endpoints"]:
        if not isinstance(row.get("path"), str) or not row["path"].startswith("/"):
            fail("raw endpoint has an invalid path: {!r}".format(row))
        if not isinstance(row.get("methods"), list):
            fail("raw endpoint has no methods list: {!r}".format(row))

    for row in endpoints["endpoints"]:
        if not isinstance(row.get("path"), str) or not row["path"].startswith("/"):
            fail("endpoint has an invalid path: {!r}".format(row))
        methods = row.get("methods")
        if not isinstance(methods, list) or not methods:
            fail("endpoint has no methods: {!r}".format(row))
        if any(not isinstance(method, str) or method != method.upper() for method in methods):
            fail("endpoint methods must be uppercase strings: {!r}".format(row))

    expected = apply_exclusions(raw["endpoints"], rules)
    if expected != endpoints["endpoints"]:
        fail("endpoints.json is not the exact filtered projection of the raw inventory")

    hits = [0] * len(rules)
    removed_hits = [0] * len(rules)
    for row in raw["endpoints"]:
        indexes = matching_rule_indexes(row, rules)
        if not row["methods"] and not indexes:
            fail(
                "raw endpoint {} has no native methods and no exclusion rule "
                "explains its omission".format(row.get("path"))
            )
        for index in indexes:
            hits[index] += 1
            rule = rules[index]
            if "methods" in rule:
                removed = {method.upper() for method in rule["methods"]}
                if any(method.upper() in removed for method in row["methods"]):
                    removed_hits[index] += 1
    for index, rule in enumerate(rules):
        if hits[index] == 0:
            fail(
                "exclusion rule #{} ({}) matches no native endpoint".format(
                    index, rule["path"]
                )
            )
        if "methods" in rule and removed_hits[index] == 0:
            fail(
                "exclusion rule #{} ({}) removes no method".format(
                    index, rule["path"]
                )
            )

    schema = load_json(stage / "schema.json")
    if schema.get("version") != 1 or schema.get("website") != website_id:
        fail("schema.json has an unexpected version/website")
    database = schema.get("database") or {}
    if database.get("engine") != "postgresql":
        fail("schema.json is not a PostgreSQL catalog document")
    tables = schema.get("tables")
    if not isinstance(tables, list) or not tables:
        fail("schema.json has no tables")
    names = {table.get("name") for table in tables if isinstance(table, dict)}
    missing = sorted(REQUIRED_TABLES - names)
    if missing:
        fail("schema.json is missing required tables: {}".format(", ".join(missing)))
    for table in tables:
        if (
            not isinstance(table.get("schema"), str)
            or not isinstance(table.get("columns"), list)
        ):
            fail("schema table has no schema/columns: {!r}".format(table.get("name")))

    for name in INITIAL_FILES:
        staged = (stage / name).read_bytes()
        source = (input_dir / name).read_bytes()
        if staged != source:
            fail("{} is not byte-identical to input/".format(name))

    if not isinstance(raw.get("non_annotated_handlers"), list):
        fail("endpoints.raw.json does not record non-annotated handlers")

    print(
        json.dumps(
            {
                "endpoints": len(endpoints["endpoints"]),
                "raw_endpoints": len(raw["endpoints"]),
                "non_annotated_handlers": len(raw["non_annotated_handlers"]),
                "exclusion_rules": len(rules),
                "exclusion_matched": hits,
                "tables": len(tables),
            },
            separators=(",", ":"),
        ),
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
