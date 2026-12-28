#!/usr/bin/env python3
"""Export Docspell's native API inventory for the AutoTestSuite input bundle.

Docspell's restserver publishes its own OpenAPI document through ``/api/doc``
(the HTML page names the exact ``/app/assets/.../docspell-openapi.yml`` URL).
That document is the primary native fact source. http4s has no route
introspection API, so path and method drift between the document and the
registered routes is recorded in ``verified-routes.json`` and applied here.

The script writes the untouched OpenAPI document and an audit log into the
staging directory, writes ``native-coverage.json`` describing every correction
that was applied, and prints only the raw endpoint inventory to stdout.
Diagnostics go to stderr.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import yaml

WEBSITE_ID = os.environ.get("WCS_WEBSITE_ID", "docspell")
BASE_URL = os.environ.get("WCS_EXPORT_BASE_URL", "http://127.0.0.1:80").rstrip("/")
HTTP_METHODS = {
    "get": "GET",
    "put": "PUT",
    "post": "POST",
    "delete": "DELETE",
    "options": "OPTIONS",
    "head": "HEAD",
    "patch": "PATCH",
    "trace": "TRACE",
}

VERIFIED_ARTIFACT = "verified-routes.json"


def log(message):
    sys.stderr.write("[wcs-export] {}\n".format(message))
    sys.stderr.flush()


def fail(message):
    log("ERROR: " + message)
    raise SystemExit(2)


def now():
    return datetime.now(timezone.utc).isoformat()


def fetch(url, accept="application/json, text/plain, */*"):
    """Fetch a localhost URL without consulting workspace proxy settings."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, headers={"Accept": accept})
    with opener.open(request, timeout=30) as response:
        return response.read()


def discover_spec_url():
    """Use the native documentation page, then a version-derived fallback."""
    doc_url = BASE_URL + "/api/doc"
    try:
        html = fetch(doc_url, "text/html, */*").decode("utf-8", "replace")
        candidates = re.findall(
            r"""(/app/assets/[^"'\s<>]+docspell-openapi\.yml)""", html
        )
        if candidates:
            spec_url = urllib.parse.urljoin(BASE_URL + "/", candidates[0])
            log("discovered OpenAPI document from {}: {}".format(doc_url, spec_url))
            return doc_url, spec_url
        log("{} did not name an OpenAPI document; trying the version endpoint".format(doc_url))
    except (urllib.error.URLError, OSError) as error:
        log("could not read {}: {}".format(doc_url, error))

    try:
        version = json.loads(fetch(BASE_URL + "/api/info/version")).get("version")
    except (urllib.error.URLError, OSError, ValueError) as error:
        fail("cannot determine the Docspell version: {}".format(error))
    if not version:
        fail("the version endpoint did not return a version")

    for name in ("docspell-restserver", "docspell-restapi"):
        spec_url = "{}/app/assets/{}/{}/docspell-openapi.yml".format(
            BASE_URL, name, version
        )
        try:
            fetch(spec_url)
        except (urllib.error.URLError, OSError):
            continue
        log("using version-derived OpenAPI document: {}".format(spec_url))
        return doc_url, spec_url
    fail("the restserver did not publish a docspell-openapi.yml document")


def normalize_path(path):
    """Apply the OpenAPI server base path while respecting absolute mounts."""
    if path.startswith("/api/"):
        return path
    return "/api/v1" + path


def read_verified(path):
    try:
        document = json.loads(Path(path).read_text())
    except FileNotFoundError:
        fail("missing verified route facts at {}".format(path))
    except ValueError as error:
        fail("verified route facts are not valid JSON: {}".format(error))
    if document.get("version") != 1 or document.get("website") != WEBSITE_ID:
        fail("unexpected verified route facts header")
    for key in ("replacements", "extra_methods", "additions"):
        if not isinstance(document.get(key), list):
            fail("verified route facts have no {} array".format(key))
    return document


def method_set(values):
    return {value.upper() for value in values}


def add_row(rows, path, evidence=None, transport=None):
    row = rows.get(path)
    if row is None:
        row = {
            "path": path,
            "methods": set(),
            "documentation_source": "runtime-route",
            "runtime_evidence": evidence,
        }
        if transport:
            row["transport"] = transport
        rows[path] = row
    elif evidence and not row.get("runtime_evidence"):
        row["runtime_evidence"] = evidence
    return row


