"""Ground-side checks for the Vikunja scene.

Modes (all run inside the Ground container, which shares ``/source`` with
Serena and reaches ``database`` directly):

  network     DNS/HTTP/PostgreSQL, zero-seed state, migrations, license row
  business    native registration + mail confirmation, roles, sharing,
              attachments, profile/password changes, TOTP lock/recovery
  protocols   WebSocket auth/subscription and MCP JSON-RPC with an API token
  browser     real Chromium (CDP) login, excluded/retained UI routes,
              mail-link confirmation/reset forms and retained UI mutations
  persistent  stop/up data and session survival
  fresh       website down -v returns to the zero-seed state
  isolated    second instance with the same domain/account stays separate
  serena      Go and TypeScript find_symbol plus disabled tool list
  schema      exported PostgreSQL catalog compared with the live database

Only the database, website, Mailu and Serena endpoints declared by support.py
are used.  No host ports, shared Mailu mailboxes or production resources are
touched.
"""

import asyncio
import base64
import fnmatch
import hashlib
import hmac
import html as html_module
import json
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

from website_checks import BASE, database, save, session

RESULTS = Path("/workspace/results")

OWNER = "wcs_owner"
MEMBER = "wcs_member"
OUTSIDER = "wcs_outsider"
TOTP_USER = "wcs_totp"
EMAIL = {
    OWNER: "owner@mail.test",
    MEMBER: "member@mail.test",
    OUTSIDER: "outsider@mail.test",
    TOTP_USER: "totp@mail.test",
}
PASSWORD = "example-website-password"
CHANGED = "changed-vikunja-password-9"
TOTP_CHANGED = "totp-vikunja-password-9"
OUTSIDER_CHANGED = "outsider-vikunja-password-9"
TOTP_BROWSER = "totp-browser-vikunja-password-9"
BROWSER_USER = "wcs_browser"
BROWSER_EMAIL = "browser@mail.test"
BROWSER_PASSWORD = "browser-vikunja-password-1"
MARKER = "wcs-vikunja-persistent-marker"
OWNER_NAME = "WCS Owner Renamed"
MAIL = "http://mail.test/api/hacker/v1"
DISABLED_SERENA_TOOLS = {
    "search_for_pattern",
    "list_memories",
    "read_memory",
}
def matches_excluded_api(method, url, rules):
    """Apply the exporter's authoritative path globs and optional methods.

    A matching browser request is a failure even when its response is 404.
    Query strings do not participate in native route matching.
    """
    return any(
        fnmatch.fnmatchcase(urlparse(url).path, rule["path"])
        and (not rule.get("methods") or method.upper() in rule["methods"])
        for rule in rules
    )


# ---------------------------------------------------------------------------
# Generic helpers


def ok(response, statuses=(200, 201, 204), what=""):
    assert response.status_code in statuses, (
        what,
        response.status_code,
        response.text[:2000],
    )
    return response


def failed(response, statuses=(400, 401, 403, 404, 412), what=""):
    assert response.status_code in statuses, (
        what,
        response.status_code,
        response.text[:2000],
    )
    return response.status_code


def auth(token):
    client = session()
    client.headers["Authorization"] = "Bearer " + token
    client.headers["Accept"] = "application/json"
    client.token = token
    return client


def login_request(username, password, totp_passcode=None):
    body = {"username": username, "password": password}
    if totp_passcode is not None:
        body["totp_passcode"] = totp_passcode
    return session().post(BASE + "/api/v2/login", json=body)


def login(username, password, totp_passcode=None):
    response = login_request(username, password, totp_passcode)
    ok(response, (200,), "login " + username)
    return auth(response.json()["token"])


def patch(client, path, payload):
    """Huma's AutoPatch only advertises merge-patch/json-patch media types."""

    return client.patch(
        BASE + path,
        content=json.dumps(payload),
        headers={"Content-Type": "application/merge-patch+json"},
    )


def register(username, email, password=PASSWORD):
    response = session().post(
        BASE + "/api/v2/register",
        json={
            "username": username,
            "password": password,
            "email": email,
            "language": "en",
        },
    )
    ok(response, (200, 201), "register " + username)
    return response.json()


# ---------------------------------------------------------------------------
# Mail helpers: only messages that appeared after the recorded baseline count.


def mail_messages(email):
    response = session().get(
        f"{MAIL}/mailboxes/{email}/messages?per_page=1024"
    )
    if response.status_code == 404:
        return []
    ok(response, (200,), "mailbox " + email)
    return response.json().get("messages", [])


def mail_uids(email):
    return {str(message["uid"]) for message in mail_messages(email)}


def new_mail(email, before, fragment):
    """Return the first new message carrying ``#<fragment>=<token>``."""

    for _ in range(240):
        for message in mail_messages(email):
            if str(message["uid"]) in before:
                continue
            body = html_module.unescape(
                (message.get("html") or "") + "\n" + (message.get("text") or "")
            )
            match = re.search(r"#" + re.escape(fragment) + r"=([^\s\"'<&]+)", body)
            if match:
                return message, match.group(1), body
        time.sleep(0.25)
    raise AssertionError(f"no new {fragment} mail for {email}")


def mail_link(body, fragment):
    """Return the exact public HTTP link the delivered mail contains.

    ``new_mail`` only returns the token; the browser flows below follow the
    link as a user would instead of posting the token directly.
    """

    match = re.search(
        r"http://website\.test[^\s\"'<&]*#"
        + re.escape(fragment)
        + r"=[^\s\"'<&]+",
        body,
    )
    assert match, (fragment, body[:2000])
    return match.group(0)


def save_mail(label, email, message, token_used):
    body = html_module.unescape(
        (message.get("html") or "") + "\n" + (message.get("text") or "")
    )
    recipient = html_module.unescape(message.get("to") or "")
    assert email in recipient, (label, recipient)
    assert message.get("subject"), (label, "missing subject")
    assert "http://website.test" in body, (label, "missing public URL")
    save(
        label,
        {
            "uid": message.get("uid"),
            "recipient": email,
            "to_header": message.get("to"),
            "subject": message.get("subject"),
            "from_header": message.get("from"),
            "contains_public_url": "http://website.test" in body,
            "contains_https_public_url": "https://website.test" in body,
            "token_used": token_used,
        },
    )


def confirm_registration(username, email):
    before = mail_uids(email)
    user = register(username, email)
    message, token, _ = new_mail(email, before, "userEmailConfirm")
    ok(
        session().post(BASE + "/api/v2/user/confirm", json={"token": token}),
        (200,),
        "confirm " + username,
    )
    save_mail("mail-confirm-" + username, email, message, True)
    client = login(username, PASSWORD)
    assert database(
        "SELECT status FROM users WHERE username=%s", (username,)
    ) == [(0,)], "confirmed user must be Active"
    return client, user


def reset_password(username, email, new_password):
    before = mail_uids(email)
    ok(
        session().post(
            BASE + "/api/v2/user/password/token", json={"email": email}
        ),
        (200,),
        "request reset " + username,
    )
    message, token, _ = new_mail(email, before, "userPasswordReset")
    ok(
        session().post(
            BASE + "/api/v2/user/password/reset",
            json={"token": token, "new_password": new_password},
        ),
        (200,),
        "reset " + username,
    )
    save_mail("mail-reset-" + username, email, message, True)
    return login(username, new_password)


# ---------------------------------------------------------------------------
# Small generated attachment (PNG) and TOTP helpers.


def png_bytes(blue=160):
    import zlib

    def chunk(kind, payload):
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    rows = b"".join(
        b"\x00" + bytes(value for x in range(64) for value in (x * 4, y * 4, blue))
        for y in range(48)
    )
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 48, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def totp_code(secret, timestamp=None, digits=6, period=30):
    padding = "=" * ((8 - len(secret) % 8) % 8)
    key = base64.b32decode(secret.upper() + padding)
    counter = int(timestamp if timestamp is not None else time.time()) // period
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = (
        struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    ) % (10**digits)
    return str(value).zfill(digits)


def wrong_totp(secret):
    valid = int(totp_code(secret))
    return str((valid + 1) % 1_000_000).zfill(6)


_LAST_TOTP_STEP = None


def next_totp(secret):
    """Return a passcode from a time step not used before in this process.

    Vikunja rejects a passcode that was already accepted (error code 1039), so
    enrollment and the logins that follow must not reuse the same 30s step.
    """

    global _LAST_TOTP_STEP
    while True:
        step = int(time.time()) // 30
        if step != _LAST_TOTP_STEP:
            _LAST_TOTP_STEP = step
            return totp_code(secret)


