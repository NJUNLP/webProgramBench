#!/usr/bin/env python3
"""Validate a staged InvoiceShelf export bundle before it replaces /exports.

Run from export.sh as:

    python3 validate-export.py STAGE EXCLUSIONS WEBSITE_ID INPUT_DIR

The check runs with the interpreter's standard library only (no Laravel boot),
so it cannot be influenced by application state. It verifies:

  * the raw inventory is exactly the native ``route:list --json`` output
    transformed to the WCS path/methods contract;
  * the second source (Route::getRoutes()) agrees with the native inventory;
  * endpoints.json is exactly the shared filter applied to the raw inventory,
    and every exclusion rule matched a route and removed a method;
  * the PostgreSQL catalog document has the expected site tables, columns,
    keys and indexes;
  * the three initial-state files are byte-identical to the adapter input and
    internally consistent with each other.

Diagnostics are written to STAGE/diagnostics; nothing is printed to stdout.
"""

from __future__ import annotations

import fnmatch
import json
import sys
from collections import Counter
from pathlib import Path

STAGE = Path(sys.argv[1])
EXCLUSIONS = Path(sys.argv[2])
WEBSITE_ID = sys.argv[3]
INPUT_DIR = Path(sys.argv[4])

INITIAL_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)


def fail(message: str) -> "NoReturn":  # type: ignore[name-defined]
    print(f"[wcs-export] validation error: {message}", file=sys.stderr)
    raise SystemExit(1)


def read_json(path: Path, label: str):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        fail(f"{label} is missing ({path})")
    except json.JSONDecodeError as error:
        fail(f"{label} is not valid JSON: {error}")


def contract_entry(uri: str, method: str) -> tuple[str, list[str]]:
    return "/" + uri.lstrip("/"), [
        verb.strip().upper() for verb in method.split("|")
    ]


def pairs(document) -> Counter:
    return Counter(
        (entry["path"], tuple(sorted(entry["methods"])))
        for entry in document["endpoints"]
    )


def named_pairs(document) -> Counter:
    return Counter(
        (entry["path"], tuple(sorted(entry["methods"])), entry.get("name") or "")
        for entry in document["endpoints"]
    )


# ---------------------------------------------------------------- endpoints
raw = read_json(STAGE / "endpoints.raw.json", "endpoints.raw.json")
filtered = read_json(STAGE / "endpoints.json", "endpoints.json")
rules = read_json(EXCLUSIONS, "endpoint-exclusions.json")
crosscheck = read_json(STAGE / "routes.crosscheck.json", "routes.crosscheck.json")
native = read_json(STAGE / "routes.native.json", "routes.native.json")

for label, document in (
    ("endpoints.raw.json", raw),
    ("endpoints.json", filtered),
    ("routes.crosscheck.json", crosscheck),
):
    if document.get("version") != 1:
        fail(f"{label} version is not 1")
    if document.get("website") != WEBSITE_ID:
        fail(
            f"{label} website is {document.get('website')!r}, "
            f"expected {WEBSITE_ID!r}"
        )
    if not isinstance(document.get("endpoints"), list):
        fail(f"{label} has no endpoints array")
    if not document["endpoints"]:
        fail(f"{label} has no endpoints")

if not isinstance(native, list) or not native:
    fail("routes.native.json is not a non-empty JSON array")
if not isinstance(rules, list):
    fail("endpoint-exclusions.json is not an array")

# The raw inventory must be a faithful transformation of the native command.
native_pairs = Counter(
    (path, tuple(sorted(methods)))
    for path, methods in (contract_entry(route["uri"], route["method"]) for route in native)
)
if pairs(raw) != native_pairs:
    missing = (native_pairs - pairs(raw)).most_common(5)
    extra = (pairs(raw) - native_pairs).most_common(5)
    fail(f"raw inventory differs from route:list (missing {missing}, extra {extra})")

for entry in raw["endpoints"]:
    if not entry["path"].startswith("/"):
        fail(f"raw endpoint path does not start with /: {entry['path']!r}")
    if not entry["methods"]:
        fail(f"raw endpoint {entry['path']} has no methods")
    original = entry.get("native_route") or {}
    if "uri" not in original or "method" not in original:
        fail(f"raw endpoint {entry['path']} lost its native route record")

