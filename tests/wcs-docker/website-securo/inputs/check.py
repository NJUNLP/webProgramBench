"""Securo acceptance checks executed inside the experiment's ground container.

Modes
-----
network     DNS, HTTP entry, PostgreSQL/pgvector and feature-switch facts.
business    Seed login, rate-limit headroom, registration, workspace invitation
            and role changes, accounts/transactions/CSV import/budgets/payees,
            transaction and invoice attachments, invoices, PDFs and share links.
async       Final records produced by the native Celery recurring tasks.
persistent  Business records and the changed administrator password survive
            ``wcs-exp stop/up``; initialization did not overwrite them.
fresh       A recreated website has no business records and restores the seed
            administrator, Personal/Business workspaces and default books.
serena      Runtime MCP find_symbol for both Python and TypeScript.

Mail is deliberately not exercised: the upstream source has no SMTP client and
``on_after_forgot_password`` is not overridden, so there is no delivery channel
to verify. The task must not claim a mail loop that the product cannot perform.
"""

import asyncio
import json
import socket
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import psycopg2

BASE = "http://website.test"
EMAIL = "owner@mail.test"
PASSWORD = "example-website-password"
CHANGED = "example-website-password-v2"
MEMBER = "member@mail.test"
MEMBER_PASSWORD = "member-example-password"
INVITEE = "invitee@mail.test"
INVITEE_PASSWORD = "invitee-example-password"
ADMIN_CREATED = "adminmade@mail.test"
ADMIN_CREATED_PASSWORD = "adminmade-password"
MARKER = "wcs-securo-marker"
CLIENT = MARKER + " client"
PROFILE = MARKER + " owner"
RESULTS = Path("/workspace/results")
DATABASE = {
    "host": "database",
    "port": 5432,
    "dbname": "website",
    "user": "website",
    "password": "website",
    "connect_timeout": 5,
}
PNG = b"\x89PNG\r\n\x1a\n" + b"wcs-securo-attachment-proof"
PDF = b"%PDF-1.4\n% WCS securo attachment proof\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
OFFICE = b"PK\x03\x04wcs-securo-office-format"


def save(name, data):
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / (name + ".json")).write_text(
        json.dumps(data, ensure_ascii=False, indent=2)
    )
    print(json.dumps(data, ensure_ascii=False), flush=True)


def client():
    return httpx.Client(trust_env=False, follow_redirects=True, timeout=60)


def call(session, method, path, **kwargs):
    return session.request(method, BASE + path, **kwargs)


def ok(session, method, path, **kwargs):
    response = call(session, method, path, **kwargs)
    assert response.is_success, (
        method,
        path,
        response.status_code,
        response.text[:2000],
    )
    return response


def login(email=EMAIL, password=PASSWORD):
    response = client().post(
        BASE + "/api/auth/login",
        data={"username": email, "password": password},
    )
    assert response.status_code == 200, (response.status_code, response.text[:1000])
    session = client()
    session.headers["Authorization"] = "Bearer " + response.json()["access_token"]
    return session


def headers(workspace_id):
    return {"X-Workspace-Id": str(workspace_id)}


def db_rows(sql, args=()):
    with psycopg2.connect(**DATABASE) as connection:
        with connection.cursor() as cursor:
            cursor.execute(sql, args)
            return cursor.fetchall()


def db_one(sql, args=()):
    rows = db_rows(sql, args)
    return rows[0] if rows else None


def today():
    return datetime.now(timezone.utc).date()


def workspaces(session):
    return ok(session, "GET", "/api/workspaces").json()


def split_workspaces(session):
    rows = workspaces(session)
    personal = next(row for row in rows if row["kind"] == "personal")
    business = next(row for row in rows if row["kind"] == "business")
    return personal, business


def initial_state(session):
    personal, business = split_workspaces(session)
    assert personal["role"] == "owner", personal
    assert business["role"] == "owner", business
    assert "invoices" in business["enabled_modules"], business["enabled_modules"]
    assert "invoices" not in personal["enabled_modules"], personal["enabled_modules"]
    assert db_one(
        "select count(*) from accounts where workspace_id=%s", (personal["id"],)
    )[0] >= 1
    assert db_one(
        "select count(*) from categories where workspace_id=%s", (personal["id"],)
    )[0] > 0
    assert db_one(
        "select count(*) from rules where workspace_id=%s", (personal["id"],)
    )[0] > 0
    return personal, business