def fresh_totp_login(username, password, secret):
    """Log in with a TOTP step this process has not submitted yet.

    The browser check runs in its own process after an earlier check.py mode
    may have consumed the current step.  Code 1039 (passcode already used)
    means "wait for the next step and retry", not a functional failure.
    """

    for _ in range(4):
        step = int(time.time()) // 30
        response = login_request(username, password, totp_code(secret, step * 30))
        if response.status_code == 200:
            return auth(response.json()["token"])
        problem = {}
        if "json" in response.headers.get("content-type", ""):
            problem = response.json()
        if problem.get("code") == 1039:
            time.sleep(max(1.0, (step + 1) * 30 - time.time() + 1))
            continue
        raise AssertionError(
            ("fresh totp login", response.status_code, response.text[:1000])
        )
    raise AssertionError("TOTP steps were repeatedly rejected as reused")


# ---------------------------------------------------------------------------
# Modes.


def network():
    hosts = {}
    for host in ("website.test", "mail.test", "serena.test", "database"):
        address = socket.gethostbyname(host)
        assert address, host
        hosts[host] = address
    assert database("SELECT current_database(),current_user") == [
        ("website", "website")
    ]
    assert database("SELECT count(*) FROM users") == [(0,)], "zero seed users"
    for table in ("projects", "tasks", "teams", "task_attachments", "files"):
        assert database(f"SELECT count(*) FROM {table}") == [(0,)], table
    migrations = database("SELECT count(*) FROM migration")[0][0]
    assert migrations > 100, migrations
    assert database("SELECT count(*) FROM license_status") == [(1,)]

    # The v1 endpoint is a plain-text "OK"; the Huma v2 endpoint returns JSON.
    legacy_health = ok(session().get(BASE + "/health"), (200,), "health-v1")
    assert legacy_health.text.strip() == "OK", legacy_health.text[:200]
    health = ok(session().get(BASE + "/api/v2/health"), (200,), "health-v2")
    assert health.json()["status"] in ("OK", "degraded")
    info = ok(session().get(BASE + "/api/v2/info"), (200,), "info").json()
    assert info["frontend_url"].rstrip("/") == BASE
    assert info["caldav_enabled"] is False
    assert info["enabled_pro_features"] == []
    assert info["auth"]["local"]["enabled"] is True
    assert info["auth"]["local"]["registration_enabled"] is True
    assert info["auth"]["ldap"]["enabled"] is False
    assert info["auth"]["openid_connect"]["enabled"] is False
    assert "unsplash" not in info["enabled_background_providers"]
    assert "todoist" not in info["available_migrators"]
    assert "trello" not in info["available_migrators"]
    assert "microsoft-todo" not in info["available_migrators"]
    assert {"vikunja-file", "ticktick", "wekan", "csv", "planka"} <= set(
        info["available_migrators"]
    )

    page = ok(session().get(BASE + "/"), (200,), "spa")
    assert not page.headers.get("Strict-Transport-Security")
    assert "http://website.test" in str(page.url)
    save(
        "network",
        {
            "dns": hosts,
            "database": "website/website",
            "zero_seed_users": 0,
            "migrations": migrations,
            "license_status_rows": 1,
            "http_without_hsts": True,
            "info": {
                "registration": info["auth"]["local"]["registration_enabled"],
                "pro_features": info["enabled_pro_features"],
                "caldav": info["caldav_enabled"],
                "migrators": info["available_migrators"],
            },
            "health": health.json()["status"],
        },
    )


