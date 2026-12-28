#!/usr/bin/env python3
"""Validate a staged Docspell export bundle before it may be published.

The check runs with plain Python and does not boot the application:

* endpoints.raw.json and endpoints.json have the documented shape, no duplicate
  path/method pairs, and no OPTIONS/TRACE (HEAD is retained for the download
  route because it is a real runtime method);
* applying endpoint-exclusions.json to the raw inventory with the shared
  File.fnmatch semantics reproduces endpoints.json exactly;
* every exclusion rule matched a real raw route and removed at least one
  method, while sibling methods on the same path stay available;
* the native OpenAPI size (170 paths / 249 operations) and every verified
  runtime correction recorded in native-coverage.json are present;
* the retained business routes this experiment depends on survived filtering;
* schema.json contains the PostgreSQL tables, columns, keys, foreign keys and
  indexes created by Flyway and by the PostgreSQL full-text-search migrations;
* the three initial-state files are byte-identical to the adapter input and,
  when non-empty, parse as the documented document types.

Diagnostics go to stderr; stdout stays empty. A non-zero exit means the staged
bundle must not replace the previous one.
"""

from __future__ import annotations

import fnmatch
import json
import os
import sys
from pathlib import Path

WEBSITE_ID = os.environ.get("WCS_WEBSITE_ID", "docspell")
INITIAL_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
ALLOWED_METHODS = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"}

REQUIRED_ENDPOINTS = [
    ("GET", "/api/info/version"),
    ("POST", "/api/v1/open/signup/register"),
    ("POST", "/api/v1/open/auth/login"),
    ("POST", "/api/v1/open/auth/two-factor"),
    ("POST", "/api/v1/sec/auth/session"),
    ("POST", "/api/v1/sec/auth/logout"),
    ("GET", "/api/v1/sec/collective"),
    ("GET", "/api/v1/sec/collective/settings"),
    ("POST", "/api/v1/sec/collective/settings"),
    ("GET", "/api/v1/sec/user"),
    ("POST", "/api/v1/sec/user"),
    ("GET", "/api/v1/sec/user/otp/state"),
    ("GET", "/api/v1/sec/tag"),
    ("POST", "/api/v1/sec/tag"),
    ("GET", "/api/v1/sec/folder"),
    ("POST", "/api/v1/sec/folder"),
    ("GET", "/api/v1/sec/person"),
    ("POST", "/api/v1/sec/person"),
    ("GET", "/api/v1/sec/organization"),
    ("POST", "/api/v1/sec/organization"),
    ("GET", "/api/v1/sec/customfield"),
    ("POST", "/api/v1/sec/customfield"),
    ("GET", "/api/v1/sec/querybookmark"),
    ("POST", "/api/v1/sec/querybookmark"),
    ("GET", "/api/v1/sec/item/search"),
    ("POST", "/api/v1/sec/item/search"),
    ("GET", "/api/v1/sec/item/{id}"),
    ("DELETE", "/api/v1/sec/item/{id}"),
    ("POST", "/api/v1/sec/upload/item"),
    ("POST", "/api/v1/sec/upload/item/{itemId}"),
    ("GET", "/api/v1/sec/downloadAll/file/{id}"),
    ("HEAD", "/api/v1/sec/downloadAll/file/{id}"),
    ("GET", "/api/v1/sec/email/settings/smtp"),
    ("POST", "/api/v1/sec/email/settings/smtp"),
    ("POST", "/api/v1/sec/email/send/{name}/{id}"),
    ("GET", "/api/v1/sec/email/sent/item/{id}"),
    ("GET", "/api/v1/sec/share"),
    ("POST", "/api/v1/sec/share"),
    ("POST", "/api/v1/sec/share/email/send/{name}"),
    ("POST", "/api/v1/open/share/verify"),
    ("GET", "/api/v1/share/item/{id}"),
    ("GET", "/api/v1/share/attachment/{id}"),
    ("GET", "/api/v1/share/search/query"),
    ("POST", "/api/v1/share/search/query"),
    ("GET", "/api/v1/share/search/stats"),
    ("POST", "/api/v1/share/search/stats"),
    ("POST", "/api/v1/share/search/stats/general"),
    ("GET", "/api/v1/sec/ws"),
    ("POST", "/api/v1/sec/fts/reIndex"),
    ("POST", "/api/v1/sec/calevent/check"),
]

