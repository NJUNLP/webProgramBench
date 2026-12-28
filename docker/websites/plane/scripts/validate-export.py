#!/usr/bin/env python3
"""Validate one staged Plane export batch before it is published.

Checked invariants:
* endpoints.json is a non-empty website document with well-formed rows;
* every configured exclusion rule matched at least one native route (stale
  rules cannot silently pass) and no excluded method survived filtering;
* schema.json contains PostgreSQL tables with columns;
* the three initial documents are byte-identical to /opt/wcs/input, including
  legitimately empty files.

Diagnostics go to stderr; stdout stays empty so the export script's output
remains machine-readable.
"""

import fnmatch
import json
import sys
from pathlib import Path

STAGE = Path(sys.argv[1])
EXCLUSIONS_PATH = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("/opt/wcs/endpoint-exclusions.json")
INPUT_DIR = Path(sys.argv[3]) if len(sys.argv) > 3 else Path("/opt/wcs/input")
INITIAL_DOCUMENTS = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)


def fail(message: str) -> None:
    print(f"validate-export: {message}", file=sys.stderr)
    raise SystemExit(1)


def read_json(path: Path):
    if not path.exists():
        fail(f"missing {path.name}")
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError as error:
        fail(f"{path.name} is not valid JSON: {error}")


def main() -> None:
    raw = read_json(STAGE / "endpoints.raw.json")
    endpoints = read_json(STAGE / "endpoints.json")
    schema = read_json(STAGE / "schema.json")

    if endpoints.get("version") != 1:
        fail("endpoints.json version is not 1")
    if endpoints.get("website") != "plane":
        fail("endpoints.json website is not plane")
    rows = endpoints.get("endpoints")
    if not rows:
        fail("endpoints.json has no endpoints")
    seen = set()
    for row in rows:
        path = row.get("path")
        methods = row.get("methods")
        if not isinstance(path, str) or not path.startswith("/"):
            fail(f"invalid endpoint path: {path!r}")
        if not methods or not all(isinstance(m, str) and m for m in methods):
            fail(f"endpoint {path} has no methods")
        if path in seen:
            fail(f"duplicate endpoint path {path}")
        seen.add(path)

    raw_rows = raw.get("endpoints")
    if not raw_rows:
        fail("endpoints.raw.json has no endpoints")
    services = sorted(raw.get("services") or [])
    if services != ["api", "live"]:
        fail(f"endpoints.raw.json services are not api+live: {services}")
    for row in raw_rows:
        if row.get("service") not in ("api", "live"):
            fail(f"raw endpoint {row.get('path')} has no native service marker")

    # The Live service is a separate Express application.  Its manifest is
    # generated from the compiled native decorator registry and copied into the
    # batch; the exported Live pairs must be exactly that set (no omissions or
    # invented HTTP routes).
    manifest = read_json(STAGE / "live-routes.manifest.json")
    if manifest.get("version") != 1 or manifest.get("service") != "live":
        fail("live-routes.manifest.json is not a live v1 manifest")
    manifest_rows = manifest.get("endpoints")
    if not isinstance(manifest_rows, list) or not manifest_rows:
        fail("live-routes.manifest.json has no endpoints")
    manifest_pairs = set()
    for row in manifest_rows:
        path = row.get("path")
        methods = row.get("methods")
        if not isinstance(path, str) or not path.startswith("/"):
            fail(f"invalid live manifest path: {path!r}")
        if not methods:
            fail(f"live manifest path {path} has no methods")
        for method in methods:
            if not isinstance(method, str) or method != method.upper() or method == "WS":
                fail(f"invalid live manifest method {method!r} on {path}")
            manifest_pairs.add((path, method))
    raw_live_pairs = {
        (row["path"], method.upper())
        for row in raw_rows
        if row.get("service") == "live"
        for method in row["methods"]
    }
    filtered_live_pairs = {
        (row["path"], method.upper())
        for row in rows
        if row.get("service") == "live"
        for method in row["methods"]
    }
    if raw_live_pairs != manifest_pairs:
        missing = sorted(manifest_pairs - raw_live_pairs)[:10]
        extra = sorted(raw_live_pairs - manifest_pairs)[:10]
        fail(f"exported Live pairs differ from native manifest: missing={missing} extra={extra}")
    if filtered_live_pairs != raw_live_pairs:
        fail("Live HTTP operations were changed by exclusions")
    if any(path.startswith("/live/collaboration") for path, _ in raw_live_pairs):
        fail("the collaboration WebSocket must not be exported as an HTTP route")

    rules = json.loads(EXCLUSIONS_PATH.read_text())
    for rule in rules:
        matches = [row for row in raw_rows if fnmatch.fnmatchcase(row["path"], rule["path"])]
        if not matches:
            fail(f"exclusion rule matched no native route: {rule['path']}")
        removed = {method.upper() for method in rule.get("methods", [])}
        if not removed:
            continue
        for row in rows:
            if fnmatch.fnmatchcase(row["path"], rule["path"]):
                surviving = removed & {method.upper() for method in row["methods"]}
                if surviving:
                    fail(
                        f"excluded method(s) {sorted(surviving)} survived on {row['path']}"
                    )

    if schema.get("version") != 1:
        fail("schema.json version is not 1")
    if schema.get("website") != "plane":
        fail("schema.json website is not plane")
    database = schema.get("database") or {}
    if database.get("engine") != "postgresql":
        fail("schema.json is not exported from PostgreSQL")
    tables = schema.get("tables")
    if not tables:
        fail("schema.json has no tables")
    for table in tables:
        if not table.get("columns"):
            fail(f"table {table.get('name')!r} has no columns")

    for name in INITIAL_DOCUMENTS:
        staged = STAGE / name
        source = INPUT_DIR / name
        if not staged.exists() or not source.exists():
            fail(f"missing initial document {name}")
        if staged.read_bytes() != source.read_bytes():
            fail(f"{name} differs from {INPUT_DIR / name}")


if __name__ == "__main__":
    main()