def network():
    for host in ("website.test", "mail.test", "serena.test", "database"):
        assert socket.gethostbyname(host), host
    assert db_one("select current_database(), current_user") == ("website", "website")
    extensions = {row[0] for row in db_rows("select extname from pg_extension")}
    assert {"vector", "pgcrypto"} <= extensions, extensions

    anonymous = client()
    page = anonymous.get(BASE + "/")
    assert page.status_code == 200, page.status_code
    assert '<div id="root"></div>' in page.text
    assert not any(
        name.lower() == "strict-transport-security" for name in page.headers
    ), "plain HTTP entry must not send HSTS"
    assert ok(anonymous, "GET", "/api/health").json() == {"status": "healthy"}

    info = ok(anonymous, "GET", "/api/info").json()
    assert info["features"]["agents"] is False, info
    assert info["features"]["tesouro_direto"] is False, info
    assert ok(anonymous, "GET", "/api/setup/status").json()["has_users"] is True
    oidc = ok(anonymous, "GET", "/api/auth/oidc/config").json()
    assert oidc["enabled"] is False and oidc["local_auth_enabled"] is True, oidc
    providers = ok(anonymous, "GET", "/api/connections/providers").json()["providers"]
    assert providers and not any(provider["configured"] for provider in providers), providers
    assert anonymous.get(BASE + "/api/agents").status_code == 404

    session = login()
    fx = ok(session, "GET", "/api/fx-rates/status").json()
    assert fx["fx_sync_mode"] == "on_demand", fx
    save(
        "network",
        {
            "dns": True,
            "private_database": True,
            "pgvector_and_pgcrypto": sorted(extensions & {"vector", "pgcrypto"}),
            "spa_entry_without_hsts": True,
            "agents_disabled": True,
            "oidc_disabled": True,
            "bank_providers_unconfigured": [row["name"] for row in providers],
            "fx_mode": fx["fx_sync_mode"],
        },
    )