def business():
    assert database("SELECT count(*) FROM users") == [(0,)]
    owner, owner_user = confirm_registration(OWNER, EMAIL[OWNER])
    member, member_user = confirm_registration(MEMBER, EMAIL[MEMBER])
    outsider, outsider_user = confirm_registration(OUTSIDER, EMAIL[OUTSIDER])
    totp_user, totp_user_record = confirm_registration(
        TOTP_USER, EMAIL[TOTP_USER]
    )
    owner_id = owner_user["id"]
    member_id = member_user["id"]
    outsider_id = outsider_user["id"]
    totp_id = totp_user_record["id"]
    assert database(
        "SELECT is_admin FROM users WHERE id=%s", (owner_id,)
    ) == [(False,)], "free mode has no implicit administrator"

    project = ok(
        owner.post(
            BASE + "/api/v2/projects",
            json={
                "title": MARKER,
                "identifier": "WCS",
                "description": "WCS adaptation project",
            },
        ),
        (201,),
        "create project",
    ).json()
    project_id = project["id"]
    task = ok(
        owner.post(
            BASE + f"/api/v2/projects/{project_id}/tasks",
            json={"title": MARKER + "-task", "description": "main marker task"},
        ),
        (201,),
        "create task",
    ).json()
    task_id = task["id"]
    label = ok(
        owner.post(
            BASE + "/api/v2/labels",
            json={"title": MARKER + "-label", "hex_color": "336699"},
        ),
        (201,),
        "create label",
    ).json()
    ok(
        owner.post(
            BASE + f"/api/v2/tasks/{task_id}/labels",
            json={"label_id": label["id"]},
        ),
        (201,),
        "attach label",
    )
    assert database(
        "SELECT count(*) FROM label_tasks WHERE task_id=%s AND label_id=%s",
        (task_id, label["id"]),
    ) == [(1,)]

    # Direct project share: read-only -> read/write -> admin.
    ok(
        owner.post(
            BASE + f"/api/v2/projects/{project_id}/users",
            json={"username": MEMBER, "permission": 0},
        ),
        (201,),
        "share member read",
    )
    ok(member.get(BASE + f"/api/v2/projects/{project_id}"), (200,))
    ok(member.get(BASE + f"/api/v2/projects/{project_id}/tasks"), (200,))
    read_only_task = failed(
        member.post(
            BASE + f"/api/v2/projects/{project_id}/tasks",
            json={"title": MARKER + "-denied"},
        ),
        what="read-only create task",
    )
    read_only_update = failed(
        patch(
            member,
            f"/api/v2/projects/{project_id}",
            {"title": MARKER + "-denied"},
        ),
        what="read-only update project",
    )
    read_only_share = failed(
        member.post(
            BASE + f"/api/v2/projects/{project_id}/users",
            json={"username": OUTSIDER, "permission": 0},
        ),
        what="read-only share",
    )
    ok(
        owner.put(
            BASE + f"/api/v2/projects/{project_id}/users/{MEMBER}",
            json={"permission": 1},
        ),
        (200,),
        "promote member write",
    )
    ok(
        member.post(
            BASE + f"/api/v2/projects/{project_id}/tasks",
            json={"title": MARKER + "-member-write"},
        ),
        (201,),
        "member write",
    )
    write_share = failed(
        member.post(
            BASE + f"/api/v2/projects/{project_id}/users",
            json={"username": OUTSIDER, "permission": 0},
        ),
        what="write-only share",
    )
    ok(
        owner.put(
            BASE + f"/api/v2/projects/{project_id}/users/{MEMBER}",
            json={"permission": 2},
        ),
        (200,),
        "promote member admin",
    )
    ok(
        member.post(
            BASE + f"/api/v2/projects/{project_id}/users",
            json={"username": OUTSIDER, "permission": 0},
        ),
        (201,),
        "member admin share",
    )
    ok(outsider.get(BASE + f"/api/v2/projects/{project_id}"), (200,))
    ok(outsider.get(BASE + f"/api/v2/tasks/{task_id}"), (200,))
    outsider_create = failed(
        outsider.post(
            BASE + f"/api/v2/projects/{project_id}/tasks",
            json={"title": MARKER + "-outsider-denied"},
        ),
        what="read-only outsider create",
    )
    outsider_share = failed(
        outsider.post(
            BASE + f"/api/v2/projects/{project_id}/users",
            json={"username": OWNER, "permission": 0},
        ),
        what="read-only outsider share",
    )
    ok(
        member.delete(
            BASE + f"/api/v2/projects/{project_id}/users/{OUTSIDER}"
        ),
        (204,),
        "remove outsider share",
    )
    outsider_after_revoke = failed(
        outsider.get(BASE + f"/api/v2/projects/{project_id}"),
        what="outsider after revoke",
    )

    # Team membership by exact username, then team share permissions.
    team = ok(
        member.post(
            BASE + "/api/v2/teams",
            json={"name": MARKER + "-team", "description": "WCS team"},
        ),
        (201,),
        "create team",
    ).json()
    team_id = team["id"]
    ok(
        member.post(
            BASE + f"/api/v2/teams/{team_id}/members",
            json={"username": OUTSIDER},
        ),
        (201,),
        "add team member",
    )
    # models/project_team_permissions.go requires BOTH project admin (the
    # sharer) and read access to the team being attached, and teams are only
    # readable by their own members when public teams are off.  The team
    # creator is a project admin here, so they are the only user who can share
    # it; the owner cannot read a team they do not belong to.
    ok(
        member.post(
            BASE + f"/api/v2/projects/{project_id}/teams",
            json={"team_id": team_id, "permission": 0},
        ),
        (201,),
        "share team read",
    )
    ok(outsider.get(BASE + f"/api/v2/projects/{project_id}"), (200,))
    team_read_create = failed(
        outsider.post(
            BASE + f"/api/v2/projects/{project_id}/tasks",
            json={"title": MARKER + "-team-read-denied"},
        ),
        what="team read create",
    )
    ok(
        owner.put(
            BASE + f"/api/v2/projects/{project_id}/teams/{team_id}",
            json={"permission": 1},
        ),
        (200,),
        "promote team write",
    )
    ok(
        patch(
            outsider,
            f"/api/v2/tasks/{task_id}",
            {"description": "team write marker"},
        ),
        (200,),
        "team write update",
    )
    assert database(
        "SELECT description FROM tasks WHERE id=%s", (task_id,)
    ) == [("team write marker",)]
    outsider_team_share = failed(
        outsider.post(
            BASE + f"/api/v2/projects/{project_id}/users",
            json={"username": OWNER, "permission": 0},
        ),
        what="team write cannot share",
    )

    # Attachment upload and byte-for-byte download.
    image = png_bytes()
    upload = ok(
        owner.post(
            BASE + f"/api/v2/tasks/{task_id}/attachments",
            files={"files": (MARKER + ".png", image, "image/png")},
        ),
        (201,),
        "upload attachment",
    ).json()
    # A Go nil slice serialises as null, so an empty error list is null here.
    assert not upload["errors"] and len(upload["success"]) == 1, upload
    attachment = upload["success"][0]
    attachment_id = attachment["id"]
    download = ok(
        owner.get(
            BASE + f"/api/v2/tasks/{task_id}/attachments/{attachment_id}"
        ),
        (200,),
        "download attachment",
    )
    assert download.content == image, "attachment bytes differ"
    stored = database(
        "SELECT f.name,f.size FROM task_attachments ta "
        "JOIN files f ON f.id=ta.file_id WHERE ta.id=%s",
        (attachment_id,),
    )
    assert stored == [(MARKER + ".png", len(image))], stored

    # Profile change: must survive stop/up and must not be re-seeded.
    settings = ok(
        owner.get(BASE + "/api/v2/user/settings/general"), (200,)
    ).json()
    settings.pop("extra_settings_links", None)
    settings["name"] = OWNER_NAME
    reminders = settings.get("overdue_tasks_reminders_time") or "09:00"
    hour, _, minute = reminders.partition(":")
    settings["overdue_tasks_reminders_time"] = f"{int(hour):02d}:{minute or '00'}"
    ok(
        owner.put(BASE + "/api/v2/user/settings/general", json=settings),
        (200,),
        "update profile",
    )

    # Password reset through the experiment Mailu.
    member = reset_password(MEMBER, EMAIL[MEMBER], CHANGED)
    for _ in range(6):
        failed(
            login_request(MEMBER, "definitely-wrong-password"),
            (401, 403, 412),
            "wrong password",
        )
    member = login(MEMBER, CHANGED)
    ok(member.get(BASE + "/api/v2/projects"), (200,))

    # TOTP enrollment, ten failures -> locked, password-reset recovery.
    ok(
        totp_user.post(
            BASE + "/api/v2/user/settings/totp/enroll",
            json={"password": PASSWORD},
        ),
        (200,),
        "totp enroll",
    )
    enrolled = ok(
        totp_user.get(BASE + "/api/v2/user/settings/totp"), (200,)
    ).json()
    secret = enrolled["secret"]
    ok(
        totp_user.post(
            BASE + "/api/v2/user/settings/totp/enable",
            json={"password": PASSWORD, "passcode": next_totp(secret)},
        ),
        (200,),
        "totp enable",
    )
    missing_totp = failed(
        login_request(TOTP_USER, PASSWORD), (400, 401, 403, 412)
    )
    totp_user = login(TOTP_USER, PASSWORD, next_totp(secret))
    ok(totp_user.get(BASE + "/api/v2/user"), (200,))
    before_lock = mail_uids(EMAIL[TOTP_USER])
    wrong = wrong_totp(secret)
    for _ in range(10):
        failed(
            login_request(TOTP_USER, PASSWORD, wrong),
            (400, 401, 403, 412),
            "wrong totp",
        )
    locked_status = failed(
        login_request(TOTP_USER, PASSWORD, next_totp(secret)),
        (400, 401, 403, 412),
        "locked login",
    )
    assert database(
        "SELECT status FROM users WHERE id=%s", (totp_id,)
    ) == [(3,)], "ten TOTP failures lock the account"
    message, token, _ = new_mail(
        EMAIL[TOTP_USER], before_lock, "userPasswordReset"
    )
    save_mail("mail-lock-" + TOTP_USER, EMAIL[TOTP_USER], message, True)
    ok(
        session().post(
            BASE + "/api/v2/user/password/reset",
            json={"token": token, "new_password": TOTP_CHANGED},
        ),
        (200,),
        "unlock with reset",
    )
    assert database(
        "SELECT status FROM users WHERE id=%s", (totp_id,)
    ) == [(0,)], "password reset unlocks the account"
    totp_user = login(TOTP_USER, TOTP_CHANGED, next_totp(secret))
    ok(totp_user.get(BASE + "/api/v2/user"), (200,))

    # Excluded APIs are not usable in the free deployment.
    unauth = session().get(BASE + "/api/v2/projects")
    unauthenticated = failed(unauth, (401, 403), "unauthenticated")
    admin_v1 = failed(
        owner.get(BASE + "/api/v1/admin/overview"), (403, 404), "v1 admin"
    )
    admin_v2 = failed(
        owner.get(BASE + "/api/v2/admin/users"), (403, 404), "v2 admin"
    )
    time_tracking = failed(
        owner.get(BASE + "/api/v2/time-entries"), (404,), "time tracking"
    )
    # Direct API probe only (the browser must never call this excluded path):
    # record the observed status instead of requiring a specific 404.
    invite_probe = session().post(
        BASE + "/api/v2/invite-links/check", json={"token": "x"}
    )
    invite_check = invite_probe.status_code
    assert invite_check >= 400, (invite_check, invite_probe.text[:500])

    created = {
        "project_id": project_id,
        "task_id": task_id,
        "label_id": label["id"],
        "team_id": team_id,
        "attachment_id": attachment_id,
        "attachment_sha256": hashlib.sha256(image).hexdigest(),
        "owner_id": owner_id,
        "member_id": member_id,
        "outsider_id": outsider_id,
        "totp_user_id": totp_id,
        "owner_token": owner.token,
        "member_token": member.token,
        "totp_secret": secret,
        "member_password": CHANGED,
        "totp_password": TOTP_CHANGED,
        "owner_name": OWNER_NAME,
    }
    (RESULTS / "created.json").write_text(json.dumps(created, indent=2))
    save(
        "business",
        {
            "registration_and_email_confirmation": True,
            "no_instance_admin": True,
            "project_task_label": True,
            "read_write_admin_permissions": {
                "read_only_create": read_only_task,
                "read_only_update": read_only_update,
                "read_only_share": read_only_share,
                "write_share": write_share,
                "outsider_read_create": outsider_create,
                "outsider_share": outsider_share,
                "outsider_after_revoke": outsider_after_revoke,
                "team_read_create": team_read_create,
                "team_write_admin": outsider_team_share,
            },
            "team_username_membership": True,
            "attachment_upload_and_download": True,
            "profile_updated": True,
            "password_reset_and_wrong_password_no_lock": True,
            "totp_missing_code": missing_totp,
            "totp_locked_login": locked_status,
            "totp_lock_status": 3,
            "totp_unlocked_by_reset": True,
            "excluded_api_status": {
                "unauthenticated": unauthenticated,
                "admin_v1": admin_v1,
                "admin_v2": admin_v2,
                "time_tracking": time_tracking,
                "invite_check": invite_check,
            },
        },
    )


