#!/usr/bin/env python3
"""Validate a staged export batch before it becomes the consumable package."""

import fnmatch
import json
import sys
from pathlib import Path

INPUT_DIR = Path("/opt/wcs/input")
EXCLUSIONS = Path("/opt/wcs/endpoint-exclusions.json")


def apply_rules(endpoints, rules):
    kept = []
    for endpoint in endpoints:
        row = dict(endpoint)
        methods = list(row["methods"])
        for rule in rules:
            if fnmatch.fnmatchcase(row["path"], rule["path"]):
                removed = {m.upper() for m in rule.get("methods", methods)}
                methods = [m for m in methods if m.upper() not in removed]
        if methods:
            row["methods"] = methods
            kept.append(row)
    return kept


def signature(endpoints):
    return sorted(
        (row["path"], tuple(sorted({m.upper() for m in row["methods"]})))
        for row in endpoints
    )


def main():
    stage = Path(sys.argv[1])
    rules = json.loads(EXCLUSIONS.read_text())

    for name in (
        "endpoints.json",
        "endpoints.raw.json",
        "schema.json",
        "routes.native.json",
        "native-generation.log",
    ):
        assert (stage / name).exists(), f"missing {name}"

    raw_document = json.loads((stage / "endpoints.raw.json").read_text())
    document = json.loads((stage / "endpoints.json").read_text())
    schema = json.loads((stage / "schema.json").read_text())

    assert raw_document.get("version") == 1
    assert raw_document.get("website") == "crater"
    raw = raw_document["endpoints"]
    assert raw, "native route export is empty"

    assert document.get("version") == 1
    assert document.get("website") == "crater"
    endpoints = document["endpoints"]
    assert endpoints, "filtered endpoint export is empty"

    for row in endpoints:
        assert row["path"].startswith("/"), row["path"]
        assert row["methods"], row["path"]
        assert row["methods"] == [m.upper() for m in row["methods"]]

    # The delivered list must be exactly the native list with the declared
    # exclusions applied: no route silently dropped or added elsewhere.
    assert signature(endpoints) == signature(apply_rules(raw, rules)), (
        "filtered endpoints are not the result of applying the exclusions"
    )

    # Every declared rule must match a real native route and, when it lists
    # methods, actually remove at least one of them. Methods that the rule does
    # not remove must still be present on the delivered route.
    filtered_pairs = {
        (row["path"], method.upper())
        for row in endpoints
        for method in row["methods"]
    }

    for rule in rules:
        matched = [
            row for row in raw if fnmatch.fnmatchcase(row["path"], rule["path"])
        ]
        assert matched, f"exclusion rule matched no route: {rule['path']}"
        if rule.get("methods"):
            removed = {m.upper() for m in rule["methods"]}
            assert any(
                removed & {m.upper() for m in row["methods"]} for row in matched
            ), f"exclusion rule removed no method: {rule['path']}"
            for row in matched:
                for method in row["methods"]:
                    if method.upper() not in removed:
                        assert (row["path"], method.upper()) in filtered_pairs, (
                            f"retained method disappeared: {row['path']} {method}"
                        )

    assert schema.get("version") == 1
    assert schema.get("website") == "crater"
    assert schema.get("database", {}).get("engine") == "postgresql"
    assert schema.get("tables"), "schema export has no tables"

    for name in (
        "initial_rsg.json",
        "initial_variables.json",
        "provided_resource_values.json",
    ):
        staged = (stage / name).read_bytes()
        source = (INPUT_DIR / name).read_bytes()
        assert staged == source, f"{name} differs from {INPUT_DIR / name}"


if __name__ == "__main__":
    main()
    print("export validation passed", file=sys.stderr)
