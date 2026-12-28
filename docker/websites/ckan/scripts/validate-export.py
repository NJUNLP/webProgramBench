#!/usr/bin/env python3
"""Validate a staged CKAN export bundle before it becomes visible.

The checks run against the staged directory produced by export.sh:

* ``endpoints.json`` and ``endpoints.raw.json`` parse, every path is in
  AutoTestSuite's token form, no explicit HEAD/OPTIONS remain, and no
  (path, methods) pair appears twice;
* applying ``endpoint-exclusions.json`` to ``endpoints.raw.json`` reproduces
  exactly the ``endpoints.json`` entry set, which proves the deployed
  exclusions both matched and left every non-excluded method in place;
* each exclusion rule reports its match/removal counts, and a rule that
  removes nothing fails the export;
* the native Action API dispatchers are present in the raw audit inventory
  and the required business endpoints survived filtering;
* ``schema.json`` contains CKAN's core tables, columns, primary key and the
  resource -> package foreign key;
* the three initial-state files are byte-identical to ``/opt/wcs/input`` and
  describe exactly the one seeded sysadmin account.

Diagnostics go to stderr; stdout stays empty. A non-zero exit means the
staged bundle must not replace the previous one.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
from pathlib import Path

WEBSITE_ID = "ckan"
STAGE = Path(sys.argv[1])
INPUT = Path(os.environ.get("WCS_INPUT_DIR", "/opt/wcs/input"))
EXCLUSIONS = Path(
    os.environ.get("WCS_EXCLUSIONS", "/opt/wcs/endpoint-exclusions.json")
)
INITIAL_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
ALLOWED_METHODS = {
    "GET",
    "POST",
    "PUT",
    "PATCH",
    "DELETE",
    "TRACE",
}
TOKEN_RE = re.compile(
    r"(:[A-Za-z_][A-Za-z0-9_]*|\{[^}]+\}|\[\.\.\.[A-Za-z_][A-Za-z0-9_]*\]"
    r"|\[[A-Za-z_][A-Za-z0-9_]*\])"
)

REQUIRED_ENDPOINTS = [
    ("GET", "/"),
    ("GET", "/dataset/"),
    ("GET", "/organization/"),
    ("GET", "/user/login"),
    ("POST", "/user/login"),
    ("GET", "/ckan-admin/"),
    ("GET", "/dataset/:id"),
    ("GET", "/dataset/:id/resource/:resource_id/download"),
    ("GET", "/api/3/action/status_show"),
    ("POST", "/api/3/action/status_show"),
    ("GET", "/api/3/action/package_search"),
    ("POST", "/api/3/action/package_search"),
    ("POST", "/api/3/action/package_create"),
    ("GET", "/api/3/action/datastore_search"),
    ("POST", "/api/3/action/datastore_search"),
    ("POST", "/api/3/action/datapusher_status"),
]

REQUIRED_TABLES = {
    "user": ("id", "name", "email", "password", "sysadmin", "state"),
    "package": ("id", "name", "owner_org", "private", "type"),
    "resource": ("id", "package_id", "url", "format"),
    "group": ("id", "name", "type", "is_organization", "state"),
    "member": (
        "id",
        "table_name",
        "table_id",
        "capacity",
        "group_id",
        "state",
    ),
    "api_token": ("id", "name", "user_id"),
    "task_status": ("id", "entity_id", "task_type", "key", "value"),
    "resource_view": ("id", "resource_id", "view_type"),
}


def fail(message: str) -> None:
    print("[export-validation] ERROR: {}".format(message), file=sys.stderr)
    raise SystemExit(1)


def read_json(path: Path, label: str) -> dict:
    if not path.is_file():
        fail("{} is missing ({})".format(label, path))
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError as error:
        fail("{} is not valid JSON: {}".format(label, error))


def check_endpoints(document: dict, label: str) -> list[dict]:
    if document.get("version") != 1:
        fail("{} version is not 1".format(label))
    if document.get("website") != WEBSITE_ID:
        fail("{} website is {!r}".format(label, document.get("website")))
    endpoints = document.get("endpoints")
    if not isinstance(endpoints, list) or not endpoints:
        fail("{} has no endpoints".format(label))
    seen = set()
    for entry in endpoints:
        path = entry.get("path")
        methods = entry.get("methods")
        if not isinstance(path, str) or not path.startswith("/"):
            fail("{}: invalid path {!r}".format(label, path))
        if "<" in path or ">" in path:
            fail(
                "{}: path {!r} still contains a Werkzeug converter".format(
                    label, path
                )
            )
        for match in TOKEN_RE.finditer(path):
            token = match.group(0)
            if not token.startswith(":"):
                fail(
                    "{}: path {!r} uses token {!r}; only :name is "
                    "accepted".format(label, path, token)
                )
        if not isinstance(methods, list) or not methods:
            fail("{}: {} has no methods".format(label, path))
        upper = [method.upper() for method in methods]
        if len(set(upper)) != len(upper):
            fail("{}: {} has duplicate methods".format(label, path))
        unknown = set(upper) - ALLOWED_METHODS
        if unknown:
            fail(
                "{}: {} has unsupported methods {}".format(
                    label, path, sorted(unknown)
                )
            )
        key = (path, tuple(sorted(upper)))
        if key in seen:
            fail("{}: duplicate endpoint {}".format(label, key))
        seen.add(key)
    return endpoints


def apply_rules(endpoints: list[dict], rules: list[dict]) -> tuple[list, list]:
    current = [
        {"path": entry["path"], "methods": list(entry["methods"])}
        for entry in endpoints
    ]
    report = []
    for rule in rules:
        matched = 0
        removed = 0
        removed_methods = []
        for entry in current:
            if not fnmatch.fnmatchcase(entry["path"], rule["path"]):
                continue
            matched += 1
            candidates = (
                [method.upper() for method in rule["methods"]]
                if "methods" in rule
                else [method.upper() for method in entry["methods"]]
            )
            hit = [
                method
                for method in entry["methods"]
                if method.upper() in candidates
            ]
            if hit:
                removed += len(hit)
                removed_methods.append(
                    {"path": entry["path"], "methods": hit}
                )
                entry["methods"] = [
                    method for method in entry["methods"] if method not in hit
                ]
        report.append(
            {
                "path": rule["path"],
                "methods": rule.get("methods"),
                "matched_endpoints": matched,
                "removed_methods": removed,
                "removed": removed_methods,
                "reason": rule.get("reason", ""),
            }
        )
    kept = [entry for entry in current if entry["methods"]]
    return kept, report


def check_schema() -> int:
    schema = read_json(STAGE / "schema.json", "schema.json")
    if schema.get("version") != 1:
        fail("schema.json version is not 1")
    if schema.get("website") != WEBSITE_ID:
        fail("schema.json website is {!r}".format(schema.get("website")))
    if schema.get("database", {}).get("engine") != "postgresql":
        fail("schema.json engine is not postgresql")
    tables = {table["name"]: table for table in schema.get("tables", [])}
    for name, columns in REQUIRED_TABLES.items():
        if name not in tables:
            fail("schema.json is missing table {}".format(name))
        present = {column["name"] for column in tables[name]["columns"]}
        absent = [column for column in columns if column not in present]
        if absent:
            fail(
                "schema.json table {} is missing columns {}".format(
                    name, absent
                )
            )
    if tables["user"].get("primary_key") != ["id"]:
        fail("schema.json user primary key is not id")
    if not any(
        fk.get("references_table") == "package"
        for fk in tables["resource"].get("foreign_keys") or []
    ):
        fail("schema.json resource has no foreign key to package")
    return len(tables)


def check_initial_state() -> int:
    for name in INITIAL_FILES:
        staged = STAGE / name
        source = INPUT / name
        if not source.is_file():
            fail("missing input file {}".format(source))
        if not staged.is_file():
            fail("missing staged file {}".format(staged))
        if staged.read_bytes() != source.read_bytes():
            fail("{} is not byte-identical to {}".format(staged, source))

    rsg = read_json(STAGE / "initial_rsg.json", "initial_rsg.json")
    nodes = rsg.get("data", {}).get("nodes")
    if not isinstance(nodes, list) or len(nodes) != 1:
        fail("initial_rsg.json must declare exactly one seeded account")
    node = nodes[0]
    if node.get("id") != "InitialAdministratorAccount":
        fail("initial_rsg.json node id is {!r}".format(node.get("id")))
    if node.get("status") != "ACTIVE":
        fail("initial administrator is not ACTIVE")
    attributes = node.get("attributes", {})
    if attributes.get("sysadmin", {}).get("value") is not True:
        fail("initial administrator is not marked sysadmin")
    if attributes.get("external", {}).get("value") is not True:
        fail("initial administrator is not marked external")

    variables = read_json(
        STAGE / "initial_variables.json", "initial_variables.json"
    )
    entries = variables.get("variables", [])
    if len(entries) != 3:
        fail("initial_variables.json must declare three variables")
    if variables.get("analyzed_efg_nodes") != []:
        fail("analyzed_efg_nodes must be empty")
    bindings = variables.get("bindings", [])
    values = read_json(
        STAGE / "provided_resource_values.json",
        "provided_resource_values.json",
    ).get("resources", {})
    for variable in entries:
        resource = variable["resource"]
        name = variable["name"]
        if resource != "InitialAdministratorAccount":
            fail("unexpected variable resource {!r}".format(resource))
        if variable.get("type") != "string":
            fail("variable {} is not a string".format(name))
        regex = re.compile(variable["regex"])
        if not regex.match(variable.get("example", "")):
            fail("example for {} does not match its regex".format(name))
        binding = next(
            (
                item
                for item in bindings
                if item.get("resource") == resource
                and item.get("variable") == name
            ),
            None,
        )
        if binding is None:
            fail("missing supplied binding for {}".format(name))
        if binding.get("efg_node") is not None:
            fail("binding for {} is not efg_node=null".format(name))
        if (
            binding.get("binding_type") != "supplied"
            or binding.get("source") != "human_provided"
        ):
            fail("binding for {} is not supplied/human_provided".format(name))
        value = values.get(resource, {}).get(name)
        if value is None:
            fail("provided values are missing {}.{}".format(resource, name))
        if not regex.match(value):
            fail("provided value for {} does not match its regex".format(name))
    return len(entries)


def main() -> None:
    if not STAGE.is_dir():
        fail("staging directory {} does not exist".format(STAGE))
    rules = json.loads(EXCLUSIONS.read_text())
    if not isinstance(rules, list):
        fail("endpoint-exclusions.json must be a JSON array")

    raw = read_json(STAGE / "endpoints.raw.json", "endpoints.raw.json")
    filtered = read_json(STAGE / "endpoints.json", "endpoints.json")
    raw_endpoints = check_endpoints(raw, "endpoints.raw.json")
    filtered_endpoints = check_endpoints(filtered, "endpoints.json")

    expected, report = apply_rules(raw_endpoints, rules)
    expected_pairs = {
        (entry["path"], method)
        for entry in expected
        for method in entry["methods"]
    }
    actual_pairs = {
        (entry["path"], method)
        for entry in filtered_endpoints
        for method in entry["methods"]
    }
    if expected_pairs != actual_pairs:
        missing = sorted(expected_pairs - actual_pairs)
        extra = sorted(actual_pairs - expected_pairs)
        fail(
            "filtered endpoints do not match exclusions: missing={} "
            "unexpected={}".format(missing[:10], extra[:10])
        )
    for rule, result in zip(rules, report):
        if (
            result["matched_endpoints"] < 1
            or result["removed_methods"] < 1
        ):
            fail(
                "exclusion rule {!r} matched {} endpoint(s) and removed {} "
                "method(s)".format(
                    rule["path"],
                    result["matched_endpoints"],
                    result["removed_methods"],
                )
            )

    filtered_set = {
        (entry["path"], method)
        for entry in filtered_endpoints
        for method in entry["methods"]
    }
    for method, path in REQUIRED_ENDPOINTS:
        if (path, method) not in filtered_set:
            fail("required endpoint {} {} is missing".format(method, path))

    raw_paths = {entry["path"] for entry in raw_endpoints}
    for dispatcher in (
        "/api/action/:logic_function",
        "/api/:ver/action/:logic_function",
    ):
        if dispatcher not in raw_paths:
            fail(
                "native Action API dispatcher {} is missing from the raw "
                "inventory".format(dispatcher)
            )

    tables = check_schema()
    variables = check_initial_state()

    report_path = STAGE / "endpoint-exclusions-report.json"
    report_path.write_text(
        json.dumps(
            {
                "raw_endpoints": len(raw_endpoints),
                "filtered_endpoints": len(filtered_endpoints),
                "rules": report,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )

    print(
        "[export-validation] {} endpoints before exclusions, {} after; "
        "{} tables in schema; {} exclusion rules; {} initial "
        "variables".format(
            len(raw_endpoints),
            len(filtered_endpoints),
            tables,
            len(rules),
            variables,
        ),
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
