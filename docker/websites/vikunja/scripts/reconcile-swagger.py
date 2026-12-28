#!/usr/bin/env python3
"""Reconcile Vikunja's runtime route registry with its native API documents.

Facts and their roles:

* registry  -- Echo ``Router().Routes()`` dumped by ``export-routes.go``.  This
  is the complete runtime route set (v1, v2/Huma operations, raw WebSocket and
  MCP routes, health, feeds, docs/spec/schema handlers).
* openapi   -- the live Huma document at ``/api/v2/openapi.json``.  Every
  operation in it must resolve to exactly one registry route; a missing or
  ambiguous operation means the runtime registry and the documented API have
  drifted, so the export fails.
* swagger   -- the live static v1 document at ``/api/v1/docs.json``.  It is
  known to lag the runtime (missing /health, /ws, /feeds, ... and carrying
  stale parameter names), so differences are reported but are not fatal.

The enriched endpoint document written to ``--endpoints-output`` is the Echo
registry (runtime truth) augmented with the matching Huma operation metadata.
No route is invented from documentation: registry-only routes stay in the
output and are listed in the coverage report with a reason.
"""

import argparse
import copy
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from urllib.parse import urlparse

HTTP_METHODS = {
    "get",
    "put",
    "post",
    "delete",
    "options",
    "head",
    "patch",
    "trace",
}

PARAMETER = re.compile(r"\{[^/{}]+\}|:[A-Za-z_][A-Za-z0-9_]*")


def canonical(path):
    """Normalise framework parameter syntaxes to one comparable shape."""
    return PARAMETER.sub(":param", path)


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def as_path_prefix(url):
    if not isinstance(url, str) or not url:
        return ""
    if url.startswith("http://") or url.startswith("https://"):
        return urlparse(url).path.rstrip("/")
    if url.startswith("/"):
        return url.rstrip("/")
    return ""


def document_prefixes(document, item=None):
    prefixes = set()
    for container in (document.get("servers") or [], (item or {}).get("servers") or []):
        for server in container:
            if isinstance(server, dict):
                prefix = as_path_prefix(server.get("url"))
                if prefix or server.get("url") in ("", "/"):
                    prefixes.add(prefix)
    # Swagger 2.0 carries a single basePath instead of servers.
    base_path = document.get("basePath")
    if isinstance(base_path, str):
        prefixes.add(base_path.rstrip("/"))
    return prefixes


def candidate_paths(path, document, item=None):
    if not path.startswith("/"):
        path = "/" + path
    prefixes = document_prefixes(document, item)
    if not prefixes:
        return {path}
    candidates = set()
    for prefix in prefixes:
        if not prefix:
            candidates.add(path)
        elif path == "/":
            candidates.add(prefix + "/")
        else:
            candidates.add(prefix + "/" + path.lstrip("/"))
            # Some generators already include the server/base path in the key.
            if path == prefix or path.startswith(prefix + "/"):
                candidates.add(path)
    return candidates


def load_registry(document):
    endpoints = []
    for entry in document.get("endpoints") or []:
        if not isinstance(entry, dict):
            continue
        path = entry.get("path")
        methods = entry.get("methods")
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValueError(f"invalid registry path: {path!r}")
        if not isinstance(methods, list) or not methods:
            raise ValueError(f"registry entry has no methods: {path!r}")
        normalised = sorted({str(method).upper() for method in methods})
        endpoints.append({"path": path, "methods": normalised})
    if not endpoints:
        raise ValueError("runtime registry is empty")
    return endpoints


def build_index(endpoints):
    index = defaultdict(list)
    for entry in endpoints:
        for method in entry["methods"]:
            index[(canonical(entry["path"]), method)].append(entry)
    return index


def lookup(index, path, method):
    hits = index.get((canonical(path), method), [])
    exact = [entry for entry in hits if entry["path"] == path]
    if len(exact) == 1:
        return exact[0], None
    if len(hits) == 1:
        return hits[0], None
    if len(hits) > 1:
        return None, "ambiguous"
    return None, "missing"


