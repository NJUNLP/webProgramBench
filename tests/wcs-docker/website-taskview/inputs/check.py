"""Container-side acceptance checks for the TaskView website scene.

Modes: network, business, persistent, fresh, serena, browser.

Everything runs inside the experiment ground container.  Business state is
created through TaskView's own HTTP API and verified in PostgreSQL; mail is
read from this experiment's Mailu Hacker API and each message is checked as a
*new* message that arrived after the trigger, then its HTTP link is visited.
"""

import asyncio
import base64
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from website_checks import BASE, database, request, save, session

OWNER_EMAIL = "owner@mail.test"
OWNER_PASSWORD = "example-website-password"
OWNER_CHANGED = "changed-website-password"
MAGIC_PASSWORD = "magic-website-password"
REG_PASSWORD = "registered-website-password"
MEMBER_EMAIL = "member@mail.test"
MARKER = "wcs-taskview-record"
RESULTS = Path("/workspace/results")
PROBE = Path("/workspace/probe.json")
RUN = str(int(time.time()))

EXCLUDED_REQUEST_PREFIXES = (
    "/module/sso",
    "/module/integrations",
    "/module/messaging",
    "/module/oauth",
    "/module/notifications/connection-token",
    "/module/notifications/device",
)
REQUIRED_TABLES = (
    "tv_auth.users",
    "tv_auth.organizations",
    "tv_auth.organization_members",
    "tasks.goals",
    "tasks.tasks",
    "collaboration.users",
    "tasks.sprints",
    "tasks.time_entries",
)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def wait_http(path="/", timeout=180):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            response = session().get(BASE + path, timeout=10)
            if response.status_code < 500:
                return response
            last = response.status_code
        except Exception as error:  # noqa: BLE001 - readiness probe
            last = repr(error)
        time.sleep(1)
    raise AssertionError(f"{BASE}{path} never became ready: {last}")


def body(response):
    document = response.json()
    return document.get("response", document)


def must(response, expected=200):
    assert response.status_code == expected, (response.status_code, response.text[:2000])
    return response


def client(access=None):
    instance = session()
    if access:
        instance.headers["Authorization"] = "Bearer " + access
    return instance


def login(email, password):
    instance = session()
    response = must(
        instance.post(
            BASE + "/module/auth/login", json={"login": email, "password": password}
        )
    )
    document = response.json()
    assert document.get("access"), document
    instance.headers["Authorization"] = "Bearer " + document["access"]
    return instance, document


def owner_login():
    """Fresh instances use the declared password; later runs use the changed one."""
    try:
        return login(OWNER_EMAIL, OWNER_PASSWORD)
    except AssertionError:
        return login(OWNER_EMAIL, OWNER_CHANGED)


def dsn_ok():
    return database("select current_database(), current_user")


def rows(sql, args=()):
    return database(sql, args)


def one(sql, args=()):
    result = rows(sql, args)
    return result[0] if result else None


def personal_workspace(user_id):
    return one(
        "select o.id, o.slug, o.is_personal, m.role from tv_auth.organizations o "
        "join tv_auth.organization_members m on m.organization_id = o.id "
        "where o.owner_id = %s and o.is_personal = 1",
        (user_id,),
    )


def inbox_of(organization_id):
    return one(
        "select id, name, is_inbox from tasks.goals "
        "where organization_id = %s and is_inbox",
        (organization_id,),
    )


def user_by_email(email):
    return one(
        "select id, login, email, block from tv_auth.users where email = %s", (email,)
    )


# --------------------------------------------------------------------------
# Mail
# --------------------------------------------------------------------------
def mailbox(email):
    try:
        response = session().get(
            "http://mail.test/api/hacker/v1/mailboxes/" + email + "/messages?per_page=1024",
            timeout=30,
        )
    except Exception:  # noqa: BLE001 - mailbox may not exist yet
        return []
    if response.status_code == 404:
        return []
    response.raise_for_status()
    return response.json().get("messages", [])


def uids(email):
    return {str(message["uid"]) for message in mailbox(email)}


