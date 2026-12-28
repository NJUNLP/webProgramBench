#!/usr/bin/env python3
"""Validate a staged Kolibri export bundle before it becomes consumable.

Checks the consumer contract for the five artifacts, the raw audit inventory,
and the byte identity of the three initial-state files. Any failure exits
non-zero so export.sh leaves the previous validated bundle untouched.
"""

import json
import os
import sys
from pathlib import Path

WEBSITE = "kolibri"
INITIAL_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
VALID_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
# Tables that must exist after Kolibri's migrations; the values come from the
# Django app labels and models in the pinned snapshot.
REQUIRED_TABLES = {
    "django_migrations",
    # Facility is a proxy of Collection in this snapshot, so the seeded
    # facility row lives in kolibriauth_collection.
    "kolibriauth_collection",
    "kolibriauth_facilitydataset",
    "kolibriauth_facilityuser",
    "kolibriauth_role",
    "device_devicesettings",
    "device_devicepermissions",
    "content_channelmetadata",
}


def fail(message):
    raise SystemExit("export validation failed: {}".format(message))


def load_json(path, label):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        fail("{}: cannot read: {}".format(label, exc))
    except ValueError as exc:
        fail("{}: invalid JSON: {}".format(label, exc))


def validate_endpoints(document, label):
    if document.get("version") != 1:
        fail("{}: expected version 1".format(label))
    if document.get("website") != WEBSITE:
        fail("{}: expected website {!r}".format(label, WEBSITE))

    rows = document.get("endpoints")
    if not isinstance(rows, list) or not rows:
        fail("{}: endpoints must be a non-empty list".format(label))

    seen = set()
    for index, row in enumerate(rows):
        path = row.get("path")
        methods = row.get("methods")
        if not isinstance(path, str) or not path.startswith("/"):
            fail("{}: endpoint {} has an invalid path".format(label, index))
        if not isinstance(methods, list) or not methods:
            fail("{}: endpoint {} has no methods".format(label, index))
        if any(method not in VALID_METHODS for method in methods):
            fail("{}: endpoint {} has unsupported methods".format(label, index))
        key = (path, tuple(methods))
        if key in seen:
            fail("{}: duplicate endpoint {}".format(label, key))
        seen.add(key)
    return rows


def validate_schema(document):
    if document.get("version") != 1:
        fail("schema.json: expected version 1")
    if document.get("website") != WEBSITE:
        fail("schema.json: expected website {!r}".format(WEBSITE))

    tables = document.get("tables")
    if not isinstance(tables, list) or not tables:
        fail("schema.json: tables must be a non-empty list")

    names = set()
    for table in tables:
        name = table.get("name")
        if not isinstance(name, str) or not name:
            fail("schema.json: table without a name")
        if not isinstance(table.get("columns"), list):
            fail("schema.json: table {} has no columns".format(name))
        names.add(name)

    missing = sorted(REQUIRED_TABLES - names)
    if missing:
        fail("schema.json: missing tables {}".format(", ".join(missing)))


def validate_initial_files(directory):
    input_dir = Path(os.environ.get("WCS_INPUT_DIR", "/opt/wcs/input"))
    for name in INITIAL_FILES:
        staged = directory / name
        source = input_dir / name
        if not staged.exists():
            fail("{}: missing from the staged bundle".format(name))
        if staged.read_bytes() != source.read_bytes():
            fail("{}: is not byte-identical to input/".format(name))

    variables = load_json(directory / "initial_variables.json", "initial_variables.json")
    if variables.get("schema_version") != 1:
        fail("initial_variables.json: expected schema_version 1")
    declared = {
        (item.get("resource"), item.get("name")) for item in variables.get("variables", [])
    }
    for binding in variables.get("bindings", []):
        key = (binding.get("resource"), binding.get("variable"))
        if key not in declared:
            fail("initial_variables.json: binding without a variable {}".format(key))

    rsg = load_json(directory / "initial_rsg.json", "initial_rsg.json")
    if rsg.get("schema_version") != 1 or rsg.get("graph") != "RSG":
        fail("initial_rsg.json: expected schema_version 1 and graph RSG")
    nodes = rsg.get("data", {}).get("nodes")
    if not isinstance(nodes, list) or not nodes:
        fail("initial_rsg.json: expected at least one node")

    values = load_json(
        directory / "provided_resource_values.json", "provided_resource_values.json"
    )
    if values.get("schema_version") != 1:
        fail("provided_resource_values.json: expected schema_version 1")
    resources = values.get("resources", {})
    facility = resources.get("InitialFacility", {})
    administrator = resources.get("InitialAdministratorAccount", {})
    if not facility.get("INITIAL_FACILITY_NAME"):
        fail("provided_resource_values.json: missing INITIAL_FACILITY_NAME")
    if not administrator.get("INITIAL_ADMIN_USERNAME"):
        fail("provided_resource_values.json: missing INITIAL_ADMIN_USERNAME")
    if not administrator.get("INITIAL_ADMIN_PASSWORD"):
        fail("provided_resource_values.json: missing INITIAL_ADMIN_PASSWORD")


def main():
    if len(sys.argv) != 2:
        fail("usage: validate-export.py <staged-directory>")
    directory = Path(sys.argv[1])

    raw_rows = validate_endpoints(
        load_json(directory / "endpoints.raw.json", "endpoints.raw.json"),
        "endpoints.raw.json",
    )
    filtered_rows = validate_endpoints(
        load_json(directory / "endpoints.json", "endpoints.json"),
        "endpoints.json",
    )
    if len(filtered_rows) > len(raw_rows):
        fail("endpoints.json: has more rows than the raw inventory")

    raw_methods = {}
    for row in raw_rows:
        raw_methods.setdefault(row["path"], set()).update(row["methods"])
    for row in filtered_rows:
        if row["path"] not in raw_methods:
            fail("endpoints.json: path is absent from the raw inventory")
        if not set(row["methods"]) <= raw_methods[row["path"]]:
            fail("endpoints.json: row adds methods absent from the raw inventory")

    validate_schema(load_json(directory / "schema.json", "schema.json"))
    validate_initial_files(directory)


if __name__ == "__main__":
    main()