def main():
    if len(sys.argv) != 2:
        fail("usage: export-endpoints.py STAGE_DIR")
    stage = Path(sys.argv[1])
    stage.mkdir(parents=True, exist_ok=True)

    verified_path = Path(__file__).resolve().parent / VERIFIED_ARTIFACT
    verified = read_verified(verified_path)

    doc_url, spec_url = discover_spec_url()
    try:
        raw_spec = fetch(spec_url, "application/yaml, text/yaml, text/plain, */*")
    except (urllib.error.URLError, OSError) as error:
        fail("cannot download {}: {}".format(spec_url, error))
    (stage / "openapi.native.yml").write_bytes(raw_spec)
    try:
        spec = yaml.safe_load(raw_spec)
    except yaml.YAMLError as error:
        fail("the published OpenAPI document is not valid YAML: {}".format(error))
    if not isinstance(spec, dict) or not isinstance(spec.get("paths"), dict):
        fail("the published OpenAPI document has no paths object")

    openapi_version = spec.get("openapi")
    document_version = (spec.get("info") or {}).get("version")
    rows = {}
    native_path_count = 0
    native_operation_count = 0
    for spec_path, item in spec["paths"].items():
        if not isinstance(item, dict):
            fail("OpenAPI path {} is not an object".format(spec_path))
        full_path = normalize_path(spec_path)
        native_path_count += 1
        for method_key, operation in item.items():
            method = HTTP_METHODS.get(method_key.lower())
            if method is None:
                continue
            native_operation_count += 1
            row = rows.get(full_path)
            if row is None:
                row = {
                    "path": full_path,
                    "methods": set(),
                    "native_openapi_path": spec_path,
                    "native_operations": {},
                    "documentation_source": "native-openapi",
                }
                rows[full_path] = row
            elif row.get("native_openapi_path") not in (None, spec_path):
                fail(
                    "two OpenAPI paths normalize to {}: {} and {}".format(
                        full_path, row["native_openapi_path"], spec_path
                    )
                )
            row["methods"].add(method)
            if isinstance(operation, dict):
                metadata = {
                    key: operation[key]
                    for key in ("operationId", "summary", "tags")
                    if key in operation
                }
            else:
                metadata = {}
            row["native_operations"][method] = metadata

    if native_path_count != 170 or native_operation_count != 249:
        fail(
            "unexpected native OpenAPI size: {} paths / {} operations "
            "(the adapter was verified against 170 / 249)".format(
                native_path_count, native_operation_count
            )
        )
    log(
        "native OpenAPI {}: {} paths, {} operations".format(
            document_version, native_path_count, native_operation_count
        )
    )

    replacements_applied = []
    for rule in verified["replacements"]:
        spec_path = rule.get("spec_path")
        actual_paths = rule.get("actual_paths") or []
        methods = method_set(rule.get("methods") or [])
        evidence = rule.get("evidence", "")
        row = rows.get(spec_path)
        if row is None:
            fail("verified replacement names a missing OpenAPI path: {}".format(spec_path))
        missing = methods - row["methods"]
        if missing:
            fail(
                "verified replacement {} expects methods {} not present in OpenAPI".format(
                    spec_path, sorted(missing)
                )
            )
        for method in methods:
            row["methods"].remove(method)
            row["native_operations"].pop(method, None)
        if not row["methods"]:
            del rows[spec_path]
        for actual_path in actual_paths:
            target = add_row(rows, actual_path, evidence=evidence)
            target["methods"] |= methods
            if target.get("native_openapi_path"):
                target["documentation_source"] = "native-openapi+runtime-route"
        replacements_applied.append(
            {
                "spec_path": spec_path,
                "actual_paths": actual_paths,
                "methods": sorted(methods),
                "applied": True,
            }
        )
        log("replaced {} -> {}".format(spec_path, ", ".join(actual_paths)))

    extra_methods_applied = []
    for rule in verified["extra_methods"]:
        path = rule.get("path")
        methods = method_set(rule.get("methods") or [])
        row = rows.get(path)
        if row is None:
            fail("verified extra-method rule names a missing path: {}".format(path))
        row["methods"] |= methods
        row["documentation_source"] = "native-openapi+runtime-route"
        row["runtime_evidence"] = rule.get("evidence", row.get("runtime_evidence"))
        extra_methods_applied.append(
            {"path": path, "methods": sorted(methods), "applied": True}
        )
        log("added runtime methods to {}: {}".format(path, ", ".join(sorted(methods))))

    additions_applied = []
    for rule in verified["additions"]:
        path = rule.get("path")
        if path in rows:
            fail("verified runtime addition already exists in OpenAPI: {}".format(path))
        methods = method_set(rule.get("methods") or [])
        row = add_row(
            rows,
            path,
            evidence=rule.get("evidence", ""),
            transport=rule.get("transport"),
        )
        row["methods"] |= methods
        row["documentation_source"] = "runtime-route"
        additions_applied.append(
            {
                "path": path,
                "methods": sorted(methods),
                "transport": rule.get("transport"),
                "applied": True,
            }
        )
        log("added undocumented runtime route {}: {}".format(path, ", ".join(sorted(methods))))

    endpoints = []
    for path in sorted(rows):
        row = rows[path]
        if not row["methods"]:
            fail("empty method set for {}".format(path))
        row["methods"] = sorted(row["methods"])
        endpoints.append(row)

    raw_operations = sum(len(row["methods"]) for row in endpoints)
    document = {
        "version": 1,
        "website": WEBSITE_ID,
        "created": now(),
        "source": (
            "native OpenAPI document published by the running restserver, "
            "reconciled with the http4s route registration tree recorded in "
            + VERIFIED_ARTIFACT
        ),
        "openapi_native": {
            "artifact": "openapi.native.yml",
            "openapi": openapi_version,
            "document_version": document_version,
            "path_count": native_path_count,
            "operation_count": native_operation_count,
        },
        "verified_routes": {
            "artifact": VERIFIED_ARTIFACT,
            "replacements": replacements_applied,
            "extra_methods": extra_methods_applied,
            "additions": additions_applied,
        },
        "endpoints": endpoints,
    }

    coverage = {
        "version": 1,
        "website": WEBSITE_ID,
        "created": document["created"],
        "openapi": document["openapi_native"],
        "verified_routes_artifact": VERIFIED_ARTIFACT,
        "replacements": replacements_applied,
        "extra_methods": extra_methods_applied,
        "additions": additions_applied,
        "raw_inventory": {
            "paths": len(endpoints),
            "operations": raw_operations,
        },
        "notes": [
            "The OpenAPI document is served by the application itself and is "
            "the primary native inventory. http4s does not expose a route "
            "registry, so the differences listed here are read from the "
            "RestAppImpl mount tree and the route objects it mounts.",
            "/api/info/version is mounted outside servers.url (/api/v1); a "
            "naive prefix would create the nonexistent /api/v1/api/info/version.",
            "SPA, documentation, service-worker and static asset routes "
            "(/, /app, /app/assets/*, /api/doc, /sw.js) are not business APIs "
            "and are not in this inventory.",
            "The joex worker API is not published through the website entry "
            "and is not part of this inventory.",
        ],
    }

    log_path = stage / "native-generation.log"
    log_path.write_text(
        "\n".join(
            [
                "{} docspell endpoint export".format(now()),
                "base_url={}".format(BASE_URL),
                "documentation_page={}".format(doc_url),
                "openapi_url={}".format(spec_url),
                "openapi_version={}".format(openapi_version),
                "document_version={}".format(document_version),
                "native_paths={}".format(native_path_count),
                "native_operations={}".format(native_operation_count),
                "replacements={}".format(len(replacements_applied)),
                "extra_methods={}".format(len(extra_methods_applied)),
                "additions={}".format(len(additions_applied)),
                "raw_paths={}".format(len(endpoints)),
                "raw_operations={}".format(raw_operations),
                "",
            ]
        )
    )
    (stage / "native-coverage.json").write_text(
        json.dumps(coverage, indent=2) + "\n"
    )
    same_bytes = (stage / "openapi.native.yml").read_bytes() == raw_spec
    if not same_bytes:
        fail("the OpenAPI audit artifact does not match the downloaded document")

    json.dump(document, sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