EXCLUDED_PATTERNS = [
    "/api/v1/open/auth/openid/*",
    "/api/v1/open/integration/item/*",
    "/api/v1/open/integration/checkfile/*",
    "/api/v1/sec/addon/archive*",
    "/api/v1/sec/addon/run-config*",
    "/api/v1/sec/addon/run/*",
    "/api/v1/sec/addonrunconfig*",
    "/api/v1/admin/*",
    "/internal/pubsub",
]

REQUIRED_TABLES = (
    "flyway_schema_history",
    "collective",
    "user_",
    "item",
    "filemeta",
    "filechunk",
    "job",
    "ftspsql_search",
    "flyway_fts_history",
)


def log(message):
    sys.stderr.write("[wcs-export] {}\n".format(message))
    sys.stderr.flush()


def fail(message):
    log("validation error: " + message)
    raise SystemExit(1)


def read_json(path, label):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        fail("{} is missing ({})".format(label, path))
    except ValueError as error:
        fail("{} is not valid JSON: {}".format(label, error))


def pairs(document):
    return [
        (endpoint["path"], method)
        for endpoint in document["endpoints"]
        for method in endpoint["methods"]
    ]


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


def table_map(schema):
    return {table["name"]: table for table in schema["tables"]}


def columns(table):
    return {column["name"] for column in table["columns"]}


