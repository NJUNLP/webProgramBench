"""InvoiceShelf acceptance checks executed inside the Ground container.

Modes
-----
network    DNS, HTTP entry and a real PostgreSQL 16 connection.
business   Native session login, initial-state facts, second company and
           cross-tenant isolation, invitation and direct member creation,
           role allow/deny differences, customer -> item -> estimate ->
           invoice -> payment, expense receipt upload/download, report and
           invoice PDFs, customer portal (including portal revocation),
           invoice/estimate/invitation/password-reset Mailu round trips and
           the s6 scheduler generating a due recurring invoice.
persistent stop/up must keep the marker records, receipt bytes, roles and the
           still-valid browser session; the owner profile change survives.
fresh      after ``website`` down -v: markers gone, the seeded super
           administrator/company/roles/reference data are back and login works.
schema     schema.json is compared table by table with the live PostgreSQL
           catalogs (columns, primary keys, foreign keys, indexes).
serena     both target languages through real MCP ``find_symbol``; the
           returned bodies exist in Ground /source; ``tools/list`` excludes
           the three disabled tools.
browser    Real Chromium via CDP: form login, authenticated navigation,
           removed entry points, direct URLs landing on the 404 view, retained
           settings pages, the containerized updater message, and Network
           evidence that excluded APIs are never requested.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import time
from email import message_from_bytes
from email.header import decode_header, make_header
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import httpx
from website_checks import BASE, EMAIL, PASSWORD, database, save, session

RESULTS = Path("/workspace/results")


def execute_sql(sql, args=()):
    """Run a fixture statement that returns no rows (database() is SELECT-only)."""
    import psycopg2

    with psycopg2.connect(
        host="database", port=5432, dbname="website", user="website", password="website"
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute(sql, args)

COMPANY_NAME = "Northwind Supply"
COMPANY_SLUG = "northwind-supply"
MARKER = "wcs-invoiceshelf-persistent"
CUSTOMER_EMAIL = "customer@mail.test"
CUSTOMER_PASSWORD = "customer-portal-password"
CUSTOMER_PASSWORD_NEW = "customer-portal-password-new"
MEMBER_EMAIL = "member@mail.test"
MEMBER_PASSWORD = "member-website-password"
READONLY_EMAIL = "readonly@mail.test"
READONLY_PASSWORD = "readonly-website-password"
READONLY_PASSWORD_NEW = "readonly-website-password-new"
INVOICE_NUMBER = "WCS-INV-1"
ESTIMATE_NUMBER = "WCS-EST-1"
PAYMENT_NUMBER = "WCS-PAY-1"
EXPENSE_NUMBER = "WCS-EXP-1"
RECEIPT_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAFgwJ/"
    "l20AAAAASUVORK5CYII="
)
TODAY = time.strftime("%Y-%m-%d")
YESTERDAY = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))

# API prefixes whose front-end entry points are out of scope.  They must never
# be requested by a page load in the browser mode.
EXCLUDED_API_PREFIXES = (
    "/api/v1/modules",
    "/api/v1/company-modules",
    "/api/v1/exchange-rate-providers",
    "/api/v1/super-admin/mcp",
    "/api/v1/mcp/",
    "/api/v1/check/update",
    "/api/v1/update/",
)


# --------------------------------------------------------------------- HTTP


def staff_client():
    client = session()
    client.headers.update(
        {
            "Accept": "application/json",
            "Origin": BASE,
            "Referer": BASE + "/login",
            "User-Agent": "WCS-InvoiceShelf-Acceptance",
        }
    )
    return client


def refresh_csrf(client):
    # A restored session plus the response's refreshed cookie can leave two
    # XSRF-TOKEN entries; read the newest one from the jar instead of asking
    # for a single value by name.
    tokens = [
        cookie.value
        for cookie in client.cookies.jar
        if cookie.name == "XSRF-TOKEN"
    ]
    if tokens:
        client.headers["X-XSRF-TOKEN"] = unquote(tokens[-1])


def call(client, method, path, *, expected=(200, 201, 204), **kwargs):
    refresh_csrf(client)
    response = client.request(method, BASE + path, **kwargs)
    assert response.status_code in expected, (
        method,
        path,
        response.status_code,
        response.text[:2000],
    )
    return response


def json_data(client, method, path, *, expected=(200, 201, 204), **kwargs):
    response = call(client, method, path, expected=expected, **kwargs)
    if not response.content:
        return None
    document = response.json()
    if isinstance(document, dict) and "data" in document:
        return document["data"]
    return document


def open_session(email=EMAIL, password=PASSWORD):
    client = staff_client()
    call(client, "GET", "/sanctum/csrf-cookie")
    response = call(
        client,
        "POST",
        "/login",
        json={"email": email, "password": password},
        headers={"Accept": "application/json"},
    )
    assert response.status_code in (200, 204), response.text[:1000]
    refresh_csrf(client)
    return client


def with_company(client, company_id):
    client.headers["company"] = str(company_id)
    return client


def token_client(email, password):
    """Bearer-token client: no Origin/Referer, therefore not stateful."""
    client = session()
    client.headers.update(
        {
            "Accept": "application/json",
            "User-Agent": "WCS-InvoiceShelf-Acceptance",
        }
    )
    token = json_data(
        client,
        "POST",
        "/api/v1/auth/login",
        json={"username": email, "password": password, "device_name": "wcs-acceptance"},
    )["token"]
    client.headers["Authorization"] = "Bearer " + token
    return client


def wait_http(path="/login", timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            response = session().get(BASE + path)
            if response.status_code == 200:
                return response
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise AssertionError(f"http://website.test{path} did not become ready")


def wait_database(timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            database("select 1")
            return
        except Exception:
            time.sleep(1)
    raise AssertionError("PostgreSQL did not become ready")


# --------------------------------------------------------------------- mail


def mailbox(email):
    response = session().get(
        f"http://mail.test/api/hacker/v1/mailboxes/{email}/messages?per_page=1024"
    )
    if response.status_code == 404:
        return []
    response.raise_for_status()
    return response.json().get("messages", [])


def mailbox_uids(email):
    return {str(message["uid"]) for message in mailbox(email)}


def message_detail(email, uid):
    response = session().get(
        f"http://mail.test/api/hacker/v1/mailboxes/{email}/messages/{uid}"
        "?include_raw=true&include_attachments=true"
    )
    response.raise_for_status()
    return response.json()


def parsed_message(detail):
    raw = detail.get("raw_base64")
    subject = detail.get("subject") or ""
    recipients = detail.get("to") or ""
    sender = detail.get("from") or ""
    if raw:
        try:
            parsed = message_from_bytes(base64.b64decode(raw))
            header = parsed.get("Subject")
            if header:
                subject = str(make_header(decode_header(header)))
            to_header = parsed.get_all("To", [])
            if to_header:
                recipients = ", ".join(to_header)
            from_header = parsed.get_all("From", [])
            if from_header:
                sender = ", ".join(from_header)
        except Exception:
            pass
    body = html.unescape(
        (detail.get("text") or "") + "\n" + (detail.get("html") or "")
    )
    if isinstance(recipients, (list, tuple)):
        recipients = ", ".join(str(item) for item in recipients)
    if isinstance(sender, (list, tuple)):
        sender = ", ".join(str(item) for item in sender)
    return {"subject": subject, "to": recipients, "from": sender, "body": body}


def links(text):
    return [
        value.rstrip(".,;")
        for value in re.findall(r'https?://website\.test/[^\s<>"\)\]]+', text)
    ]


def first_link(text, fragment):
    for value in links(text):
        if fragment in value:
            return value
    return None


def wait_new_mail(email, before, predicate, timeout=120):
    deadline = time.time() + timeout
    seen = set()
    while time.time() < deadline:
        for summary in mailbox(email):
            uid = str(summary["uid"])
            if uid in before or uid in seen:
                continue
            seen.add(uid)
            detail = message_detail(email, uid)
            parsed = parsed_message(detail)
            parsed["uid"] = uid
            if predicate(parsed, detail):
                return parsed, detail
        time.sleep(0.5)
    raise AssertionError(f"No new matching message arrived for {email}")


def contains_recipient(parsed, email):
    return email.lower() in (parsed.get("to") or "").lower()


def visit(url, expected=200):
    response = session().get(url)
    assert response.status_code == expected, (url, response.status_code)
    return response


# ------------------------------------------------------------------ network


def network():
    import socket

    for host in ("website.test", "mail.test", "serena.test", "database"):
        assert socket.gethostbyname(host), host
    version = database("select current_database(), current_user, version()")[0]
    assert version[0] == "website" and version[1] == "website", version
    assert "PostgreSQL 16" in version[2], version[2]
    login = wait_http("/login")
    assert "text/html" in login.headers.get("content-type", "")
    assert not login.headers.get("Strict-Transport-Security")
    up = session().get(BASE + "/up")
    assert up.status_code == 200, up.status_code
    # An API client asks for JSON: only then does the exception handler answer
    # 401 instead of redirecting a guest to the sign-in page.
    anonymous = session().get(
        BASE + "/api/v1/bootstrap", headers={"Accept": "application/json"}
    )
    assert anonymous.status_code == 401, anonymous.status_code
    root = session().get(BASE + "/")
    assert root.status_code == 200 and root.url.path == "/login", (root.status_code, root.url)
    save(
        "network",
        {
            "dns": ["website.test", "mail.test", "serena.test", "database"],
            "database": {"engine": "postgresql", "name": "website", "user": "website", "version": version[2].split(" ")[1]},
            "login_status": login.status_code,
            "up_status": up.status_code,
            "anonymous_api_status": anonymous.status_code,
            "root_redirects_to_login": True,
            "http_without_hsts": True,
        },
    )


# ----------------------------------------------------------------- business


def business():
    wait_http()
    wait_database()
    owner = open_session()
    companies = json_data(owner, "GET", "/api/v1/companies")
    company = next(item for item in companies if item["slug"] == COMPANY_SLUG)
    company_id = company["id"]
    with_company(owner, company_id)

    bootstrap = json_data(owner, "GET", "/api/v1/bootstrap")
    assert bootstrap["current_user"]["email"] == EMAIL
    assert bootstrap["current_company"]["slug"] == COMPANY_SLUG

    # Initial state: exactly the documented seed, no business data.
    seed = {
        "super_admins": database(
            "select count(*) from users where role = 'super admin'"
        )[0][0],
        "companies": database("select name, slug from companies"),
        "roles": sorted(
            row[0]
            for row in database(
                "select name from roles where scope = %s", (company_id,)
            )
        ),
        "payment_methods": database(
            "select count(*) from payment_methods where company_id = %s",
            (company_id,),
        )[0][0],
        "units": database(
            "select count(*) from units where company_id = %s", (company_id,)
        )[0][0],
        "company_settings": database(
            "select count(*) from company_settings where company_id = %s",
            (company_id,),
        )[0][0],
    }
    assert seed["super_admins"] == 1, seed
    assert seed["companies"] == [(COMPANY_NAME, COMPANY_SLUG)], seed
    assert set(seed["roles"]) >= {"owner", "preset:manager", "preset:read-only"}, seed
    assert seed["payment_methods"] == 4 and seed["units"] == 11, seed
    assert seed["company_settings"] >= 25, seed

    currencies = json_data(owner, "GET", "/api/v1/currencies")
    usd = next(item for item in currencies if item["code"] == "USD")
    countries = json_data(owner, "GET", "/api/v1/countries")
    country = next(
        (item for item in countries if item["code"] == "US"), countries[0]
    )

    # A real customer record with portal credentials.
    customer = json_data(
        owner,
        "POST",
        "/api/v1/customers",
        json={
            "name": f"WCS Persistent Customer {MARKER}",
            "email": CUSTOMER_EMAIL,
            "currency_id": usd["id"],
            "password": CUSTOMER_PASSWORD,
            "enable_portal": True,
            "billing": {"name": "WCS Billing", "country_id": country["id"]},
        },
    )
    customer_id = customer["id"]
    assert database(
        "select enable_portal, currency_id from customers where id = %s",
        (customer_id,),
    ) == [(True, usd["id"])]

    item = json_data(
        owner,
        "POST",
        "/api/v1/items",
        json={
            "name": f"WCS Persistent Item {MARKER}",
            "description": MARKER,
            "price": 10000,
            "currency_id": usd["id"],
        },
    )
    item_id = item["id"]

    # Estimate -> convert -> invoice -> manual payment allocation.
    estimate = json_data(
        owner,
        "POST",
        "/api/v1/estimates",
        json={
            "estimate_date": TODAY,
            "expiry_date": TODAY,
            "customer_id": customer_id,
            "estimate_number": ESTIMATE_NUMBER,
            "currency_id": usd["id"],
            "exchange_rate": 1,
            "discount": 0,
            "discount_val": 0,
            "sub_total": 20000,
            "total": 20000,
            "tax": 0,
            "template_name": "estimate1",
            "items": [
                {
                    "name": f"WCS Persistent Item {MARKER}",
                    "description": MARKER,
                    "quantity": 2,
                    "price": 10000,
                    # estimate_items.discount_type/tax are NOT NULL and
                    # DocumentItemService reads discount_val/tax from every
                    # line; omitting them makes the API answer 500.
                    "discount": 0,
                    "discount_val": 0,
                    "discount_type": "fixed",
                    "tax": 0,
                }
            ],
        },
    )
    estimate_id = estimate["id"]
    invoice = json_data(
        owner, "POST", f"/api/v1/estimates/{estimate_id}/convert-to-invoice"
    )
    invoice_id = invoice["id"]
    invoice_number = invoice["invoice_number"]
    assert invoice["status"] == "DRAFT" and invoice["total"] == 20000, invoice
    json_data(owner, "POST", f"/api/v1/invoices/{invoice_id}/status", json={"status": "SENT"})
    payment = json_data(
        owner,
        "POST",
        "/api/v1/payments",
        json={
            "payment_date": TODAY,
            "customer_id": customer_id,
            "amount": 20000,
            "payment_number": PAYMENT_NUMBER,
            "allocations": [{"invoice_id": invoice_id, "amount": 20000}],
        },
    )
    invoice = json_data(owner, "GET", f"/api/v1/invoices/{invoice_id}")
    assert invoice["paid_status"] == "PAID", invoice
    assert invoice["status"] == "COMPLETED", invoice
    assert invoice["due_amount"] == 0 and invoice["base_due_amount"] == 0, invoice
    assert payment["allocated_amount"] == 20000, payment

    # Real PDFs: invoice by unique hash, and a financial report.
    invoice_pdf = call(owner, "GET", f"/invoices/pdf/{invoice['unique_hash']}")
    assert invoice_pdf.content.startswith(b"%PDF"), invoice_pdf.content[:16]
    report_pdf = call(
        owner,
        "GET",
        f"/reports/profit-loss/{company['unique_hash']}?from_date=2020-01-01&to_date=2030-01-01",
    )
    assert report_pdf.content.startswith(b"%PDF"), report_pdf.content[:16]
    sales_pdf = call(
        owner,
        "GET",
        f"/reports/sales/customers/{company['unique_hash']}?from_date=2020-01-01&to_date=2030-01-01",
    )
    assert sales_pdf.content.startswith(b"%PDF"), sales_pdf.content[:16]

    # Expense with a receipt; the download must be byte-identical.
    category = json_data(
        owner, "POST", "/api/v1/categories", json={"name": "WCS Repairs"}
    )
    expense = json_data(
        owner,
        "POST",
        "/api/v1/expenses",
        data={
            "expense_date": TODAY,
            "expense_number": EXPENSE_NUMBER,
            "expense_category_id": str(category["id"]),
            "currency_id": str(usd["id"]),
            "amount": "5000",
            "notes": MARKER,
        },
        files={
            "attachment_receipt": (
                "wcs-receipt.png",
                RECEIPT_BYTES,
                "image/png",
            )
        },
    )
    expense_id = expense["id"]
    receipt = call(owner, "GET", f"/reports/expenses/{expense_id}/download-receipt")
    receipt_hash = hashlib.sha256(receipt.content).hexdigest()
    assert receipt_hash == hashlib.sha256(RECEIPT_BYTES).hexdigest(), "receipt bytes changed"
    assert "expense" in call(owner, "GET", f"/api/v1/expenses/{expense_id}").text

    # Local backups: the native job writes a PostgreSQL dump to the local
    # disk; the download must return the archive.
    disks = json_data(owner, "GET", "/api/v1/disks?limit=all")
    disk_rows = disks if isinstance(disks, list) else disks.get("data", [])
    disk = next(
        (row for row in disk_rows if row.get("set_as_default")),
        disk_rows[0],
    )
    disk_id = disk["id"]
    # This deployment offers local storage only: creating or rewriting a disk
    # with a remote driver is rejected by the form request (422).
    remote_payload = {
        "name": "WCS Remote Disk",
        "driver": "s3",
        "credentials": {
            "key": "test-key",
            "secret": "test-secret",
            "region": "us-east-1",
            "bucket": "test-bucket",
            "root": "test-root",
        },
    }
    call(owner, "POST", "/api/v1/disks", json=remote_payload, expected=(422,))
    call(
        owner,
        "PUT",
        f"/api/v1/disks/{disk_id}",
        json={
            "driver": "s3",
            "credentials": remote_payload["credentials"],
        },
        expected=(422,),
    )
    before_backups = {
        row["path"]
        for row in json_data(
            owner,
            "GET",
            f"/api/v1/backups?disk=local&file_disk_id={disk_id}",
        ).get("backups", [])
    }
    json_data(
        owner,
        "POST",
        "/api/v1/backups",
        json={"option": "only-db", "file_disk_id": disk_id},
    )
    archives = json_data(
        owner,
        "GET",
        f"/api/v1/backups?disk=local&file_disk_id={disk_id}",
    )["backups"]
    new_archives = [row for row in archives if row["path"] not in before_backups]
    assert new_archives, archives
    archive_path = new_archives[0]["path"]
    backup_download = call(
        owner,
        "GET",
        "/api/v1/download-backup?disk=local&file_disk_id="
        f"{disk_id}&path={quote(archive_path)}",
    )
    assert backup_download.content.startswith(b"PK"), backup_download.content[:8]
    assert len(backup_download.content) > 1000, len(backup_download.content)

    # Mail: invoice and estimate to the customer, from the configured sender.
    before = mailbox_uids(CUSTOMER_EMAIL)
    json_data(
        owner,
        "POST",
        f"/api/v1/invoices/{invoice_id}/send",
        json={
            "subject": f"Invoice {MARKER}",
            "body": f"<p>Invoice body {MARKER}</p>",
            "from": "noreply@mail.test",
            "to": CUSTOMER_EMAIL,
        },
    )
    invoice_mail, _ = wait_new_mail(
        CUSTOMER_EMAIL,
        before,
        lambda parsed, detail: parsed["subject"] == f"Invoice {MARKER}"
        and contains_recipient(parsed, CUSTOMER_EMAIL),
    )
    invoice_link = first_link(invoice_mail["body"], "/customer/invoices/view/")
    assert invoice_link, invoice_mail["body"][:1000]
    visit(invoice_link)
    pdf_response = visit(invoice_link + "?pdf")
    assert pdf_response.content.startswith(b"%PDF")

    before = mailbox_uids(CUSTOMER_EMAIL)
    json_data(
        owner,
        "POST",
        f"/api/v1/estimates/{estimate_id}/send",
        json={
            "subject": f"Estimate {MARKER}",
            "body": f"<p>Estimate body {MARKER}</p>",
            "from": "noreply@mail.test",
            "to": CUSTOMER_EMAIL,
        },
    )
    estimate_mail, _ = wait_new_mail(
        CUSTOMER_EMAIL,
        before,
        lambda parsed, detail: parsed["subject"] == f"Estimate {MARKER}"
        and contains_recipient(parsed, CUSTOMER_EMAIL),
    )
    estimate_link = first_link(estimate_mail["body"], "/customer/estimates/")
    assert estimate_link, estimate_mail["body"][:1000]
    assert visit(estimate_link).content.startswith(b"%PDF")

    # Members: invitation (manager) and direct account (read-only).
    roles = json_data(owner, "GET", "/api/v1/roles")
    manager_role = next(role for role in roles if role.get("preset") == "manager")
    read_only_role = next(role for role in roles if role.get("preset") == "read-only")

    before = mailbox_uids(MEMBER_EMAIL)
    json_data(
        owner,
        "POST",
        "/api/v1/company-invitations",
        json={"email": MEMBER_EMAIL, "role_id": manager_role["id"]},
    )
    invitation_mail, _ = wait_new_mail(
        MEMBER_EMAIL,
        before,
        lambda parsed, detail: contains_recipient(parsed, MEMBER_EMAIL)
        and (
            "/register?invitation=" in parsed["body"]
            or "/login?invitation=" in parsed["body"]
        ),
    )
    invitation_link = first_link(invitation_mail["body"], "invitation=")
    assert invitation_link, invitation_mail["body"][:1000]
    visit(invitation_link)
    invitation_token = parse_qs(urlparse(invitation_link).query)["invitation"][0]
    registered = json_data(
        session(),
        "POST",
        "/api/v1/auth/register-with-invitation",
        json={
            "name": "WCS Manager",
            "email": MEMBER_EMAIL,
            "password": MEMBER_PASSWORD,
            "password_confirmation": MEMBER_PASSWORD,
            "invitation_token": invitation_token,
        },
    )
    assert registered["token"]

    json_data(
        owner,
        "POST",
        "/api/v1/members",
        json={
            "name": "WCS Read Only",
            "email": READONLY_EMAIL,
            "password": READONLY_PASSWORD,
            "companies": [
                {"id": company_id, "role": "preset:read-only"}
            ],
        },
    )
    assert database(
        "select r.name from assigned_roles ar join roles r on r.id = ar.role_id "
        "join users u on u.id = ar.entity_id where u.email = %s",
        (MEMBER_EMAIL,),
    ) == [("preset:manager",)]
    assert database(
        "select r.name from assigned_roles ar join roles r on r.id = ar.role_id "
        "join users u on u.id = ar.entity_id where u.email = %s",
        (READONLY_EMAIL,),
    ) == [("preset:read-only",)]

    manager = with_company(token_client(MEMBER_EMAIL, MEMBER_PASSWORD), company_id)
    readonly = with_company(token_client(READONLY_EMAIL, READONLY_PASSWORD), company_id)
    manager_customer = json_data(
        manager,
        "POST",
        "/api/v1/customers",
        json={"name": f"WCS Manager Customer {MARKER}", "currency_id": usd["id"]},
    )
    assert manager_customer["id"]
    call(manager, "POST", "/api/v1/members", json={}, expected=(403,))
    call(readonly, "GET", "/api/v1/customers?limit=all")
    call(readonly, "POST", "/api/v1/customers", json={"name": "forbidden"}, expected=(403,))

    # The hidden navigation applies to every role, including Read only, whose
    # ability set would otherwise expose the exchange-rate entry.
    for label, client in (("manager", manager), ("read-only", readonly)):
        payload = json_data(client, "GET", "/api/v1/bootstrap")
        entries = (
            (payload.get("main_menu") or [])
            + (payload.get("setting_menu") or [])
            + (payload.get("user_menu") or [])
        )
        links = {entry.get("link") for entry in entries}
        for excluded_link in (
            "/admin/settings/exchange-rate",
            "/admin/settings/modules",
            "/admin/administration/modules",
        ):
            assert excluded_link not in links, (label, excluded_link, links)

    # Second company on the same installation; tenant isolation in both
    # directions, including direct object access.
    other_company = json_data(
        owner,
        "POST",
        "/api/v1/companies",
        json={
            "name": "WCS Isolation Co",
            "currency": usd["id"],
            "address": {"country_id": country["id"]},
        },
    )
    other_id = other_company["id"]
    with_company(owner, other_id)
    other_customer = json_data(
        owner,
        "POST",
        "/api/v1/customers",
        json={"name": "WCS Other Customer", "email": "other@mail.test", "currency_id": usd["id"]},
    )
    other_item = json_data(
        owner, "POST", "/api/v1/items", json={"name": "WCS Other Item", "price": 1000}
    )
    tenants = json_data(owner, "GET", "/api/v1/customers?limit=all")
    assert customer_id not in {row["id"] for row in tenants}, "company A customer leaked into B"
    invoices_b = json_data(owner, "GET", "/api/v1/invoices?limit=all")
    assert invoice_id not in {row["id"] for row in invoices_b}, "company A invoice leaked into B"
    # The owner belongs to both companies (creating one makes the creator a
    # member), so cross-object isolation is proven with a first-company member.
    call(manager, "GET", f"/api/v1/customers/{other_customer['id']}", expected=(403, 404))
    call(manager, "GET", f"/api/v1/items/{other_item['id']}", expected=(403, 404))
    with_company(owner, company_id)
    tenants = json_data(owner, "GET", "/api/v1/customers?limit=all")
    assert other_customer["id"] not in {row["id"] for row in tenants}
    items_a = json_data(owner, "GET", "/api/v1/items?limit=all")
    assert other_item["id"] not in {row["id"] for row in items_a}
    # Even naming the second company in the header must not widen a member's
    # reach: the middleware falls back to a company the member belongs to.
    with_company(manager, other_id)
    call(manager, "GET", f"/api/v1/customers/{other_customer['id']}", expected=(403, 404))
    with_company(manager, company_id)

    # Mailed password resets, spent through the real HTTP link.  A dedicated
    # member is used so the documented owner credentials stay public.
    before = mailbox_uids(READONLY_EMAIL)
    session().post(
        BASE + "/api/v1/auth/password/email", json={"email": READONLY_EMAIL}
    ).raise_for_status()
    reset_mail, _ = wait_new_mail(
        READONLY_EMAIL,
        before,
        lambda parsed, detail: contains_recipient(parsed, READONLY_EMAIL)
        and "/reset-password/" in parsed["body"],
    )
    reset_link = first_link(reset_mail["body"], "/reset-password/")
    assert reset_link
    visit(reset_link)
    reset_token = urlparse(reset_link).path.rsplit("/", 1)[1]
    json_data(
        session(),
        "POST",
        "/api/v1/auth/reset/password",
        json={
            "email": READONLY_EMAIL,
            "token": reset_token,
            "password": READONLY_PASSWORD_NEW,
            "password_confirmation": READONLY_PASSWORD_NEW,
        },
    )
    json_data(
        session(),
        "POST",
        "/api/v1/auth/login",
        json={
            "username": READONLY_EMAIL,
            "password": READONLY_PASSWORD_NEW,
            "device_name": "wcs-reset-check",
        },
    )

    # Customer portal: login, scoped documents, reset mail, and revocation.
    portal = portal_login(CUSTOMER_EMAIL, CUSTOMER_PASSWORD)
    portal_bootstrap = json_data(
        portal, "GET", f"/api/v1/{COMPANY_SLUG}/customer/bootstrap"
    )
    assert portal_bootstrap["email"] == CUSTOMER_EMAIL
    portal_invoices = json_data(
        portal, "GET", f"/api/v1/{COMPANY_SLUG}/customer/invoices?limit=all"
    )
    portal_ids = {row["id"] for row in portal_invoices}
    own_ids = {
        row[0]
        for row in database(
            "select id from invoices where customer_id = %s", (customer_id,)
        )
    }
    assert portal_ids == own_ids and invoice_id in portal_ids, (portal_ids, own_ids)
    portal_payments = json_data(
        portal, "GET", f"/api/v1/{COMPANY_SLUG}/customer/payments?limit=all"
    )
    assert {row["id"] for row in portal_payments} == {
        row[0]
        for row in database(
            "select id from payments where customer_id = %s", (customer_id,)
        )
    }

    before = mailbox_uids(CUSTOMER_EMAIL)
    session().post(
        BASE + f"/api/v1/{COMPANY_SLUG}/customer/auth/password/email",
        json={"email": CUSTOMER_EMAIL},
    ).raise_for_status()
    customer_reset, _ = wait_new_mail(
        CUSTOMER_EMAIL,
        before,
        lambda parsed, detail: contains_recipient(parsed, CUSTOMER_EMAIL)
        and "/customer/reset/password/" in parsed["body"],
    )
    customer_link = first_link(customer_reset["body"], "/customer/reset/password/")
    assert customer_link
    visit(customer_link)
    customer_token = urlparse(customer_link).path.rsplit("/", 1)[1]
    json_data(
        session(),
        "POST",
        f"/api/v1/{COMPANY_SLUG}/customer/auth/reset/password",
        json={
            "email": CUSTOMER_EMAIL,
            "token": customer_token,
            "password": CUSTOMER_PASSWORD_NEW,
            "password_confirmation": CUSTOMER_PASSWORD_NEW,
        },
    )
    portal = portal_login(CUSTOMER_EMAIL, CUSTOMER_PASSWORD_NEW)
    json_data(portal, "GET", f"/api/v1/{COMPANY_SLUG}/customer/bootstrap")

    json_data(
        owner,
        "PUT",
        f"/api/v1/customers/{customer_id}",
        json={
            "name": f"WCS Persistent Customer {MARKER}",
            "email": CUSTOMER_EMAIL,
            "currency_id": usd["id"],
            "enable_portal": False,
        },
    )
    revoked = call(
        portal, "GET", f"/api/v1/{COMPANY_SLUG}/customer/bootstrap", expected=(401,)
    )
    assert revoked.status_code == 401
    json_data(
        owner,
        "PUT",
        f"/api/v1/customers/{customer_id}",
        json={
            "name": f"WCS Persistent Customer {MARKER}",
            "email": CUSTOMER_EMAIL,
            "currency_id": usd["id"],
            "enable_portal": True,
        },
    )
    portal_login(CUSTOMER_EMAIL, CUSTOMER_PASSWORD_NEW)

    # The account change the restart must not overwrite.
    json_data(owner, "PUT", "/api/v1/me", json={"name": MARKER, "email": EMAIL})

    # Scheduler: a due recurring invoice must be minted exactly once.
    recurring = json_data(
        owner,
        "POST",
        "/api/v1/recurring-invoices",
        json={
            "starts_at": YESTERDAY,
            "send_automatically": False,
            "customer_id": customer_id,
            "currency_id": usd["id"],
            "exchange_rate": 1,
            "discount": 0,
            "discount_val": 0,
            "sub_total": 20000,
            "total": 20000,
            "tax": 0,
            "status": "ACTIVE",
            "frequency": "0 0 * * *",
            "limit_by": "NONE",
            "template_name": "invoice1",
            "items": [
                {
                    "name": f"WCS Recurring {MARKER}",
                    "description": MARKER,
                    "quantity": 1,
                    "price": 20000,
                    "discount": 0,
                    "discount_val": 0,
                    "discount_type": "fixed",
                    "tax": 0,
                }
            ],
        },
    )
    recurring_id = recurring["id"]
    # Documented test fixture: force the due date into the past instead of
    # waiting for midnight; no application code or business row is altered.
    execute_sql(
        "update recurring_invoices set next_invoice_at = now() - interval '1 minute' "
        "where id = %s",
        (recurring_id,),
    )
    deadline = time.time() + 120
    generated = []
    while time.time() < deadline:
        generated = database(
            "select id, total, status from invoices where recurring_invoice_id = %s",
            (recurring_id,),
        )
        if generated:
            break
        time.sleep(2)
    assert len(generated) == 1, generated
    assert generated[0][1] == 20000 and generated[0][2] == "DRAFT", generated
    time.sleep(8)
    assert database(
        "select count(*) from invoices where recurring_invoice_id = %s",
        (recurring_id,),
    ) == [(1,)], "the scheduler billed the same schedule twice"

    cookies = {cookie.name: cookie.value for cookie in owner.cookies.jar}
    save(
        "business",
        {
            "session_cookies": cookies,
            "company_id": company_id,
            "company_unique_hash": company["unique_hash"],
            "other_company_id": other_id,
            "customer_id": customer_id,
            "invoice_id": invoice_id,
            "invoice_number": invoice_number,
            "estimate_number": ESTIMATE_NUMBER,
            "payment_number": PAYMENT_NUMBER,
            "expense_id": expense_id,
            "receipt_sha256": receipt_hash,
            "backup_path": archive_path,
            "backup_bytes": len(backup_download.content),
            "remote_driver_rejected": True,
            "recurring_invoice_id": recurring_id,
            "marker": MARKER,
            "seed": {
                "roles": seed["roles"],
                "payment_methods": seed["payment_methods"],
                "units": seed["units"],
                "company_settings": seed["company_settings"],
            },
            "roles_checked": {"manager_can_create_customer": True, "manager_cannot_create_member": True, "read_only_cannot_create_customer": True},
            "mail": {
                "invoice": invoice_mail["subject"],
                "estimate": estimate_mail["subject"],
                "invitation": invitation_mail["subject"],
                "staff_reset": reset_mail["subject"],
                "customer_reset": customer_reset["subject"],
            },
            "customer_portal_password": CUSTOMER_PASSWORD_NEW,
            "readonly_password": READONLY_PASSWORD_NEW,
            "scheduler_generated_invoices": len(generated),
            "scheduler_fixture": "recurring_invoices.next_invoice_at moved one minute into the past",
        },
    )


def portal_login(email, password):
    client = session()
    client.headers.update(
        {
            "Accept": "application/json",
            "Origin": BASE,
            "Referer": BASE + f"/{COMPANY_SLUG}/customer/login",
            "User-Agent": "WCS-InvoiceShelf-Acceptance",
        }
    )
    call(client, "GET", "/sanctum/csrf-cookie")
    response = call(
        client,
        "POST",
        f"/{COMPANY_SLUG}/customer/login",
        json={"email": email, "password": password},
    )
    assert response.json().get("success") is True, response.text[:1000]
    return client


# --------------------------------------------------------------- persistent


def load_business():
    path = RESULTS / "business.json"
    assert path.exists(), "business mode must run before persistent"
    return json.loads(path.read_text())


def persistent():
    wait_http()
    wait_database()
    state = load_business()
    company_id = state["company_id"]

    # The browser session saved before stop/up is still valid after restart.
    client = staff_client()
    for name, value in state["session_cookies"].items():
        client.cookies.set(name, value, domain="website.test", path="/")
    with_company(client, company_id)
    bootstrap = json_data(client, "GET", "/api/v1/bootstrap")
    assert bootstrap["current_user"]["name"] == MARKER, bootstrap["current_user"]
    assert bootstrap["current_company"]["slug"] == COMPANY_SLUG

    assert database(
        "select count(*) from customers where name = %s",
        (f"WCS Persistent Customer {MARKER}",),
    ) == [(1,)]
    assert database(
        "select count(*) from invoices where invoice_number = %s",
        (state["invoice_number"],),
    ) == [(1,)]
    assert database(
        "select count(*) from payments where payment_number = %s",
        (state["payment_number"],),
    ) == [(1,)]
    assert database(
        "select count(*) from expenses where notes = %s", (MARKER,)
    ) == [(1,)]
    assert database(
        "select count(*) from invoices where recurring_invoice_id = %s",
        (state["recurring_invoice_id"],),
    ) == [(1,)]
    assert database(
        "select r.name from assigned_roles ar join roles r on r.id = ar.role_id "
        "join users u on u.id = ar.entity_id where u.email = %s",
        (READONLY_EMAIL,),
    ) == [("preset:read-only",)]

    receipt = call(
        client, "GET", f"/reports/expenses/{state['expense_id']}/download-receipt"
    )
    assert hashlib.sha256(receipt.content).hexdigest() == state["receipt_sha256"]

    portal_login(CUSTOMER_EMAIL, state["customer_portal_password"])
    token_client(READONLY_EMAIL, state["readonly_password"])
    # The seeded owner credentials are untouched by the restart.
    open_session()
    save(
        "persistent",
        {
            "marker_customer": True,
            "invoice": state["invoice_number"],
            "payment": state["payment_number"],
            "receipt_sha256": state["receipt_sha256"],
            "roles": ["preset:read-only"],
            "saved_session_still_valid": True,
            "portal_password_still_valid": True,
            "owner_profile_change_preserved": True,
        },
    )


# -------------------------------------------------------------------- fresh


def fresh():
    wait_http()
    wait_database()
    counts = {
        "users": database("select count(*) from users")[0][0],
        "companies": database("select count(*) from companies")[0][0],
        "customers": database("select count(*) from customers")[0][0],
        "items": database("select count(*) from items")[0][0],
        "invoices": database("select count(*) from invoices")[0][0],
        "estimates": database("select count(*) from estimates")[0][0],
        "payments": database("select count(*) from payments")[0][0],
        "expenses": database("select count(*) from expenses")[0][0],
        "recurring": database("select count(*) from recurring_invoices")[0][0],
    }
    assert counts == {
        "users": 1,
        "companies": 1,
        "customers": 0,
        "items": 0,
        "invoices": 0,
        "estimates": 0,
        "payments": 0,
        "expenses": 0,
        "recurring": 0,
    }, counts
    company = database("select name, slug from companies")
    assert company == [(COMPANY_NAME, COMPANY_SLUG)], company
    assert database(
        "select role from users where email = %s", (EMAIL,)
    ) == [("super admin",)]
    assert database("select count(*) from role_presets") == [(3,)]
    owner = open_session()
    companies = json_data(owner, "GET", "/api/v1/companies")
    assert any(item["slug"] == COMPANY_SLUG for item in companies)
    with_company(owner, companies[0]["id"])
    bootstrap = json_data(owner, "GET", "/api/v1/bootstrap")
    assert bootstrap["current_user"]["email"] == EMAIL
    save(
        "fresh",
        {
            "zero_business_rows": True,
            "seed_users": 1,
            "seed_companies": [COMPANY_SLUG],
            "seed_role_presets": 3,
            "login_with_seed_owner": True,
        },
    )


# ------------------------------------------------------------------- schema


def _simple_name(value):
    return str(value).split(".")[-1].strip('"')


def schema():
    document = json.loads(Path("/workspace/schema.json").read_text())
    assert document["version"] == 1 and document["website"] == "invoiceshelf"
    assert document["database"] == {"engine": "postgresql", "name": "website"}, document[
        "database"
    ]
    tables = {table["name"]: table for table in document["tables"]}

    live_tables = {
        row[0]
        for row in database(
            "select table_name from information_schema.tables "
            "where table_schema = 'public' and table_type = 'BASE TABLE'"
        )
    }
    assert set(tables) == live_tables, {
        "missing": sorted(set(tables) - live_tables),
        "extra": sorted(live_tables - set(tables)),
    }

    live_columns = {}
    for table, column in database(
        "select table_name, column_name from information_schema.columns "
        "where table_schema = 'public'"
    ):
        live_columns.setdefault(table, set()).add(column)
    for name, table in tables.items():
        assert {column["name"] for column in table["columns"]} == live_columns[name], name

    constraints = database(
        "select c.conrelid::regclass::text, c.contype, "
        "  array(select a.attname from unnest(c.conkey) with ordinality k(attnum, ord) "
        "        join pg_attribute a on a.attrelid = c.conrelid and a.attnum = k.attnum "
        "        order by k.ord), "
        "  case when c.contype = 'f' then c.confrelid::regclass::text end, "
        "  case when c.contype = 'f' then "
        "    (select array_agg(a.attname order by k.ord) "
        "     from unnest(c.confkey) with ordinality k(attnum, ord) "
        "     join pg_attribute a on a.attrelid = c.confrelid and a.attnum = k.attnum) "
        "  end "
        "from pg_constraint c "
        "where c.connamespace = 'public'::regnamespace and c.contype in ('p', 'f')"
    )
    live_primary = {}
    live_foreign = set()
    for table, kind, columns, reference, reference_columns in constraints:
        table = _simple_name(table)
        if kind == "p":
            live_primary[table] = list(columns or [])
        else:
            live_foreign.add(
                (
                    table,
                    tuple(columns or []),
                    _simple_name(reference),
                    tuple(reference_columns or []),
                )
            )
    for name, table in tables.items():
        assert list(table.get("primary_key") or []) == live_primary.get(name, []), name
    document_foreign = {
        (
            table,
            tuple(key.get("columns") or []),
            key.get("references_table"),
            tuple(key.get("references_columns") or []),
        )
        for table, payload in tables.items()
        for key in payload.get("foreign_keys", [])
    }
    assert document_foreign == live_foreign, {
        "missing": sorted(document_foreign - live_foreign)[:10],
        "extra": sorted(live_foreign - document_foreign)[:10],
    }

    live_indexes = {
        (_simple_name(table), name): (bool(unique), tuple(columns or []))
        for table, name, unique, columns in database(
            "select t.relname, i.relname, ix.indisunique, "
            "  array(select pg_get_indexdef(ix.indexrelid, pos, true) "
            "        from generate_series(1, ix.indnkeyatts) as pos "
            "        order by pos) "
            "from pg_index ix "
            "join pg_class i on i.oid = ix.indexrelid "
            "join pg_class t on t.oid = ix.indrelid "
            "join pg_namespace n on n.oid = t.relnamespace "
            "where n.nspname = 'public'"
        )
    }
    document_indexes = {
        (table, index["name"]): (
            bool(index.get("unique")),
            tuple(index.get("columns") or []),
        )
        for table, payload in tables.items()
        for index in payload.get("indexes", [])
    }
    assert document_indexes == live_indexes, {
        "missing": sorted(set(document_indexes) - set(live_indexes))[:10],
        "extra": sorted(set(live_indexes) - set(document_indexes))[:10],
    }
    assert len(tables) == 57, len(tables)
    save(
        "schema",
        {
            "tables": len(tables),
            "columns": sum(len(table["columns"]) for table in tables.values()),
            "foreign_keys": len(live_foreign),
            "indexes": len(live_indexes),
            "matches_live_catalog": True,
        },
    )


# ------------------------------------------------------------------- serena


async def serena():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    probe = json.loads(Path("/workspace/probe.json").read_text())
    targets = [
        (probe["relative_path"], probe["symbol"]),
        ("resources/scripts/api/endpoints.ts", "API"),
    ]
    async with streamablehttp_client("http://serena.test:9121/mcp") as (
        read,
        write,
        _,
    ):
        async with ClientSession(read, write) as client:
            await client.initialize()
            tools = await client.list_tools()
            names = {tool.name for tool in tools.tools}
            forbidden = {"search_for_pattern", "list_memories", "read_memory"}
            assert not names & forbidden, names & forbidden
            results = []
            for relative_path, symbol in targets:
                result = await client.call_tool(
                    "find_symbol",
                    {
                        "name_path_pattern": symbol,
                        "relative_path": relative_path,
                        "include_body": True,
                    },
                )
                assert not result.isError, result
                entries = [
                    entry
                    for content in result.content
                    if content.type == "text"
                    for entry in json.loads(content.text)
                ]
                assert entries, (relative_path, symbol)
                for entry in entries:
                    source = (Path("/source") / entry["relative_path"]).read_text()
                    assert entry["body"].strip() in source, entry["relative_path"]
                results.append(
                    {
                        "language": "php" if relative_path.endswith(".php") else "typescript",
                        "relative_path": relative_path,
                        "symbol": symbol,
                        "matches": len(entries),
                    }
                )
    save(
        "serena",
        {
            "symbols": results,
            "bodies_match_ground_source": True,
            "disabled_tools_absent": sorted(forbidden),
        },
    )


# ------------------------------------------------------------------ browser


async def browser():
    """Drive real Chromium through CDP as the seeded owner."""
    import websockets

    output = RESULTS / "browser"
    output.mkdir(parents=True, exist_ok=True)
    profile = "/tmp/wcs-invoiceshelf-cdp"
    log_path = output / "chrome.log"
    log = log_path.open("w")
    process = subprocess.Popen(
        [
            "google-chrome",
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--no-first-run",
            "--disable-background-networking",
            "--no-proxy-server",
            "--remote-debugging-address=127.0.0.1",
            "--remote-debugging-port=9334",
            "--remote-allow-origins=*",
            "--user-data-dir=" + profile,
            "--window-size=1280,900",
            "about:blank",
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
        env=dict(os.environ, HOME="/workspace", TMPDIR="/tmp"),
        start_new_session=True,
    )
    requests = []
    responses = []
    failures = []
    try:
        tabs = None
        for _ in range(150):
            try:
                response = httpx.get(
                    "http://127.0.0.1:9334/json", trust_env=False, timeout=2
                )
                candidates = [
                    tab
                    for tab in response.json()
                    if tab.get("type") == "page" and tab.get("url") == "about:blank"
                ]
                if candidates:
                    tabs = candidates
                    break
            except Exception:
                pass
            await asyncio.sleep(0.2)
        assert tabs, "Chrome CDP endpoint did not start"

        async with websockets.connect(
            tabs[0]["webSocketDebuggerUrl"], max_size=40_000_000
        ) as socket:
            sequence = 0

            async def command(method, params=None):
                nonlocal sequence
                sequence += 1
                identifier = sequence
                await socket.send(
                    json.dumps(
                        {"id": identifier, "method": method, "params": params or {}}
                    )
                )
                while True:
                    message = json.loads(await socket.recv())
                    if message.get("method") == "Network.requestWillBeSent":
                        request = message["params"]["request"]
                        requests.append(request["url"])
                    elif message.get("method") == "Network.responseReceived":
                        response = message["params"]["response"]
                        responses.append((response["url"], response["status"]))
                    elif message.get("method") == "Network.loadingFailed":
                        failures.append(message["params"])
                    if message.get("id") == identifier:
                        assert "error" not in message, message
                        return message.get("result", {})

            async def evaluate(expression):
                result = await command(
                    "Runtime.evaluate",
                    {
                        "expression": expression,
                        "returnByValue": True,
                        "awaitPromise": True,
                    },
                )
                assert "exceptionDetails" not in result, result
                return result.get("result", {}).get("value")

            async def wait_for(expression, timeout=30.0):
                deadline = time.time() + timeout
                while time.time() < deadline:
                    if await evaluate(expression):
                        return True
                    await asyncio.sleep(0.2)
                return False

            async def navigate(path, ready, name):
                requests.clear()
                await command("Page.navigate", {"url": BASE + path})
                assert await wait_for(
                    "location.pathname.startsWith(%s) "
                    "&& document.readyState === 'complete'" % json.dumps(path),
                    60,
                ), (path, await evaluate("location.href"))
                assert await wait_for(ready), (path, await evaluate("location.href"))
                await asyncio.sleep(1.2)
                await evaluate("1")
                dom = await evaluate("document.documentElement.outerHTML")
                shot = await command("Page.captureScreenshot", {"format": "png"})
                (output / f"{name}.html").write_text(dom)
                (output / f"{name}.png").write_bytes(base64.b64decode(shot["data"]))
                text = await evaluate("document.body.innerText")
                sidebar = await evaluate("document.querySelector('aside nav')?.innerText || ''")
                record = {
                    "path": path,
                    "url": await evaluate("location.href"),
                    "text": text,
                    "sidebar": sidebar,
                    "requests": list(requests),
                    "failed_requests": [item.get("errorText") for item in failures],
                }
                (output / f"{name}.json").write_text(
                    json.dumps(record, indent=2, ensure_ascii=False)
                )
                return record

            await command("Page.enable")
            await command("Runtime.enable")
            await command("Network.enable")

            # Anonymous direct access must be redirected to the login shell and
            # must never reach the excluded marketplace API.
            requests.clear()
            await command(
                "Page.navigate", {"url": BASE + "/admin/administration/modules"}
            )
            assert await wait_for(
                "location.pathname.startsWith('/login') "
                "&& document.readyState === 'complete'",
                60,
            ), await evaluate("location.href")
            await asyncio.sleep(1)
            await evaluate("1")
            assert not any(
                urlparse(url).path.startswith(prefix)
                for url in requests
                for prefix in EXCLUDED_API_PREFIXES
            ), list(requests)
            (output / "anonymous-modules.html").write_text(
                await evaluate("document.documentElement.outerHTML")
            )
            anonymous = {
                "requested": "/admin/administration/modules",
                "final_path": await evaluate("location.pathname"),
                "excluded_api_requests": [],
            }

            # Real form login, not a cookie injection.
            requests.clear()
            await command("Page.navigate", {"url": BASE + "/login"})
            assert await wait_for(
                "!!document.querySelector('input[name=email]') "
                "&& !!document.querySelector('input[name=password]')",
                60,
            )
            await evaluate(
                """(() => {
                for (const [name, value] of [['email', %s], ['password', %s]]) {
                  const element = document.querySelector('input[name=' + name + ']');
                  element.value = value;
                  element.dispatchEvent(new Event('input', {bubbles: true}));
                  element.dispatchEvent(new Event('change', {bubbles: true}));
                }
                return true;
              })()"""
                % (json.dumps(EMAIL), json.dumps(PASSWORD))
            )
            await evaluate(
                "document.querySelector('form#loginForm button[type=submit]').click()"
            )
            assert await wait_for(
                "!location.pathname.startsWith('/login') "
                "&& !!document.querySelector('aside nav')",
                60,
            ), await evaluate("location.href + ' ' + document.body.innerText.slice(0,500)")

            pages = {}

            def excluded(record):
                for url in record["requests"]:
                    path = urlparse(url).path
                    if any(path.startswith(prefix) for prefix in EXCLUDED_API_PREFIXES):
                        raise AssertionError((record["path"], url))

            pages["admin_dashboard"] = await navigate(
                "/admin/administration/dashboard",
                "!!document.querySelector('aside nav') && document.body.innerText.length > 20",
                "admin-dashboard",
            )
            assert "Modules" not in pages["admin_dashboard"]["sidebar"], pages[
                "admin_dashboard"
            ]["sidebar"]
            excluded(pages["admin_dashboard"])

            pages["company_settings"] = await navigate(
                "/admin/settings",
                "document.body.innerText.length > 40",
                "company-settings",
            )
            for label in ("Exchange Rate", "Module Configuration"):
                assert label not in pages["company_settings"]["text"], label
            excluded(pages["company_settings"])

            pages["admin_settings"] = await navigate(
                "/admin/administration/settings",
                "document.body.innerText.length > 40",
                "admin-settings",
            )
            assert "AI connections" not in pages["admin_settings"]["text"]
            excluded(pages["admin_settings"])

            pages["account_settings"] = await navigate(
                "/admin/account-settings",
                "document.body.innerText.length > 40",
                "account-settings",
            )
            assert "Connected apps" not in pages["account_settings"]["text"]
            excluded(pages["account_settings"])

            # Direct URLs for removed routes must reach the catch-all 404 view
            # and must not call the excluded APIs.
            removed = {
                "/admin/administration/modules": ("Marketplace access", "Pair marketplace"),
                "/admin/settings/modules": ("Module Configuration", "No modules"),
                "/admin/settings/exchange-rate": ("Exchange Rate", "New driver"),
                "/admin/administration/settings/mcp": ("AI connections", "MCP server"),
                "/admin/account-settings/connected-apps": ("Connected apps", "Connect an assistant"),
            }
            pages["removed_urls"] = {}
            for path, markers in removed.items():
                name = "removed-" + path.strip("/").replace("/", "-")
                record = await navigate(path, "document.body.innerText.includes('404')", name)
                assert "404" in record["text"], (path, record["text"][:500])
                for marker in markers:
                    assert marker not in record["text"], (path, marker)
                excluded(record)
                pages["removed_urls"][path] = {"status_404_view": True, "markers_absent": list(markers)}

            # Containerized updater: instructions only, no updater API call.
            record = await navigate(
                "/admin/administration/settings/update-app",
                "document.body.innerText.length > 40",
                "update-app",
            )
            assert "Running in Docker" in record["text"], record["text"][:1000]
            assert "pull the latest image" in record["text"]
            excluded(record)
            pages["update_app"] = {"containerized_message": True, "updater_api_called": False}

            # File Disks, Backups, PDF Generation, Fonts and Currencies are
            # platform-administration pages: their router children live under
            # /admin/administration/settings (see features/admin/routes.ts).
            # Mail Configuration and Roles exist on both sides; the company
            # settings pages are checked under /admin/settings.
            retained = [
                ("/admin/administration/settings/backup", "Backups", "backups"),
                (
                    "/admin/administration/settings/pdf-generation",
                    "PDF Generation",
                    "pdf-generation",
                ),
                ("/admin/administration/settings/fonts", "Font Packages", "fonts"),
                (
                    "/admin/administration/settings/currencies",
                    "Currencies",
                    "currencies",
                ),
                ("/admin/settings/mail-config", "Mail Configuration", "mail-config"),
                ("/admin/settings/roles", "Roles", "roles"),
                ("/admin/members", "Members", "members"),
                (
                    "/admin/administration/settings/mail-configuration",
                    "Mail Configuration",
                    "admin-mail",
                ),
            ]
            pages["retained"] = {}
            for path, label, name in retained:
                record = await navigate(
                    path, "document.body.innerText.length > 40", name
                )
                assert "404" not in record["text"], (path, record["text"][:500])
                assert label in record["text"], (path, label, record["text"][:500])
                excluded(record)
                pages["retained"][path] = {"label": label, "rendered": True}

            # File Disks stays available for local storage. Only the Local
            # driver is offered, and the Save PDFs to Disk switch must persist
            # through the settings endpoint.
            requests.clear()
            responses.clear()
            file_disks = await navigate(
                "/admin/administration/settings/file-disk",
                "document.body.innerText.includes('Save PDFs to Disk')",
                "file-disks",
            )
            for remote in (
                "Amazon S3",
                "S3 Compatible Storage",
                "Digital Ocean Spaces",
                "Dropbox",
            ):
                assert remote not in file_disks["text"], (
                    remote,
                    file_disks["text"][:500],
                )
            drivers = await evaluate(
                "fetch('/api/v1/disk/drivers', "
                "{headers: {'Accept': 'application/json'}}).then((r) => r.json())"
            )
            assert [item["value"] for item in drivers["drivers"]] == ["local"], drivers
            excluded(file_disks)
            await asyncio.sleep(1)

            toggle_script = """(() => {
              const label = [...document.querySelectorAll('p')].find(
                (node) => node.textContent.trim() === 'Save PDFs to Disk');
              if (!label) return {found: false};
              const section = label.closest('div.py-4') || label.parentElement;
              const button = section && section.querySelector('button[role="switch"]');
              if (!button) return {found: true, switch: false};
              const before = button.getAttribute('aria-checked');
              button.click();
              return {found: true, switch: true, before};
            })()"""
            requests.clear()
            responses.clear()
            toggle = await evaluate(toggle_script)
            assert toggle.get("found") and toggle.get("switch"), toggle
            await asyncio.sleep(1.5)
            # Network events arriving while we sleep are buffered; one more
            # command drains them into requests/responses.
            await evaluate("1")
            settings_calls = [
                status
                for url, status in responses
                if urlparse(url).path == "/api/v1/settings"
            ]
            assert settings_calls and all(
                200 <= status < 300 for status in settings_calls
            ), settings_calls
            assert not any(
                urlparse(url).path.startswith(prefix)
                for url in requests
                for prefix in EXCLUDED_API_PREFIXES
            ), list(requests)
            # Put the switch back where it was.
            await evaluate(toggle_script)
            await asyncio.sleep(1.5)
            pages["file_disks"] = {
                "local_only": True,
                "remote_drivers_absent": True,
                "save_pdfs_toggle": True,
                "driver_options": [item["value"] for item in drivers["drivers"]],
            }
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        log.close()

    save(
        "browser",
        {
            "real_form_login": True,
            "anonymous_redirect": anonymous,
            "removed_entries_absent": True,
            "removed_direct_urls_404": True,
            "excluded_api_requests": [],
            "containerized_update_message": True,
            "retained_pages": sorted(pages["retained"]),
            "pages": pages,
        },
    )


# --------------------------------------------------------------------- main

MODES = {
    "network": network,
    "business": business,
    "persistent": persistent,
    "fresh": fresh,
    "schema": schema,
    "serena": lambda: asyncio.run(serena()),
    "browser": lambda: asyncio.run(browser()),
}

if __name__ == "__main__":
    mode = sys.argv[1]
    assert mode in MODES, mode
    MODES[mode]()
