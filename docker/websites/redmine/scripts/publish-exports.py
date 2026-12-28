#!/usr/bin/env python3
"""Validate a staged Redmine export batch and publish it as one atomic switch.

Usage:
    publish-exports.py STAGE EXPORT_ROOT

The batch is produced by /opt/wcs/export.sh in a fresh sibling directory of
EXPORT_ROOT (same filesystem). This script first validates the complete batch,
then replaces the live bundle with a single renameat2(RENAME_EXCHANGE) call.
A validation error, an injected failure (WCS_EXPORT_FAIL_BEFORE_PUBLISH=1) or
an error before the exchange leaves the previous live bundle untouched, so a
consumer can never observe new endpoints together with an old schema.

If the kernel or filesystem rejects RENAME_EXCHANGE the script falls back to a
documented degraded path: the previous bundle is renamed aside, the staged
bundle is renamed into place, and the previous bundle is restored if that
second rename fails. That path never exposes a mixed batch, but it does have a
short window in which EXPORT_ROOT is absent; the method used is reported in
the JSON result. exit code is non-zero on any failure.

When EXPORT_ROOT is an empty directory that only exists on a lower overlayfs
layer (an image-baked /exports), neither rename nor exchange can move it. In
that state there is no previous bundle to protect, so the empty directory is
replaced by one rename of the validated staged batch ("rename-empty-bootstrap").
export.sh normally creates /exports in the writable layer, making that path a
first-run fallback only.

stdout carries exactly one JSON object; all diagnostics go to stderr.
"""

import ctypes
import errno
import fnmatch
import json
import os
import shutil
import sys
from pathlib import Path

AT_FDCWD = -100
RENAME_EXCHANGE = 2

INITIAL_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
BUNDLE_FILES = (
    "endpoints.json",
    "endpoints.raw.json",
    "schema.json",
) + INITIAL_FILES

INPUT_DIR = os.environ.get("WCS_INPUT_DIR", "/opt/wcs/input")
EXCLUSIONS_PATH = os.environ.get("WCS_EXCLUSIONS", "/opt/wcs/endpoint-exclusions.json")
WEBSITE_ID = os.environ.get("WCS_WEBSITE_ID", "redmine")

FALLBACK_ERRNOS = {
    errno.ENOSYS,
    errno.EINVAL,
    errno.EXDEV,
    getattr(errno, "ENOTSUP", errno.EOPNOTSUPP),
    getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
}


def log(message):
    print(f"[wcs-publish] {message}", file=sys.stderr)


