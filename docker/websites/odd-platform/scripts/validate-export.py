#!/usr/bin/env python3
"""Validate a staged ODD Platform export bundle before it replaces /exports.

The validation is independent of the generator: the filtered inventory is
recomputed from the raw inventory with the shared fnmatch filter, the schema
document is checked against the tables, columns, keys and indexes this
application's migrations create, and the three initial-state files are compared
byte for byte with the adapter input.

Usage: validate-export.py STAGE EXCLUSIONS INPUT_DIR WEBSITE_ID TOOLS_DIR
Exit status is non-zero on the first failed assertion.
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys

WEBSITE_ID = "odd-platform"
INITIAL_FILES = ("initial_rsg.json", "initial_variables.json", "provided_resource_values.json")

REQUIRED_ENDPOINTS = [
    ("GET", "/api/identity/whoami"),
    ("GET", "/api/features/active"),
    ("GET", "/api/directory"),
    ("GET", "/api/datasources"),
    ("POST", "/api/datasources"),
    ("GET", "/api/terms"),
    ("POST", "/api/terms"),
    ("POST", "/api/search"),
    ("GET", "/api/dataentities/{data_entity_id}"),
    ("POST", "/api/dataentities/{data_entity_id}/terms"),
    ("GET", "/api/dataentities/{data_entity_id}/alerts"),
    ("GET", "/api/dataentities/{data_entity_id}/attachments"),
    ("GET", "/api/dataentities/{data_entity_id}/lineage/upstream"),
    ("GET", "/api/dataentities/{data_entity_id}/lineage/downstream"),
    ("GET", "/api/dataentities/{data_entity_id}/files/uploads"),
    ("POST", "/api/dataentities/{data_entity_id}/files/uploads"),
    ("PUT", "/api/dataentities/{data_entity_id}/files/uploads/{upload_id}"),
    ("POST", "/api/dataentities/{data_entity_id}/files/uploads/{upload_id}/chunks"),
    ("GET", "/api/dataentities/{data_entity_id}/files/{file_id}"),
    ("POST", "/ingestion/entities"),
    ("POST", "/ingestion/datasources"),
    ("POST", "/ingestion/alert/alertmanager"),
]

REQUIRED_TABLES = [
    "activity",
    "alert",
    "collector",
    "data_entity",
    "data_entity_to_term",
    "data_source",
    "dataset_field",
    "dataset_structure",
    "file",
    "lineage",
    "message",
    "metadata_field",
    "namespace",
    "owner",
    "ownership",
    "policy",
    "query_example",
    "role",
    "search_entrypoint",
    "tag",
    "term",
    "token",
]


def log(message: str) -> None:
    print(f"[wcs-export] {message}", file=sys.stderr)


def fail(message: str) -> None:
    log(f"validation error: {message}")
    raise SystemExit(1)


def read_json(path: pathlib.Path, label: str):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        fail(f"{label} is missing ({path})")
    except ValueError as error:
        fail(f"{label} is not valid JSON: {error}")


def pairs(document: dict) -> list[tuple[str, str]]:
    return [
        (entry["path"], method)
        for entry in document["endpoints"]
        for method in entry["methods"]
    ]


def check_endpoints(stage: pathlib.Path, exclusions: pathlib.Path, tools_dir: pathlib.Path) -> None:
    raw = read_json(stage / "endpoints.raw.json", "endpoints.raw.json")
    filtered = read_json(stage / "endpoints.json", "endpoints.json")
    rules = json.loads(exclusions.read_text(encoding="utf-8"))
    report = read_json(stage / "endpoint-filter-report.json", "endpoint-filter-report.json")

    for label, document in (("endpoints.raw.json", raw), ("endpoints.json", filtered)):
        if document.get("version") != 1:
            fail(f"{label} version is not 1")
        if document.get("website") != WEBSITE_ID:
            fail(f"{label} website is {document.get('website')!r}, expected {WEBSITE_ID!r}")
        if not isinstance(document.get("endpoints"), list) or not document["endpoints"]:
            fail(f"{label} has no endpoints array")

    raw_pairs = pairs(raw)
    filtered_pairs = pairs(filtered)
    if len(set(raw_pairs)) != len(raw_pairs):
        fail("raw route inventory has duplicate path/method pairs")
    if len(set(filtered_pairs)) != len(filtered_pairs):
        fail("endpoint list has duplicate path/method pairs")

    # Recompute the filtered inventory with the shared filter instead of trusting
    # the generator's own application of the rules.
    completed = subprocess.run(
        [sys.executable, str(tools_dir / "filter.py"), str(exclusions)],
        input=json.dumps(raw).encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0:
        fail(f"shared endpoint filter failed: {completed.stderr.decode(errors='replace')}")
    expected_pairs = pairs(json.loads(completed.stdout))
    missing = sorted(set(expected_pairs) - set(filtered_pairs))
    extra = sorted(set(filtered_pairs) - set(expected_pairs))
    if missing:
        fail(f"filtered endpoints are missing native routes: {missing[:5]}")
    if extra:
        fail(f"filtered endpoints contain routes the rules should have removed: {extra[:5]}")

    for entry in filtered["endpoints"]:
        if not entry.get("path", "").startswith("/"):
            fail(f"invalid endpoint path {entry.get('path')!r}")
        if not entry.get("methods"):
            fail(f"endpoint {entry['path']} has no methods")
        unexpected = set(entry["methods"]) & {"HEAD", "OPTIONS"}
        if unexpected:
            fail(f"endpoint {entry['path']} exposes {sorted(unexpected)}")
        if not entry.get("operations") or set(entry["operations"]) != set(entry["methods"]):
            fail(f"endpoint {entry['path']} does not carry one native operation per method")

    if len(report) != len(rules):
        fail(f"filter report covers {len(report)} rules but {len(rules)} are declared")
    for rule in report:
        if rule.get("matched_routes", 0) < 1 or rule.get("removed_methods", 0) < 1:
            # A static_absent rule describes a feature-gated route that is deliberately
            # missing from the live document; there is nothing for the filter to remove,
            # so a zero match is the expected result for that rule only.
            declared = next(
                (item for item in rules if item.get("path") == rule.get("path")), {}
            )
            if declared.get("static_absent"):
                continue
            fail(
                f"exclusion rule {rule.get('path')!r} matched {rule.get('matched_routes')} routes "
                f"and removed {rule.get('removed_methods')} methods"
            )

    for method, path in REQUIRED_ENDPOINTS:
        if (path, method) not in set(filtered_pairs):
            fail(f"required endpoint {method} {path} is missing")

    absent_rules = [rule for rule in rules if rule.get("static_absent")]
    feature_gated = {
        (rule["path"], method.upper())
        for rule in absent_rules
        for method in rule.get("methods", [])
    }
    for path, method in [
        ("/api/genai/ask", "POST"),
        ("/ingestion/alerts", "POST"),
        *sorted(feature_gated),
    ]:
        if (path, method) in set(filtered_pairs):
            fail(f"excluded endpoint {method} {path} survived filtering")

    coverage = read_json(stage / "native-coverage.json", "native-coverage.json")
    if coverage.get("missing_from_live"):
        fail(f"static contract operations are missing from the live documents: {coverage['missing_from_live'][:5]}")
    declared_absent = {
        f"{method.upper()} {rule['path']}"
        for rule in absent_rules
        for method in rule.get("methods", [])
    }
    reported_absent = set(coverage.get("expected_absent_by_feature") or [])
    if declared_absent - reported_absent:
        fail(
            "static_absent rules were not confirmed by the static contract: "
            f"{sorted(declared_absent - reported_absent)[:5]}"
        )

    log(
        f"endpoints validated: {len(raw_pairs)} native methods, {len(filtered_pairs)} exported, "
        f"{len(rules)} exclusion rules matched"
    )


def columns(table: dict) -> list[str]:
    return [column["name"] for column in table["columns"]]


def check_schema(stage: pathlib.Path) -> None:
    schema = read_json(stage / "schema.json", "schema.json")
    if schema.get("version") != 1:
        fail("schema version is not 1")
    if schema.get("website") != WEBSITE_ID:
        fail(f"schema website is {schema.get('website')!r}")
    if schema.get("database", {}).get("engine") != "postgresql":
        fail("schema engine is not postgresql")

    tables = {table["name"]: table for table in schema.get("tables", [])}
    if len(tables) < 60:
        fail(f"schema has only {len(tables)} tables; the migration set creates more")

    for name in REQUIRED_TABLES:
        if name not in tables:
            fail(f"schema is missing table {name}")

    data_entity = tables["data_entity"]
    if data_entity["primary_key"] != ["id"]:
        fail(f"data_entity primary key is {data_entity['primary_key']}")
    for column in ("id", "oddrn", "data_source_id", "namespace_id", "type_id"):
        if column not in columns(data_entity):
            fail(f"data_entity is missing column {column}")

    lineage = tables["lineage"]
    # V0_0_17 adds establisher_oddrn to the primary key created in V0_0_2.
    if lineage["primary_key"] != ["parent_oddrn", "child_oddrn", "establisher_oddrn"]:
        fail(f"lineage primary key is {lineage['primary_key']}")

    attachment = tables["file"]
    for column in ("id", "data_entity_id", "name", "path", "status", "upload_id"):
        if column not in columns(attachment):
            fail(f"file is missing column {column}")
    if not any(
        foreign["references_table"] == "data_entity"
        for foreign in attachment["foreign_keys"]
    ):
        fail("file has no foreign key to data_entity")
    if not any(index["name"] == "file_data_entity_id_name_unique" and index["unique"]
               for index in attachment["indexes"]):
        fail("file_data_entity_id_name_unique index is missing or not unique")

    term = tables["term"]
    if not any(foreign["references_table"] == "namespace" for foreign in term["foreign_keys"]):
        fail("term has no foreign key to namespace")
    if "namespace_id" not in columns(term):
        fail("term is missing column namespace_id")

    relation = tables["data_entity_to_term"]
    referenced = {foreign["references_table"] for foreign in relation["foreign_keys"]}
    if not {"term", "data_entity"} <= referenced:
        fail(f"data_entity_to_term foreign keys point at {sorted(referenced)}")
    # V0_0_77 replaced the (data_entity_id, term_id) key with one that also carries
    # is_description_link.
    if relation["primary_key"] != ["data_entity_id", "term_id", "is_description_link"]:
        fail(f"data_entity_to_term primary key is {relation['primary_key']}")

    log(
        f"schema validated: {len(tables)} tables, "
        f"data_entity {len(data_entity['columns'])} columns, file {len(attachment['indexes'])} indexes"
    )


def check_initial_state(stage: pathlib.Path, input_dir: pathlib.Path) -> None:
    for name in INITIAL_FILES:
        original = (input_dir / name).read_bytes()
        staged = (stage / name).read_bytes()
        if staged != original:
            fail(f"{name} is not byte-identical to {input_dir / name}")

    rsg = read_json(stage / "initial_rsg.json", "initial_rsg.json")
    nodes = rsg.get("data", {}).get("nodes") or []
    if len(nodes) != 1 or nodes[0].get("id") != "InitialAdministratorAccount":
        fail("initial_rsg.json must declare exactly the InitialAdministratorAccount node")
    node = nodes[0]
    if node.get("status") != "ACTIVE":
        fail("the initial administrator node is not ACTIVE")
    attributes = node.get("attributes", {})
    expectations = {
        "external": True,
        "provider": "LOGIN_FORM",
        "permission": "administrator",
        "role": "Administrator",
    }
    for name, expected in expectations.items():
        if attributes.get(name, {}).get("value") != expected:
            fail(f"InitialAdministratorAccount attribute {name} is {attributes.get(name)}")
    if rsg["data"].get("edges"):
        fail("initial_rsg.json declares edges but this deployment seeds no relations")

    variables = read_json(stage / "initial_variables.json", "initial_variables.json")
    definitions = variables.get("variables") or []
    bindings = variables.get("bindings") or []
    names = {definition["name"] for definition in definitions}
    if names != {"INITIAL_ADMIN_USERNAME", "INITIAL_ADMIN_PASSWORD"}:
        fail(f"initial_variables.json declares {sorted(names)}")
    for definition in definitions:
        if definition.get("resource") != "InitialAdministratorAccount":
            fail(f"variable {definition['name']} is not bound to InitialAdministratorAccount")
        pattern = re.compile(definition["regex"])
        if not pattern.match(definition["example"]):
            fail(f"example for {definition['name']} does not match its regex")
        binding = next(
            (candidate for candidate in bindings
             if candidate.get("resource") == definition["resource"]
             and candidate.get("variable") == definition["name"]),
            None,
        )
        if binding is None:
            fail(f"missing supplied binding for {definition['name']}")
        if binding.get("efg_node") is not None:
            fail(f"binding for {definition['name']} is not efg_node=null")
        if binding.get("binding_type") != "supplied" or binding.get("source") != "human_provided":
            fail(f"binding for {definition['name']} is not supplied/human_provided")
    if variables.get("analyzed_efg_nodes") != []:
        fail("initial_variables analyzed_efg_nodes is not empty")

    values = read_json(stage / "provided_resource_values.json", "provided_resource_values.json")
    resources = values.get("resources") or {}
    if set(resources) != {"InitialAdministratorAccount"}:
        fail(f"provided_resource_values.json declares {sorted(resources)}")
    account = resources["InitialAdministratorAccount"]
    for definition in definitions:
        value = account.get(definition["name"])
        if value is None:
            fail(f"provided values are missing {definition['name']}")
        if value != definition["example"]:
            fail(f"provided value for {definition['name']} does not equal its example")
        if not re.match(definition["regex"], value):
            fail(f"provided value for {definition['name']} does not match its regex")
    for field in ("INITIAL_ADMIN_USERNAME", "INITIAL_ADMIN_PASSWORD"):
        if any(separator in account[field] for separator in (":", ",", "\r", "\n")):
            fail(f"{field} contains a separator the native LOGIN_FORM provider cannot parse")

    log(
        "initial state validated: one LOGIN_FORM administrator, "
        f"values {account['INITIAL_ADMIN_USERNAME']!r}"
    )


def main(argv: list[str]) -> None:
    if len(argv) != 6:
        fail("usage: validate-export.py STAGE EXCLUSIONS INPUT_DIR WEBSITE_ID TOOLS_DIR")
    stage = pathlib.Path(argv[1])
    exclusions = pathlib.Path(argv[2])
    input_dir = pathlib.Path(argv[3])
    website = argv[4]
    tools_dir = pathlib.Path(argv[5])
    if website != WEBSITE_ID:
        fail(f"website id {website!r} does not match {WEBSITE_ID!r}")
    if not stage.is_dir():
        fail(f"staging directory {stage} does not exist")
    check_endpoints(stage, exclusions, tools_dir)
    check_schema(stage)
    check_initial_state(stage, input_dir)
    log("staged bundle is valid")


if __name__ == "__main__":
    main(sys.argv)
