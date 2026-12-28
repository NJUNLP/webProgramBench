#!/usr/bin/env python3
"""Validate one staged Securo export batch before it is delivered.

The checks cover the consumer contract and the adapter-specific consistency:
the three initial-state files are copied byte-for-byte from ``/opt/wcs/input``,
the exclusion rules really remove the documented path/method pairs from the
native runtime inventory, the reconciled endpoint document agrees with the
runtime/OpenAPI coverage report, and the PostgreSQL catalog document has the
expected table/column/index structure.

This validator runs on the complete staged batch. It never mutates the staged
files; a failure exits non-zero so ``export.sh`` keeps the previous valid batch.
"""

import fnmatch
import json
import re
import sys
from pathlib import Path

INPUT_DIR = Path("/opt/wcs/input")
INITIAL_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD", "TRACE"}


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def validate_initial_files(stage):
    for name in INITIAL_FILES:
        staged = stage / name
        assert staged.is_file(), f"missing staged initial file: {name}"
        assert (
            staged.read_bytes() == (INPUT_DIR / name).read_bytes()
        ), f"{name} differs byte-for-byte from /opt/wcs/input/{name}"
        # Securo is a non-zero seed: every initial file must carry content.
        assert staged.stat().st_size > 0, f"{name} unexpectedly empty"

    rsg = load_json(stage / "initial_rsg.json")
    assert rsg["schema_version"] == 1, "initial_rsg schema_version must be 1"
    assert rsg["graph"] == "RSG", "initial_rsg graph must be RSG"
    data = rsg["data"]
    assert data["directed"] is True and data["multigraph"] is True
    nodes = data["nodes"]
    assert nodes, "initial_rsg must declare at least one node"
    node_ids = [node["id"] for node in nodes]
    assert len(node_ids) == len(set(node_ids)), "duplicate RSG node id"
    for node in nodes:
        assert node.get("status") == "ACTIVE", f"inactive initial node: {node['id']}"
        assert isinstance(node.get("attributes"), dict), f"missing attributes: {node['id']}"
        assert node.get("description"), f"missing description: {node['id']}"

    variables_doc = load_json(stage / "initial_variables.json")
    assert variables_doc["schema_version"] == 1
    variables = variables_doc["variables"]
    bindings = variables_doc["bindings"]
    assert variables_doc["analyzed_efg_nodes"] == []
    variable_index = {}
    for variable in variables:
        assert variable["resource"] in node_ids, (
            f"variable {variable['name']} references unknown resource "
            f"{variable['resource']}"
        )
        assert variable["type"] == "string"
        assert "value" not in variable, (
            f"variable definition {variable['name']} must not embed a value"
        )
        key = (variable["resource"], variable["name"])
        assert key not in variable_index, f"duplicate variable {key}"
        variable_index[key] = variable

    supplied = set()
    for binding in bindings:
        assert binding["efg_node"] is None, "initial bindings must use efg_node: null"
        assert binding["binding_type"] == "supplied"
        assert binding["source"] == "human_provided"
        key = (binding["resource"], binding["variable"])
        assert key in variable_index, f"binding references unknown variable {key}"
        supplied.add(key)
    assert supplied == set(variable_index), "every initial variable needs a binding"

    values_doc = load_json(stage / "provided_resource_values.json")
    assert values_doc["schema_version"] == 1
    resources = values_doc["resources"]
    for (resource, name), variable in variable_index.items():
        assert resource in resources, f"missing provided values for resource {resource}"
        assert name in resources[resource], f"missing provided value for {resource}.{name}"
        value = resources[resource][name]
        assert isinstance(value, str) and value, f"empty provided value for {name}"
        pattern = variable.get("regex")
        if pattern:
            assert re.fullmatch(pattern, value), (
                f"provided value for {name} does not match its declared regex"
            )