def fail(message):
    print(f"[wcs-publish] ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def load_json(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as error:
        fail(f"cannot read JSON {path}: {error}")


def endpoint_rows(document, label):
    if not isinstance(document, dict):
        fail(f"{label} is not a JSON object")
    if document.get("website") != WEBSITE_ID:
        fail(f"{label} website is {document.get('website')!r}, expected {WEBSITE_ID!r}")
    endpoints = document.get("endpoints")
    if not isinstance(endpoints, list) or not endpoints:
        fail(f"{label} has no endpoints array")
    rows = []
    for entry in endpoints:
        if not isinstance(entry, dict) or "path" not in entry or "methods" not in entry:
            fail(f"{label} contains an endpoint without path/methods: {entry!r}")
        methods = entry["methods"]
        if not isinstance(methods, list) or not methods:
            fail(f"{label} endpoint {entry['path']!r} has no methods")
        rows.append((entry["path"], tuple(str(method).upper() for method in methods)))
    return rows


def apply_rules(rows, rules):
    kept = []
    for path, methods in rows:
        remaining = list(methods)
        for rule in rules:
            if fnmatch.fnmatchcase(path, rule["path"]):
                removed = {str(method).upper() for method in rule.get("methods", remaining)}
                remaining = [method for method in remaining if method not in removed]
        if remaining:
            kept.append((path, tuple(remaining)))
    return kept


def validate_exclusions(raw_rows):
    try:
        rules = json.loads(Path(EXCLUSIONS_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        fail(f"cannot read exclusion rules {EXCLUSIONS_PATH}: {error}")
    if not isinstance(rules, list):
        fail("endpoint-exclusions.json must contain an array")
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict) or "path" not in rule:
            fail(f"exclusion rule #{index} has no path")
        matched = [row for row in raw_rows if fnmatch.fnmatchcase(row[0], rule["path"])]
        if not matched:
            fail(f"exclusion rule #{index} ({rule['path']}) does not match any native route")
        if "methods" in rule and not isinstance(rule["methods"], list):
            fail(f"exclusion rule #{index} methods must be an array")
    return rules


def validate_schema(schema):
    if not isinstance(schema, dict):
        fail("schema.json is not a JSON object")
    database = schema.get("database")
    if not isinstance(database, dict) or database.get("engine") != "postgresql":
        fail("schema.json does not describe a PostgreSQL database")
    tables = schema.get("tables")
    if not isinstance(tables, list) or not tables:
        fail("schema.json has no tables")
    names = set()
    for table in tables:
        if not isinstance(table, dict) or not table.get("name"):
            fail("schema.json contains a table without a name")
        if not isinstance(table.get("columns"), list) or not table["columns"]:
            fail(f"schema.json table {table['name']!r} has no columns")
        names.add(table["name"])
    return names


def validate(stage):
    for name in BUNDLE_FILES:
        path = os.path.join(stage, name)
        if not os.path.isfile(path):
            fail(f"staged batch is missing {name}")
    for name in INITIAL_FILES:
        source = os.path.join(INPUT_DIR, name)
        if not os.path.isfile(source):
            fail(f"adapter input is missing {source}")
        with open(source, "rb") as handle:
            expected = handle.read()
        with open(os.path.join(stage, name), "rb") as handle:
            actual = handle.read()
        if expected != actual:
            fail(f"{name} is not byte-identical to the adapter input")

    raw_document = load_json(os.path.join(stage, "endpoints.raw.json"))
    filtered_document = load_json(os.path.join(stage, "endpoints.json"))
    raw_rows = endpoint_rows(raw_document, "endpoints.raw.json")
    filtered_rows = endpoint_rows(filtered_document, "endpoints.json")

    rules = validate_exclusions(raw_rows)
    expected = apply_rules(raw_rows, rules)
    if sorted(expected) != sorted(filtered_rows):
        missing = len(set(expected) - set(filtered_rows))
        extra = len(set(filtered_rows) - set(expected))
        fail(
            "endpoints.json does not match endpoints.raw.json filtered by "
            f"endpoint-exclusions.json (missing={missing}, unexpected={extra})"
        )

    table_names = validate_schema(load_json(os.path.join(stage, "schema.json")))
    return {
        "raw_endpoints": len(raw_rows),
        "endpoints": len(filtered_rows),
        "removed_endpoints": len(raw_rows) - len(filtered_rows),
        "exclusion_rules": len(rules),
        "tables": len(table_names),
    }


def exchange(path_a, path_b):
    """Try renameat2(RENAME_EXCHANGE); return True on success, False if unsupported."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
    except OSError as error:
        log(f"libc unavailable ({error}); using the degraded rename path")
        return False
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is None:
        log("libc has no renameat2 wrapper; using the degraded rename path")
        return False
    renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    renameat2.restype = ctypes.c_int
    result = renameat2(
        AT_FDCWD,
        os.fsencode(path_a),
        AT_FDCWD,
        os.fsencode(path_b),
        RENAME_EXCHANGE,
    )
    if result == 0:
        return True
    error_number = ctypes.get_errno()
    if error_number in FALLBACK_ERRNOS:
        log(
            "renameat2(RENAME_EXCHANGE) unsupported "
            f"({os.strerror(error_number)}); using the degraded rename path"
        )
        return False
    fail(f"renameat2(RENAME_EXCHANGE) failed: {os.strerror(error_number)}")


def publish(stage, export_root):
    stage = os.path.abspath(stage)
    export_root = os.path.abspath(export_root)
    if not os.path.isdir(stage):
        fail(f"staged batch {stage} is not a directory")
    if os.path.islink(export_root):
        fail(f"{export_root} is a symlink; the runtime layer expects a real directory")
    if not os.path.exists(export_root):
        try:
            os.rename(stage, export_root)
        except OSError as error:
            fail(f"cannot move the staged batch into place: {error}")
        return "rename-created"
    if not os.path.isdir(export_root):
        fail(f"{export_root} exists but is not a directory")
    if os.stat(stage).st_dev != os.stat(export_root).st_dev:
        fail("staged batch and export root are on different filesystems; cannot publish atomically")

    if exchange(stage, export_root):
        # The exchange moved the previous bundle to the staging path.
        shutil.rmtree(stage, ignore_errors=True)
        return "renameat2-RENAME_EXCHANGE"

    # An export root baked into the image sits on a lower overlayfs layer,
    # where both RENAME_EXCHANGE and plain rename fail with EXDEV. There is no
    # previous bundle to preserve in that state, so replace the empty directory
    # with the fully validated staged batch in one rename.
    if not os.listdir(export_root):
        log(
            "export root is empty and cannot be exchanged (image layer); "
            "bootstrapping the writable-layer directory with one rename"
        )
        try:
            os.rmdir(export_root)
            os.rename(stage, export_root)
        except OSError as error:
            fail(f"cannot bootstrap the export root: {error}")
        return "rename-empty-bootstrap"

    previous = f"{export_root}.previous.{os.getpid()}"
    shutil.rmtree(previous, ignore_errors=True)
    try:
        os.rename(export_root, previous)
    except OSError as error:
        fail(f"cannot move the previous bundle aside: {error}")
    try:
        os.rename(stage, export_root)
    except OSError as error:
        try:
            os.rename(previous, export_root)
            log("restored the previous bundle after a failed publication")
        except OSError as restore_error:
            fail(
                "publication failed and the previous bundle could not be restored: "
                f"{error}; {restore_error}"
            )
        fail(f"cannot move the staged batch into place: {error}")
    shutil.rmtree(previous, ignore_errors=True)
    return "rename-degraded"


def main():
    if len(sys.argv) != 3:
        fail("usage: publish-exports.py STAGE EXPORT_ROOT")
    stage, export_root = sys.argv[1], sys.argv[2]
    summary = validate(stage)
    if os.environ.get("WCS_EXPORT_FAIL_BEFORE_PUBLISH") == "1":
        fail("injected failure before publication (WCS_EXPORT_FAIL_BEFORE_PUBLISH=1)")
    method = publish(stage, export_root)
    result = {
        "website": WEBSITE_ID,
        "status": "published",
        "export_root": os.path.abspath(export_root),
        "publication": method,
        **summary,
    }
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
