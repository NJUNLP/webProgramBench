#!/usr/bin/env python3
"""Export the ODD Platform API inventory from its own live OpenAPI documents.

ODD Platform publishes the API contract through springdoc, which scans the Spring
WebFlux handler mappings of the running application. Two grouped documents are
served (``platform-api`` for ``/api/**`` and ``ingestion-api`` for
``/ingestion/**``); together they are the framework's native route registry and
carry the upstream operation metadata (operationId, tags, parameters, request
body). The documents are fetched from the running process after signing in
through the native form login, so the inventory describes what this deployment
actually maps.

The static contract shipped by upstream (``odd-platform-specification/openapi.yaml``)
is read as an independent second source; every operation it declares must appear
in the live document, otherwise the export fails instead of shipping a partial
inventory. Operations whose feature is deliberately not configured (Slack data
collaboration) are declared as ``static_absent`` in endpoint-exclusions.json and
reported separately, because they have no live route for the filter to remove.

Outputs (all written into STAGE):
  openapi.swagger-config.native.json   springdoc group discovery document
  openapi.<group>.native.json          the untouched grouped documents
  endpoints.raw.json                   merged, unfiltered inventory
  endpoints.json                       inventory after endpoint-exclusions.json
  endpoint-filter-report.json          per-rule match and removal counts
  native-coverage.json                 static-contract vs live-document comparison

Only informational messages go to stderr. This script writes no stdout, so the
caller can safely keep JSON artifacts free of logs.
"""

from __future__ import annotations

import datetime
import fnmatch
import json
import os
import pathlib
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import http.cookiejar

WEBSITE_ID = "odd-platform"
HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
GROUPS = ("platform-api", "ingestion-api")
# The application deliberately swaps the springdoc defaults: api-docs.path is
# /api/v3/swagger-ui.html (the JSON documents and their group discovery document live under
# that prefix) and swagger-ui.path is /api/v3/api-docs (the UI itself). springdoc serves
# swagger-config below the api-docs path, i.e. /api/v3/swagger-ui.html/swagger-config.
SWAGGER_CONFIG = "/api/v3/swagger-ui.html/swagger-config"
API_DOCS_ROOT = "/api/v3/swagger-ui.html"
FILTER_TOOL = os.environ.get("WCS_FILTER_TOOL", "/opt/wcs/tools/filter.py")


def log(message: str) -> None:
    print(f"[wcs-export] {message}", file=sys.stderr)


def fail(message: str) -> None:
    log(f"ERROR: {message}")
    raise SystemExit(2)


def canonical(path: str) -> str:
    """Collapse native path parameters so two spellings of one route compare equal."""
    return re.sub(r"\{[^/{}]+\}|:[A-Za-z_][A-Za-z_0-9]*", "{}", path)