def validate_endpoints(stage, exclusions_path):
    raw = load_json(stage / "endpoints.raw.json")
    final = load_json(stage / "endpoints.json")
    coverage = load_json(stage / "native-coverage.json")

    assert raw["version"] == 1 and final["version"] == 1
    assert raw["website"] == "securo" and final["website"] == "securo"
    assert raw["endpoints"], "reconciled endpoint inventory is empty"
    assert final["endpoints"], "filtered endpoint inventory is empty"

    raw_pairs = set()
    raw_paths = set()
    for endpoint in raw["endpoints"]:
        assert endpoint["path"].startswith("/"), endpoint["path"]
        raw_paths.add(endpoint["path"])
        assert endpoint["methods"], f"endpoint without methods: {endpoint['path']}"
        for method in endpoint["methods"]:
            method = method.upper()
            assert method in HTTP_METHODS, f"unexpected HTTP method: {method}"
            pair = (endpoint["path"], method)
            assert pair not in raw_pairs, f"duplicate raw operation: {pair}"
            raw_pairs.add(pair)

    non_api = raw.get("excluded_non_api_routes", [])
    assert non_api, "framework documentation routes were not recorded for audit"
    for entry in non_api:
        assert entry.get("path") and entry.get("reason"), entry
        assert entry["path"] not in raw_paths, (
            f"non-API route leaked into the endpoint inventory: {entry['path']}"
        )

    coverage_identity = coverage["native_operations"] + len(
        coverage["recovered_operations"]
    )
    assert coverage_identity == coverage["runtime_operations"], (
        "coverage report does not account for every runtime operation: "
        f"{coverage['native_operations']} native + "
        f"{len(coverage['recovered_operations'])} recovered != "
        f"{coverage['runtime_operations']} runtime"
    )
    assert coverage["unmatched_native_operations"] == [], (
        "native OpenAPI operations without a runtime route: "
        f"{coverage['unmatched_native_operations']}"
    )
    assert coverage["native_operations"] > 0

    rules = load_json(Path(exclusions_path))
    assert isinstance(rules, list), "endpoint-exclusions.json must be an array"
    for rule in rules:
        assert rule.get("path"), "exclusion rule without path"
        assert rule.get("reason"), f"exclusion rule without reason: {rule['path']}"
        if "methods" in rule:
            assert rule["methods"], f"empty methods list in rule: {rule['path']}"
            for method in rule["methods"]:
                assert method.upper() in HTTP_METHODS, method

    # Every rule must remove at least one real operation from the native
    # inventory; an unmatched rule means the exclusion no longer describes the
    # deployed route table.
    for rule in rules:
        hits = 0
        for path, method in raw_pairs:
            if not fnmatch.fnmatchcase(path, rule["path"]):
                continue
            if "methods" in rule:
                if method in {m.upper() for m in rule["methods"]}:
                    hits += 1
            else:
                hits += 1
        assert hits > 0, f"exclusion rule matched no operation: {rule['path']}"

    # Reproduce the shared filter's semantics and require the delivered
    # inventory to be exactly the expected remainder. This also proves that
    # methods not named by a rule stay on the same path.
    expected = set()
    for endpoint in raw["endpoints"]:
        methods = [method.upper() for method in endpoint["methods"]]
        for rule in rules:
            if not fnmatch.fnmatchcase(endpoint["path"], rule["path"]):
                continue
            removed = {m.upper() for m in rule.get("methods", list(methods))}
            methods = [method for method in methods if method not in removed]
        for method in methods:
            expected.add((endpoint["path"], method))

    delivered = set()
    for endpoint in final["endpoints"]:
        assert endpoint["methods"], f"endpoint without methods: {endpoint['path']}"
        for method in endpoint["methods"]:
            pair = (endpoint["path"], method.upper())
            assert pair not in delivered, f"duplicate delivered operation: {pair}"
            delivered.add(pair)
    assert delivered == expected, (
        "delivered endpoints differ from the documented exclusions: "
        f"missing={sorted(expected - delivered)} extra={sorted(delivered - expected)}"
    )