# Every official record must appear verbatim, including fields the WCS
# contract does not use (domain, action, middleware, closure path, ...).
native_records = Counter(
    json.dumps(route, sort_keys=True, ensure_ascii=False) for route in native
)
raw_records = Counter(
    json.dumps(entry["native_route"], sort_keys=True, ensure_ascii=False)
    for entry in raw["endpoints"]
)
if raw_records != native_records:
    fail("endpoints.raw.json did not preserve the native route records verbatim")

# The second framework source must describe the same routes.
if named_pairs(crosscheck) != named_pairs(raw):
    missing = (named_pairs(raw) - named_pairs(crosscheck)).most_common(5)
    extra = (named_pairs(crosscheck) - named_pairs(raw)).most_common(5)
    fail(
        "Route::getRoutes() disagrees with route:list "
        f"(missing {missing}, extra {extra})"
    )

# Replay the shared filter semantics and require an exact match.
simulated = []
per_rule = []
for rule in rules:
    per_rule.append({"path": rule["path"], "matched_routes": 0, "removed_methods": 0})

for entry in raw["endpoints"]:
    row = dict(entry)
    methods = list(row["methods"])
    for index, rule in enumerate(rules):
        if not fnmatch.fnmatchcase(row["path"], rule["path"]):
            continue
        per_rule[index]["matched_routes"] += 1
        removed = {
            method.upper()
            for method in rule.get("methods", methods)
        }
        kept = [method for method in methods if method.upper() not in removed]
        per_rule[index]["removed_methods"] += len(methods) - len(kept)
        methods = kept
    if methods:
        row["methods"] = methods
        simulated.append(row)

if simulated != filtered["endpoints"]:
    fail(
        "endpoints.json is not the shared filter applied to endpoints.raw.json"
    )

unmatched = [
    rule
    for rule in per_rule
    if rule["matched_routes"] < 1 or rule["removed_methods"] < 1
]
if unmatched:
    fail(f"exclusion rules did not match/remove anything: {unmatched}")

filtered_pairs = pairs(filtered)
duplicates = [
    pair for pair, count in filtered_pairs.items() if count > 1
]
if duplicates:
    fail(f"endpoints.json repeats path/method pairs: {duplicates[:5]}")
if any(not entry["methods"] for entry in filtered["endpoints"]):
    fail("endpoints.json contains an entry without methods")
if any(not entry["path"].startswith("/") for entry in filtered["endpoints"]):
    fail("endpoints.json contains a path without a leading slash")

# Business routes that must survive the exclusions.
required = [
    ("POST", "/api/v1/auth/login"),
    ("GET", "/api/v1/bootstrap"),
    ("POST", "/api/v1/customers"),
    ("POST", "/api/v1/items"),
    ("POST", "/api/v1/estimates"),
    ("POST", "/api/v1/estimates/{estimate}/convert-to-invoice"),
    ("POST", "/api/v1/invoices"),
    ("POST", "/api/v1/invoices/{invoice}/send"),
    ("POST", "/api/v1/payments"),
    ("POST", "/api/v1/expenses"),
    ("GET", "/api/v1/{company:slug}/customer/bootstrap"),
    ("GET", "/api/v1/currencies"),
    ("GET", "/api/v1/currencies/{currency}/exchange-rate"),
]
surviving = {
    (entry["path"], method)
    for entry in filtered["endpoints"]
    for method in entry["methods"]
}
for method, path in required:
    if (path, method) not in surviving:
        fail(f"required endpoint {method} {path} is missing")

# ------------------------------------------------------------------- schema
schema = read_json(STAGE / "schema.json", "schema.json")
if schema.get("version") != 1:
    fail("schema.json version is not 1")
if schema.get("website") != WEBSITE_ID:
    fail(f"schema.json website is {schema.get('website')!r}")
if (schema.get("database") or {}).get("engine") != "postgresql":
    fail("schema.json database engine is not postgresql")