def business():
    # The experiment raises the native 5/60 s login window; more than five bad
    # attempts must still answer 400 (bad credentials), not 429.
    for attempt in range(8):
        response = client().post(
            BASE + "/api/auth/login",
            data={"username": EMAIL, "password": "wrong-password"},
        )
        assert response.status_code == 400, (attempt, response.status_code, response.text)

    session = login()
    personal, business_workspace = initial_state(session)
    personal_id = personal["id"]
    business_id = business_workspace["id"]
    current = ok(
        session, "GET", "/api/workspaces/current", headers=headers(business_id)
    ).json()
    assert current["id"] == business_id, current
    assert "invoices" in current["enabled_modules"], current

    # Open registration creates a real user with its own Personal workspace.
    registration = client().post(
        BASE + "/api/auth/register",
        json={
            "email": MEMBER,
            "password": MEMBER_PASSWORD,
            "preferences": {"language": "en", "currency_display": "USD"},
        },
    )
    assert registration.status_code == 201, (registration.status_code, registration.text[:1500])
    member = login(MEMBER, MEMBER_PASSWORD)
    member_workspaces = workspaces(member)
    assert len(member_workspaces) == 1, member_workspaces
    assert member_workspaces[0]["kind"] == "personal"

    # Owner invites a brand-new user with a password as viewer. The invite
    # creates the account and its Personal workspace synchronously.
    invited = ok(
        session,
        "POST",
        f"/api/workspaces/{business_id}/members",
        json={"email": INVITEE, "role": "viewer", "password": INVITEE_PASSWORD},
    ).json()
    member_id = invited["user_id"]
    assert invited["role"] == "viewer"
    invitee = login(INVITEE, INVITEE_PASSWORD)
    member_business = next(
        row for row in workspaces(invitee) if row["id"] == business_id
    )
    assert member_business["role"] == "viewer"

    # Site administrator creates an account through the admin area. The
    # admin path must accept the same @mail.test addresses as registration
    # and invitations, and must provision the user's Personal workspace.
    admin_created = ok(
        session,
        "POST",
        "/api/admin/users",
        json={
            "email": ADMIN_CREATED,
            "password": ADMIN_CREATED_PASSWORD,
            "is_superuser": False,
            "preferences": {"language": "en", "currency_display": "USD"},
        },
    ).json()
    assert admin_created["email"] == ADMIN_CREATED, admin_created
    admin_created_session = login(ADMIN_CREATED, ADMIN_CREATED_PASSWORD)
    admin_created_workspaces = workspaces(admin_created_session)
    assert len(admin_created_workspaces) == 1, admin_created_workspaces
    assert admin_created_workspaces[0]["kind"] == "personal", admin_created_workspaces

    account_payload = {
        "name": MARKER + " member account",
        "type": "checking",
        "balance": "0.00",
        "currency": "USD",
    }
    denied = invitee.post(
        BASE + "/api/accounts",
        json=account_payload,
        headers=headers(business_id),
    )
    assert denied.status_code == 403, (denied.status_code, denied.text[:1000])
    assert ok(
        session,
        "PATCH",
        f"/api/workspaces/{business_id}/members/{member_id}",
        json={"role": "editor"},
    ).json()["role"] == "editor"
    promoted = ok(
        invitee,
        "POST",
        "/api/accounts",
        json=account_payload,
        headers=headers(business_id),
    ).json()
    assert promoted["id"]
    assert ok(
        session,
        "PATCH",
        f"/api/workspaces/{business_id}/members/{member_id}",
        json={"role": "viewer"},
    ).json()["role"] == "viewer"
    assert (
        invitee.post(
            BASE + "/api/accounts",
            json=account_payload,
            headers=headers(business_id),
        ).status_code
        == 403
    )
    assert db_one(
        "select role from workspace_members where workspace_id=%s and user_id=%s",
        (business_id, member_id),
    ) == ("viewer",)

    # Personal workspace: accounts, transactions, attachments and CRUD.
    personal_account = ok(
        session,
        "POST",
        "/api/accounts",
        json={
            "name": MARKER + " personal account",
            "type": "checking",
            "balance": "100.00",
            "currency": "USD",
        },
        headers=headers(personal_id),
    ).json()
    personal_account_id = personal_account["id"]
    transaction = ok(
        session,
        "POST",
        "/api/transactions",
        json={
            "description": MARKER + " transaction",
            "amount": "42.50",
            "date": today().isoformat(),
            "type": "debit",
            "account_id": personal_account_id,
        },
        headers=headers(personal_id),
    ).json()
    transaction_id = transaction["id"]
    attachment = ok(
        session,
        "POST",
        f"/api/transactions/{transaction_id}/attachments",
        files={"file": ("wcs-proof.png", PNG, "image/png")},
        headers=headers(personal_id),
    ).json()
    downloaded = ok(
        session,
        "GET",
        f"/api/transactions/{transaction_id}/attachments/{attachment['id']}",
        headers=headers(personal_id),
    )
    assert downloaded.content == PNG
    rejected = session.post(
        BASE + f"/api/transactions/{transaction_id}/attachments",
        files={
            "file": (
                "wcs-proof.docx",
                OFFICE,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        headers=headers(personal_id),
    )
    assert rejected.status_code == 400, (rejected.status_code, rejected.text[:1000])
    ok(
        session,
        "PATCH",
        f"/api/transactions/{transaction_id}",
        json={"description": MARKER + " transaction updated", "notes": MARKER},
        headers=headers(personal_id),
    )
    temp_account = ok(
        session,
        "POST",
        "/api/accounts",
        json={"name": MARKER + " temp account", "type": "savings", "currency": "USD"},
        headers=headers(personal_id),
    ).json()
    ok(
        session,
        "PATCH",
        f"/api/accounts/{temp_account['id']}",
        json={"name": MARKER + " temp account updated"},
        headers=headers(personal_id),
    )
    ok(session, "DELETE", f"/api/accounts/{temp_account['id']}", headers=headers(personal_id))
    assert (
        session.get(
            BASE + f"/api/accounts/{temp_account['id']}",
            headers=headers(personal_id),
        ).status_code
        == 404
    )
    temp_transaction = ok(
        session,
        "POST",
        "/api/transactions",
        json={
            "description": MARKER + " temp transaction",
            "amount": "1.00",
            "date": today().isoformat(),
            "type": "debit",
            "account_id": personal_account_id,
        },
        headers=headers(personal_id),
    ).json()
    ok(
        session,
        "DELETE",
        f"/api/transactions/{temp_transaction['id']}",
        headers=headers(personal_id),
    )

    # CSV import: preview parses the file, import persists the rows.
    csv_text = (
        "date,description,amount,type\n"
        f"{today().isoformat()},{MARKER} imported,12.34,debit\n"
    )
    preview = ok(
        session,
        "POST",
        "/api/transactions/import/preview",
        files={"file": ("wcs-import.csv", csv_text.encode(), "text/csv")},
        headers=headers(personal_id),
    ).json()
    assert preview["detected_format"] == "csv", preview
    assert preview["transactions"], preview
    imported = ok(
        session,
        "POST",
        "/api/transactions/import",
        json={
            "account_id": personal_account_id,
            "transactions": preview["transactions"],
            "filename": "wcs-import.csv",
            "detected_format": "csv",
        },
        headers=headers(personal_id),
    ).json()
    assert imported["imported"] >= 1, imported

    # Budgets and payees.
    categories = ok(session, "GET", "/api/categories", headers=headers(personal_id)).json()
    assert categories
    month = today().replace(day=1)
    budget = ok(
        session,
        "POST",
        "/api/budgets",
        json={
            "category_id": categories[0]["id"],
            "amount": "50.00",
            "month": month.isoformat(),
        },
        headers=headers(personal_id),
    ).json()
    assert ok(
        session,
        "PATCH",
        f"/api/budgets/{budget['id']}",
        json={"amount": "75.00"},
        headers=headers(personal_id),
    ).json()["amount"] == "75.00"
    personal_payee = ok(
        session,
        "POST",
        "/api/payees",
        json={"name": MARKER + " personal payee", "type": "person"},
        headers=headers(personal_id),
    ).json()
    ok(session, "GET", f"/api/payees/{personal_payee['id']}/summary", headers=headers(personal_id))

    # Recurring transaction materialised later by the native Celery task.
    recurring = ok(
        session,
        "POST",
        "/api/recurring-transactions",
        json={
            "description": MARKER + " recurring",
            "amount": "9.99",
            "currency": "USD",
            "type": "debit",
            "frequency": "monthly",
            "start_date": today().isoformat(),
            "account_id": personal_account_id,
        },
        headers=headers(personal_id),
    ).json()

    # Business workspace: invoices, invoice PDFs, attachments and share links.
    settings = ok(session, "GET", "/api/invoices/settings", headers=headers(business_id)).json()
    assert settings["preset"] == "tracking" and settings["initial_state"] == "open", settings
    assert (
        session.get(BASE + "/api/invoices", headers=headers(personal_id)).status_code
        == 404
    ), "the invoices module must be unavailable in the personal workspace"
    payee = ok(
        session,
        "POST",
        "/api/payees",
        json={"name": CLIENT, "type": "company", "email": "billing@mail.test"},
        headers=headers(business_id),
    ).json()
    due = (today() + timedelta(days=7)).isoformat()
    draft = ok(
        session,
        "POST",
        "/api/invoices",
        json={
            "payee_id": payee["id"],
            "issue_date": today().isoformat(),
            "due_date": due,
            "currency": "USD",
            "as_draft": True,
            "lines": [
                {
                    "description": MARKER + " invoice",
                    "quantity": "1",
                    "unit_price": "120.00",
                }
            ],
        },
        headers=headers(business_id),
    ).json()
    assert draft["status"] == "draft" and draft["state"] == "draft", draft
    issued = ok(
        session, "POST", f"/api/invoices/{draft['id']}/issue", headers=headers(business_id)
    ).json()
    assert issued["status"] == "open" and issued["number"] is not None, issued
    pdf = ok(
        session, "GET", f"/api/invoices/{draft['id']}/pdf", headers=headers(business_id)
    )
    assert pdf.content.startswith(b"%PDF"), pdf.content[:20]
    invoice_attachment = ok(
        session,
        "POST",
        f"/api/invoices/{draft['id']}/attachments",
        files={"file": ("wcs-invoice.pdf", PDF, "application/pdf")},
        data={"kind": "bill"},
        headers=headers(business_id),
    ).json()
    invoice_download = ok(
        session,
        "GET",
        f"/api/invoices/{draft['id']}/attachments/{invoice_attachment['id']}",
        headers=headers(business_id),
    )
    assert invoice_download.content == PDF
    assert (
        session.post(
            BASE + f"/api/invoices/{draft['id']}/attachments",
            files={
                "file": (
                    "wcs-invoice.docx",
                    OFFICE,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
            data={"kind": "bill"},
            headers=headers(business_id),
        ).status_code
        == 400
    )

    shared = ok(
        session,
        "POST",
        "/api/invoices",
        json={
            "payee_id": payee["id"],
            "issue_date": today().isoformat(),
            "due_date": due,
            "currency": "USD",
            "lines": [
                {
                    "description": MARKER + " shared invoice",
                    "quantity": "1",
                    "unit_price": "50.00",
                }
            ],
        },
        headers=headers(business_id),
    ).json()
    assert shared["status"] == "open", shared
    share = ok(
        session,
        "POST",
        f"/api/invoices/{shared['id']}/share",
        headers=headers(business_id),
    ).json()
    assert share["path"] == f"/i/{share['token']}", share
    public = ok(client(), "GET", f"/api/public/invoices/{share['token']}").json()
    assert public["total"] == "50.00", public
    public_pdf = ok(client(), "GET", f"/api/public/invoices/{share['token']}/pdf")
    assert public_pdf.content.startswith(b"%PDF"), public_pdf.content[:20]
    ok(session, "DELETE", f"/api/invoices/{shared['id']}/share", headers=headers(business_id))
    assert client().get(BASE + f"/api/public/invoices/{share['token']}").status_code == 404
    voided = ok(
        session, "POST", f"/api/invoices/{shared['id']}/void", headers=headers(business_id)
    ).json()
    assert voided["status"] == "void" and voided["state"] == "void", voided

    schedule = ok(
        session,
        "POST",
        "/api/invoice-schedules",
        json={
            "name": MARKER + " schedule",
            "payee_id": payee["id"],
            "frequency": "monthly",
            "start_date": today().isoformat(),
            "lines": [
                {
                    "description": MARKER + " recurring invoice",
                    "quantity": "1",
                    "unit_price": "30.00",
                }
            ],
        },
        headers=headers(business_id),
    ).json()

    # Change the password and profile; later modes prove initialization does not
    # overwrite these values on stop/up.
    me = ok(session, "GET", "/api/users/me").json()
    preferences = dict(me.get("preferences") or {})
    preferences.update(
        {
            "language": "en",
            "date_format": "MM/DD/YYYY",
            "currency_display": "USD",
            "onboarding_completed": True,
            "display_name": PROFILE,
        }
    )
    changed = ok(
        session,
        "PATCH",
        "/api/users/me",
        json={"password": CHANGED, "preferences": preferences},
    ).json()
    assert changed["preferences"]["display_name"] == PROFILE, changed
    assert (
        client()
        .post(BASE + "/api/auth/login", data={"username": EMAIL, "password": PASSWORD})
        .status_code
        == 400
    )
    assert login(password=CHANGED)

    save(
        "created",
        {
            "personal": personal_id,
            "business": business_id,
            "account": personal_account_id,
            "transaction": transaction_id,
            "attachment": attachment["id"],
            "imported": imported["imported"],
            "budget": budget["id"],
            "payee": payee["id"],
            "client": CLIENT,
            "invoice": draft["id"],
            "invoice_number": issued["number"],
            "invoice_attachment": invoice_attachment["id"],
            "shared_invoice": shared["id"],
            "share_token": share["token"],
            "schedule": schedule["id"],
            "recurring": recurring["id"],
            "member": member_id,
            "member_email": INVITEE,
            "profile": PROFILE,
        },
    )
    save(
        "business",
        {
            "seed_login_and_two_workspaces": True,
            "continuous_login_attempts": 8,
            "open_registration": True,
            "invite_with_password_creates_user": True,
            "invitation_and_role_changes": ["viewer", "editor", "viewer"],
            "viewer_write_rejected": True,
            "account_crud": True,
            "transaction_crud": True,
            "transaction_attachment_upload_download": True,
            "office_extension_rejected": True,
            "csv_import_preview_and_import": True,
            "budget_create_update": True,
            "payee_create_and_summary": True,
            "invoice_draft_issue": True,
            "invoice_pdf": True,
            "invoice_attachment_upload_download": True,
            "invoice_public_share_and_revoke": True,
            "invoice_void_transition": True,
            "invoice_schedule_created": True,
            "password_and_profile_changed": True,
            "email_applicable": False,
            "email_reason": "source has no SMTP/mail client and no reset-token delivery hook",
        },
    )


def async_results():
    created = json.loads((RESULTS / "created.json").read_text())
    generated = db_one(
        "select count(*) from transactions where description=%s",
        (MARKER + " recurring",),
    )
    assert generated and generated[0] >= 1, generated
    invoices = db_rows(
        "select id::text, status, number from invoices where schedule_id=%s and sequence=1",
        (created["schedule"],),
    )
    assert invoices, "the recurring invoice task emitted no first-period invoice"
    invoice_id, status, number = invoices[0]
    assert status == "open" and number is not None, invoices[0]

    session = login(password=CHANGED)
    listed = ok(
        session, "GET", "/api/invoices", headers=headers(created["business"])
    ).json()
    assert any(row["id"] == invoice_id for row in listed), listed
    # The worker files the issued document itself through the shared
    # attachments volume (invoice_archive.file_issued_document). Downloading
    # that archive proves the volume is shared between api and worker, not
    # just that the task created a database row.
    attachments = ok(
        session,
        "GET",
        f"/api/invoices/{invoice_id}/attachments",
        headers=headers(created["business"]),
    ).json()
    archived = [row for row in attachments if row.get("is_primary")]
    assert archived, attachments
    archive_pdf = ok(
        session,
        "GET",
        f"/api/invoices/{invoice_id}/attachments/{archived[0]['id']}",
        headers=headers(created["business"]),
    )
    assert archive_pdf.content.startswith(b"%PDF"), archive_pdf.content[:20]
    save(
        "async",
        {
            "recurring_transaction_rows": generated[0],
            "recurring_invoice_id": invoice_id,
            "recurring_invoice_status": status,
            "visible_through_api": True,
            "worker_filed_archive_pdf": True,
        },
    )


def persistent():
    created = json.loads((RESULTS / "created.json").read_text())
    session = login(password=CHANGED)
    me = ok(session, "GET", "/api/users/me").json()
    assert me["preferences"]["display_name"] == created["profile"], me
    assert (
        client()
        .post(BASE + "/api/auth/login", data={"username": EMAIL, "password": PASSWORD})
        .status_code
        == 400
    ), "initialization overwrote the changed administrator password"
    assert db_one(
        "select count(*) from transactions where id=%s", (created["transaction"],)
    )[0] == 1
    downloaded = ok(
        session,
        "GET",
        f"/api/transactions/{created['transaction']}/attachments/{created['attachment']}",
        headers=headers(created["personal"]),
    )
    assert downloaded.content == PNG
    assert db_one(
        "select count(*) from transactions where description like %s",
        (MARKER + " imported%",),
    )[0] >= 1
    invoice = ok(
        session,
        "GET",
        f"/api/invoices/{created['invoice']}",
        headers=headers(created["business"]),
    ).json()
    assert invoice["status"] == "open" and invoice["number"] == created["invoice_number"]
    assert ok(
        session,
        "GET",
        f"/api/invoices/{created['invoice']}/pdf",
        headers=headers(created["business"]),
    ).content.startswith(b"%PDF")
    assert ok(
        session,
        "GET",
        f"/api/invoices/{created['invoice']}/attachments/{created['invoice_attachment']}",
        headers=headers(created["business"]),
    ).content == PDF
    members = ok(
        session,
        "GET",
        f"/api/workspaces/{created['business']}/members",
        headers=headers(created["business"]),
    ).json()
    assert next(row for row in members if row["email"] == created["member_email"])[
        "role"
    ] == "viewer"
    assert db_one("select count(*) from budgets where id=%s", (created["budget"],))[0] == 1
    save(
        "persistent",
        {
            "password_profile_transaction_attachment_invoice_and_role_preserved": True,
            "initialization_did_not_overwrite": True,
        },
    )


def fresh():
    session = login()
    assert (
        client()
        .post(BASE + "/api/auth/login", data={"username": EMAIL, "password": CHANGED})
        .status_code
        == 400
    ), "a rebuilt website must restore the initial administrator password"
    personal, business = initial_state(session)
    assert len(workspaces(session)) == 2
    assert db_one("select count(*) from users")[0] == 1
    assert db_one("select count(*) from users where email=%s", (MEMBER,))[0] == 0
    assert db_one("select count(*) from users where email=%s", (INVITEE,))[0] == 0
    assert db_one("select count(*) from users where email=%s", (ADMIN_CREATED,))[0] == 0
    assert db_one(
        "select count(*) from transactions where description like %s",
        (MARKER + "%",),
    )[0] == 0
    assert db_one("select count(*) from invoices")[0] == 0
    assert db_one("select count(*) from invoice_schedules")[0] == 0
    assert db_one("select count(*) from budgets")[0] == 0
    assert db_one("select count(*) from payees")[0] == 0
    assert db_one(
        "select count(*) from accounts where workspace_id=%s", (personal["id"],)
    )[0] == 1
    assert db_one(
        "select name from accounts where workspace_id=%s", (personal["id"],)
    )[0] == "Wallet"
    assert db_one(
        "select count(*) from categories where workspace_id=%s", (personal["id"],)
    )[0] > 0
    assert db_one(
        "select count(*) from rules where workspace_id=%s", (personal["id"],)
    )[0] > 0
    assert "invoices" in business["enabled_modules"]
    save(
        "fresh",
        {
            "marker_records_absent": True,
            "seed_user_and_workspaces_restored": True,
            "default_wallet_categories_rules_restored": True,
            "initial_password_restored": True,
        },
    )


async def serena():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    probe = json.loads(Path("/workspace/probe.json").read_text())
    async with streamablehttp_client("http://serena.test:9121/mcp") as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            assert not names & {
                "search_for_pattern",
                "list_memories",
                "read_memory",
            }, sorted(names)
            results = {}
            for relative_path, symbol in (
                (probe["relative_path"], probe["symbol"]),
                (
                    "frontend/src/hooks/use-auto-update-check.ts",
                    "useAutoUpdateCheck",
                ),
            ):
                result = await session.call_tool(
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
                    for item in result.content
                    if item.type == "text"
                    for entry in json.loads(item.text)
                ]
                assert entries, (relative_path, symbol)
                for entry in entries:
                    assert (
                        entry["body"].strip()
                        in (Path("/source") / entry["relative_path"]).read_text()
                    )
                results[symbol] = len(entries)
    save(
        "serena",
        {
            "python_symbol": probe["symbol"],
            "typescript_symbol": "useAutoUpdateCheck",
            "matches": results,
            "bodies_match_ground_source": True,
            "disabled_tools_absent": True,
        },
    )


def run():
    mode = sys.argv[1]
    if mode == "network":
        network()
    elif mode == "business":
        business()
    elif mode == "async":
        async_results()
    elif mode == "persistent":
        persistent()
    elif mode == "fresh":
        fresh()
    elif mode == "serena":
        asyncio.run(serena())
    else:
        raise SystemExit(f"unknown mode: {mode}")


if __name__ == "__main__":
    run()
