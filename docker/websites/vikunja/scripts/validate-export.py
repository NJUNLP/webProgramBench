#!/usr/bin/env python3
"""Validate a staged Vikunja export bundle before delivery.

The export workflow writes everything into a private staging directory and only
calls this script once every artefact exists.  A non-zero exit means the
previous /exports package must stay untouched.

Checks:
  1. endpoint/schema/OpenAPI/Swagger/coverage documents have the contracts the
     downstream consumer expects;
  2. the filtered endpoint list is a strict subset of the raw registry list and
     contains no duplicates;
  3. every rule in endpoint-exclusions.json actually matched at least one
     runtime operation, and methods on a matched path that were not excluded
     remain in the filtered list;
  4. the three initial JSON files are byte-identical to input/ (zero-byte files
     are valid and are not rewritten to "{}" or parsed as JSON).
"""

import argparse
import fnmatch
import json
import os
import sys
from datetime import datetime, timezone

INITIAL_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def load_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path, value):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


def endpoint_pairs(document, label, errors):
    pairs = set()
    endpoints = document.get("endpoints")
    if not isinstance(endpoints, list) or not endpoints:
        errors.append("%s has no endpoints" % label)
        return pairs
    for entry in endpoints:
        if not isinstance(entry, dict):
            errors.append("%s contains a non-object endpoint" % label)
            continue
        path = entry.get("path")
        methods = entry.get("methods")
        if not isinstance(path, str) or not path.startswith("/"):
            errors.append("%s contains an invalid path: %r" % (label, path))
            continue
        if not isinstance(methods, list) or not methods:
            errors.append("%s endpoint %s has no methods" % (label, path))
            continue
        for method in methods:
            if not isinstance(method, str) or method != method.upper():
                errors.append("%s endpoint %s has a non-uppercase method: %r" % (label, path, method))
                continue
            pair = (path, method)
            if pair in pairs:
                errors.append("%s contains duplicate operation: %s %s" % (label, method, path))
            pairs.add(pair)
    return pairs


def validate_endpoints(work_dir, website, errors):
    raw_path = os.path.join(work_dir, "endpoints.raw.json")
    filtered_path = os.path.join(work_dir, "endpoints.json")

    if not os.path.isfile(raw_path):
        errors.append("missing endpoints.raw.json")
        return set(), set()
    if not os.path.isfile(filtered_path):
        errors.append("missing endpoints.json")
        return set(), set()

    raw_document = load_json(raw_path)
    filtered_document = load_json(filtered_path)

    for label, document in (("endpoints.raw.json", raw_document), ("endpoints.json", filtered_document)):
        if document.get("version") != 1:
            errors.append("%s has version %r, expected 1" % (label, document.get("version")))
        if document.get("website") != website:
            errors.append("%s has website %r, expected %r" % (label, document.get("website"), website))

    raw = endpoint_pairs(raw_document, "endpoints.raw.json", errors)
    filtered = endpoint_pairs(filtered_document, "endpoints.json", errors)

    unexpected = filtered - raw
    if unexpected:
        for path, method in sorted(unexpected)[:20]:
            errors.append("filtered endpoint is absent from the raw registry: %s %s" % (method, path))
    return raw, filtered


def validate_exclusions(work_dir, exclusions_path, raw, filtered, errors):
    rules = load_json(exclusions_path)
    if not isinstance(rules, list):
        errors.append("endpoint-exclusions.json must be a JSON array")
        return []

    reports = []
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict) or not isinstance(rule.get("path"), str):
            errors.append("exclusion rule %d is invalid" % index)
            continue
        pattern = rule["path"]
        raw_methods = rule.get("methods")
        if raw_methods is None:
            rule_methods = None
        elif isinstance(raw_methods, list) and raw_methods:
            rule_methods = {str(method).upper() for method in raw_methods}
        else:
            errors.append("exclusion rule %d has invalid methods" % index)
            continue

        matching_paths = {path for (path, _method) in raw if fnmatch.fnmatchcase(path, pattern)}
        matched = {
            (path, method)
            for (path, method) in raw
            if fnmatch.fnmatchcase(path, pattern)
            and (rule_methods is None or method in rule_methods)
        }
        if not matched:
            errors.append("exclusion rule %d (%s) matched no runtime operation" % (index, pattern))

        still_present = matched & filtered
        if still_present:
            for path, method in sorted(still_present)[:20]:
                errors.append(
                    "exclusion rule %d (%s) did not remove %s %s"
                    % (index, pattern, method, path)
                )

        preserved = set()
        if rule_methods is not None:
            remaining = {
                (path, method)
                for (path, method) in raw
                if fnmatch.fnmatchcase(path, pattern) and method not in rule_methods
            }
            preserved = remaining & filtered
            for path, method in sorted(remaining - filtered):
                # Another rule may intentionally remove this operation too.
                removed_elsewhere = False
                for other_index, other in enumerate(rules):
                    if other_index == index or not isinstance(other, dict):
                        continue
                    if not isinstance(other.get("path"), str):
                        continue
                    if not fnmatch.fnmatchcase(path, other["path"]):
                        continue
                    other_methods = other.get("methods")
                    if other_methods is None:
                        removed_elsewhere = True
                        break
                    if not isinstance(other_methods, list):
                        continue
                    if method in {str(item).upper() for item in other_methods}:
                        removed_elsewhere = True
                        break
                if not removed_elsewhere:
                    errors.append(
                        "exclusion rule %d (%s) removed a non-excluded method: %s %s"
                        % (index, pattern, method, path)
                    )

        reports.append(
            {
                "path": pattern,
                "methods": sorted(rule_methods) if rule_methods is not None else None,
                "reason": rule.get("reason", ""),
                "matched_operations": len(matched),
                "matched_paths": len(matching_paths),
                "preserved_operations": len(preserved),
            }
        )
    return reports