def validate_schema(stage):
    schema = load_json(stage / "schema.json")
    assert schema["version"] == 1
    assert schema["website"] == "securo"
    assert schema["database"]["engine"] == "postgresql"
    tables = schema["tables"]
    assert tables, "schema export contains no tables"
    names = set()
    table_by_name = {}
    for table in tables:
        key = (table["schema"], table["name"])
        assert key not in names, f"duplicate table in schema: {key}"
        names.add(key)
        table_by_name[f"{key[0]}.{key[1]}"] = table
        columns = table["columns"]
        assert columns, f"table without columns: {key}"
        for column in columns:
            assert column["name"] and column["type"], f"invalid column in {key}"
        assert isinstance(table["primary_key"], list)
        assert isinstance(table["foreign_keys"], list)
        assert isinstance(table["checks"], list)
        assert isinstance(table["indexes"], list)
        for index in table["indexes"]:
            assert index["name"] and isinstance(index["columns"], list)

    crosscheck = load_json(stage / "schema-crosscheck.json")
    assert crosscheck["website"] == "securo"
    crosscheck_tables = crosscheck["tables"]
    assert set(crosscheck_tables) == set(table_by_name), (
        "catalog cross-check table set differs: "
        f"schema-only={sorted(set(table_by_name) - set(crosscheck_tables))} "
        f"catalog-only={sorted(set(crosscheck_tables) - set(table_by_name))}"
    )
    for table_name, crosscheck_columns in crosscheck_tables.items():
        schema_columns = {
            column["name"] for column in table_by_name[table_name]["columns"]
        }
        assert set(crosscheck_columns) == schema_columns, (
            f"column set differs for {table_name}: "
            f"schema-only={sorted(schema_columns - set(crosscheck_columns))} "
            f"catalog-only={sorted(set(crosscheck_columns) - schema_columns)}"
        )

    crosscheck_indexes = crosscheck["indexes"]
    for table_name, table in table_by_name.items():
        schema_indexes = {index["name"] for index in table["indexes"]}
        catalog_indexes = set(crosscheck_indexes.get(table_name, []))
        assert catalog_indexes == schema_indexes, (
            f"index set differs for {table_name}: "
            f"schema-only={sorted(schema_indexes - catalog_indexes)} "
            f"catalog-only={sorted(catalog_indexes - schema_indexes)}"
        )

    crosscheck_primary_keys = crosscheck["primary_keys"]
    for table_name, table in table_by_name.items():
        assert list(table["primary_key"]) == list(
            crosscheck_primary_keys.get(table_name, [])
        ), f"primary key differs for {table_name}"

    schema_foreign_keys = set()
    for table_name, table in table_by_name.items():
        for foreign_key in table["foreign_keys"]:
            schema_foreign_keys.add(
                (
                    table_name,
                    tuple(foreign_key["columns"]),
                    foreign_key["references_table"],
                    tuple(foreign_key["references_columns"]),
                )
            )
    catalog_foreign_keys = {
        (
            foreign_key["table"],
            tuple(foreign_key["columns"]),
            foreign_key["references_table"],
            tuple(foreign_key["references_columns"]),
        )
        for foreign_key in crosscheck["foreign_keys"]
    }
    assert catalog_foreign_keys == schema_foreign_keys, (
        "foreign key set differs: "
        f"schema-only={sorted(schema_foreign_keys - catalog_foreign_keys)} "
        f"catalog-only={sorted(catalog_foreign_keys - schema_foreign_keys)}"
    )


def main():
    stage = Path(sys.argv[1])
    exclusions = sys.argv[2]
    for required in ("endpoints.json", "schema.json", "schema-crosscheck.json",
                     "endpoints.raw.json", "native-coverage.json",
                     "openapi.native.json", "endpoints.registry.json"):
        assert (stage / required).is_file(), f"missing staged artifact: {required}"
    validate_initial_files(stage)
    validate_endpoints(stage, exclusions)
    validate_schema(stage)


if __name__ == "__main__":
    main()
