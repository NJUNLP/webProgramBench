"""Crater acceptance checks executed inside the Ground container.

Modes:
  network     DNS, PostgreSQL identity, HTTP entry point without HSTS
  business    native Sanctum session + Bearer login, company/role state, the
              customer/item/invoice/payment/PDF chain, invoice and password
              reset mail, retained exchange-rate/disk/mail endpoints, scheduler
              recurring invoice, and the absence of queue job tables
  persistent  stop/up keeps the business marker, the changed password and the
              installation marker
  fresh       website volume rebuild restores the declared seed and removes
              the previous business records
  serena      MCP find_symbol with the real Invoice symbol, tools/list must not
              expose the three disabled tools, bodies match /source
"""

import asyncio
import html
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import unquote

from website_checks import (
    EMAIL,
    PASSWORD,
    database,
    network as check_network,
    request,
    save,
    session,
)

BASE = "http://website.test"
MARKER = "wcs-crater-persistent"
CUSTOMER = "customer@mail.test"
CUSTOMER_PASSWORD = "customer-website-password"
DISABLED_PORTAL_CUSTOMER = "no-portal@mail.test"
CHANGED = "Changed-website-456!"
INVOICE_NUMBER = "WCS-ADAPT-INV-1"
PAYMENT_NUMBER = "WCS-ADAPT-PAY-1"
MAILU = "http://mail.test/api/hacker/v1"
EXCLUDED_TOOLS = {"search_for_pattern", "list_memories", "read_memory"}


# --------------------------------------------------------------------------- #
# API / session helpers