tables = {table["name"]: table for table in schema.get("tables", [])}
required_tables = {
    "users",
    "companies",
    "user_company",
    "company_settings",
    "settings",
    "roles",
    "abilities",
    "assigned_roles",
    "customers",
    "items",
    "units",
    "invoices",
    "invoice_items",
    "estimates",
    "estimate_items",
    "payments",
    "payment_allocations",
    "expenses",
    "expense_categories",
    "currencies",
    "countries",
    "recurring_invoices",
}
missing_tables = sorted(required_tables - set(tables))
if missing_tables:
    fail(f"schema.json is missing tables: {missing_tables}")

required_columns = {
    "users": {"id", "name", "email", "password", "role"},
    "companies": {"id", "name", "slug", "owner_id"},
    "invoices": {
        "id",
        "invoice_number",
        "status",
        "paid_status",
        "total",
        "due_amount",
        "customer_id",
        "company_id",
    },
    "payments": {"id", "payment_number", "amount", "company_id", "customer_id"},
    "payment_allocations": {"id", "payment_id", "invoice_id", "amount"},
    "recurring_invoices": {
        "id",
        "starts_at",
        "frequency",
        "next_invoice_at",
        "status",
        "customer_id",
        "company_id",
    },
    "customers": {"id", "name", "email", "password", "enable_portal", "company_id"},
    "company_settings": {"id", "option", "value", "company_id"},
}
for table, columns in required_columns.items():
    present = {column["name"] for column in tables[table]["columns"]}
    missing = sorted(columns - present)
    if missing:
        fail(f"table {table} is missing columns: {missing}")

for table in ("users", "companies", "invoices", "customers", "payments"):
    if "id" not in (tables[table].get("primary_key") or []):
        fail(f"table {table} has no primary key on id")

foreign_keys = {
    (table, column, reference)
    for table, document in tables.items()
    for key in document.get("foreign_keys", [])
    for column in key.get("columns", [])
    for reference in [key.get("references_table")]
}
for table, column, reference in (
    ("invoices", "customer_id", "customers"),
    ("invoices", "company_id", "companies"),
    ("user_company", "user_id", "users"),
    ("user_company", "company_id", "companies"),
    ("company_settings", "company_id", "companies"),
):
    if (table, column, reference) not in foreign_keys:
        fail(
            f"table {table} has no foreign key {column} -> {reference}"
        )

user_indexes = tables["users"].get("indexes", [])
if not any(
    index.get("unique") and "email" in (index.get("columns") or [])
    for index in user_indexes
):
    fail("users.email has no unique index")

allocation_indexes = tables["payment_allocations"].get("indexes", [])
if not any(
    index.get("unique")
    and set(index.get("columns") or []) == {"payment_id", "invoice_id"}
    for index in allocation_indexes
):
    fail("payment_allocations has no unique (payment_id, invoice_id) index")

# -------------------------------------------------------------- initial state
for name in INITIAL_FILES:
    staged_bytes = (STAGE / name).read_bytes()
    original_bytes = (INPUT_DIR / name).read_bytes()
    if staged_bytes != original_bytes:
        fail(f"{name} is not byte-identical to {INPUT_DIR / name}")

initial_rsg = read_json(STAGE / "initial_rsg.json", "initial_rsg.json")
initial_variables = read_json(
    STAGE / "initial_variables.json", "initial_variables.json"
)
provided_values = read_json(
    STAGE / "provided_resource_values.json", "provided_resource_values.json"
)

nodes = {node.get("id"): node for node in initial_rsg["data"]["nodes"]}
for node_id in ("InitialAdminAccount", "InitialCompany"):
    if node_id not in nodes:
        fail(f"initial_rsg.json has no {node_id} node")
    if nodes[node_id].get("status") != "ACTIVE":
        fail(f"initial_rsg.json node {node_id} is not ACTIVE")

admin = nodes["InitialAdminAccount"]["attributes"]
if admin.get("external", {}).get("value") is not True:
    fail("InitialAdminAccount is not marked external")