def pre_restart():
    """Issue a native session immediately before stop, not early in a long suite."""
    created = json.loads((RESULTS / "created.json").read_text())
    owner = login(OWNER, PASSWORD)
    created["restart_token"] = owner.token
    (RESULTS / "created.json").write_text(json.dumps(created, indent=2))
    save("pre-restart", {"native_login_before_stop": True})


def persistent():
    created = json.loads((RESULTS / "created.json").read_text())
    # Sessions have a native ten-minute TTL. Do not confuse natural expiry
    # during a long scene/debugging pause with loss of signing state on restart.
    token = created["restart_token"]
    payload = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    expired = time.time() >= claims["exp"]
    session_response = auth(token).get(BASE + "/api/v2/user")
    ok(session_response, (401,) if expired else (200,), "pre-stop token after restart")
    owner = login(OWNER, PASSWORD)
    user = ok(owner.get(BASE + "/api/v2/user"), (200,)).json()
    assert user["name"] == created["owner_name"], user.get("name")
    project = ok(
        owner.get(BASE + f"/api/v2/projects/{created['project_id']}"), (200,)
    ).json()
    assert project["title"] == MARKER
    task = ok(
        owner.get(BASE + f"/api/v2/tasks/{created['task_id']}"), (200,)
    ).json()
    assert task["title"] == MARKER + "-task"
    download = ok(
        owner.get(
            BASE
            + f"/api/v2/tasks/{created['task_id']}/attachments/"
            + str(created["attachment_id"])
        ),
        (200,),
        "attachment after restart",
    )
    assert hashlib.sha256(download.content).hexdigest() == created[
        "attachment_sha256"
    ]
    assert database(
        "SELECT permission FROM users_projects WHERE project_id=%s AND user_id=%s",
        (created["project_id"], created["member_id"]),
    ) == [(2,)]
    assert database(
        "SELECT permission FROM team_projects WHERE project_id=%s AND team_id=%s",
        (created["project_id"], created["team_id"]),
    ) == [(1,)]
    member = login(MEMBER, created["member_password"])
    ok(member.get(BASE + f"/api/v2/projects/{created['project_id']}"), (200,))
    totp_client = login(
        TOTP_USER,
        created["totp_password"],
        next_totp(created["totp_secret"]),
    )
    ok(totp_client.get(BASE + "/api/v2/user"), (200,))
    assert database("SELECT count(*) FROM users WHERE username=%s", (OWNER,)) == [
        (1,)
    ]
    mail_total = len(mail_messages(EMAIL[OWNER]))
    assert mail_total > 0, "Mailu history must survive website stop/up"
    peer_path = Path("/workspace/isolation-peer.json")
    peer = json.loads(peer_path.read_text())
    assert peer["attachment_sha256"] != created["attachment_sha256"]
    assert database("SELECT count(*) FROM projects WHERE title=%s", (MARKER + "-second",)) == [(0,)]
    assert database("SELECT count(*) FROM files WHERE name=%s", (MARKER + "-second.png",)) == [(0,)]
    # The second instance sent a fresh confirmation message to the same address.
    # Its exact token must not appear anywhere in the first instance's mailbox.
    confirmation_hashes = set()
    for message in mail_messages(EMAIL[OWNER]):
        body = html_module.unescape((message.get("html") or "") + "\n" + (message.get("text") or ""))
        for token in re.findall(r"#userEmailConfirm=([^\s\"'<&]+)", body):
            confirmation_hashes.add(hashlib.sha256(token.encode()).hexdigest())
    assert confirmation_hashes, "first instance confirmation history must be readable"
    assert peer["confirmation_token_sha256"] not in confirmation_hashes
    save(
        "persistent",
        {
            "project_task_attachment": True,
            "profile_and_password_preserved": True,
            "project_and_team_permissions": True,
            "totp_state_preserved": True,
            "pre_stop_jwt_valid": session_response.status_code == 200,
            "pre_stop_jwt_expired": expired,
            "native_session_expiry_respected": True,
            "mail_history_messages": mail_total,
            "peer_attachment_distinct_and_absent": True,
            "peer_confirmation_mail_absent": True,
        },
    )


def fresh():
    assert database("SELECT count(*) FROM users") == [(0,)], "zero seed users"
    for table in (
        "projects",
        "tasks",
        "teams",
        "team_members",
        "team_projects",
        "users_projects",
        "labels",
        "label_tasks",
        "task_attachments",
        "files",
        "api_tokens",
        "totp",
        "user_tokens",
    ):
        assert database(f"SELECT count(*) FROM {table}") == [(0,)], table
    assert database("SELECT count(*) FROM license_status") == [(1,)]
    assert database("SELECT count(*) FROM migration")[0][0] > 100
    assert MARKER not in json.dumps(
        ok(session().get(BASE + "/api/v2/info"), (200,)).json()
    )
    created = RESULTS / "created.json"
    mail_total = None
    if created.exists():
        mail_total = len(mail_messages(EMAIL[OWNER]))
        assert mail_total > 0, "mail project must survive website down -v"
    save(
        "fresh",
        {
            "zero_seed": True,
            "marker_absent": True,
            "migrations_and_license_row_restored": True,
            "mail_history_messages": mail_total,
        },
    )


def isolated():
    assert database("SELECT count(*) FROM users") == [(0,)]

    # This instance has its own Mailu volume: the first instance's
    # confirmation messages and mailbox history must not be visible here.
    before = mail_uids(EMAIL[OWNER])
    assert before == set(), ("second-instance mail is not isolated", before)

    register(OWNER, EMAIL[OWNER])
    message, token, _ = new_mail(
        EMAIL[OWNER], before, "userEmailConfirm"
    )
    ok(
        session().post(BASE + "/api/v2/user/confirm", json={"token": token}),
        (200,),
        "second-instance confirm",
    )
    save_mail("mail-isolated-confirm", EMAIL[OWNER], message, True)
    client = login(OWNER, PASSWORD)
    user = ok(client.get(BASE + "/api/v2/user"), (200,)).json()
    assert user["username"] == OWNER
    assert database("SELECT count(*) FROM users") == [(1,)]
    # The first instance's business marker must not exist in this database.
    assert database(
        "SELECT count(*) FROM projects WHERE title=%s", (MARKER,)
    ) == [(0,)], "first-instance project leaked into the second database"

    # The second instance stores and serves its own attachment bytes.
    project = ok(
        client.post(
            BASE + "/api/v2/projects",
            json={"title": MARKER + "-second", "identifier": "SEC"},
        ),
        (201,),
        "second-instance project",
    ).json()
    task = ok(
        client.post(
            BASE + f"/api/v2/projects/{project['id']}/tasks",
            json={"title": MARKER + "-second-task"},
        ),
        (201,),
        "second-instance task",
    ).json()
    image = png_bytes(blue=40)
    assert image != png_bytes(), "peer attachment must have distinguishable bytes"
    upload = ok(
        client.post(
            BASE + f"/api/v2/tasks/{task['id']}/attachments",
            files={"files": (MARKER + "-second.png", image, "image/png")},
        ),
        (201,),
        "second-instance attachment",
    ).json()
    attachment = upload["success"][0]
    download = ok(
        client.get(
            BASE
            + f"/api/v2/tasks/{task['id']}/attachments/{attachment['id']}"
        ),
        (200,),
        "second-instance attachment download",
    )
    assert download.content == image, "second-instance attachment bytes differ"
    assert database("SELECT count(*) FROM task_attachments") == [(1,)]
    assert database(
        "SELECT count(*) FROM files WHERE name=%s", (MARKER + "-second.png",)
    ) == [(1,)], "second-instance file rows are not isolated"
    save(
        "isolated",
        {
            "same_domain": BASE,
            "same_username_registered": OWNER,
            "second_instance_users": 1,
            "second_instance_mail_history_empty_at_start": True,
            "first_instance_marker_absent": True,
            "second_instance_attachment_bytes": True,
            "attachment_sha256": hashlib.sha256(image).hexdigest(),
            "confirmation_token_sha256": hashlib.sha256(token.encode()).hexdigest(),
        },
    )