def check_endpoints(stage, exclusions_path):
    raw = read_json(stage / "endpoints.raw.json", "endpoints.raw.json")
    filtered = read_json(stage / "endpoints.json", "endpoints.json")
    rules = read_json(exclusions_path, "endpoint-exclusions.json")

    for label, document in (("endpoints.raw.json", raw), ("endpoints.json", filtered)):
        if document.get("version") != 1:
            fail("{} version is {!r}, expected 1".format(label, document.get("version")))
        if document.get("website") != WEBSITE_ID:
            fail("{} website is {!r}, expected {!r}".format(label, document.get("website"), WEBSITE_ID))
        if not isinstance(document.get("endpoints"), list) or not document["endpoints"]:
            fail("{} has no endpoints array".format(label))

    raw_pairs = pairs(raw)
    filtered_pairs = pairs(filtered)
    if len(raw_pairs) != len(set(raw_pairs)):
        fail("raw route inventory has duplicate path/method pairs")
    if len(filtered_pairs) != len(set(filtered_pairs)):
        fail("filtered route inventory has duplicate path/method pairs")

    expected = pairs({"endpoints": apply_rules(raw["endpoints"], rules)})
    if set(expected) != set(filtered_pairs):
        missing = sorted(set(expected) - set(filtered_pairs))
        extra = sorted(set(filtered_pairs) - set(expected))
        fail("filtered inventory differs from the shared filter; missing={} extra={}".format(missing[:5], extra[:5]))

    for label, document in (("endpoints.raw.json", raw), ("endpoints.json", filtered)):
        for endpoint in document["endpoints"]:
            path = endpoint.get("path", "")
            if not path.startswith("/"):
                fail("{} has a non-absolute path {!r}".format(label, path))
            methods = endpoint.get("methods") or []
            if not methods:
                fail("{} endpoint {} has no methods".format(label, path))
            for method in methods:
                if method not in ALLOWED_METHODS:
                    fail("{} endpoint {} exposes unexpected method {}".format(label, path, method))

    report = []
    for rule in rules:
        matched = [row for row in raw["endpoints"] if fnmatch.fnmatchcase(row["path"], rule["path"])]
        removed = 0
        kept_elsewhere = 0
        for row in matched:
            scope = {m.upper() for m in rule.get("methods", row["methods"])}
            removed += len([m for m in row["methods"] if m.upper() in scope])
            kept_elsewhere += len([m for m in row["methods"] if m.upper() not in scope])
        entry = {
            "path": rule["path"],
            "methods": rule.get("methods"),
            "matched_routes": len(matched),
            "matched_paths": sorted({row["path"] for row in matched}),
            "removed_methods": removed,
            "remaining_methods_on_matched_paths": kept_elsewhere,
        }
        report.append(entry)
        if not matched:
            fail("exclusion rule {!r} matched no raw route".format(rule["path"]))
        if removed == 0:
            fail("exclusion rule {!r} removed no method".format(rule["path"]))

    raw_pair_set = set(raw_pairs)
    filtered_pair_set = set(filtered_pairs)
    for method, path in REQUIRED_ENDPOINTS:
        if (path, method) not in filtered_pair_set:
            fail("required endpoint {} {} is missing".format(method, path))

    for pattern in EXCLUDED_PATTERNS:
        for path, method in filtered_pairs:
            if fnmatch.fnmatchcase(path, pattern):
                fail("excluded endpoint {} {} is still exported".format(method, path))

    # Undocumented runtime routes used by the acceptance suite must be in the
    # raw inventory even when they are deliberately excluded from the bundle.
    required_raw = [
        ("GET", "/api/v1/sec/ws"),
        ("GET", "/api/v1/sec/addonrunconfig"),
        ("POST", "/api/v1/sec/addonrunconfig"),
        ("PUT", "/api/v1/sec/addonrunconfig/{id}"),
        ("DELETE", "/api/v1/sec/addonrunconfig/{id}"),
        ("GET", "/api/v1/admin/info/system"),
        ("POST", "/internal/pubsub"),
        ("HEAD", "/api/v1/sec/downloadAll/file/{id}"),
        ("POST", "/api/v1/share/search/stats/general"),
    ]
    for method, path in required_raw:
        if (path, method) not in raw_pair_set:
            fail("raw inventory is missing verified runtime route {} {}".format(method, path))

    # The OpenAPI drift corrections must be real, not documentation-only.
    corrected_paths = [
        ("POST", "/api/v1/sec/upload/item/{itemId}"),
        ("POST", "/api/v1/sec/item/searchStats/general"),
        ("POST", "/api/v1/sec/item/searchStats/fields"),
        ("POST", "/api/v1/sec/item/searchStats/full"),
        ("GET", "/api/v1/share/search/query"),
        ("GET", "/api/v1/share/search/stats"),
    ]
    for method, path in corrected_paths:
        if (path, method) not in raw_pair_set:
            fail("verified correction is missing from the raw inventory: {} {}".format(method, path))
    for stale in ("/api/v1/sec/upload/{itemId}", "/api/v1/sec/item/searchStats/{profile}"):
        if any(path == stale for path, _ in raw_pairs):
            fail("stale OpenAPI path is still exported: {}".format(stale))

    # Not-found/feature-gated groups must be absent from the delivered bundle.
    absent_from_filtered = [
        ("GET", "/api/v1/sec/addonrunconfig"),
        ("PUT", "/api/v1/sec/addonrunconfig/{id}"),
        ("GET", "/api/v1/admin/info/system"),
        ("POST", "/internal/pubsub"),
    ]
    for method, path in absent_from_filtered:
        if (path, method) in filtered_pair_set:
            fail("excluded runtime route is still delivered: {} {}".format(method, path))

    coverage = read_json(stage / "native-coverage.json", "native-coverage.json")
    native = coverage.get("openapi") or {}
    if native.get("path_count") != 170 or native.get("operation_count") != 249:
        fail("native OpenAPI coverage is not the verified 170 paths / 249 operations")
    if coverage.get("raw_inventory", {}).get("paths") != len(raw["endpoints"]):
        fail("native-coverage raw path count does not match endpoints.raw.json")
    if coverage.get("raw_inventory", {}).get("operations") != len(raw_pairs):
        fail("native-coverage raw operation count does not match endpoints.raw.json")
    for key in ("replacements", "extra_methods", "additions"):
        for entry in coverage.get(key) or []:
            if not entry.get("applied"):
                fail("native-coverage entry in {} was not applied: {!r}".format(key, entry))

    report_document = {
        "version": 1,
        "website": WEBSITE_ID,
        "rules": report,
        "raw_endpoints": len(raw["endpoints"]),
        "raw_operations": len(raw_pairs),
        "filtered_endpoints": len(filtered["endpoints"]),
        "filtered_operations": len(filtered_pairs),
    }
    (stage / "endpoint-exclusions-report.json").write_text(
        json.dumps(report_document, indent=2) + "\n"
    )
    return report_document