def match_operation(index, path, method, document, item=None):
    """Return (endpoint, matched_path, status, tried_candidates)."""
    candidates = sorted(candidate_paths(path, document, item))
    matched = {}
    for candidate in candidates:
        endpoint, error = lookup(index, candidate, method)
        if endpoint is not None:
            matched[endpoint["path"]] = (endpoint, candidate)
        elif error == "ambiguous":
            return None, None, "ambiguous", candidates
    if len(matched) == 1:
        endpoint, candidate = next(iter(matched.values()))
        return endpoint, candidate, "matched", candidates
    if len(matched) > 1:
        return None, None, "ambiguous", candidates
    return None, None, "missing", candidates


def registry_only_reason(path):
    if "/docs" in path or "/openapi" in path or "/schemas/" in path:
        return "documentation-endpoint"
    if path.endswith("/ws") or path.endswith("/mcp") or "/mcp/" in path:
        return "separate-protocol-registry"
    return "runtime-only-route"


def openapi_operations(document):
    paths = document.get("paths")
    if not isinstance(paths, dict) or not paths:
        raise ValueError("Huma OpenAPI document has no paths")
    for path, item in paths.items():
        if not isinstance(item, dict):
            continue
        for method, operation in item.items():
            if method.lower() not in HTTP_METHODS or not isinstance(operation, dict):
                continue
            yield path, method.upper(), operation, item


def reconcile_openapi(index, document, website):
    operations = {}
    missing = []
    ambiguous = []

    for path, method, operation, item in openapi_operations(document):
        endpoint, matched_path, status, candidates = match_operation(
            index, path, method, document, item
        )
        if endpoint is None:
            record = {
                "path": path,
                "method": method,
                "operation_id": operation.get("operationId"),
                "candidates": candidates,
            }
            if status == "ambiguous":
                ambiguous.append(record)
            else:
                missing.append(record)
            continue

        key = (endpoint["path"], method)
        if key in operations:
            ambiguous.append(
                {
                    "path": path,
                    "method": method,
                    "operation_id": operation.get("operationId"),
                    "reason": "two OpenAPI operations resolve to the same registry route",
                }
            )
            continue

        operations[key] = {
            "native_path": path,
            "matched_registry_path": endpoint["path"],
            "operation": copy.deepcopy(operation),
        }

    return operations, missing, ambiguous