async def serena():
    probe = json.loads(Path("/workspace/probe.json").read_text())
    symbols = [
        {
            "language": "go",
            "relative_path": probe["relative_path"],
            "symbol": probe["symbol"],
        }
    ]
    symbols.extend(probe.get("additional_symbols", []))
    results = []
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async with streamablehttp_client("http://serena.test:9121/mcp") as (
        read,
        write,
        _,
    ):
        async with ClientSession(read, write) as client:
            await client.initialize()
            tools = await client.list_tools()
            names = {tool.name for tool in tools.tools}
            assert not (names & DISABLED_SERENA_TOOLS), names & DISABLED_SERENA_TOOLS
            for probe_symbol in symbols:
                result = await client.call_tool(
                    "find_symbol",
                    {
                        "name_path_pattern": probe_symbol["symbol"],
                        "relative_path": probe_symbol["relative_path"],
                        "include_body": True,
                    },
                )
                assert not result.isError, result
                entries = []
                for content in result.content:
                    if content.type != "text":
                        continue
                    payload = json.loads(content.text)
                    if isinstance(payload, dict):
                        payload = payload.get("symbols") or [payload]
                    entries.extend(payload)
                assert entries, result
                for entry in entries:
                    assert (
                        entry["body"].strip()
                        in (
                            Path("/source") / entry["relative_path"]
                        ).read_text()
                    ), entry["relative_path"]
                assert any(
                    entry["relative_path"] == probe_symbol["relative_path"]
                    for entry in entries
                )
                results.append(
                    {
                        "language": probe_symbol["language"],
                        "relative_path": probe_symbol["relative_path"],
                        "symbol": probe_symbol["symbol"],
                        "matches": len(entries),
                        "bodies_match_ground_source": True,
                    }
                )
            save(
                "serena",
                {
                    "project_root": "/source",
                    "disabled_tools_present": sorted(
                        names & DISABLED_SERENA_TOOLS
                    ),
                    "disabled_tools_verified_absent": True,
                    "symbols": results,
                },
            )


