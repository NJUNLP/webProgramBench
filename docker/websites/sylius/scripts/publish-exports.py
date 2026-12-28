#!/usr/bin/env python3
"""Validate a staged Sylius input bundle and publish it atomically.

The exporter first writes a complete batch into a sibling staging directory.
This script checks the batch against the source files and the live framework
artifacts, stages the publish report inside that same batch, and then swaps the
staging directory with the delivered ``/exports`` directory. The previous
coherent batch survives any failure before the commit.

The commit is a single atomic operation: ``rename`` for a missing/empty target
and Linux ``renameat2(RENAME_EXCHANGE)`` for an existing non-empty directory.
There is deliberately **no** two-rename or per-file fallback: if the kernel,
libc or filesystem cannot perform the atomic exchange, publication fails closed
and the old bundle is left untouched. An existing ``/exports`` root that is a
file or a symlink is rejected without touching its target.

The script does not implement concurrent-export coordination. Export, prepare
and edits for the same experiment must be serialized by the caller.

Usage:
    publish-exports.py <staging-dir> <target-dir> --input-dir DIR \
        --exclusions FILE --website sylius
"""

from __future__ import annotations

import argparse
import ctypes
import errno
import fnmatch
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

INITIAL_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
FIVE_PIECE_FILES = ("endpoints.json", "schema.json", *INITIAL_FILES)
AUDIT_FILES = (
    "endpoints.raw.json",
    "routes.native.json",
    "native-coverage.json",
    "native-generation.log",
    "schema.audit.json",
    "schema.native.sql",
)
CREATE_TABLE_RE = re.compile(
    r'^CREATE TABLE (?:ONLY )?(?:(?:"?([A-Za-z0-9_$]+)"?)\.)?"?([A-Za-z0-9_$]+)"? \(',
    re.MULTILINE,
)
AT_FDCWD = -100
RENAME_EXCHANGE = 2


class BundleError(RuntimeError):
    """The staged batch is not a coherent, complete input bundle."""


def load_json(path: Path, label: str) -> object:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError as exc:
        raise BundleError(f"missing {label}: {path}") from exc
    except json.JSONDecodeError as exc:
        raise BundleError(f"{label} is not valid JSON: {exc}") from exc


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def apply_exclusions(endpoints: list[dict], rules: list[dict]) -> list[dict]:
    """Replicate docker/shared/endpoint-tools/filter.py exactly."""
    kept: list[dict] = []
    for endpoint in endpoints:
        row = dict(endpoint)
        methods = list(row["methods"])
        for rule in rules:
            if fnmatch.fnmatchcase(row["path"], rule["path"]):
                removed = {method.upper() for method in rule.get("methods", methods)}
                methods = [method for method in methods if method.upper() not in removed]
        if methods:
            row["methods"] = methods
            kept.append(row)
    return kept


def endpoint_signature(endpoints: list[dict]) -> list[tuple]:
    signature = []
    for endpoint in endpoints:
        signature.append(
            (
                str(endpoint.get("path")),
                tuple(sorted(str(method).upper() for method in endpoint.get("methods", []))),
                str(endpoint.get("name", "")),
            )
        )
    return sorted(signature)


def validate_initial_files(staging: Path, input_dir: Path) -> None:
    for name in INITIAL_FILES:
        staged = staging / name
        source = input_dir / name
        if not staged.exists():
            raise BundleError(f"missing initial file in staged batch: {name}")
        if not source.exists():
            raise BundleError(f"missing source initial file: {source}")
        staged_bytes = staged.read_bytes()
        source_bytes = source.read_bytes()
        if staged_bytes != source_bytes:
            raise BundleError(
                f"{name} is not byte-identical to {source} "
                f"({len(staged_bytes)} bytes staged, {len(source_bytes)} bytes in input)"
            )