class Client:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )

    def url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return self.base_url + "/" + path.lstrip("/")

    def request(self, path: str, data: bytes | None = None, headers: dict | None = None):
        request = urllib.request.Request(self.url(path), data=data, headers=headers or {})
        try:
            with self.opener.open(request, timeout=120) as response:
                return response.status, response.headers.get_content_type(), response.read()
        except urllib.error.HTTPError as error:
            return error.code, (error.headers.get_content_type() if error.headers else ""), error.read()
        except urllib.error.URLError as error:
            fail(f"cannot reach {self.url(path)}: {error.reason}")

    def login(self, username: str, password: str) -> None:
        body = urllib.parse.urlencode({"username": username, "password": password}).encode()
        status, _, _ = self.request(
            "/login",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if status not in (200, 302):
            fail(f"native form login failed for user {username!r} (HTTP {status})")
        # The authenticated identity is the real proof: an unauthenticated request
        # is redirected to the sign-in page and never answers with JSON.
        self.verify_identity(username)

    def verify_identity(self, username: str) -> None:
        status, content_type, payload = self.request("/api/identity/whoami")
        if status != 200 or "json" not in content_type:
            fail(f"/api/identity/whoami did not answer with JSON after login (HTTP {status})")
        try:
            identity = json.loads(payload)["identity"]
        except (ValueError, KeyError) as error:
            fail(f"unexpected /api/identity/whoami payload: {error}")
        if identity.get("username") != username:
            fail(
                "signed-in identity is "
                f"{identity.get('username')!r}, expected {username!r}; refuse to export another account's view"
            )
        log(f"authenticated as {username} with permissions {identity.get('permissions')}")


def read_credentials(path: pathlib.Path) -> tuple[str, str]:
    try:
        resources = json.loads(path.read_text(encoding="utf-8"))["resources"]
        account = resources["InitialAdministratorAccount"]
        username = str(account["INITIAL_ADMIN_USERNAME"])
        password = str(account["INITIAL_ADMIN_PASSWORD"])
    except (OSError, ValueError, KeyError, TypeError) as error:
        fail(f"cannot read administrator credentials from {path}: {error}")
    if not username or not password:
        fail(f"administrator credentials in {path} are empty")
    return username, password


def discover_groups(client: Client, stage: pathlib.Path) -> dict[str, str]:
    """Ask springdoc which documents it serves; fall back to the configured groups."""
    status, _, payload = client.request(SWAGGER_CONFIG)
    if status == 200:
        try:
            config = json.loads(payload)
        except ValueError as error:
            fail(f"swagger-config is not JSON: {error}")
        (stage / "openapi.swagger-config.native.json").write_bytes(payload)
        urls = {
            entry.get("name"): entry.get("url")
            for entry in config.get("urls", [])
            if isinstance(entry, dict) and entry.get("name") and entry.get("url")
        }
        missing = [group for group in GROUPS if group not in urls]
        if not missing:
            return {group: urls[group] for group in GROUPS}
        log(f"swagger-config does not list {missing}; trying the configured document paths")
    else:
        log(f"swagger-config returned HTTP {status}; trying the configured document paths")
    return {group: f"{API_DOCS_ROOT}/{group}" for group in GROUPS}


def fetch_documents(client: Client, stage: pathlib.Path, groups: dict[str, str]) -> dict[str, dict]:
    documents = {}
    for group, path in groups.items():
        status, content_type, payload = client.request(path)
        if status != 200 or "json" not in content_type:
            fail(f"OpenAPI document {group!r} is unavailable (HTTP {status} from {path})")
        try:
            document = json.loads(payload)
        except ValueError as error:
            fail(f"OpenAPI document {group!r} is not JSON: {error}")
        if not document.get("paths"):
            fail(f"OpenAPI document {group!r} contains no paths")
        (stage / f"openapi.{group}.native.json").write_bytes(payload)
        documents[group] = document
        log(f"{group}: OpenAPI {document.get('openapi')} with {len(document['paths'])} paths")
    return documents


def merged_inventory(documents: dict[str, dict]) -> list[dict]:
    """Merge the grouped documents into one native path/method inventory."""
    inventory: dict[str, dict] = {}
    for group, document in documents.items():
        for path, item in document["paths"].items():
            methods = [key for key in item if key in HTTP_METHODS]
            if not methods:
                continue
            entry = inventory.setdefault(
                path,
                {
                    "path": path,
                    "methods": [],
                    "groups": [],
                    "operations": {},
                    "native_path_item": {
                        key: value for key, value in item.items() if key not in HTTP_METHODS
                    },
                },
            )
            if group not in entry["groups"]:
                entry["groups"].append(group)
            for method in methods:
                operation = item[method]
                upper = method.upper()
                if upper in entry["operations"]:
                    fail(f"ambiguous operation: {upper} {path} is documented by more than one group")
                entry["methods"].append(upper)
                entry["operations"][upper] = {
                    "operation_id": operation.get("operationId"),
                    "summary": operation.get("summary"),
                    "description": operation.get("description"),
                    "deprecated": bool(operation.get("deprecated")),
                    "tags": operation.get("tags", []),
                    "parameters": [
                        {"name": parameter.get("name"), "in": parameter.get("in")}
                        for parameter in operation.get("parameters", [])
                        if isinstance(parameter, dict)
                    ],
                    "request_body": "requestBody" in operation,
                    "responses": sorted(operation.get("responses", {})),
                    "native_operation": operation,
                }
    for entry in inventory.values():
        entry["methods"].sort()
        entry["groups"].sort()
    return [inventory[path] for path in sorted(inventory)]


def filter_inventory(raw: dict, exclusions: pathlib.Path, stage: pathlib.Path) -> dict:
    """Apply the shared fnmatch filter so every site uses the same semantics."""
    completed = subprocess.run(
        [sys.executable, FILTER_TOOL, str(exclusions)],
        input=json.dumps(raw).encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0:
        fail(f"endpoint filter failed: {completed.stderr.decode(errors='replace')}")
    filtered = json.loads(completed.stdout)
    # The shared filter only rewrites "methods"; keep the per-method native
    # operations in step with it so a partially excluded path does not advertise
    # the operations the rules removed.
    for entry in filtered["endpoints"]:
        entry["operations"] = {
            method: operation
            for method, operation in entry.get("operations", {}).items()
            if method in entry["methods"]
        }
    (stage / "endpoints.json").write_text(json.dumps(filtered, indent=2) + "\n", encoding="utf-8")

    rules = json.loads(exclusions.read_text(encoding="utf-8"))
    report = []
    for rule in rules:
        matched = 0
        removed = []
        for entry in raw["endpoints"]:
            if not fnmatch.fnmatchcase(entry["path"], rule["path"]):
                continue
            matched += 1
            targets = {method.upper() for method in rule.get("methods", entry["methods"])}
            for method in entry["methods"]:
                if method.upper() in targets:
                    removed.append(f"{method} {entry['path']}")
        report.append(
            {
                "path": rule["path"],
                "methods": [method.upper() for method in rule.get("methods", [])],
                "reason": rule.get("reason", ""),
                "matched_routes": matched,
                "removed_methods": len(removed),
                "removed": removed,
            }
        )
    (stage / "endpoint-filter-report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    return filtered


def static_contract_operations(spec_path: pathlib.Path) -> dict[str, dict]:
    try:
        import yaml  # noqa: PLC0415 - optional at import time, required for the check
    except ImportError:
        fail("PyYAML is required to read the static contract; install python3-yaml in the image")
    try:
        document = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        fail(f"cannot read the static OpenAPI contract at {spec_path}: {error}")
    operations = {}
    for path, item in (document.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        for method, operation in item.items():
            if method not in HTTP_METHODS or not isinstance(operation, dict):
                continue
            operations[f"{method.upper()} {path}"] = {
                "path": path,
                "method": method.upper(),
                "operation_id": operation.get("operationId"),
            }
    if not operations:
        fail(f"the static OpenAPI contract at {spec_path} declares no operations")
    return operations


def compare_with_static(
    raw: dict, spec_path: pathlib.Path, stage: pathlib.Path, exclusions: pathlib.Path
) -> None:
    static = static_contract_operations(spec_path)
    rules = json.loads(exclusions.read_text(encoding="utf-8"))
    # Rules marked static_absent describe features that are deliberately not configured
    # (for example Slack data collaboration). Their operations are still declared by the
    # upstream contract but must not appear in the live document; the live filter has no
    # route to remove, so the completeness check has to account for them explicitly.
    absent_rules = [rule for rule in rules if rule.get("static_absent")]

    def is_expected_absent(path: str, method: str) -> bool:
        return any(
            fnmatch.fnmatchcase(path, rule["path"])
            and method.upper()
            in {item.upper() for item in rule.get("methods", [])}
            for rule in absent_rules
        )

    live_by_operation = {}
    live_canonical = set()
    for entry in raw["endpoints"]:
        for method, operation in entry["operations"].items():
            live_canonical.add((canonical(entry["path"]), method))
            operation_id = operation.get("operation_id")
            if operation_id:
                live_by_operation[operation_id] = (entry["path"], method)

    static_ids = {
        operation["operation_id"] for operation in static.values() if operation.get("operation_id")
    }
    # An operation is present when either its documented identity or its native
    # path/method pair appears in the live document; a generator that omits one
    # of the two must not hide a missing route.
    missing = []
    expected_absent = []
    matched_by_operation_id = 0
    matched_by_path = 0
    for key, operation in static.items():
        operation_id = operation.get("operation_id")
        if operation_id and operation_id in live_by_operation:
            matched_by_operation_id += 1
            continue
        if (canonical(operation["path"]), operation["method"]) in live_canonical:
            matched_by_path += 1
            continue
        if is_expected_absent(operation["path"], operation["method"]):
            expected_absent.append(f"{operation['method']} {operation['path']}")
            continue
        missing.append(operation_id or key)

    path_mismatches = []
    for key, operation in static.items():
        operation_id = operation.get("operation_id")
        if not operation_id or operation_id not in live_by_operation:
            continue
        live_path, live_method = live_by_operation[operation_id]
        if live_method != operation["method"] or canonical(live_path) != canonical(operation["path"]):
            path_mismatches.append(
                {
                    "operation_id": operation_id,
                    "static": f"{operation['method']} {operation['path']}",
                    "live": f"{live_method} {live_path}",
                }
            )

    platform_live_ids = set()
    for entry in raw["endpoints"]:
        if entry["path"].startswith("/api/"):
            for operation in entry["operations"].values():
                if operation.get("operation_id"):
                    platform_live_ids.add(operation["operation_id"])
    undocumented = sorted(platform_live_ids - static_ids)

    live_count = sum(
        1
        for entry in raw["endpoints"]
        for _ in entry["operations"]
        if entry["path"].startswith("/api/")
    )
    ingestion_count = sum(
        1
        for entry in raw["endpoints"]
        for _ in entry["operations"]
        if entry["path"].startswith("/ingestion/")
    )
    report = {
        "static_contract": str(spec_path),
        "static_operations": len(static),
        "live_platform_operations": live_count,
        "live_ingestion_operations": ingestion_count,
        "matched_by_operation_id": matched_by_operation_id,
        "matched_by_path": matched_by_path,
        "missing_from_live": missing,
        "expected_absent_by_feature": expected_absent,
        "path_mismatches": path_mismatches,
        "not_in_static_contract": undocumented,
    }
    (stage / "native-coverage.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if missing:
        fail(
            "the live documents are missing operations declared by the static contract: "
            f"{missing[:10]}"
        )
    if path_mismatches:
        log(f"warning: {len(path_mismatches)} documented operations moved path; see native-coverage.json")
    if undocumented:
        log(f"warning: {len(undocumented)} documented platform operations are absent from the static contract")


def main(argv: list[str]) -> None:
    if len(argv) != 6:
        fail("usage: export-endpoints.py STAGE EXCLUSIONS STATIC_SPEC CREDENTIALS_FILE BASE_URL")
    stage = pathlib.Path(argv[1])
    exclusions = pathlib.Path(argv[2])
    spec_path = pathlib.Path(argv[3])
    credentials_path = pathlib.Path(argv[4])
    base_url = argv[5]

    clients = Client(base_url)
    username, password = read_credentials(credentials_path)
    clients.login(username, password)

    documents = fetch_documents(clients, stage, discover_groups(clients, stage))
    endpoints = merged_inventory(documents)

    raw = {
        "version": 1,
        "created": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "website": WEBSITE_ID,
        "source": "Spring WebFlux live springdoc grouped OpenAPI documents",
        "base_url": base_url,
        "openapi_versions": {
            group: document.get("openapi") for group, document in documents.items()
        },
        "groups": list(documents),
        "endpoints": endpoints,
    }
    (stage / "endpoints.raw.json").write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
    log(f"merged {sum(len(entry['methods']) for entry in endpoints)} documented operations")

    compare_with_static(raw, spec_path, stage, exclusions)
    filtered = filter_inventory(raw, exclusions, stage)
    log(
        f"exported {sum(len(entry['methods']) for entry in endpoints)} raw methods, "
        f"{sum(len(entry['methods']) for entry in filtered['endpoints'])} after exclusions"
    )


if __name__ == "__main__":
    main(sys.argv)