def reconcile_swagger(index, document, endpoints):
    matched = []
    documented_not_in_registry = []
    for path, item in (document.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        for method, operation in item.items():
            if method.lower() not in HTTP_METHODS:
                continue
            endpoint, matched_path, status, candidates = match_operation(
                index, path, method.upper(), document, item
            )
            if endpoint is None:
                documented_not_in_registry.append(
                    {
                        "path": path,
                        "method": method.upper(),
                        "status": status,
                        "candidates": candidates,
                    }
                )
            else:
                matched.append(
                    {
                        "registry_path": endpoint["path"],
                        "native_path": path,
                        "method": method.upper(),
                        "operation_id": (
                            operation.get("operationId")
                            if isinstance(operation, dict)
                            else None
                        ),
                    }
                )

    documented = {(entry["registry_path"], entry["method"]) for entry in matched}
    registry_only = sorted(
        {
            (entry["path"], method)
            for entry in endpoints
            if entry["path"].startswith("/api/v1")
            for method in entry["methods"]
            if (entry["path"], method) not in documented
        }
    )
    return matched, documented_not_in_registry, registry_only


def enrich_endpoints(endpoints, operations):
    enriched = []
    documented_pairs = set(operations)
    registry_only = []

    for entry in endpoints:
        row = copy.deepcopy(entry)
        per_method = {}
        for method in entry["methods"]:
            key = (entry["path"], method)
            if key in operations:
                per_method[method] = operations[key]
            else:
                registry_only.append(
                    {
                        "path": entry["path"],
                        "method": method,
                        "reason": registry_only_reason(entry["path"]),
                    }
                )
        if per_method:
            row["documentation_source"] = "native-openapi"
            row["native_operations"] = per_method
        else:
            row["documentation_source"] = "runtime-echo-registry"
        enriched.append(row)

    # Preserve the caller's ordering determinism even if the input was not sorted.
    enriched.sort(key=lambda item: (item["path"], item["methods"]))
    registry_only.sort(key=lambda item: (item["path"], item["method"]))
    return enriched, registry_only, documented_pairs


def write_json(path, value):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", required=True, help="raw runtime registry JSON")
    parser.add_argument("--openapi", required=True, help="live Huma OpenAPI JSON")
    parser.add_argument("--swagger", required=True, help="live static Swagger v1 JSON")
    parser.add_argument("--endpoints-output", required=True, help="enriched raw endpoint document")
    parser.add_argument("--coverage-output", required=True, help="native coverage report")
    parser.add_argument("--website", default="vikunja")
    args = parser.parse_args()

    with open(args.registry, "r", encoding="utf-8") as handle:
        registry_document = json.load(handle)
    with open(args.openapi, "r", encoding="utf-8") as handle:
        openapi_document = json.load(handle)
    with open(args.swagger, "r", encoding="utf-8") as handle:
        swagger_document = json.load(handle)

    endpoints = load_registry(registry_document)
    index = build_index(endpoints)

    operations, missing, ambiguous = reconcile_openapi(index, openapi_document, args.website)
    (
        swagger_matched,
        swagger_documented_not_in_registry,
        swagger_registry_only,
    ) = reconcile_swagger(index, swagger_document, endpoints)
    enriched, registry_only, documented_pairs = enrich_endpoints(endpoints, operations)

    registry_operations = sum(len(entry["methods"]) for entry in endpoints)

    enriched_document = {
        "version": 1,
        "created": utc_now(),
        "website": args.website,
        "source": "runtime Echo registry enriched with live Huma OpenAPI operations",
        "endpoints": enriched,
    }
    write_json(args.endpoints_output, enriched_document)

    valid = not missing and not ambiguous
    coverage = {
        "version": 1,
        "created": utc_now(),
        "website": args.website,
        "sources": {
            "registry": "runtime Echo Router().Routes() (routes.native.json)",
            "openapi": "live GET /api/v2/openapi.json (openapi.native.json)",
            "swagger": "live static GET /api/v1/docs.json (swagger.native.json); cross-check only",
        },
        "counts": {
            "registry_paths": len(endpoints),
            "registry_operations": registry_operations,
            "openapi_operations": len(documented_pairs) + len(missing) + len(ambiguous),
            "openapi_matched_operations": len(documented_pairs),
            "swagger_operations": len(swagger_matched) + len(swagger_documented_not_in_registry),
            "swagger_matched_operations": len(swagger_matched),
        },
        "openapi": {
            "missing_in_registry": missing,
            "ambiguous_in_registry": ambiguous,
            "registry_only_operations": registry_only,
        },
        "swagger": {
            "documented_not_in_registry": swagger_documented_not_in_registry,
            "registry_only_operations": [
                {"path": path, "method": method}
                for path, method in swagger_registry_only
            ],
            "note": (
                "The static v1 Swagger document is known to lag the runtime and is "
                "not used as the endpoint fact source; the runtime Echo registry wins."
            ),
        },
        "valid": valid,
    }

    write_json(args.coverage_output, coverage)

    print(
        "reconcile-swagger: registry=%d paths/%d operations, openapi=%d matched, "
        "swagger=%d matched, registry-only=%d, missing=%d, ambiguous=%d"
        % (
            len(endpoints),
            registry_operations,
            len(documented_pairs),
            len(swagger_matched),
            len(registry_only),
            len(missing),
            len(ambiguous),
        ),
        file=sys.stderr,
    )
    for record in missing:
        print(
            "reconcile-swagger: OpenAPI operation missing from registry: "
            "%s %s (%s)" % (record["method"], record["path"], record["operation_id"]),
            file=sys.stderr,
        )
    for record in ambiguous:
        print(
            "reconcile-swagger: ambiguous OpenAPI/registry match: "
            "%s %s (%s)" % (record["method"], record["path"], record["operation_id"]),
            file=sys.stderr,
        )

    if not valid:
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:  # noqa: BLE001 - CLI boundary
        print("reconcile-swagger: %s" % error, file=sys.stderr)
        sys.exit(1)