def validate_endpoints(staging: Path, exclusions_path: Path, website: str) -> tuple[int, int]:
    document = load_json(staging / "endpoints.json", "endpoints.json")
    if not isinstance(document, dict) or document.get("version") != 1:
        raise BundleError("endpoints.json does not declare version 1")
    if document.get("website") != website:
        raise BundleError(
            f"endpoints.json website is {document.get('website')!r}, expected {website!r}"
        )
    endpoints = document.get("endpoints")
    if not isinstance(endpoints, list) or not endpoints:
        raise BundleError("endpoints.json has no endpoints")
    for endpoint in endpoints:
        if not isinstance(endpoint, dict):
            raise BundleError("endpoints.json contains a non-object endpoint")
        if not isinstance(endpoint.get("path"), str) or not endpoint["path"]:
            raise BundleError("endpoints.json contains an endpoint without a path")
        methods = endpoint.get("methods")
        if not isinstance(methods, list) or not methods:
            raise BundleError(f"endpoint {endpoint.get('path')!r} has no methods")

    raw_document = load_json(staging / "endpoints.raw.json", "endpoints.raw.json")
    if not isinstance(raw_document, dict) or not isinstance(raw_document.get("endpoints"), list):
        raise BundleError("endpoints.raw.json has no endpoints array")
    raw_endpoints = raw_document["endpoints"]

    rules = load_json(exclusions_path, "endpoint exclusions")
    if not isinstance(rules, list):
        raise BundleError("endpoint-exclusions.json must be a JSON array")

    for rule in rules:
        if not isinstance(rule, dict) or not isinstance(rule.get("path"), str):
            raise BundleError("each exclusion rule needs a string path")
        hits = [
            endpoint
            for endpoint in raw_endpoints
            if isinstance(endpoint, dict)
            and isinstance(endpoint.get("path"), str)
            and fnmatch.fnmatchcase(endpoint["path"], rule["path"])
        ]
        if not hits:
            raise BundleError(
                f"exclusion rule {rule['path']!r} matches no route in the native inventory"
            )

    expected = endpoint_signature(apply_exclusions(raw_endpoints, rules))
    actual = endpoint_signature(endpoints)
    if expected != actual:
        missing = [item for item in expected if item not in actual][:10]
        extra = [item for item in actual if item not in expected][:10]
        raise BundleError(
            "endpoints.json does not equal the native inventory after exclusions "
            f"(missing={missing}, extra={extra})"
        )

    return len(raw_endpoints), len(endpoints)


def table_index(document: object, label: str) -> dict[tuple[str, str], tuple[str, ...]]:
    if not isinstance(document, dict) or not isinstance(document.get("tables"), list):
        raise BundleError(f"{label} has no tables array")
    index: dict[tuple[str, str], tuple[str, ...]] = {}
    for table in document["tables"]:
        if not isinstance(table, dict) or not isinstance(table.get("name"), str):
            raise BundleError(f"{label} contains a table without a name")
        columns = table.get("columns")
        if not isinstance(columns, list):
            raise BundleError(f"{label} table {table.get('name')!r} has no columns")
        column_names = []
        for column in columns:
            if not isinstance(column, dict) or not isinstance(column.get("name"), str):
                raise BundleError(f"{label} table {table.get('name')!r} has a bad column")
            column_names.append(column["name"])
        key = (str(table.get("schema", "public")), table["name"])
        if key in index:
            raise BundleError(f"{label} contains duplicate table {key}")
        index[key] = tuple(column_names)
    if not index:
        raise BundleError(f"{label} exposes no application tables")
    return index


def validate_schema(staging: Path) -> int:
    primary = table_index(load_json(staging / "schema.json", "schema.json"), "schema.json")
    audit = table_index(
        load_json(staging / "schema.audit.json", "schema.audit.json"),
        "schema.audit.json",
    )
    if primary != audit:
        missing = sorted(set(primary) - set(audit))
        extra = sorted(set(audit) - set(primary))
        changed = sorted(key for key in set(primary) & set(audit) if primary[key] != audit[key])
        raise BundleError(
            "schema.json disagrees with information_schema audit "
            f"(missing={missing[:5]}, extra={extra[:5]}, changed={changed[:5]})"
        )

    dump_path = staging / "schema.native.sql"
    try:
        dump = dump_path.read_text()
    except FileNotFoundError as exc:
        raise BundleError(f"missing pg_dump audit: {dump_path}") from exc

    dumped = {
        (schema or "public", name)
        for schema, name in CREATE_TABLE_RE.findall(dump)
    }
    if dumped != set(primary):
        missing = sorted(set(primary) - dumped)
        extra = sorted(dumped - set(primary))
        raise BundleError(
            "pg_dump table set disagrees with the catalog export "
            f"(missing={missing[:5]}, extra={extra[:5]})"
        )

    return len(primary)


def validate_batch(staging: Path, input_dir: Path, exclusions: Path, website: str) -> dict:
    for name in FIVE_PIECE_FILES:
        if not (staging / name).exists():
            raise BundleError(f"staged batch is missing {name}")
    for name in AUDIT_FILES:
        if not (staging / name).exists():
            raise BundleError(f"staged batch is missing audit file {name}")

    validate_initial_files(staging, input_dir)
    raw_count, kept_count = validate_endpoints(staging, exclusions, website)
    table_count = validate_schema(staging)

    coverage = load_json(staging / "native-coverage.json", "native-coverage.json")
    if not isinstance(coverage, dict):
        raise BundleError("native-coverage.json is not a JSON object")

    return {
        "native_endpoints": raw_count,
        "published_endpoints": kept_count,
        "tables": table_count,
        "openapi_export_available": bool(coverage.get("openapi_export_available")),
    }


def exchange(staging: Path, target: Path) -> tuple[bool, str]:
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = getattr(libc, "renameat2", None)
        if renameat2 is None:
            return False, "renameat2-not-exported"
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
            os.fsencode(staging),
            AT_FDCWD,
            os.fsencode(target),
            RENAME_EXCHANGE,
        )
        if result == 0:
            return True, "renameat2-RENAME_EXCHANGE"
        error_number = ctypes.get_errno()
        return False, f"renameat2-failed-{errno.errorcode.get(error_number, error_number)}"
    except OSError as exc:
        return False, f"renameat2-oserror-{exc.errno}"