def json_session():
    """An anonymous client that asks Laravel for JSON error responses.

    The shared session() helper sends no Accept header, so a rejected login is
    redirected (302) to the SPA and follows to HTML 200. Failed-login checks
    need the framework's 422 validation response, exactly as the SPA's axios
    client requests it.
    """
    s = session()
    s.headers.update(
        {"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}
    )
    return s


def api(password=PASSWORD):
    s = session()
    s.headers.update(
        {"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}
    )
    r = s.post(
        BASE + "/api/v1/auth/login",
        json={
            "username": EMAIL,
            "password": password,
            "device_name": "wcs-crater-acceptance",
        },
    )
    assert r.status_code == 200, (r.status_code, r.text[:1000])
    s.headers["Authorization"] = "Bearer " + r.json()["token"]
    boot = request(s, "GET", "/api/v1/bootstrap").json()
    s.headers["company"] = str(boot["current_company"]["id"])
    return s, boot


def stateful_login(password=PASSWORD):
    s = session()
    s.headers.update(
        {
            "Accept": "application/json",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": BASE,
            "Referer": BASE + "/login",
        }
    )
    r = s.get(BASE + "/sanctum/csrf-cookie")
    assert r.status_code in (200, 204), (r.status_code, r.text[:300])
    token = s.cookies.get("XSRF-TOKEN")
    assert token, "sanctum csrf cookie was not issued"
    s.headers["X-XSRF-TOKEN"] = unquote(token)
    r = s.post(BASE + "/login", json={"email": EMAIL, "password": password})
    assert r.status_code in (200, 204), (r.status_code, r.text[:1000])
    me = request(s, "GET", "/api/v1/me").json()["data"]
    return s, me


def stateful_customer_cookies():
    s = session()
    s.headers.update(
        {
            "Accept": "application/json",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": BASE,
            "Referer": BASE + "/crater/customer/login",
        }
    )
    r = s.get(BASE + "/sanctum/csrf-cookie")
    assert r.status_code in (200, 204)
    token = s.cookies.get("XSRF-TOKEN")
    assert token
    s.headers["X-XSRF-TOKEN"] = unquote(token)
    return s


# --------------------------------------------------------------------------- #
# Mail helpers


def messages(recipient):
    r = session().get(f"{MAILU}/mailboxes/{recipient}/messages?per_page=1024")
    if r.status_code == 404:
        return []
    r.raise_for_status()
    body = r.json()
    return body.get("messages", [])


def message_detail(recipient, uid):
    r = session().get(
        f"{MAILU}/mailboxes/{recipient}/messages/{uid}"
        "?include_raw=true&include_attachments=true"
    )
    r.raise_for_status()
    return r.json()


def new_message(recipient, before, subject, fragment):
    for _ in range(240):
        for item in messages(recipient):
            if str(item["uid"]) in before:
                continue
            if item.get("subject") != subject:
                continue
            detail = message_detail(recipient, item["uid"])
            content = html.unescape(
                (detail.get("text") or "") + "\n" + (detail.get("html") or "")
            )
            if fragment in content:
                return detail
        time.sleep(0.25)
    raise AssertionError(
        f"no new {recipient} message with subject {subject!r} containing {fragment!r}"
    )


def message_link(detail, fragment):
    content = html.unescape(
        (detail.get("html") or "") + "\n" + (detail.get("text") or "")
    )
    for candidate in re.findall(r"http://website\.test/[^\s<>\"\)]+", content):
        if fragment in candidate:
            return candidate
    raise AssertionError(f"no application link containing {fragment!r}")


# --------------------------------------------------------------------------- #
# State assertions


def assert_initial(s, boot):
    user = boot["current_user"]
    assert user["email"] == EMAIL, user
    assert user["is_owner"] is True, user
    roles = {role.get("name") for role in user.get("roles", [])}
    assert "super admin" in roles, roles
    assert len(boot["current_user_abilities"]) == 47, len(
        boot["current_user_abilities"]
    )

    company = boot["current_company"]
    assert company["slug"] == "crater", company
    assert company["owner_id"] == user["id"], company
    settings = boot["current_company_settings"]
    assert str(settings["currency"]) == "1", settings
    assert settings["time_zone"] == "UTC", settings
    assert settings["language"] == "en", settings
    assert settings["save_pdf_to_disk"] == "YES", settings

    main = {item["name"] for item in boot["main_menu"]}
    assert {"Customers", "Invoices", "Payments", "Settings"} <= main, main
    assert "Modules" not in main, main
    setting = {item["name"] for item in boot["setting_menu"]}
    assert {"File Disk", "Mail Configuration"} <= setting, setting
    assert not {"Update App", "Backup", "Exchange Rate Provider"} & setting, setting

    user_id = database("select id from users where email=%s", (EMAIL,))[0][0]
    company_id = database("select id from companies where slug=%s", ("crater",))[0][0]
    assert database("select role from users where id=%s", (user_id,)) == [
        ("super admin",)
    ]
    assert database(
        "select count(*) from user_company where user_id=%s and company_id=%s",
        (user_id, company_id),
    ) == [(1,)]
    assert database(
        "select count(*) from roles where scope=%s and name=%s",
        (company_id, "super admin"),
    ) == [(1,)]
    assert database("select count(*) from abilities") == [(47,)]
    assert database(
        "select count(*) from permissions where scope=%s", (company_id,)
    ) == [(47,)]
    assert database(
        "select count(*) from assigned_roles where entity_id=%s and scope=%s",
        (user_id, company_id),
    ) == [(1,)]
    assert database(
        "select count(*) from payment_methods where company_id=%s", (company_id,)
    ) == [(4,)]
    assert database("select count(*) from units where company_id=%s", (company_id,)) == [
        (11,)
    ]
    assert database("select name,set_as_default from file_disks order by id") == [
        ("local_public", False),
        ("local_private", True),
    ]
    assert database("select id from currencies where code=%s", ("USD",)) == [(1,)]
    assert database("select count(*) from currencies") == [(71,)]
    assert database("select count(*) from countries") == [(246,)]
    assert database(
        "select option,value from company_settings where company_id=%s "
        "and option in ('currency','time_zone','language','save_pdf_to_disk') "
        "order by option",
        (company_id,),
    ) == [
        ("currency", "1"),
        ("language", "en"),
        ("save_pdf_to_disk", "YES"),
        ("time_zone", "UTC"),
    ]
    assert database(
        "select value from settings where option=%s", ("profile_complete",)
    ) == [("COMPLETED",)]
    return user_id, company_id


def installation_gate_reachable():
    r = session().get(BASE + "/login")
    assert r.status_code == 200, r.status_code
    expected = "/login"
    assert r.url.path == expected, (r.url.path, "installation gate is not satisfied")


# --------------------------------------------------------------------------- #
# Business flow


def business():
    # Native SPA (Sanctum stateful) login and native Bearer-token login are two
    # distinct authentication paths; both must work on the same account.
    spa, spa_user = stateful_login()
    assert spa_user["email"] == EMAIL, spa_user
    s, boot = api()
    user_id, company_id = assert_initial(s, boot)

    # Admin password reset: read the new message, use its token, then prove the
    # old password is rejected and the new one authenticates.
    #
    # Crater applies throttle:10,2 to this route while the
    # whole api group uses throttle:180,1. Numeric throttle middleware keys the
    # counter on the request signature only (user id or domain|ip), so all api
    # traffic shares this route's ten-request, two-minute budget. Run the reset
    # before the CRUD chain raises the shared counter. Keep throttling enabled.
    before = {str(message["uid"]) for message in messages(EMAIL)}
    r = s.post(BASE + "/api/v1/auth/password/email", json={"email": EMAIL})
    assert r.status_code == 200, (r.status_code, r.text[:1000])
    detail = new_message(
        EMAIL, before, "Reset Password Notification", "/reset-password/"
    )
    link = message_link(detail, "/reset-password/")
    token = link.rstrip("/").rsplit("/", 1)[1]
    r = s.post(
        BASE + "/api/v1/auth/reset/password",
        json={
            "email": EMAIL,
            "token": token,
            "password": CHANGED,
            "password_confirmation": CHANGED,
        },
    )
    assert r.status_code == 200, (r.status_code, r.text[:1000])
    r = json_session().post(
        BASE + "/api/v1/auth/login",
        json={
            "username": EMAIL,
            "password": PASSWORD,
            "device_name": "old-password-must-fail",
        },
    )
    assert r.status_code == 422, (r.status_code, r.text[:500])
    s, boot = api(CHANGED)
    assert boot["current_user"]["email"] == EMAIL

    # Laravel's api group advertises its quota headers; a single failure must
    # not lock the web login (the lockout threshold is five per minute).
    r = s.get(BASE + "/api/ping")
    assert r.status_code == 200
    assert r.headers.get("X-RateLimit-Limit") == "180", dict(r.headers)
    assert "X-RateLimit-Remaining" in r.headers, dict(r.headers)
    bad = session()
    bad.headers.update({"Accept": "application/json"})
    r = bad.post(BASE + "/login", json={"email": EMAIL, "password": "wrong-password"})
    assert r.status_code == 422, (r.status_code, r.text[:500])
    # The password was already changed by the reset closed loop above.
    good, _ = stateful_login(CHANGED)
    assert good.cookies.get("crater_session")

    # Retained read-only exchange-rate surface: no provider is configured, so
    # the shared forms fall back to a manually entered rate without calling an
    # external service.
    r = request(s, "GET", "/api/v1/currencies/1/active-provider")
    assert r.json().get("error") == "no_active_provider", r.text
    r = request(s, "GET", "/api/v1/currencies/2/exchange-rate")
    assert r.json().get("error") == "no_exchange_rate_available", r.text
    r = request(s, "GET", "/api/v1/used-currencies")
    assert r.json() == {"allUsedCurrencies": [], "activeUsedCurrencies": []}, r.text

    # File disks must be local-only in the UI/API surface.
    r = request(s, "GET", "/api/v1/disk/drivers")
    assert [driver["value"] for driver in r.json()["drivers"]] == ["local"], r.text
    # The mail page must still read the Compose-provided SMTP configuration.
    r = request(s, "GET", "/api/v1/mail/config")
    mail_config = r.json()
    assert mail_config["mail_driver"] == "smtp", mail_config
    assert mail_config["mail_host"] == "mail.test", mail_config
    assert str(mail_config["mail_port"]) == "25", mail_config

    # Tax type, customer with portal access, a disabled-portal customer, item.
    r = s.post(
        BASE + "/api/v1/tax-types",
        json={
            "name": MARKER + " tax",
            "percent": 10,
            "description": "WCS acceptance",
            "compound_tax": False,
        },
    )
    assert r.status_code in (200, 201), (r.status_code, r.text[:1000])
    tax_type_id = r.json()["data"]["id"]

    customer_payload = {
        "name": MARKER + " customer",
        "email": CUSTOMER,
        "password": CUSTOMER_PASSWORD,
        "currency_id": 1,
        "phone": "",
        "enable_portal": True,
    }
    r = s.post(BASE + "/api/v1/customers", json=customer_payload)
    assert r.status_code in (200, 201), (r.status_code, r.text[:1000])
    customer = r.json()["data"]
    customer_id = customer["id"]
    assert customer["enable_portal"] is True and customer["password_added"] is True

    r = s.post(
        BASE + "/api/v1/customers",
        json={
            "name": MARKER + " disabled portal",
            "email": DISABLED_PORTAL_CUSTOMER,
            "password": CUSTOMER_PASSWORD,
            "currency_id": 1,
            "enable_portal": False,
        },
    )
    assert r.status_code in (200, 201), (r.status_code, r.text[:1000])

    r = s.post(
        BASE + "/api/v1/items",
        json={"name": MARKER + " item", "price": 10000, "description": "WCS"},
    )
    assert r.status_code in (200, 201), (r.status_code, r.text[:1000])
    item_id = r.json()["data"]["id"]

    item = {
        "name": MARKER + " item",
        "description": "WCS acceptance line",
        "quantity": 1,
        "price": 10000,
        "discount_type": "fixed",
        "discount_val": 0,
        "discount": 0,
        "total": 10000,
        "tax": 0,
        "taxes": [],
    }
    invoice_payload = {
        "invoice_date": "2026-11-05",
        "due_date": "2026-11-12",
        "customer_id": customer_id,
        "invoice_number": INVOICE_NUMBER,
        "exchange_rate": 1,
        "discount_type": "fixed",
        "discount": 0,
        "discount_val": 0,
        "sub_total": 20000,
        "tax": 2000,
        "total": 22000,
        "template_name": "invoice1",
        "notes": MARKER + " invoice notes",
        "tax_per_item": "NO",
        "discount_per_item": "NO",
        "items": [dict(item, name=item["name"] + " A"), dict(item, name=item["name"] + " B")],
        "taxes": [
            {
                "name": MARKER + " tax",
                "tax_type_id": tax_type_id,
                "type": "GENERAL",
                "amount": 2000,
                "percent": 10,
                "compound_tax": False,
            }
        ],
    }
    r = s.post(BASE + "/api/v1/invoices", json=invoice_payload)
    assert r.status_code in (200, 201), (r.status_code, r.text[:2000])
    invoice = r.json()["data"]
    invoice_id = invoice["id"]
    unique_hash = invoice["unique_hash"]
    assert invoice["payment_module_enabled"] is False, invoice

    assert database(
        "select company_id,sub_total,tax,total,status,paid_status from invoices where id=%s",
        (invoice_id,),
    ) == [(company_id, 20000, 2000, 22000, "DRAFT", "UNPAID")]

    # The PDF is generated synchronously in the request thread (queue=sync).
    r = s.get(BASE + "/invoices/pdf/" + unique_hash)
    assert r.status_code == 200, (r.status_code, r.text[:500])
    assert r.headers["content-type"].startswith("application/pdf"), dict(r.headers)
    assert r.headers["content-disposition"].lower().startswith("inline"), dict(r.headers)
    assert r.content.startswith(b"%PDF-1.7"), r.content[:16]
    (Path("/workspace/results") / "invoice.pdf").write_bytes(r.content)
    assert database(
        "select fd.name, m.file_name from media m "
        "join file_disks fd on fd.id=(m.custom_properties::jsonb->>'file_disk_id')::int "
        "where m.model_type=%s and m.model_id=%s and m.collection_name=%s",
        ("Crater\\Models\\Invoice", invoice_id, "invoice"),
    ) == [("local_private", INVOICE_NUMBER + ".pdf")]

    # Invoice mail: only a message that appears after this trigger may count.
    before = {str(message["uid"]) for message in messages(CUSTOMER)}
    r = s.post(
        BASE + f"/api/v1/invoices/{invoice_id}/send",
        json={
            "from": "noreply@mail.test",
            "to": CUSTOMER,
            "subject": MARKER,
            "body": "WCS acceptance invoice body",
        },
    )
    assert r.status_code == 200, (r.status_code, r.text[:1000])
    assert database("select status from invoices where id=%s", (invoice_id,)) == [
        ("SENT",)
    ]
    detail = new_message(CUSTOMER, before, MARKER, "/customer/invoices/view/")
    assert CUSTOMER in json.dumps(detail), detail.get("to")
    assert "WCS acceptance invoice body" in json.dumps(detail)
    link = message_link(detail, "/customer/invoices/view/")
    r = session().get(link)
    assert r.status_code == 200, (r.status_code, link)
    assert database("select status from invoices where id=%s", (invoice_id,)) == [
        ("VIEWED",)
    ]

    # Payment closes the invoice; no jobs/failed_jobs tables exist, and the PDF
    # media row is already present from the synchronous job.
    payment_method_id = database(
        "select id from payment_methods where company_id=%s and name=%s",
        (company_id, "Cash"),
    )[0][0]
    r = s.post(
        BASE + "/api/v1/payments",
        json={
            "payment_date": "2026-11-05",
            "customer_id": customer_id,
            "invoice_id": invoice_id,
            "payment_method_id": payment_method_id,
            "payment_number": PAYMENT_NUMBER,
            "amount": 22000,
            "notes": MARKER + " payment",
        },
    )
    assert r.status_code in (200, 201), (r.status_code, r.text[:1000])
    payment_id = r.json()["data"]["id"]
    assert database(
        "select amount,company_id,invoice_id from payments where id=%s", (payment_id,)
    ) == [(22000, company_id, invoice_id)]
    assert database(
        "select sub_total,tax,total,due_amount,status,paid_status from invoices where id=%s",
        (invoice_id,),
    ) == [(20000, 2000, 22000, 0, "COMPLETED", "PAID")]
    assert database("select to_regclass('public.jobs'),to_regclass('public.failed_jobs')") == [
        (None, None)
    ]

    # Customer portal: the enabled customer can log in, the disabled one cannot.
    portal = stateful_customer_cookies()
    r = portal.post(
        BASE + "/crater/customer/login",
        json={"email": CUSTOMER, "password": CUSTOMER_PASSWORD},
    )
    assert r.status_code == 200, (r.status_code, r.text[:1000])
    me = request(portal, "GET", "/api/v1/crater/customer/me").json()["data"]
    assert me["email"] == CUSTOMER and me["enable_portal"] is True, me

    denied = stateful_customer_cookies()
    r = denied.post(
        BASE + "/crater/customer/login",
        json={"email": DISABLED_PORTAL_CUSTOMER, "password": CUSTOMER_PASSWORD},
    )
    assert r.status_code == 422, (r.status_code, r.text[:1000])
    assert "Customer portal not available" in r.text, r.text[:1000]

    # Scheduler: a per-minute recurring invoice must generate a draft invoice
    # without sending mail, then be removed so later assertions stay stable.
    starts_at = time.strftime(
        "%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - 90)
    )
    recurring_payload = {
        "starts_at": starts_at,
        "send_automatically": False,
        "customer_id": customer_id,
        "exchange_rate": 1,
        "discount_type": "fixed",
        "discount": 0,
        "discount_val": 0,
        "sub_total": 5000,
        "tax": 0,
        "total": 5000,
        "status": "ACTIVE",
        "frequency": "* * * * *",
        "limit_by": "NONE",
        "tax_per_item": "NO",
        "discount_per_item": "NO",
        "template_name": "invoice1",
        "notes": MARKER + " recurring",
        "items": [
            {
                "name": MARKER + " recurring item",
                "description": "scheduler line",
                "quantity": 1,
                "price": 5000,
                "discount_type": "fixed",
                "discount": 0,
                "discount_val": 0,
                "total": 5000,
                "tax": 0,
                "taxes": [],
            }
        ],
    }
    r = s.post(BASE + "/api/v1/recurring-invoices", json=recurring_payload)
    assert r.status_code in (200, 201), (r.status_code, r.text[:2000])
    recurring_id = r.json()["data"]["id"]
    generated = None
    for _ in range(75):
        rows = database(
            "select id,invoice_number from invoices where recurring_invoice_id=%s "
            "order by id",
            (recurring_id,),
        )
        if rows:
            generated = rows[0]
            break
        time.sleep(2)
    else:
        raise AssertionError("schedule:work did not generate the recurring invoice")
    assert database(
        "select total,company_id,customer_id from invoices where id=%s", (generated[0],)
    ) == [(5000, company_id, customer_id)]
    r = s.post(BASE + "/api/v1/recurring-invoices/delete", json={"ids": [recurring_id]})
    assert r.status_code == 200, (r.status_code, r.text[:1000])
    assert database("select count(*) from recurring_invoices where id=%s", (recurring_id,)) == [
        (0,)
    ]

    save(
        "business",
        {
            "sanctum_session_login": True,
            "bearer_token_login": True,
            "initial_owner_company_and_47_abilities": True,
            "menus_exclude_external_features": True,
            "rate_limit_headers_180_per_minute": True,
            "single_failed_login_recovered": True,
            "retained_exchange_rate_endpoints": True,
            "disk_drivers_local_only": True,
            "mail_config_smtp_mail_test": True,
            "customer_portal_enabled": True,
            "customer_portal_disabled_rejected": True,
            "invoice_number": INVOICE_NUMBER,
            "invoice_totals": {"sub_total": 20000, "tax": 2000, "total": 22000},
            "invoice_pdf": True,
            "payment_number": PAYMENT_NUMBER,
            "invoice_paid": True,
            "invoice_mail_new_message_and_public_link": True,
            "invoice_status_after_public_link": "VIEWED",
            "password_reset_mail_and_changed_password": True,
            "scheduler_generated_invoice": generated[1],
            "no_queue_job_tables": True,
            "item_id": item_id,
            "customer_id": customer_id,
            "invoice_id": invoice_id,
            "user_id": user_id,
            "company_id": company_id,
        },
    )


# --------------------------------------------------------------------------- #
# Persistent / fresh


def persistent():
    s, boot = api(CHANGED)
    assert_initial(s, boot)
    assert database("select count(*) from customers where email=%s", (CUSTOMER,)) == [
        (1,)
    ]
    assert database("select name from customers where email=%s", (CUSTOMER,)) == [
        (MARKER + " customer",)
    ]
    assert database(
        "select count(*) from invoices where invoice_number=%s and notes like %s",
        (INVOICE_NUMBER, "%" + MARKER + "%"),
    ) == [(1,)]
    assert database(
        "select sub_total,tax,total,due_amount,status,paid_status from invoices where invoice_number=%s",
        (INVOICE_NUMBER,),
    ) == [(20000, 2000, 22000, 0, "COMPLETED", "PAID")]
    assert database(
        "select value from settings where option=%s", ("profile_complete",)
    ) == [("COMPLETED",)]
    installation_gate_reachable()
    r = json_session().post(
        BASE + "/api/v1/auth/login",
        json={
            "username": EMAIL,
            "password": PASSWORD,
            "device_name": "original-password-must-fail",
        },
    )
    assert r.status_code == 422, (r.status_code, r.text[:500])
    save(
        "persistent",
        {
            "business_records_preserved": True,
            "changed_password_preserved": True,
            "installation_marker_preserved": True,
        },
    )


def fresh():
    s, boot = api(PASSWORD)
    user_id, company_id = assert_initial(s, boot)
    installation_gate_reachable()
    assert database("select count(*) from users") == [(1,)]
    assert database("select count(*) from companies") == [(1,)]
    assert database("select count(*) from customers") == [(0,)]
    assert database("select count(*) from invoices") == [(0,)]
    assert database("select count(*) from payments") == [(0,)]
    assert database("select count(*) from recurring_invoices") == [(0,)]
    assert database("select count(*) from tax_types where company_id=%s", (company_id,)) == [
        (0,)
    ]
    assert database("select count(*) from media") == [(0,)]
    assert database("select count(*) from payment_methods where company_id=%s", (company_id,)) == [
        (4,)
    ]
    assert database("select count(*) from units where company_id=%s", (company_id,)) == [
        (11,)
    ]
    assert database("select count(*) from currencies") == [(71,)]
    assert database("select count(*) from countries") == [(246,)]
    r = json_session().post(
        BASE + "/api/v1/auth/login",
        json={
            "username": EMAIL,
            "password": CHANGED,
            "device_name": "changed-password-must-fail-after-rebuild",
        },
    )
    assert r.status_code == 422, (r.status_code, r.text[:500])
    save(
        "fresh",
        {
            "business_records_removed": True,
            "declared_seed_restored": True,
            "original_credentials_restored": True,
            "changed_password_rejected": True,
            "installation_marker_recreated": True,
        },
    )


# --------------------------------------------------------------------------- #
# Serena


async def serena():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    probe = json.loads(Path("/workspace/probe.json").read_text())
    async with streamablehttp_client("http://serena.test:9121/mcp") as (
        read,
        write,
        _,
    ):
        async with ClientSession(read, write) as client:
            await client.initialize()
            tools = await client.list_tools()
            names = sorted(tool.name for tool in tools.tools)
            assert not (EXCLUDED_TOOLS & set(names)), names
            result = await client.call_tool(
                "find_symbol",
                {
                    "name_path_pattern": probe["symbol"],
                    "relative_path": probe["relative_path"],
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
            assert entries, result
            for entry in entries:
                assert entry["body"].strip() in (
                    Path("/source") / entry["relative_path"]
                ).read_text()
            save(
                "serena",
                {
                    "symbol": probe["symbol"],
                    "relative_path": probe["relative_path"],
                    "matches": len(entries),
                    "excluded_tools_absent": sorted(EXCLUDED_TOOLS),
                    "tools": names,
                    "bodies_match_ground_source": True,
                },
            )


if __name__ == "__main__":
    Path("/workspace/results").mkdir(exist_ok=True)
    mode = sys.argv[1]
    if mode == "network":
        check_network()
    elif mode == "serena":
        asyncio.run(serena())
    else:
        globals()[mode]()