async def protocols():
    created = json.loads((RESULTS / "created.json").read_text())
    owner = login(OWNER, PASSWORD)
    member = login(MEMBER, created["member_password"])

    import websockets

    websocket_result = {}
    async with websockets.connect(
        "ws://website.test/api/v2/ws",
        additional_headers={"Origin": BASE},
        proxy=None,
    ) as websocket:
        await websocket.send(
            json.dumps({"action": "auth", "token": member.token})
        )
        reply = json.loads(
            await asyncio.wait_for(websocket.recv(), timeout=15)
        )
        assert reply.get("action") == "auth.success", reply
        await websocket.send(
            json.dumps(
                {"action": "subscribe", "event": "notification.created"}
            )
        )

        def assign():
            response = owner.post(
                BASE + f"/api/v2/tasks/{created['task_id']}/assignees",
                json={"user_id": created["member_id"]},
            )
            ok(response, (200, 201), "assign member")

        await asyncio.to_thread(assign)
        deadline = time.monotonic() + 30
        notification = None
        while time.monotonic() < deadline:
            message = json.loads(
                await asyncio.wait_for(
                    websocket.recv(), timeout=max(0.1, deadline - time.monotonic())
                )
            )
            if message.get("event") == "notification.created":
                notification = message
                break
        assert notification is not None, "no notification.created event"
        websocket_result = {
            "authenticated": True,
            "subscribed": "notification.created",
            "event_received": True,
            "event_data_present": bool(notification.get("data")),
        }

    token_response = ok(
        owner.post(
            BASE + "/api/v2/tokens",
            json={
                "title": MARKER + "-mcp-token",
                "permissions": {
                    "mcp": ["access"],
                    "projects": ["read_all"],
                    "tasks": ["read_all"],
                },
                "expires_at": (
                    datetime.now(timezone.utc) + timedelta(days=1)
                ).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        ),
        (201,),
        "create mcp token",
    ).json()
    token = token_response["token"]
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async with streamablehttp_client(
        BASE + "/api/v2/mcp",
        headers={"Authorization": "Bearer " + token},
    ) as (read, write, _):
        async with ClientSession(read, write) as client:
            await client.initialize()
            tools = await client.list_tools()
            names = {tool.name for tool in tools.tools}
            assert "projects_list" in names, sorted(names)
            result = await client.call_tool("projects_list", {})
            assert not result.isError, result
            payload = json.loads(
                next(
                    content.text
                    for content in result.content
                    if content.type == "text"
                )
            )
            assert MARKER in json.dumps(payload), payload
    save(
        "protocols",
        {
            "websocket": websocket_result,
            "mcp": {
                "tools": sorted(names),
                "projects_list_contains_marker": True,
                "token_scope": "mcp:access + projects.read_all + tasks.read_all",
            },
        },
    )


# ---------------------------------------------------------------------------
# Real browser (Chrome DevTools Protocol).


async def browser():
    exclusion_rules = json.loads(
        Path(__file__).with_name("endpoint-exclusions.json").read_text()
    )
    output = RESULTS
    output.mkdir(exist_ok=True)
    created = json.loads((RESULTS / "created.json").read_text())
    log = (output / "chrome.log").open("w")
    profile = tempfile.mkdtemp(prefix="vikunja-cdp-")
    proc = subprocess.Popen(
        [
            "google-chrome",
            "--headless=new",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--no-proxy-server",
            "--remote-debugging-port=9222",
            "--user-data-dir=" + profile,
            "about:blank",
        ],
        stdout=log,
        stderr=log,
    )
    try:
        tabs = None
        for _ in range(150):
            try:
                response = httpx.get(
                    "http://127.0.0.1:9222/json", trust_env=False
                )
                candidates = [
                    tab
                    for tab in response.json()
                    if tab.get("type") == "page"
                    and tab.get("url") == "about:blank"
                ]
                if candidates:
                    tabs = candidates
                    break
            except Exception:  # noqa: BLE001 - startup race
                pass
            await asyncio.sleep(0.2)
        assert tabs, "Chrome DevTools endpoint did not start"
        import websockets

        async with websockets.connect(
            tabs[0]["webSocketDebuggerUrl"], max_size=20_000_000
        ) as websocket:
            sequence = 0
            requests = []
            # Never cleared: the final absence assertion covers every flow in
            # this browser session, not just the last navigation.
            all_requests = []
            responses = {}
            errors = []

            async def call(method, params=None):
                nonlocal sequence
                sequence += 1
                identifier = sequence
                await websocket.send(
                    json.dumps(
                        {"id": identifier, "method": method, "params": params or {}}
                    )
                )
                while True:
                    message = json.loads(await websocket.recv())
                    if message.get("method") == "Network.requestWillBeSent":
                        url = message["params"]["request"]["url"]
                        requests.append(url)
                        all_requests.append(
                            (message["params"]["request"]["method"], url)
                        )
                    elif message.get("method") == "Network.responseReceived":
                        responses[message["params"]["response"]["url"]] = message[
                            "params"
                        ]["response"]["status"]
                    elif message.get("method") in (
                        "Runtime.exceptionThrown",
                        "Network.loadingFailed",
                    ):
                        errors.append(message)
                    if message.get("id") == identifier:
                        assert "error" not in message, message
                        return message.get("result", {})

            async def evaluate(expression):
                result = await call(
                    "Runtime.evaluate",
                    {
                        "expression": expression,
                        "returnByValue": True,
                        "awaitPromise": True,
                    },
                )
                assert "exceptionDetails" not in result, result
                return result.get("result", {}).get("value")

            async def wait(expression, timeout=40):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    if await evaluate(expression):
                        return True
                    await asyncio.sleep(0.2)
                return False

            async def navigate(url):
                requests.clear()
                responses.clear()
                result = await call("Page.navigate", {"url": url})
                assert not result.get("errorText"), result
                await wait("document.readyState === 'complete'", 30)
                await asyncio.sleep(0.8)

            def paths():
                return [urlparse(url).path for url in requests]

            def assert_absent(prefixes, label):
                hit = [
                    path
                    for path in paths()
                    if any(path.startswith(prefix) for prefix in prefixes)
                ]
                assert not hit, (label, hit)

            def statuses(path):
                return [
                    status
                    for url, status in responses.items()
                    if urlparse(url).path == path
                ]

            async def set_input(selector, value):
                """Set an input/textarea the way a user would, through its events."""

                return await evaluate(
                    "(function(){const i=document.querySelector(%s);"
                    "if(!i)return false;"
                    "const d=Object.getOwnPropertyDescriptor("
                    "Object.getPrototypeOf(i),'value');"
                    "d.set.call(i,%s);"
                    "i.dispatchEvent(new Event('input',{bubbles:true}));"
                    "i.dispatchEvent(new Event('change',{bubbles:true}));"
                    "return true})()"
                    % (json.dumps(selector), json.dumps(value))
                )

            async def login_form(username, password):
                """Submit the real Vue login form and wait for the session."""

                await navigate(BASE + "/login")
                assert await wait("!!document.querySelector('#username')", 40)
                assert await set_input("#username", username)
                assert await set_input("#password", password)
                await evaluate(
                    "document.querySelector('#loginform').requestSubmit(); true"
                )
                assert await wait("location.pathname !== '/login'", 60), (
                    await evaluate("location.pathname"),
                    await evaluate("document.body.innerText.slice(0,2000)"),
                )
                assert await wait(
                    "!!localStorage.getItem('token')", 20
                ), "login did not persist a session"
                return await evaluate("location.pathname")

            async def submit_password_reset(new_password):
                """Fill and submit the password-reset page reached from the mail."""

                assert await wait(
                    "location.pathname === '/password-reset' && "
                    "!!document.querySelector('#password')",
                    40,
                ), (
                    await evaluate("location.pathname"),
                    await evaluate("document.body.innerText.slice(0,2000)"),
                )
                assert await set_input("#password", new_password)
                await evaluate(
                    "document.querySelector('#form').requestSubmit(); true"
                )
                assert await wait("!document.querySelector('#form')", 60), (
                    await evaluate("document.body.innerText.slice(0,2000)")
                )
                text = await evaluate("document.body.innerText")
                assert "updated successfully" in text, text[:2000]
                return True

            evidence = {}
            network_evidence = {}

            def record(label):
                network_evidence[label] = {
                    "requests": sorted(set(requests)),
                    "responses": dict(responses),
                }

            await call("Page.enable")
            await call("Network.enable")
            await call("Runtime.enable")
            await call(
                "Emulation.setDeviceMetricsOverride",
                {
                    "width": 1280,
                    "height": 900,
                    "deviceScaleFactor": 1,
                    "mobile": False,
                },
            )

            # Login page before authentication: no OIDC/LDAP provider entry.
            await navigate(BASE + "/login")
            assert await wait("!!document.querySelector('#username')")
            evidence["login_page"] = {
                "provider_links": await evaluate(
                    "document.querySelectorAll('a[href^=\"/auth/openid\"], a[href^=\"/auth/ldap\"]').length"
                ),
                "registration_enabled": await evaluate(
                    "document.body.innerText.toLowerCase().includes('register')"
                ),
            }
            assert evidence["login_page"]["provider_links"] == 0
            record("login-page")

            # Invite links are a disabled (unlicensed) feature here.  Its UI
            # must ignore the fragment instead of probing the excluded check
            # endpoint, so no request may be observed at all.
            before_users = database("SELECT count(*) FROM users")[0][0]
            await navigate(BASE + "/register#invite-link=wcs-invalid-browser-token")
            assert await wait(
                "!!document.querySelector('#username')", 40
            ), (
                "the ignored invite fragment must leave normal registration usable",
                await evaluate("document.body.innerText.slice(0,2000)"),
            )
            # Network events arrive only while a CDP command is in flight;
            # poll through ``evaluate`` to drain anything the disabled UI may
            # have deferred, then assert absence.
            for _ in range(20):
                await evaluate("1")
                await asyncio.sleep(0.1)
            invite_requests = [
                url
                for _, url in all_requests
                if urlparse(url).path == "/api/v2/invite-links/check"
            ]
            assert not invite_requests, invite_requests
            after_users = database("SELECT count(*) FROM users")[0][0]
            assert before_users == after_users
            evidence["invite_hash_disabled"] = {
                "invite_check_requests": invite_requests,
                "registration_form_rendered": True,
                "users_before": before_users,
                "users_after": after_users,
            }
            record("invite-hash")

            # Real login through the Vue form.
            await navigate(BASE + "/login")
            assert await wait("!!document.querySelector('#username')")
            await evaluate(
                """(() => {
                    const set = (selector, value) => {
                        const input = document.querySelector(selector);
                        const setter = Object.getOwnPropertyDescriptor(
                            HTMLInputElement.prototype, 'value').set;
                        setter.call(input, value);
                        input.dispatchEvent(new Event('input', {bubbles: true}));
                        input.dispatchEvent(new Event('change', {bubbles: true}));
                    };
                    set('#username', 'wcs_owner');
                    set('#password', 'example-website-password');
                    document.querySelector('#loginform').requestSubmit();
                    return true;
                })()"""
            )
            assert await wait("location.pathname !== '/login'", 40), (
                await evaluate("location.pathname"),
                await evaluate("document.body.innerText.slice(0,2000)"),
            )
            assert await wait(
                "!!localStorage.getItem('token') || !!document.querySelector('.navbar')",
                20,
            )
            evidence["login"] = {
                "path": await evaluate("location.pathname"),
                "authenticated": True,
            }
            record("login")

            info = await evaluate(
                "fetch('/api/v2/info').then(r => r.json())"
            )
            assert info["enabled_pro_features"] == []
            assert info["caldav_enabled"] is False
            assert "todoist" not in info["available_migrators"]
            evidence["info"] = {
                "pro_features": info["enabled_pro_features"],
                "caldav": info["caldav_enabled"],
                "migrators": info["available_migrators"],
            }

            await navigate(BASE + "/")
            assert await wait("document.body.innerText.length > 0")
            links = await evaluate(
                "Array.from(document.querySelectorAll('a[href]')).map(a => a.getAttribute('href'))"
            )
            assert not any(
                link.startswith("/admin") or link == "/time-tracking"
                for link in links
            ), [link for link in links if link.startswith("/admin")]
            evidence["navigation"] = {"excluded_links_present": False}
            record("home")

            # Excluded routes must render not-found and must not call excluded APIs.
            for label, path, prefixes in (
                ("admin", "/admin", ("/api/v1/admin", "/api/v2/admin")),
                ("admin-users", "/admin/users", ("/api/v1/admin", "/api/v2/admin")),
                (
                    "time-tracking",
                    "/time-tracking",
                    ("/api/v1/time-entries", "/api/v2/time-entries"),
                ),
                (
                    "migrate-oauth",
                    "/migrate/todoist",
                    ("/api/v2/migration", "/api/v1/migration"),
                ),
            ):
                await navigate(BASE + path)
                assert await wait(
                    "document.body.innerText.includes('Not found') || "
                    "document.body.innerText.includes('does not exist')",
                    40,
                ), (
                    path,
                    await evaluate("location.pathname"),
                    await evaluate("document.body.innerText.slice(0,2000)"),
                )
                assert_absent(prefixes, label)
                evidence[label] = {
                    "url": await evaluate("location.href"),
                    "not_found": True,
                    "excluded_api_requests": sorted(
                        {
                            path
                            for path in paths()
                            if any(
                                path.startswith(prefix) for prefix in prefixes
                            )
                        }
                    ),
                }
                record(label)

            await navigate(BASE + "/user/settings/caldav")
            assert await wait(
                "location.pathname === '/user/settings/general'", 40
            ), await evaluate("location.pathname")
            assert_absent(
                (
                    "/api/v1/user/settings/token/caldav",
                    "/api/v2/user/settings/token/caldav",
                ),
                "caldav",
            )
            caldav_links = await evaluate(
                "Array.from(document.querySelectorAll('a[href]')).map(a => a.getAttribute('href'))"
            )
            assert "/user/settings/caldav" not in caldav_links
            evidence["caldav"] = {
                "redirected_to": await evaluate("location.pathname"),
                "menu_entry_absent": True,
            }
            record("caldav")

            # Retained shared features.
            await navigate(BASE + "/user/settings/api-tokens")
            assert await wait("document.body.innerText.length > 0")
            assert "Not found" not in await evaluate("document.body.innerText")
            evidence["api_tokens_page"] = True
            record("api-tokens")

            await navigate(BASE + "/user/settings/mcp")
            assert await wait(
                "document.body.innerText.toUpperCase().includes('MCP')", 40
            )
            for _ in range(100):
                await evaluate("1")
                if any(
                    urlparse(url).path == "/api/v2/mcp/info"
                    for url in responses
                ):
                    break
                await asyncio.sleep(0.2)
            mcp_info_statuses = [
                status
                for url, status in responses.items()
                if urlparse(url).path == "/api/v2/mcp/info"
            ]
            assert mcp_info_statuses and all(
                status == 200 for status in mcp_info_statuses
            ), mcp_info_statuses
            assert "Not found" not in await evaluate("document.body.innerText")
            evidence["mcp_page"] = {"mcp_info_status": mcp_info_statuses}
            record("mcp")

            await navigate(BASE + "/user/settings/migrate")
            assert await wait(
                "document.body.innerText.includes('Vikunja')", 40
            )
            migration_text = await evaluate("document.body.innerText")
            for name in ("Vikunja", "TickTick", "WeKan", "CSV", "Planka"):
                assert name in migration_text, (name, migration_text[:1000])
            for name in ("Todoist", "Trello", "Microsoft Todo"):
                assert name not in migration_text, (name, migration_text[:1000])
            evidence["migrate_page"] = {
                "file_migrators_present": True,
                "oauth_migrators_absent": True,
            }
            record("migrate")

            await navigate(
                BASE + f"/projects/{created['project_id']}"
            )
            assert await wait(
                f"document.body.innerText.includes({MARKER!r})", 40
            ), await evaluate("document.body.innerText.slice(0,2000)")

            # A representative retained mutation: create a task through the
            # project list form, not through the API.
            ui_task = MARKER + "-ui-task"
            assert await wait(
                "!!document.querySelector('.add-task-textarea')", 40
            ), await evaluate("document.body.innerText.slice(0,2000)")
            assert await set_input(".add-task-textarea", ui_task)
            assert await wait(
                "!!document.querySelector('.add-task-button') && "
                "!document.querySelector('.add-task-button').disabled",
                20,
            )
            await evaluate(
                "document.querySelector('.add-task-button').click(); true"
            )
            ui_task_created = False
            for _ in range(150):
                if database(
                    "SELECT count(*) FROM tasks WHERE title=%s", (ui_task,)
                ) == [(1,)]:
                    ui_task_created = True
                    break
                await asyncio.sleep(0.2)
            assert ui_task_created, "UI task creation did not reach PostgreSQL"
            assert await wait(
                f"document.body.innerText.includes({ui_task!r})", 40
            ), await evaluate("document.body.innerText.slice(0,2000)")
            evidence["project_page"] = {
                "url": await evaluate("location.href"),
                "marker_visible": True,
                "ui_task_created_in_database": True,
            }
            record("project")

            await navigate(BASE + f"/tasks/{created['task_id']}")
            assert await wait(
                f"document.body.innerText.includes({(MARKER + '-task')!r})", 40
            )
            evidence["task_page"] = {"marker_visible": True}
            record("task")

            await navigate(BASE + "/")
            dom = await evaluate("document.documentElement.outerHTML")
            (output / "browser.html").write_text(dom)
            shot = await call("Page.captureScreenshot", {"format": "png"})
            (output / "browser.png").write_bytes(
                base64.b64decode(shot["data"])
            )
            record("home-final")

            # Email confirmation through the link actually delivered by Mailu:
            # register in the Vue form, open the HTTP link, and complete the
            # frontend flow instead of posting the token directly.
            await evaluate("localStorage.clear(); true")
            before_mail = mail_uids(BROWSER_EMAIL)
            await navigate(BASE + "/register")
            assert await wait(
                "!!document.querySelector('#username') && "
                "!!document.querySelector('#password')",
                40,
            ), await evaluate("document.body.innerText.slice(0,2000)")
            assert await set_input("#username", BROWSER_USER)
            assert await set_input("#email", BROWSER_EMAIL)
            assert await set_input("#password", BROWSER_PASSWORD)
            await evaluate(
                "document.querySelector('#registerform').requestSubmit(); true"
            )
            assert await wait(
                "document.body.innerText.toLowerCase().includes('check your inbox')", 60
            ), await evaluate("document.body.innerText.slice(0,2000)")
            register_statuses = statuses("/api/v2/register")
            assert register_statuses and set(register_statuses) <= {200, 201}, (
                register_statuses
            )
            message, token, body = new_mail(
                BROWSER_EMAIL, before_mail, "userEmailConfirm"
            )
            confirm_link = mail_link(body, "userEmailConfirm")
            save_mail("mail-browser-confirm", BROWSER_EMAIL, message, True)
            await navigate(confirm_link)
            assert await wait(
                "document.body.innerText.includes("
                "'successfully confirmed your email')",
                60,
            ), (
                await evaluate("location.pathname"),
                await evaluate("document.body.innerText.slice(0,2000)"),
            )
            confirm_statuses = statuses("/api/v2/user/confirm")
            assert confirm_statuses == [200], confirm_statuses
            assert database(
                "SELECT status FROM users WHERE username=%s", (BROWSER_USER,)
            ) == [(0,)], "confirmation link must activate the account"
            confirmed_path = await login_form(BROWSER_USER, BROWSER_PASSWORD)
            evidence["email_confirmation_via_link"] = {
                "link": confirm_link,
                "register_status": register_statuses,
                "confirm_status": confirm_statuses,
                "account_active": True,
                "login_path": confirmed_path,
            }
            record("email-confirm")

            # Password reset: request the mail from the frontend form, follow
            # the delivered link, and submit the new password form.
            await evaluate("localStorage.clear(); true")
            before_mail = mail_uids(EMAIL[OUTSIDER])
            await navigate(BASE + "/get-password-reset")
            assert await wait("!!document.querySelector('#email')", 40)
            assert await set_input("#email", EMAIL[OUTSIDER])
            await evaluate(
                "document.querySelector('#email').closest('form')"
                ".requestSubmit(); true"
            )
            assert await wait(
                "document.body.innerText.toLowerCase().includes('check your inbox')", 60
            ), await evaluate("document.body.innerText.slice(0,2000)")
            token_statuses = statuses("/api/v2/user/password/token")
            assert token_statuses == [200], token_statuses
            message, token, body = new_mail(
                EMAIL[OUTSIDER], before_mail, "userPasswordReset"
            )
            reset_link = mail_link(body, "userPasswordReset")
            save_mail("mail-browser-reset-" + OUTSIDER, EMAIL[OUTSIDER], message, True)
            await navigate(reset_link)
            await submit_password_reset(OUTSIDER_CHANGED)
            reset_statuses = statuses("/api/v2/user/password/reset")
            assert reset_statuses == [200], reset_statuses
            failed(
                login_request(OUTSIDER, PASSWORD),
                (401, 403, 412),
                "old password after browser reset",
            )
            login(OUTSIDER, OUTSIDER_CHANGED)
            evidence["password_reset_via_link"] = {
                "link": reset_link,
                "request_token_status": token_statuses,
                "reset_status": reset_statuses,
                "form_success_message": True,
                "old_password_rejected": True,
                "new_password_accepted": True,
            }
            record("password-reset")

            # Lock the TOTP account again; the lock mail always carries a reset
            # token.  Reset it through the browser and prove TOTP still gates
            # the account afterwards.
            before_mail = mail_uids(EMAIL[TOTP_USER])
            wrong = wrong_totp(created["totp_secret"])
            for _ in range(10):
                failed(
                    login_request(
                        TOTP_USER, created["totp_password"], wrong
                    ),
                    (400, 401, 403, 412),
                    "wrong totp before browser reset",
                )
            assert database(
                "SELECT status FROM users WHERE id=%s",
                (created["totp_user_id"],),
            ) == [(3,)], "ten wrong TOTP codes must lock the account"
            message, token, body = new_mail(
                EMAIL[TOTP_USER], before_mail, "userPasswordReset"
            )
            totp_reset_link = mail_link(body, "userPasswordReset")
            save_mail(
                "mail-browser-totp-reset",
                EMAIL[TOTP_USER],
                message,
                True,
            )
            await navigate(totp_reset_link)
            await submit_password_reset(TOTP_BROWSER)
            assert statuses("/api/v2/user/password/reset") == [200], statuses(
                "/api/v2/user/password/reset"
            )
            assert database(
                "SELECT status FROM users WHERE id=%s",
                (created["totp_user_id"],),
            ) == [(0,)], "browser reset must unlock the account"
            failed(
                login_request(TOTP_USER, created["totp_password"]),
                (400, 401, 403, 412),
                "old totp password after browser reset",
            )
            totp_required = login_request(TOTP_USER, TOTP_BROWSER)
            assert totp_required.status_code in (400, 401, 403, 412), (
                totp_required.status_code,
                totp_required.text[:1000],
            )
            assert totp_required.json().get("code") == 1017, (
                totp_required.text[:1000]
            )
            totp_client = fresh_totp_login(
                TOTP_USER, TOTP_BROWSER, created["totp_secret"]
            )
            ok(totp_client.get(BASE + "/api/v2/user"), (200,))
            created["totp_password"] = TOTP_BROWSER
            (RESULTS / "created.json").write_text(json.dumps(created, indent=2))
            evidence["totp_reset_via_link"] = {
                "link": totp_reset_link,
                "locked_status": 3,
                "unlocked_status": 0,
                "old_password_rejected": True,
                "totp_required_code": 1017,
                "new_password_and_totp_login": True,
            }
            record("totp-reset")

            # Keep the last mail-flow page (the successful reset form) as
            # visual evidence alongside the logged-in dashboard capture.
            (output / "browser-mail-flows.html").write_text(
                await evaluate("document.documentElement.outerHTML")
            )
            shot = await call("Page.captureScreenshot", {"format": "png"})
            (output / "browser-mail-flows.png").write_bytes(
                base64.b64decode(shot["data"])
            )

            # Cover every flow in this session, not only the last navigation.
            await evaluate("1")
            await asyncio.sleep(0.5)
            excluded_paths = sorted(
                {
                    (method, urlparse(url).path)
                    for method, url in all_requests
                    if matches_excluded_api(method, url, exclusion_rules)
                }
            )
            assert not excluded_paths, excluded_paths
            (output / "browser-network.json").write_text(
                json.dumps(
                    {
                        "routes": network_evidence,
                        "requests": sorted({url for _, url in all_requests}),
                        "request_methods": [
                            {"method": method, "url": url}
                            for method, url in sorted(set(all_requests))
                        ],
                        "errors": len(errors),
                    },
                    indent=2,
                )
            )
            save(
                "browser",
                dict(
                    evidence,
                    network_evidence_file="browser-network.json",
                    excluded_api_rules=exclusion_rules,
                    excluded_api_requests_observed=excluded_paths,
                    excluded_api_absence_verified=True,
                ),
            )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        log.close()


# ---------------------------------------------------------------------------
# Exported schema compared against the live PostgreSQL catalog.


def _quote_type(code):
    return {
        "a": "no_action",
        "r": "restrict",
        "c": "cascade",
        "n": "set_null",
    }.get(code, "unknown")


def live_schema():
    import psycopg2

    with psycopg2.connect(
        host="database",
        port=5432,
        dbname="website",
        user="website",
        password="website",
    ) as connection:
        cursor = connection.cursor()
        cursor.execute(
            """
            SELECT n.nspname, c.relname, c.oid
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r','p')
              AND n.nspname NOT IN ('pg_catalog','information_schema')
              AND n.nspname NOT LIKE 'pg_toast%'
              AND n.nspname NOT LIKE 'pg_temp_%'
            ORDER BY n.nspname, c.relname
            """
        )
        tables = []
        for schema_name, table_name, oid in cursor.fetchall():
            cursor.execute(
                """
                SELECT a.attname,
                       pg_catalog.format_type(a.atttypid, a.atttypmod),
                       NOT a.attnotnull,
                       pg_catalog.pg_get_expr(d.adbin, d.adrelid)
                FROM pg_catalog.pg_attribute a
                LEFT JOIN pg_catalog.pg_attrdef d
                  ON d.adrelid = a.attrelid AND d.adnum = a.attnum
                WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped
                ORDER BY a.attnum
                """,
                (oid,),
            )
            columns = [
                {
                    "name": name,
                    "type": type_name,
                    "nullable": bool(nullable),
                    "default": default,
                }
                for name, type_name, nullable, default in cursor.fetchall()
            ]
            cursor.execute(
                """
                SELECT a.attname
                FROM pg_catalog.pg_constraint c
                JOIN LATERAL unnest(c.conkey) WITH ORDINALITY
                  AS k(attnum, ordinal) ON true
                JOIN pg_catalog.pg_attribute a
                  ON a.attrelid = c.conrelid AND a.attnum = k.attnum
                WHERE c.conrelid = %s AND c.contype = 'p'
                ORDER BY k.ordinal
                """,
                (oid,),
            )
            primary_key = [row[0] for row in cursor.fetchall()]
            cursor.execute(
                """
                SELECT c.conname, a.attname, ta.attname, rt.relname,
                       c.confdeltype, c.confupdtype, k.ordinal
                FROM pg_catalog.pg_constraint c
                JOIN LATERAL unnest(c.conkey, c.confkey) WITH ORDINALITY
                  AS k(attnum, tgtattnum, ordinal) ON true
                JOIN pg_catalog.pg_attribute a
                  ON a.attrelid = c.conrelid AND a.attnum = k.attnum
                JOIN pg_catalog.pg_attribute ta
                  ON ta.attrelid = c.confrelid AND ta.attnum = k.tgtattnum
                JOIN pg_catalog.pg_class rt ON rt.oid = c.confrelid
                WHERE c.conrelid = %s AND c.contype = 'f'
                ORDER BY c.conname, k.ordinal
                """,
                (oid,),
            )
            foreign_keys = []
            grouped = {}
            for name, source, target, ref_table, on_delete, on_update, _ in (
                cursor.fetchall()
            ):
                entry = grouped.setdefault(
                    name,
                    {
                        "columns": [],
                        "references_table": ref_table,
                        "references_columns": [],
                        "on_delete": _quote_type(on_delete),
                        "on_update": _quote_type(on_update),
                    },
                )
                entry["columns"].append(source)
                entry["references_columns"].append(target)
            foreign_keys = list(grouped.values())
            cursor.execute(
                """
                SELECT c.conname, pg_catalog.pg_get_constraintdef(c.oid, true)
                FROM pg_catalog.pg_constraint c
                WHERE c.conrelid = %s AND c.contype = 'c'
                ORDER BY c.conname
                """,
                (oid,),
            )
            checks = [
                {"name": name, "expression": expression}
                for name, expression in cursor.fetchall()
            ]
            cursor.execute(
                """
                SELECT ic.relname, i.indisunique,
                       pg_catalog.pg_get_indexdef(
                           i.indexrelid, pos::integer, true
                       )
                FROM pg_catalog.pg_index i
                JOIN pg_catalog.pg_class ic ON ic.oid = i.indexrelid
                CROSS JOIN generate_series(
                    1, i.indnkeyatts::integer
                ) AS pos
                WHERE i.indrelid = %s
                ORDER BY ic.relname, pos
                """,
                (oid,),
            )
            indexes = []
            index_groups = {}
            for name, unique, column in cursor.fetchall():
                entry = index_groups.setdefault(
                    name, {"name": name, "columns": [], "unique": bool(unique)}
                )
                entry["columns"].append(column)
            indexes = list(index_groups.values())
            tables.append(
                {
                    "schema": schema_name,
                    "name": table_name,
                    "columns": columns,
                    "primary_key": primary_key,
                    "foreign_keys": foreign_keys,
                    "checks": checks,
                    "indexes": indexes,
                }
            )
    return tables


def schema():
    document = json.loads(Path("/workspace/schema.json").read_text())
    assert document["version"] == 1
    assert document["website"] == "vikunja"
    assert document["database"] == {"engine": "postgresql", "name": "website"}
    exported = {table["name"]: table for table in document["tables"]}
    live = {table["name"]: table for table in live_schema()}
    assert set(exported) == set(live), (
        sorted(set(exported) - set(live)),
        sorted(set(live) - set(exported)),
    )
    for name in sorted(exported):
        assert exported[name] == live[name], name
    required = {
        "users",
        "projects",
        "tasks",
        "labels",
        "label_tasks",
        "teams",
        "team_members",
        "team_projects",
        "users_projects",
        "task_attachments",
        "files",
        "api_tokens",
        "totp",
        "user_tokens",
        "migration",
        "license_status",
    }
    assert required <= set(exported), required - set(exported)
    save(
        "schema",
        {
            "tables": len(exported),
            "columns": sum(len(table["columns"]) for table in exported.values()),
            "foreign_keys": sum(
                len(table["foreign_keys"]) for table in exported.values()
            ),
            "indexes": sum(len(table["indexes"]) for table in exported.values()),
            "matches_live_postgresql": True,
        },
    )


def run():
    mode = sys.argv[1]
    if mode == "serena":
        asyncio.run(serena())
    elif mode == "protocols":
        asyncio.run(protocols())
    elif mode == "browser":
        asyncio.run(browser())
    else:
        globals()[mode]()


if __name__ == "__main__":
    RESULTS.mkdir(exist_ok=True)
    run()