def new_mail(email, before, predicate, timeout=180, label=""):
    """Wait for a *new* message and return it. Existing mail never counts."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for message in mailbox(email):
            if str(message["uid"]) in before:
                continue
            text = "\n".join(
                part
                for part in (message.get("text"), message.get("html"), message.get("subject"))
                if part
            )
            if predicate(message, text):
                save(
                    "mail-" + label,
                    {
                        "uid": message["uid"],
                        "subject": message.get("subject"),
                        "to": message.get("to"),
                        "is_new_message": True,
                    },
                )
                return message, text
        time.sleep(1)
    raise AssertionError(f"no new business email for {label or email} on {email}")


def visit(path):
    return session().get(path if path.startswith("http") else BASE + path, timeout=30)


# --------------------------------------------------------------------------
# Modes
# --------------------------------------------------------------------------
def network():
    wait_http("/")
    for host in ("website.test", "mail.test", "serena.test", "database"):
        import socket

        assert socket.gethostbyname(host)
    assert dsn_ok() == [("website", "website")]
    page = request(session(), "GET", "/")
    assert not page.headers.get("Strict-Transport-Security")
    assert page.status_code == 200

    options = must(session().get(BASE + "/module/auth/login-options")).json()
    assert options == {
        "magicLink": True,
        "password": True,
        "sso": False,
        "socialProviders": [],
        "publicRegistration": True,
    }, options

    config = must(session().get(BASE + "/config.js")).text
    assert 'apiUrl: "http://website.test"' in config, config

    for table in REQUIRED_TABLES:
        assert one("select to_regclass(%s)", (table,))[0] == table
    save(
        "network",
        {
            "same_origin_api": True,
            "sso_disabled_by_login_methods": True,
            "social_providers_empty": True,
            "runtime_config_points_to_experiment_origin": True,
            "private_database": True,
            "http_without_hsts": True,
            "tables": list(REQUIRED_TABLES),
        },
    )


def business():
    owner, owner_doc = owner_login()
    owner_id = owner_doc["userData"]["id"]
    owner_row = one(
        "select id, login, email, block from tv_auth.users where id = %s", (owner_id,)
    )
    assert owner_row[2] == OWNER_EMAIL and owner_row[3] == 0, owner_row

    workspace = personal_workspace(owner_id)
    assert workspace, "personal organization with an owner membership is missing"
    org_id, org_slug, is_personal, role = workspace
    assert is_personal == 1 and role == "owner", workspace
    inbox = inbox_of(org_id)
    assert inbox and inbox[2] is True, "Inbox goal missing in the personal workspace"

    goals = body(must(owner.get(BASE + "/module/goals", params={"organizationId": org_id})))
    assert any(goal["id"] == inbox[0] for goal in goals), goals

    # --- project, list, task, tag, kanban --------------------------------
    goal = body(
        must(
            owner.post(
                BASE + "/module/goals",
                json={
                    "name": MARKER,
                    "description": "WCS adaptation record",
                    "organizationId": org_id,
                },
            )
        )
    )
    goal_id = goal["id"]
    assert goal_id
    assert any(
        item["name"] == MARKER
        for item in body(
            must(owner.get(BASE + "/module/goals", params={"organizationId": org_id}))
        )
    )

    goal_list = body(
        must(
            owner.post(
                BASE + "/module/goal_lists",
                json={"name": MARKER + "-list", "description": "list", "goalId": goal_id},
            )
        )
    )
    if isinstance(goal_list, list):
        goal_list = goal_list[0]
    list_id = goal_list["id"]

    task = body(
        must(
            owner.post(
                BASE + "/module/tasks",
                json={
                    "goalId": goal_id,
                    "description": MARKER + "-task",
                    "goalListId": list_id,
                },
            )
        )
    )
    task_id = task["id"]
    assert task_id

    tag = body(
        must(
            owner.post(
                BASE + "/module/tags",
                json={"name": MARKER + "-tag", "color": "#3366ff", "goalId": goal_id},
            )
        )
    )
    tag_id = tag["id"]
    assert body(
        must(owner.patch(BASE + "/module/tags/toggle", json={"tagId": tag_id, "taskId": task_id}))
    )["action"] in ("add", "delete")

    tasks = body(
        must(
            owner.get(
                BASE + "/module/tasks",
                params={
                    "goalId": goal_id,
                    "componentId": -1401,
                    # The API treats page as a zero-based offset multiplier
                    # (offset = page * 30), so the first page is 0.
                    "page": 0,
                    "showCompleted": 0,
                    "firstNew": 0,
                },
            )
        )
    )
    listed = next(item for item in tasks if item["id"] == task_id)
    assert listed["description"] == MARKER + "-task"
    assert tag_id in listed.get("tags", []), listed

    statuses = body(must(owner.post(BASE + "/module/kanban/fetch-statuses", json={"goalId": goal_id})))
    assert statuses, "default kanban statuses missing"
    body(must(owner.post(BASE + "/module/kanban/add-status", json={"goalId": goal_id, "name": MARKER + "-col"})))

    # --- sprint, time tracking, analytics --------------------------------
    sprint = body(
        must(
            owner.post(
                BASE + "/module/sprints",
                json={
                    "goalId": goal_id,
                    "name": MARKER + "-sprint",
                    "startDate": "2026-01-05",
                    "endDate": "2026-01-18",
                },
            )
        )
    )
    sprint_id = sprint["id"]
    sprint_list = body(must(owner.get(BASE + "/module/sprints/%d" % goal_id)))
    assert any(item["id"] == sprint_id for item in sprint_list), sprint_list

    entry = body(
        must(
            owner.post(
                BASE + "/module/time-tracking/entries",
                json={
                    "taskId": task_id,
                    "startedAt": "2026-01-01T09:00:00.000Z",
                    "endedAt": "2026-01-01T10:30:00.000Z",
                    "description": MARKER + "-time",
                    "billable": True,
                },
            )
        )
    )
    entry_id = entry["id"]
    entries = body(
        must(owner.get(BASE + "/module/time-tracking/entries", params={"goalId": goal_id}))
    )
    assert any(item["id"] == entry_id for item in entries), entries

    sections = must(
        owner.get(
            BASE + "/module/analytics/sections",
            params={
                "scope": "project",
                "organizationId": org_id,
                "goalId": goal_id,
                "period": "30d",
            },
        )
    )
    assert sections.status_code == 200 and body(sections) is not None

    # --- billing + invoices ----------------------------------------------
    seller = body(
        must(
            owner.post(
                BASE + "/module/billing/sellers",
                json={
                    "organizationId": org_id,
                    "name": MARKER + "-seller",
                    "legalName": "WCS Seller LLC",
                    "address": "1 Experiment Street",
                    "email": "seller@mail.test",
                    "phone": "+10000000000",
                    "logoUrl": "",
                    "currencyCode": "USD",
                    "bank": {
                        "bankName": "WCS Bank",
                        "accountNumber": "12345678",
                        "iban": "US00WCS0000000001",
                        "swift": "WCSBUS33",
                        "correspondentAccount": "00000001",
                    },
                    "requisites": [{"key": "vat", "label": "VAT", "value": "US000"}],
                    "defaultTerms": "net14",
                    "taxNote": "",
                },
            )
        )
    )
    counterparty = body(
        must(
            owner.post(
                BASE + "/module/billing/counterparties",
                json={
                    "organizationId": org_id,
                    "kind": "organization",
                    "name": MARKER + "-counterparty",
                    "legalName": "WCS Counterparty LLC",
                    "address": "2 Experiment Street",
                    "email": "counterparty@mail.test",
                    "phone": "+10000000001",
                    "contactPerson": "WCS",
                    "requisites": [],
                },
            )
        )
    )
    invoice = body(
        must(
            owner.post(
                BASE + "/module/invoices",
                json={
                    "organizationId": org_id,
                    "goalId": goal_id,
                    "sellerId": seller["id"],
                    "counterpartyId": counterparty["id"],
                    "number": MARKER + "-inv-" + RUN,
                    "reference": MARKER,
                    "currencyCode": "USD",
                    "issueDate": "2026-01-02",
                    "paymentTerms": "net14",
                    "dueDate": "2026-01-16",
                    "periodFrom": None,
                    "periodTo": None,
                    "discountType": "percent",
                    "discountValue": 0,
                    "taxRate": 0,
                    "taxExempt": True,
                    "taxNote": "",
                    "notes": MARKER,
                    "terms": "",
                    "lines": [
                        {
                            "taskId": None,
                            "description": MARKER + "-line",
                            "unit": "service",
                            "quantity": 1,
                            "unitPrice": 100,
                        }
                    ],
                },
            )
        )
    )
    invoice_id = invoice["id"]
    invoices = body(must(owner.get(BASE + "/module/invoices", params={"organizationId": org_id})))
    assert any(item["id"] == invoice_id for item in invoices), invoices
    must(owner.get(BASE + "/module/invoices/%d" % invoice_id))

    # --- persistence evidence in PostgreSQL ------------------------------
    assert one("select name, organization_id from tasks.goals where id = %s", (goal_id,)) == (
        MARKER,
        org_id,
    )
    assert one("select description, goal_id from tasks.tasks where id = %s", (task_id,)) == (
        MARKER + "-task",
        goal_id,
    )
    assert one("select name from tasks.tags where id = %s", (tag_id,)) == (MARKER + "-tag",)
    assert one("select count(*) from tasks.tasks_to_tags where task_id = %s and tag_id = %s", (task_id, tag_id))[0] == 1
    assert one("select name from tasks.sprints where id = %s", (sprint_id,)) == (MARKER + "-sprint",)
    assert one("select description from tasks.time_entries where id = %s", (entry_id,)) == (MARKER + "-time",)
    assert one("select number, status from tv_billing.invoices where id = %s", (invoice_id,)) == (
        MARKER + "-inv-" + RUN,
        "draft",
    )

    # --- Magic Link registration and login -------------------------------
    magic_email = f"wcs-magic-{RUN}@mail.test"
    before = uids(magic_email)
    must(session().post(BASE + "/module/auth/send-login-code", json={"email": magic_email}))
    message, text = new_mail(
        magic_email,
        before,
        lambda item, value: "code" in (item.get("subject") or "").lower(),
        label="magic-code",
    )
    assert magic_email in (message.get("to") or ""), message.get("to")
    code = re.search(r"\b(\d{6})\b", text)
    assert code, text[:500]
    tokens = must(
        session().post(
            BASE + "/module/auth/login-by-code",
            json={"email": magic_email, "code": code.group(1)},
        )
    ).json()
    assert tokens.get("access")
    magic_user = user_by_email(magic_email)
    assert magic_user and magic_user[3] == 0, magic_user
    magic_workspace = personal_workspace(magic_user[0])
    assert magic_workspace and magic_workspace[3] == "owner"
    assert inbox_of(magic_workspace[0]), "magic-link user has no Inbox"
    magic = client(tokens["access"])

    # --- Password registration with email confirmation -------------------
    reg_email = f"wcs-reg-{RUN}@mail.test"
    reg_login = f"wcsreg{RUN}"
    before = uids(reg_email)
    must(
        session().post(
            BASE + "/module/auth/registration",
            json={
                "email": reg_email,
                "password": REG_PASSWORD,
                "passwordRepeat": REG_PASSWORD,
                "login": reg_login,
            },
        )
    )
    assert user_by_email(reg_email)[3] == 1, "registration must create a blocked account"
    message, text = new_mail(
        reg_email,
        before,
        lambda item, value: "confirm" in (item.get("subject") or "").lower(),
        label="registration-confirm",
    )
    assert reg_email in (message.get("to") or ""), message.get("to")
    link = re.search(r"http://website\.test/module/auth/confirm/email/[^\s\"'<>]+", text)
    assert link, text[:1000]
    confirmation = must(visit(link.group(0)))
    assert "Success conformation" in confirmation.text
    assert user_by_email(reg_email)[3] == 0, "confirmation did not unblock the account"
    login(reg_email, REG_PASSWORD)

    # --- Password recovery for the initial account ----------------------
    before = uids(OWNER_EMAIL)
    must(session().post(BASE + "/module/auth/email/recovery", json={"email": OWNER_EMAIL}))
    message, text = new_mail(
        OWNER_EMAIL,
        before,
        lambda item, value: "remind password" in (item.get("subject") or "").lower(),
        label="password-recovery",
    )
    assert OWNER_EMAIL in (message.get("to") or ""), message.get("to")
    link = re.search(r"http://website\.test/login/\?resetCode=[^\s\"'<>]+", text)
    assert link, text[:1000]
    page = must(visit(link.group(0)))
    assert 'id="app"' in page.text, "reset link did not reach the SPA"
    reset_code = re.search(r"resetCode=([^&\s]+)", link.group(0)).group(1)
    must(
        session().post(
            BASE + "/module/auth/password/reset",
            json={
                "login": owner_row[1],
                "code": reset_code,
                "password": OWNER_CHANGED,
                "passwordRepeat": OWNER_CHANGED,
            },
        )
    )
    owner, owner_doc = login(OWNER_EMAIL, OWNER_CHANGED)
    assert owner_doc["userData"]["id"] == owner_id

    # --- Password change code for the magic-link account ----------------
    before = uids(magic_email)
    must(magic.post(BASE + "/module/auth/password/change/code"))
    message, text = new_mail(
        magic_email,
        before,
        lambda item, value: "password change" in (item.get("subject") or "").lower(),
        label="password-change-code",
    )
    assert magic_email in (message.get("to") or ""), message.get("to")
    change_code = re.search(r"code is ([A-Za-z0-9]+)", text)
    assert change_code, text[:500]
    must(
        magic.post(
            BASE + "/module/auth/password/change",
            json={
                "code": change_code.group(1),
                "password": MAGIC_PASSWORD,
                "passwordRepeat": MAGIC_PASSWORD,
            },
        )
    )
    login(magic_email, MAGIC_PASSWORD)

    # --- Project invitation, role assignment and access control --------
    before = uids(MEMBER_EMAIL)
    invite = body(
        must(
            owner.post(
                BASE + "/module/collaboration",
                json={"goalId": goal_id, "email": MEMBER_EMAIL},
            )
        )
    )
    assert invite and invite.get("email") == MEMBER_EMAIL, invite
    message, text = new_mail(
        MEMBER_EMAIL,
        before,
        lambda item, value: "invited you" in (item.get("subject") or "").lower(),
        label="project-invite",
    )
    assert MEMBER_EMAIL in (message.get("to") or ""), message.get("to")
    invite_link = re.search(r"http://website\.test/[^\s\"'<>]+", text)
    assert invite_link, text[:1000]
    assert invite_link.group(0) == f"http://website.test/{org_slug}/{goal_id}", invite_link.group(0)
    landing = must(visit(invite_link.group(0)))
    assert 'id="app"' in landing.text, "invite link did not reach the SPA"

    collaboration = body(must(owner.get(BASE + "/module/collaboration/%d" % goal_id)))
    member_row = next(item for item in collaboration if item["email"] == MEMBER_EMAIL)
    assert one(
        "select count(*) from collaboration.users where email = %s", (MEMBER_EMAIL,)
    )[0] == 1
    assert one(
        "select count(*) from tv_auth.organization_members where organization_id = %s and email = %s",
        (org_id, MEMBER_EMAIL),
    )[0] == 1

    # The invitee can sign in, but with no project role the task API denies.
    member_before = uids(MEMBER_EMAIL)
    must(session().post(BASE + "/module/auth/send-login-code", json={"email": MEMBER_EMAIL}))
    message, text = new_mail(
        MEMBER_EMAIL,
        member_before,
        lambda item, value: "code" in (item.get("subject") or "").lower(),
        label="member-magic-code",
    )
    member_code = re.search(r"\b(\d{6})\b", text)
    assert member_code, text[:500]
    member_tokens = must(
        session().post(
            BASE + "/module/auth/login-by-code",
            json={"email": MEMBER_EMAIL, "code": member_code.group(1)},
        )
    ).json()
    member = client(member_tokens["access"])
    params = {
        "goalId": goal_id,
        "componentId": -1401,
        "page": 0,
        "showCompleted": 0,
        "firstNew": 0,
    }
    assert member.get(BASE + "/module/tasks", params=params).status_code == 403, (
        "an invited collaborator without a role must not read project tasks"
    )

    role = body(
        must(
            owner.post(
                BASE + "/module/collaborationroles",
                json={"goalId": goal_id, "roleName": "WcsReader"},
            )
        )
    )
    role_id = role["id"]
    permissions = body(must(owner.get(BASE + "/module/collaborationroles/all-permissions")))
    wanted = [
        "component_can_watch_content",
        "task_can_watch_details",
        "task_can_watch_tags",
        "task_can_watch_assigned_users",
    ]
    selected = [item for item in permissions if item["name"] in wanted]
    assert any(item["name"] == "component_can_watch_content" for item in selected), permissions
    for item in selected:
        must(
            owner.patch(
                BASE + "/module/collaborationroles/role-permission",
                json={"permissionId": item["id"], "roleId": role_id},
            )
        )

    must(
        owner.patch(
            BASE + "/module/collaboration",
            json={"goalId": goal_id, "userId": member_row["id"], "roles": [role_id]},
        )
    )
    allowed = must(member.get(BASE + "/module/tasks", params=params))
    assert any(item["id"] == task_id for item in body(allowed)), body(allowed)
    assert one(
        "select count(*) from collaboration.users_to_roles where user_id = %s and role_id = %s",
        (member_row["id"], role_id),
    )[0] == 1

    # SSO admin routes follow AUTH_LOGIN_METHODS, like the SSO login routes. With
    # SSO disabled, /admin/metadata must stop before SsoController.parseMetadata
    # fetches the caller-supplied URL. A browser session passes
    # RequireTokenPermission, so the role guard alone would let an organization
    # admin make the server request an arbitrary https origin.
    sso_admin = owner.get(
        BASE + "/module/sso/admin/metadata", params={"url": "https://example.com/"}
    )
    assert sso_admin.status_code in (403, 404), (
        sso_admin.status_code,
        sso_admin.text[:200],
    )
    assert "Failed to fetch" not in sso_admin.text
    save(
        "sso-admin-disabled",
        {
            "status": sso_admin.status_code,
            "url": "https://example.com/",
            "body": sso_admin.text[:200],
        },
    )

    save(
        "created",
        {
            "owner_id": owner_id,
            "owner_login": owner_row[1],
            "organization_id": org_id,
            "organization_slug": org_slug,
            "inbox_id": inbox[0],
            "goal_id": goal_id,
            "list_id": list_id,
            "task_id": task_id,
            "tag_id": tag_id,
            "sprint_id": sprint_id,
            "time_entry_id": entry_id,
            "invoice_id": invoice_id,
            "invoice_number": MARKER + "-inv-" + RUN,
            "magic_email": magic_email,
            "reg_email": reg_email,
            "member_email": MEMBER_EMAIL,
            "role_id": role_id,
            "users": one("select count(*) from tv_auth.users")[0],
        },
    )
    save(
        "business",
        {
            "initial_account_and_personal_workspace": True,
            "project_list_task_tag_kanban": True,
            "sprint_time_tracking_analytics": True,
            "billing_and_invoice": True,
            "magic_link_user_created_with_workspace_and_inbox": True,
            "password_registration_email_confirmed": True,
            "password_recovery_link_used": True,
            "password_change_code_email_used": True,
            "project_invite_email_and_link": True,
            "invitee_denied_then_allowed_by_native_role": True,
            "sso_admin_routes_disabled_with_the_login_method": True,
        },
    )


def persistent():
    created = json.loads((RESULTS / "created.json").read_text())
    owner, document = login(OWNER_EMAIL, OWNER_CHANGED)
    assert document["userData"]["id"] == created["owner_id"]

    assert one(
        "select name, organization_id from tasks.goals where id = %s",
        (created["goal_id"],),
    ) == (MARKER, created["organization_id"])
    assert one(
        "select description from tasks.tasks where id = %s", (created["task_id"],)
    ) == (MARKER + "-task",)
    assert one(
        "select name from tasks.tags where id = %s", (created["tag_id"],)
    ) == (MARKER + "-tag",)
    assert one(
        "select name from tasks.sprints where id = %s", (created["sprint_id"],)
    ) == (MARKER + "-sprint",)
    assert one(
        "select number from tv_billing.invoices where id = %s", (created["invoice_id"],)
    ) == (created["invoice_number"],)
    assert one(
        "select description from tasks.time_entries where id = %s",
        (created["time_entry_id"],),
    ) == (MARKER + "-time",)
    assert one(
        "select count(*) from collaboration.users_to_roles where role_id = %s",
        (created["role_id"],),
    )[0] == 1
    assert one("select count(*) from tv_auth.users")[0] == created["users"], (
        "restart changed the account set; initialization must be idempotent"
    )
    assert user_by_email(created["magic_email"]) and user_by_email(created["reg_email"])
    login(created["reg_email"], REG_PASSWORD)
    save(
        "persistent",
        {
            "marker_and_related_records_preserved": True,
            "changed_password_preserved": True,
            "assigned_role_preserved": True,
            "initialization_skipped_existing_account": True,
        },
    )


def fresh():
    wait_http("/module/auth/login-options")
    owner, document = login(OWNER_EMAIL, OWNER_PASSWORD)
    owner_id = document["userData"]["id"]
    instance = session()
    assert instance.post(
        BASE + "/module/auth/login",
        json={"login": OWNER_EMAIL, "password": OWNER_CHANGED},
    ).status_code == 400

    assert one("select count(*) from tv_auth.users")[0] == 1, "rebuilt instance must hold only the seed account"
    assert one("select count(*) from tv_auth.organizations")[0] == 1
    assert user_by_email("test@mail.dest") is None
    workspace = personal_workspace(owner_id)
    assert workspace and workspace[3] == "owner"
    inbox = inbox_of(workspace[0])
    assert inbox and inbox[2] is True

    assert one("select count(*) from tasks.goals where name = %s", (MARKER,))[0] == 0
    assert one("select count(*) from tasks.tasks where description = %s", (MARKER + "-task",))[0] == 0
    assert one("select count(*) from tv_billing.invoices where reference = %s", (MARKER,))[0] == 0
    goals = body(must(owner.get(BASE + "/module/goals", params={"organizationId": workspace[0]})))
    assert all(goal["name"] != MARKER for goal in goals)
    save(
        "fresh",
        {
            "business_marker_absent": True,
            "seed_account_restored_with_declared_password": True,
            "personal_workspace_and_inbox_restored": True,
            "changed_password_not_restored": True,
        },
    )


async def serena():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    probe = json.loads(PROBE.read_text())
    targets = [
        (probe["relative_path"], probe["symbol"]),
        ("web/src/composables/useTaskViewMainUrl.ts", "useTaskViewMainUrl"),
    ]
    async with streamablehttp_client("http://serena.test:9121/mcp") as (read, write, _):
        async with ClientSession(read, write) as mcp:
            await mcp.initialize()
            # Repo rule: text search and memory reads are disabled through
            # serena/serena_config.yml excluded_tools; they must not be listed.
            tools = await mcp.list_tools()
            names = {tool.name for tool in tools.tools}
            forbidden = {"search_for_pattern", "list_memories", "read_memory"} & names
            assert not forbidden, sorted(forbidden)
            checked = []
            for relative_path, symbol in targets:
                result = await mcp.call_tool(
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
                    assert (
                        entry["body"].strip()
                        in (Path("/source") / entry["relative_path"]).read_text()
                    )
                checked.append({"relative_path": relative_path, "symbol": symbol, "matches": len(entries)})
    save(
        "serena",
        {
            "typescript_projects": checked,
            "api_and_web_indexed": len(checked) == 2,
            "bodies_match_ground_source": True,
            "excluded_tools_absent": sorted(forbidden) == [],
            "tool_count": len(names),
        },
    )


# --------------------------------------------------------------------------
# Browser: excluded-entry verification with real Chromium through CDP
# --------------------------------------------------------------------------
async def browser():
    import httpx
    import websockets

    wait_http("/")
    profile = tempfile.mkdtemp(prefix="wcs-taskview-cdp-")
    log = (RESULTS / "browser-chrome.log").open("w")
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
            "--host-resolver-rules=EXCLUDE website.test, MAP * ~NOTFOUND",
            "--remote-debugging-address=127.0.0.1",
            "--remote-debugging-port=9333",
            "--remote-allow-origins=*",
            "--user-data-dir=" + profile,
            "--window-size=1400,1000",
            "about:blank",
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
        env=dict(os.environ, HOME="/workspace", TMPDIR="/tmp"),
        start_new_session=True,
    )
    requests, responses = [], []
    try:
        pages = []
        for _ in range(200):
            try:
                tabs = httpx.get("http://127.0.0.1:9333/json", trust_env=False, timeout=10).json()
                pages = [tab for tab in tabs if tab.get("type") == "page"]
                if pages:
                    break
            except (httpx.HTTPError, ValueError):
                pass
            await asyncio.sleep(0.2)
        assert pages, "Chromium DevTools endpoint did not start"
        async with websockets.connect(pages[0]["webSocketDebuggerUrl"], max_size=40_000_000) as websocket:
            sequence = 0

            async def call(method, params=None):
                nonlocal sequence
                sequence += 1
                identifier = sequence
                await websocket.send(json.dumps({"id": identifier, "method": method, "params": params or {}}))
                while True:
                    message = json.loads(await websocket.recv())
                    event = message.get("method")
                    if event == "Network.requestWillBeSent":
                        requests.append(message["params"]["request"]["url"])
                    elif event == "Network.responseReceived":
                        responses.append(
                            (message["params"]["response"].get("url"), message["params"]["response"].get("status"))
                        )
                    if message.get("id") == identifier:
                        assert "error" not in message, message
                        return message.get("result", {})

            async def evaluate(expression):
                result = await call(
                    "Runtime.evaluate",
                    {"expression": expression, "returnByValue": True, "awaitPromise": True},
                )
                assert "exceptionDetails" not in result, result
                return result.get("result", {}).get("value")

            async def wait(expression, description, timeout=60):
                deadline = time.time() + timeout
                while time.time() < deadline:
                    try:
                        if await evaluate(expression):
                            return
                    except AssertionError:
                        pass
                    await asyncio.sleep(0.2)
                (RESULTS / "browser-failure.html").write_text(
                    await evaluate("document.documentElement.outerHTML")
                )
                raise AssertionError("browser timed out: " + description)

            async def navigate(path, ready=None):
                navigation = await call("Page.navigate", {"url": BASE + path})
                assert not navigation.get("errorText"), navigation
                await wait("document.readyState === 'complete'", path)
                if ready:
                    await wait(ready, ready)
                await asyncio.sleep(0.6)
                return await evaluate("document.documentElement.outerHTML")

            async def screenshot(name):
                data = await call("Page.captureScreenshot", {"format": "png"})
                (RESULTS / (name + ".png")).write_bytes(base64.b64decode(data["data"]))

            await call("Page.enable")
            await call("Runtime.enable")
            await call("Network.enable")
            await call("Network.setCacheDisabled", {"cacheDisabled": True})

            created = json.loads((RESULTS / "created.json").read_text())
            org_slug = created["organization_slug"]
            goal_id = created["goal_id"]

            login_dom = await navigate(
                "/login", "document.body.innerText.includes('Magic link')"
            )
            (RESULTS / "browser-login.html").write_text(login_dom)
            await screenshot("browser-login")
            assert "Magic link" in login_dom and "Password" in login_dom
            assert "Continue with Google" not in login_dom
            assert "Continue with GitHub" not in login_dom
            assert "SSO" not in login_dom

            # Sign in through the real password form (the default tab is Magic link).
            # The tabs are Reka UI triggers: a programmatic .click() does not activate
            # them, so dispatch a real mouse press/release at the trigger centre.
            tab = await evaluate(
                """(() => {
                  const item = [...document.querySelectorAll('button[role="tab"]')].find(
                    (node) => node.textContent.trim() === 'Password'
                  );
                  if (!item) return null;
                  const rect = item.getBoundingClientRect();
                  return [rect.x + rect.width / 2, rect.y + rect.height / 2];
                })()"""
            )
            assert tab, "password login tab is missing"
            for event in ("mousePressed", "mouseReleased"):
                await call(
                    "Input.dispatchMouseEvent",
                    {
                        "type": event,
                        "x": tab[0],
                        "y": tab[1],
                        "button": "left",
                        "clickCount": 1,
                    },
                )
            await wait(
                'document.querySelector(\'[data-testid="login-input"]\') !== null',
                "password form",
            )
            await evaluate(
                """(() => {
                  const set = (selector, value) => {
                    const field = document.querySelector(selector);
                    field.value = value;
                    field.dispatchEvent(new Event('input', {bubbles: true}));
                    field.dispatchEvent(new Event('change', {bubbles: true}));
                  };
                  set('[data-testid="login-input"]', %s);
                  set('[data-testid="password-input"]', %s);
                  document.querySelector('[data-testid="sign-in-button"]').click();
                  return true;
                })()"""
                % (json.dumps(OWNER_EMAIL), json.dumps(OWNER_CHANGED))
            )
            await wait(
                "location.pathname !== '/' && location.pathname !== '/login'",
                "sign in redirect",
            )

            organizations = await navigate(
                "/" + org_slug + "/organizations",
                "document.body.innerText.includes(" + json.dumps(org_slug) + ")",
            )
            (RESULTS / "browser-organizations.html").write_text(organizations)
            opened = await evaluate(
                """(() => {
                  const card = [...document.querySelectorAll('*')].find(
                    (node) => node.children.length === 0 && node.textContent.trim() === %s
                  );
                  if (!card) return false;
                  const clickable = card.closest('div.cursor-pointer') || card.parentElement;
                  clickable.click();
                  return true;
                })()"""
                % json.dumps(org_slug)
            )
            assert opened, "organization card was not found"
            await wait("document.body.innerText.includes('Members')", "organization modal")
            modal = await evaluate("document.body.innerText")
            (RESULTS / "browser-organization-modal.html").write_text(await evaluate("document.documentElement.outerHTML"))
            await screenshot("browser-organization-modal")
            assert "Members" in modal
            assert "SSO" not in modal

            project = await navigate(
                "/" + org_slug + "/" + str(goal_id),
                "document.body.innerText.includes('Webhooks')",
            )
            (RESULTS / "browser-project.html").write_text(project)
            await screenshot("browser-project")
            assert "Webhooks" in project
            assert "Integrations" not in project
            assert "Messengers" not in project

            account = await navigate(
                "/" + org_slug + "/account",
                "document.body.innerText.includes('API Tokens')",
            )
            (RESULTS / "browser-account.html").write_text(account)
            await screenshot("browser-account")
            assert "API Tokens" in account
            assert "Connected apps" not in account
            assert "Push" not in account

            # The settings hub renders packaged Iconify collections and the About
            # section links out to the vendor. Opening it proves the page loaded
            # without asking api.iconify.design for a missing icon set.
            # Section titles are CSS-uppercased ("ABOUT"), so match the row labels.
            settings = await navigate(
                "/" + org_slug + "/settings",
                "document.body.innerText.includes('GitHub repository')",
            )
            (RESULTS / "browser-settings.html").write_text(settings)
            await screenshot("browser-settings")
            assert "Docker Images" in settings
            assert "v1.56.0" in settings

            excluded_page = await navigate("/" + org_slug + "/" + str(goal_id) + "/integrations", "document.body.innerText.length > 0")
            (RESULTS / "browser-integrations-url.html").write_text(excluded_page)
            assert "Add Integration" not in excluded_page
            assert "Connect Repository" not in excluded_page

            consent = await navigate("/oauth/consent", "document.body.innerText.length > 0")
            (RESULTS / "browser-oauth-consent.html").write_text(consent)
            assert "Authorize" not in consent

            offending = [
                url
                for url in requests
                if any(prefix in url for prefix in EXCLUDED_REQUEST_PREFIXES)
            ]
            assert not offending, offending

            # The page must be self-contained: every real network request goes to
            # the experiment origin. Data and blob URLs are local document content.
            external = []
            for url in requests:
                if url.startswith(("data:", "blob:", "about:")):
                    continue
                parts = urlsplit(url)
                if parts.scheme not in ("http", "https"):
                    external.append(url)
                    continue
                if parts.hostname != "website.test":
                    external.append(url)
            assert not external, external

            (RESULTS / "browser-network.json").write_text(
                json.dumps({"requests": requests, "responses": responses}, indent=2)
            )
            save(
                "browser",
                {
                    "real_browser_login": True,
                    "login_page_without_sso_or_social": True,
                    "organization_settings_without_sso_tab": True,
                    "project_sidebar_keeps_webhooks_without_integrations_or_messaging": True,
                    "account_keeps_api_tokens_without_connected_apps": True,
                    "notification_settings_without_push": True,
                    "settings_about_section_renders": True,
                    "removed_routes_do_not_enter_excluded_flows": True,
                    "page_load_requests_no_excluded_endpoints": True,
                    "all_requests_use_the_experiment_origin": True,
                },
            )
    finally:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        log.close()


# --------------------------------------------------------------------------
if __name__ == "__main__":
    RESULTS.mkdir(parents=True, exist_ok=True)
    mode = sys.argv[1]
    if mode == "serena":
        asyncio.run(serena())
    elif mode == "browser":
        asyncio.run(browser())
    else:
        globals()[mode]()