def validate_schema(work_dir, website, errors):
    path = os.path.join(work_dir, "schema.json")
    if not os.path.isfile(path):
        errors.append("missing schema.json")
        return
    document = load_json(path)
    if document.get("version") != 1:
        errors.append("schema.json has version %r, expected 1" % document.get("version"))
    if document.get("website") != website:
        errors.append("schema.json has website %r, expected %r" % (document.get("website"), website))
    tables = document.get("tables")
    if not isinstance(tables, list) or not tables:
        errors.append("schema.json has no tables")
        return
    for table in tables:
        if not isinstance(table, dict) or not table.get("name"):
            errors.append("schema.json contains a table without a name")
            continue
        for key in ("columns", "primary_key", "foreign_keys", "indexes"):
            if not isinstance(table.get(key), list):
                errors.append("schema table %s has no %s list" % (table.get("name"), key))


def validate_native_documents(work_dir, errors):
    for name in ("routes.native.json", "openapi.native.json", "swagger.native.json"):
        if not os.path.isfile(os.path.join(work_dir, name)):
            errors.append("missing native audit document %s" % name)

    openapi_path = os.path.join(work_dir, "openapi.native.json")
    if os.path.isfile(openapi_path):
        document = load_json(openapi_path)
        if not isinstance(document.get("paths"), dict) or not document["paths"]:
            errors.append("openapi.native.json has no paths")

    coverage_path = os.path.join(work_dir, "native-coverage.json")
    if not os.path.isfile(coverage_path):
        errors.append("missing native-coverage.json")
        return None
    coverage = load_json(coverage_path)
    if coverage.get("valid") is not True:
        errors.append("native-coverage.json reports an invalid reconciliation")
    openapi = coverage.get("openapi") or {}
    for key in ("missing_in_registry", "ambiguous_in_registry"):
        if not isinstance(openapi.get(key), list):
            errors.append("native-coverage.json has no openapi.%s list" % key)
        elif openapi[key]:
            errors.append("native-coverage.json lists %d openapi operations in %s" % (len(openapi[key]), key))
    return coverage


def validate_initial_files(work_dir, input_dir, errors):
    for name in INITIAL_FILES:
        source = os.path.join(input_dir, name)
        staged = os.path.join(work_dir, name)
        if not os.path.isfile(source):
            errors.append("input/%s is missing" % name)
            continue
        if not os.path.isfile(staged):
            errors.append("staged %s is missing" % name)
            continue
        with open(source, "rb") as handle:
            source_bytes = handle.read()
        with open(staged, "rb") as handle:
            staged_bytes = handle.read()
        if source_bytes != staged_bytes:
            errors.append("%s is not byte-identical to input/%s" % (name, name))
        if staged_bytes:
            try:
                json.loads(staged_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                errors.append("%s is non-empty but not valid JSON: %s" % (name, error))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--input-dir", required=True)
    parser.add_argument("--exclusions", required=True)
    parser.add_argument("--website", default="vikunja")
    args = parser.parse_args()

    errors = []
    raw, filtered = validate_endpoints(args.work_dir, args.website, errors)
    rule_reports = validate_exclusions(
        args.work_dir, args.exclusions, raw, filtered, errors
    )
    validate_schema(args.work_dir, args.website, errors)
    coverage = validate_native_documents(args.work_dir, errors)
    validate_initial_files(args.work_dir, args.input_dir, errors)

    if coverage is not None:
        coverage["exclusions"] = {
            "all_rules_matched": all(report["matched_operations"] > 0 for report in rule_reports),
            "rules": rule_reports,
        }
        coverage["validation"] = {
            "valid": not errors,
            "checked_at": utc_now(),
            "raw_operations": len(raw),
            "filtered_operations": len(filtered),
            "errors": errors,
        }
        write_json(os.path.join(args.work_dir, "native-coverage.json"), coverage)

    if errors:
        print("validate-export: %d error(s):" % len(errors), file=sys.stderr)
        for error in errors:
            print("validate-export: %s" % error, file=sys.stderr)
        return 1

    print(
        "validate-export: %d raw operations, %d filtered operations, "
        "%d exclusion rules matched, initial files byte-identical"
        % (len(raw), len(filtered), len(rule_reports)),
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:  # noqa: BLE001 - CLI boundary
        print("validate-export: %s" % error, file=sys.stderr)
        sys.exit(1)