def check_schema(stage):
    schema = read_json(stage / "schema.json", "schema.json")
    if schema.get("version") != 1:
        fail("schema version is {!r}, expected 1".format(schema.get("version")))
    if schema.get("website") != WEBSITE_ID:
        fail("schema website is {!r}".format(schema.get("website")))
    if (schema.get("database") or {}).get("engine") != "postgresql":
        fail("schema engine is not postgresql")
    if (schema.get("database") or {}).get("name") != "website":
        fail("schema database name is not website")

    tables = table_map(schema)
    for name in REQUIRED_TABLES:
        if name not in tables:
            fail("schema is missing table {}".format(name))

    expected_columns = {
        "collective": {"id", "name", "state", "created"},
        "user_": {
            "uid",
            "login",
            "coll_id",
            "password",
            "state",
            "account_source",
            "email",
        },
        "item": {"itemid", "coll_id", "name", "state", "itemdate"},
        "filemeta": {"file_id", "mimetype", "length", "checksum"},
        "filechunk": {"file_id", "chunk_nr", "chunk_len", "chunk_data"},
        "job": {"jid", "task", "state", "priority"},
        "ftspsql_search": {"id", "item_id", "collective", "text_index"},
    }
    for name, expected in expected_columns.items():
        absent = sorted(expected - columns(tables[name]))
        if absent:
            fail("table {} is missing columns {}".format(name, absent))

    expected_primary_keys = {
        "collective": ["id"],
        "user_": ["uid"],
        "item": ["itemid"],
        "filemeta": ["file_id"],
        "filechunk": ["file_id", "chunk_nr"],
        "job": ["jid"],
        "ftspsql_search": ["id"],
    }
    for name, expected in expected_primary_keys.items():
        if tables[name].get("primary_key") != expected:
            fail(
                "table {} primary key is {!r}, expected {!r}".format(
                    name, tables[name].get("primary_key"), expected
                )
            )

    user_keys = {key["references_table"] for key in tables["user_"].get("foreign_keys", [])}
    if "collective" not in user_keys:
        fail("user_ has no foreign key to collective")
    item_keys = {key["references_table"] for key in tables["item"].get("foreign_keys", [])}
    if "collective" not in item_keys:
        fail("item has no foreign key to collective")

    fts_indexes = {index["name"] for index in tables["ftspsql_search"].get("indexes", [])}
    if "ftspsql_search_ftsidx" not in fts_indexes:
        fail("ftspsql_search is missing the GIN text index")
    return tables


def check_initial_state(stage, input_dir):
    for name in INITIAL_FILES:
        staged = (stage / name).read_bytes()
        original = (input_dir / name).read_bytes()
        if staged != original:
            fail("{} is not byte-identical to {}".format(name, input_dir / name))
        if not staged:
            # Zero-byte files are a valid zero-seed declaration and must not
            # be parsed or rewritten as "{}".
            continue
        try:
            document = json.loads(staged)
        except ValueError as error:
            fail("{} is non-empty but not valid JSON: {}".format(name, error))
        if name == "initial_rsg.json":
            if document.get("schema_version") != 1 or document.get("graph") != "RSG":
                fail("initial_rsg.json does not declare schema_version 1 / RSG")
        elif name == "initial_variables.json":
            if document.get("schema_version") != 1 or not isinstance(document.get("bindings"), list):
                fail("initial_variables.json does not declare schema_version 1 / bindings")
            if document.get("analyzed_efg_nodes") != []:
                fail("initial_variables.json analyzed_efg_nodes is not empty")
        else:
            if document.get("schema_version") != 1 or not isinstance(document.get("resources"), dict):
                fail("provided_resource_values.json does not declare schema_version 1 / resources")


def main():
    if len(sys.argv) != 4:
        fail("usage: validate-export.py STAGE EXCLUSIONS INPUT_DIR")
    stage, exclusions, input_dir = map(Path, sys.argv[1:])

    report = check_endpoints(stage, exclusions)
    tables = check_schema(stage)
    check_initial_state(stage, input_dir)

    log(
        "validated {} rules: raw {} endpoints / {} operations, "
        "filtered {} / {}, {} tables, zero-seed initial files byte-identical".format(
            len(report["rules"]),
            report["raw_endpoints"],
            report["raw_operations"],
            report["filtered_endpoints"],
            report["filtered_operations"],
            len(tables),
        )
    )


if __name__ == "__main__":
    main()