def publication_method(target: Path) -> str:
    """Return the only permitted atomic commit method for this target root.

    A host/container ``exports`` root must be an ordinary directory (or absent).
    Symlinks, dangling symlinks and files fail closed; their targets are never
    touched. This check is not race-proof against a hostile local writer.
    """
    if target.is_symlink():
        raise OSError(
            errno.ELOOP,
            "exports root must not be a symbolic link",
            str(target),
        )
    if not target.exists():
        return "rename-into-missing-target"
    if not target.is_dir():
        raise OSError(
            errno.ENOTDIR,
            "exports root must be an ordinary directory",
            str(target),
        )
    try:
        next(target.iterdir())
    except StopIteration:
        return "rename-over-empty-target"
    return "renameat2-RENAME_EXCHANGE"


def stage_report(staging: Path, website: str, method: str, summary: dict) -> dict:
    """Write the coherent publish report into the batch before it is committed.

    The report describes exactly the bytes that are about to become visible, so
    a successful exchange exposes the bundle and its report in the same atomic
    operation. A report write failure aborts before the commit.
    """
    report = {
        "version": 1,
        "published_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "website": website,
        "method": method,
        "files": {
            name: {
                "sha256": sha256(staging / name),
                "bytes": (staging / name).stat().st_size,
            }
            for name in FIVE_PIECE_FILES
        },
        **summary,
    }
    temporary = staging / ".wcs-publish-report.json.tmp"
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    os.replace(temporary, staging / ".wcs-publish-report.json")
    return report


def pause(marker: Path, message: str) -> None:
    """Test-only deterministic stop at a publication boundary."""
    marker.write_text("waiting for publication test signal\n", encoding="utf-8")
    print(message, file=sys.stderr, flush=True)
    try:
        while True:
            time.sleep(1)
    finally:
        marker.unlink(missing_ok=True)


def publish(staging: Path, target: Path, website: str, summary: dict) -> str:
    """Commit the validated staging batch with one atomic filesystem operation."""
    if staging.is_symlink() or not staging.is_dir():
        raise OSError(
            errno.ENOTDIR,
            "staging must be an ordinary directory",
            str(staging),
        )

    method = publication_method(target)
    stage_report(staging, website, method, summary)

    if os.environ.get("WCS_EXPORT_PAUSE_BEFORE_PUBLISH") == "1":
        # Marker outside the delivered directory: the acceptance test waits for
        # it to confirm the batch (including its report) is fully validated and
        # the process is parked immediately before the commit.
        pause(
            target.parent / f"{target.name}.paused",
            "publish-exports: paused at the publication boundary "
            "(WCS_EXPORT_PAUSE_BEFORE_PUBLISH=1); previous package left in place",
        )

    if method == "renameat2-RENAME_EXCHANGE":
        exchanged, detail = exchange(staging, target)
        if not exchanged:
            # Fail closed. A two-rename exchange is not atomic: a crash between
            # the renames would expose a missing or mixed bundle.
            raise OSError(
                errno.ENOTSUP,
                f"atomic directory exchange is unavailable: {detail}",
                str(target),
            )
    else:
        os.rename(staging, target)

    if os.environ.get("WCS_EXPORT_PAUSE_AFTER_COMMIT") == "1":
        # Marker written only after the atomic commit returned successfully.
        # The old bundle (if any) is still present at the staging path until
        # cleanup; killing here must leave the complete new bundle published.
        pause(
            target.parent / f"{target.name}.committed",
            "publish-exports: paused immediately after the atomic commit "
            "(WCS_EXPORT_PAUSE_AFTER_COMMIT=1); new package is published",
        )

    if method == "renameat2-RENAME_EXCHANGE":
        # staging now holds the previous bundle; remove it only after commit.
        shutil.rmtree(staging, ignore_errors=True)
        return detail
    return method


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("staging")
    parser.add_argument("target")
    parser.add_argument("--input-dir", default="/opt/wcs/input")
    parser.add_argument("--exclusions", default="/opt/wcs/endpoint-exclusions.json")
    parser.add_argument("--website", default="sylius")
    arguments = parser.parse_args()

    staging = Path(arguments.staging)
    target = Path(arguments.target)
    input_dir = Path(arguments.input_dir)
    exclusions = Path(arguments.exclusions)

    if staging.is_symlink() or not staging.is_dir():
        print(
            f"publish-exports: staging directory {staging} does not exist "
            "or is not an ordinary directory",
            file=sys.stderr,
        )
        return 1

    try:
        summary = validate_batch(staging, input_dir, exclusions, arguments.website)
    except BundleError as exc:
        print(f"publish-exports: validation failed: {exc}", file=sys.stderr)
        return 1

    try:
        method = publish(staging, target, arguments.website, summary)
    except OSError as exc:
        print(f"publish-exports: publication failed: {exc}", file=sys.stderr)
        return 1

    print(f"publish-exports: published {target} via {method}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