if admin.get("permission", {}).get("value") != "super_admin":
    fail("InitialAdminAccount permission is not super_admin")

company = nodes["InitialCompany"]["attributes"]
for attribute in ("name", "slug", "currency"):
    value = company.get(attribute, {}).get("value")
    if not isinstance(value, str) or not value:
        fail(f"InitialCompany has no {attribute}")
if not initial_rsg["data"].get("edges") == []:
    fail("initial_rsg.json declares edges, but the installer creates none")

variables = initial_variables.get("variables") or []
bindings = initial_variables.get("bindings") or []
if len(variables) != 2:
    fail(f"expected exactly two initial variables, found {len(variables)}")
if initial_variables.get("analyzed_efg_nodes") != []:
    fail("initial_variables.json analyzed_efg_nodes is not empty")

import re  # noqa: E402  (kept next to its only use for readability)

for variable in variables:
    name = variable.get("name")
    if variable.get("resource") != "InitialAdminAccount":
        fail(f"variable {name} is not bound to InitialAdminAccount")
    if not variable.get("description"):
        fail(f"variable {name} has no description")
    pattern = re.compile(variable["regex"])
    if not pattern.fullmatch(variable["example"]):
        fail(f"example for {name} does not match its regex")
    binding = next(
        (
            candidate
            for candidate in bindings
            if candidate.get("resource") == variable["resource"]
            and candidate.get("variable") == name
        ),
        None,
    )
    if binding is None:
        fail(f"variable {name} has no supplied binding")
    if binding.get("efg_node") is not None:
        fail(f"binding for {name} is not efg_node=null")
    if binding.get("binding_type") != "supplied" or binding.get("source") != "human_provided":
        fail(f"binding for {name} is not supplied/human_provided")

if {variable["name"] for variable in variables} != {
    "INITIAL_ADMIN_EMAIL",
    "INITIAL_ADMIN_PASSWORD",
}:
    fail("initial variable names do not match the installer contract")

values = (provided_values.get("resources") or {}).get("InitialAdminAccount") or {}
for variable in variables:
    value = values.get(variable["name"])
    if not isinstance(value, str) or value == "":
        fail(f"provided values are missing {variable['name']}")
    if not re.fullmatch(variable["regex"], value):
        fail(f"provided value for {variable['name']} does not match its regex")
    if value != variable["example"]:
        fail(f"provided value for {variable['name']} does not equal its example")

# --------------------------------------------------------------- diagnostics
diagnostics = STAGE / "diagnostics"
diagnostics.mkdir(exist_ok=True)

(diagnostics / "endpoint-filter-report.json").write_text(
    json.dumps(
        {
            "version": 1,
            "website": WEBSITE_ID,
            "rules": per_rule,
        },
        indent=2,
        ensure_ascii=False,
    )
    + "\n",
    encoding="utf-8",
)

openapi = Path("/var/www/html/public/openapi.json")
if openapi.is_file():
    try:
        legacy = json.loads(openapi.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        legacy = {}
    legacy_paths = legacy.get("paths") or {}
    native_paths = {entry["path"] for entry in raw["endpoints"]}
    note = {
        "version": 1,
        "source": "public/openapi.json",
        "status": "stale",
        "documented_version": (legacy.get("info") or {}).get("version"),
        "paths": len(legacy_paths),
        "paths_absent_from_native_inventory": sorted(
            set(legacy_paths) - native_paths
        )[:50],
        "note": (
            "public/openapi.json ships with the source tree and documents an "
            "older (alpha.9) API surface; it is audit context only and never "
            "defines the exported endpoint list."
        ),
    }
    (diagnostics / "openapi-legacy.json").write_text(
        json.dumps(note, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

print(
    "[wcs-export] validated "
    f"{sum(len(entry['methods']) for entry in filtered['endpoints'])} endpoint "
    f"methods across {len(filtered['endpoints'])} filtered entries "
    f"({len(filtered_pairs)} distinct path/method pairs, "
    f"{len(rules)} exclusion rules), "
    f"{len(tables)} tables and {len(variables)} initial variables",
    file=sys.stderr,
)
