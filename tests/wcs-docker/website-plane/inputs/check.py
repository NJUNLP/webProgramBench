"""Real Plane acceptance checks executed inside the experiment ground container.

The modes named by the shared verification contract are network/business/
persistent/fresh/serena.  `browser` exercises the removed front-end entries with
a real Chromium driven over the DevTools protocol, and `schema` compares the
exported PostgreSQL catalog document with the live database.

Every check uses the native Plane HTTP API and the real experiment Mailu.  The
two seeded accounts are read from the public experiment values, not from a
shared default: Plane uses different credentials from the other websites.
"""

import asyncio
import base64
import html
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import websockets
from bs4 import BeautifulSoup
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from website_checks import BASE, database, save, session

RESULTS = Path("/workspace/results")

WORKSPACE_SLUG = "wcs-workspace"
WORKSPACE_NAME = "WCS Workspace"

ADMIN_EMAIL = "owner@mail.test"
ADMIN_PASSWORD = "WcsPlane!9xK2mVq7Lr4Tz"
MEMBER_EMAIL = "member@mail.test"
MEMBER_PASSWORD = "WcsMember!7tR4nZq2Pv8Kx"

# A new address created through the native sign-up view, then invited by the
# workspace administrator.  Kept out of provided_resource_values.json because
# it is created by this acceptance run, not by start-up seeding.
INVITEE_EMAIL = "invitee@mail.test"
INVITEE_PASSWORD = "WcsInvitee!5pL3wZ8k"

NEW_PASSWORD = "WcsPlaneChanged!7rQ2mN9x"
PROFILE_NAME = "WCS Owner Changed"

MARKER = "wcs-plane-persistent-marker"
MARKER_CYCLE = "wcs-plane-persistent-cycle"

REMOVED_ADMIN_PATHS = ("/god-mode/authentication", "/god-mode/ai", "/god-mode/image")
REMOVED_APP_PATHS = ("/auth/google/", "/auth/github/", "/auth/gitlab/", "/auth/gitea/")

# Retained browser operations write values that later phases look up.  The
# profile name is changed through the real settings form, and the work item is
# created through the native quick-add form on the issues page.
PROFILE_NAME_BROWSER = "WCS Browser Edited"
# Plane's display-name validator allows letters, numbers, periods, hyphens and
# underscores only, so the display name cannot contain spaces.
PROFILE_DISPLAY_BROWSER = "WCS-Browser-Edited"
BROWSER_ISSUE_MARKER = "wcs-plane-browser-issue"

# A real attachment crosses the application's native presigned flow:
# POST asset metadata -> presigned POST to website.test/uploads -> PATCH
# upload status -> GET redirect -> GET bytes.  The name is stable so the
# isolation, persistence and reset phases can query the same asset.
FILE_MARKER = "wcs-plane-file-marker"
FILE_NAME = FILE_MARKER + ".pdf"
FILE_MIME = "application/pdf"
FILE_BYTES = (
    b"%PDF-1.4\n"
    b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n"
    b"trailer<</Root 1 0 R>>\n%%EOF\n"
)

# Synthetic project-invitation fixtures for the method-preservation review.
# They are created through the native Django ORM in the API container and are
# removed again after the focused read/delete checks.
SYNTHETIC_ADMIN_INVITE = "synthetic-admin-invite@mail.test"
SYNTHETIC_OUTSIDER_INVITE = "synthetic-outsider-invite@mail.test"
SYNTHETIC_OUTSIDER_EMAIL = "review-outsider@mail.test"
SYNTHETIC_OUTSIDER_PASSWORD = "WcsReviewOutsider!7kQ2mN"


# ---------------------------------------------------------------------------
# small database and HTTP helpers
# ---------------------------------------------------------------------------


def scalar(sql, args=()):
    rows = database(sql, args)
    return rows[0][0] if rows else None


def one(sql, args=()):
    rows = database(sql, args)
    return rows[0] if rows else None


def rows(sql, args=()):
    return database(sql, args)


def api(client, method, path, payload=None, headers=None):
    return client.request(
        method,
        BASE + path,
        json=payload,
        headers={"Origin": BASE, "Referer": BASE + "/", **(headers or {})},
    )


def csrf(client):
    response = client.get(
        BASE + "/auth/get-csrf-token/", headers={"Referer": BASE + "/"}
    )
    response.raise_for_status()
    return response.json()["csrf_token"]


def login(email, password):
    """Native form sign-in; returns (client, response) or (None, response)."""
    client = session()
    token = csrf(client)
    response = client.post(
        BASE + "/auth/sign-in/",
        data={"email": email, "password": password},
        headers={
            "X-CSRFToken": token,
            "Origin": BASE,
            "Referer": BASE + "/",
        },
    )
    if "error_code" in str(response.url):
        return None, response
    me = client.get(BASE + "/api/users/me/")
    assert me.status_code == 200, (email, me.status_code, me.text[:2000])
    return client, response


def signup(email, password):
    client = session()
    token = csrf(client)
    response = client.post(
        BASE + "/auth/sign-up/",
        data={"email": email, "password": password},
        headers={
            "X-CSRFToken": token,
            "Origin": BASE,
            "Referer": BASE + "/",
        },
    )
    assert "error_code" not in str(response.url), (response.url, response.text[:2000])
    return client, response


def messages(email):
    response = session().get(
        "http://mail.test/api/hacker/v1/mailboxes/"
        + email
        + "/messages?per_page=1024"
    )
    if response.status_code == 404:
        return []
    response.raise_for_status()
    document = response.json()
    return document.get("messages", document.get("items", []))


def message_uids(email):
    return {str(message.get("uid")) for message in messages(email)}


def message_content(message):
    return html.unescape(
        (message.get("html") or "")
        + "\n"
        + (message.get("text") or "")
        + "\n"
        + (message.get("body") or "")
    )


def message_links(message):
    content = message_content(message)
    links = []
    soup = BeautifulSoup(content, "html.parser")
    for anchor in soup.find_all("a", href=True):
        links.append(html.unescape(anchor["href"]))
    links.extend(re.findall(r"http://website\.test/[^\s<>\"')]+", content))
    return [link.rstrip(".,;") for link in links]


def wait_for_message(email, before, fragment, description, timeout=240):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for message in messages(email):
            if str(message.get("uid")) in before:
                continue
            for link in message_links(message):
                if fragment in link:
                    assert email in json.dumps(
                        message.get("to") or message.get("rcpt") or ""
                    ), (email, message.get("to"))
                    return message, link
        time.sleep(1)
    raise AssertionError("No new application e-mail containing " + fragment + " (" + description + ")")


def wait_until(predicate, description, timeout=90, interval=0.25):
    """Poll a Python predicate; used for database state after a UI submit."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("timed out: " + description)


def csrf_headers(client, referer=None):
    return {
        "X-CSRFToken": csrf(client),
        "Origin": BASE,
        "Referer": referer or (BASE + "/"),
    }


def presigned_url_parts(url):
    """The native storage client must sign URLs against the website entry."""
    parsed = urlparse(url)
    assert parsed.hostname == "website.test", url
    assert parsed.path.startswith("/uploads"), url
    return parsed


def upload_native_attachment(client, workspace_slug, project_id, issue_id):
    """Upload a real attachment through Plane's native presigned flow."""
    path = (
        "/api/assets/v2/workspaces/%s/projects/%s/issues/%s/attachments/"
        % (workspace_slug, project_id, issue_id)
    )
    created = api(
        client,
        "POST",
        path,
        {"name": FILE_NAME, "type": FILE_MIME, "size": len(FILE_BYTES)},
        headers=csrf_headers(client),
    )
    assert created.status_code == 200, created.text[:2000]
    signed = created.json()
    upload_data = signed["upload_data"]
    assert upload_data["fields"].get("key"), upload_data
    presigned_url_parts(upload_data["url"])
    with httpx.Client(trust_env=False, timeout=120) as raw:
        uploaded = raw.post(
            upload_data["url"],
            data=upload_data["fields"],
            files={"file": (FILE_NAME, FILE_BYTES, FILE_MIME)},
        )
    assert 200 <= uploaded.status_code < 300, (
        uploaded.status_code,
        uploaded.text[:2000],
    )
    asset_id = signed["asset_id"]
    marked = api(
        client,
        "PATCH",
        path + str(asset_id) + "/",
        {},
        headers=csrf_headers(client),
    )
    assert marked.status_code == 204, (marked.status_code, marked.text[:2000])
    listing = api(client, "GET", path)
    assert listing.status_code == 200, listing.text[:2000]
    attachments = listing.json()
    match = [row for row in attachments if str(row.get("id")) == str(asset_id)]
    assert match, attachments
    assert match[0].get("attributes", {}).get("name") == FILE_NAME, match[0]
    asset_url = signed.get("asset_url") or match[0].get("asset_url")
    assert asset_url, signed
    redirect = client.get(BASE + asset_url, follow_redirects=False)
    assert redirect.status_code in (301, 302, 307, 308), (
        redirect.status_code,
        redirect.text[:800],
    )
    location = redirect.headers["location"]
    presigned_url_parts(location)
    assert FILE_NAME in location, location
    with httpx.Client(trust_env=False, follow_redirects=True, timeout=120) as raw:
        fetched = raw.get(location)
    assert fetched.status_code == 200, fetched.status_code
    assert fetched.content == FILE_BYTES, (len(fetched.content), len(FILE_BYTES))
    row = one(
        "SELECT asset, size, is_uploaded, attributes->>'name' FROM file_assets "
        "WHERE id=%s",
        (asset_id,),
    )
    assert row, "file asset database row missing"
    asset_key, size, is_uploaded, stored_name = row
    assert is_uploaded is True, row
    assert stored_name == FILE_NAME, row
    assert int(size) == len(FILE_BYTES), row
    evidence = {
        "asset_id": str(asset_id),
        "asset_key": asset_key,
        "stored_name": stored_name,
        "size": len(FILE_BYTES),
        "presigned_post_host": urlparse(upload_data["url"]).hostname,
        "presigned_post_path": urlparse(upload_data["url"]).path,
        "presigned_get_host": urlparse(location).hostname,
        "presigned_get_path": urlparse(location).path,
        "upload_status": uploaded.status_code,
        "mark_uploaded_status": marked.status_code,
        "attachment_list_count": len(attachments),
        "readback_bytes_match": True,
        "native_flow": (
            "POST asset metadata -> presigned POST through website.test/uploads "
            "-> PATCH uploaded -> GET redirect -> GET object bytes"
        ),
    }
    save("file-upload", evidence)
    return evidence


def latest_native_file():
    return one(
        "SELECT id, asset FROM file_assets WHERE attributes->>'name'=%s "
        "AND is_uploaded=True AND is_deleted=False ORDER BY created_at DESC LIMIT 1",
        (FILE_NAME,),
    )


def readback_native_file(client, asset_id):
    row = one("SELECT project_id, issue_id FROM file_assets WHERE id=%s", (asset_id,))
    assert row, "file asset row missing"
    project_id, issue_id = row
    path = (
        "/api/assets/v2/workspaces/%s/projects/%s/issues/%s/attachments/%s/"
        % (WORKSPACE_SLUG, project_id, issue_id, asset_id)
    )
    redirect = client.get(BASE + path, follow_redirects=False)
    assert redirect.status_code in (301, 302, 307, 308), (
        redirect.status_code,
        redirect.text[:800],
    )
    location = redirect.headers["location"]
    presigned_url_parts(location)
    assert FILE_NAME in location, location
    with httpx.Client(trust_env=False, follow_redirects=True, timeout=120) as raw:
        fetched = raw.get(location)
    assert fetched.status_code == 200, fetched.status_code
    assert fetched.content == FILE_BYTES, (len(fetched.content), len(FILE_BYTES))
    return {
        "asset_id": str(asset_id),
        "readback_bytes_match": True,
        "presigned_get_host": urlparse(location).hostname,
    }


# ---------------------------------------------------------------------------
# network
# ---------------------------------------------------------------------------


def network():
    addresses = {}
    for host in ("website.test", "mail.test", "serena.test", "database"):
        address = socket.gethostbyname(host)
        assert address, host
        addresses[host] = address
    assert database("SELECT current_database(), current_user") == [("website", "website")]

    document = session().get(BASE + "/")
    assert document.status_code == 200, document.status_code
    assert not document.headers.get("Strict-Transport-Security")
    assert '<div id="root"' in document.text or "<body" in document.text

    admin_shell = session().get(BASE + "/god-mode/")
    assert admin_shell.status_code == 200
    space_shell = session().get(BASE + "/spaces/")
    assert space_shell.status_code == 200
    assert "text/html" in space_shell.headers.get("content-type", "")

    config = session().get(BASE + "/api/instances/").json()["config"]
    assert config["is_google_enabled"] is False
    assert config["is_github_enabled"] is False
    assert config["is_gitlab_enabled"] is False
    assert config["is_gitea_enabled"] is False
    assert config["is_magic_login_enabled"] is False
    assert config["is_email_password_enabled"] is True
    assert config["enable_signup"] is True
    assert config["is_smtp_configured"] is True
    assert config["has_unsplash_configured"] is False
    assert config["has_llm_configured"] is False
    assert config["app_base_url"].startswith("http://website.test")

    # A mailbox record is only created by Mailu on the first delivery, so query
    # the mailbox-independent health endpoint here. Business checks use the
    # per-mailbox endpoint after actually triggering mail.
    mailu_health = session().get("http://mail.test/api/hacker/v1/health")
    assert mailu_health.status_code == 200, mailu_health.status_code
    assert mailu_health.json().get("status") == "ok", mailu_health.text[:2000]

    # The excluded magic-link flow must be rejected by the native provider
    # gate, not silently start an e-mail flow.
    magic = session().post(
        BASE + "/auth/magic-generate/",
        json={"email": ADMIN_EMAIL},
        headers={"Origin": BASE, "Referer": BASE + "/"},
    )
    assert magic.status_code == 400, magic.text[:2000]
    assert magic.json().get("error_message") == "MAGIC_LINK_LOGIN_DISABLED", (
        magic.status_code,
        magic.text[:2000],
    )

    save(
        "network",
        {
            "dns": addresses,
            "entry_http_no_hsts": True,
            "admin_and_space_shells": True,
            "postgresql": True,
            "mailu_http": True,
            "magic_link_rejected": True,
            "excluded_features_disabled": True,
        },
    )


# ---------------------------------------------------------------------------
# native Live HTTP service (separate Express app behind /live)
# ---------------------------------------------------------------------------


def live():
    """Exercise the public Live HTTP operations through the entry proxy.

    The collaboration WebSocket is intentionally out of scope here.  Native
    PDF authentication and body validation are always asserted; the full PDF
    render is asserted only when the native page fetch succeeds, and a 4xx/5xx
    is recorded that way rather than treated as success.
    """
    results = {}
    base = BASE + "/live"

    health = session().get(base + "/health/")
    assert health.status_code == 200, (health.status_code, health.text[:2000])
    health_body = health.json()
    assert health_body.get("status") == "OK", health_body
    results["health"] = {"status_code": 200, "status": health_body.get("status")}

    convert = session().post(
        base + "/convert-document/",
        json={"description_html": "<p>WCS live conversion</p>", "variant": "document"},
    )
    assert convert.status_code == 200, (convert.status_code, convert.text[:2000])
    convert_body = convert.json()
    assert "description_json" in convert_body and "description_binary" in convert_body, (
        list(convert_body)
    )
    results["convert_document"] = {
        "status_code": 200,
        "has_description_json": True,
        "has_description_binary": True,
        "description_binary_length": len(str(convert_body.get("description_binary") or "")),
    }

    unauthorized = session().post(base + "/pdf-export/", json={})
    assert unauthorized.status_code == 401, (
        unauthorized.status_code,
        unauthorized.text[:2000],
    )
    results["pdf_export_unauthenticated"] = {"status_code": 401}

    admin = login(ADMIN_EMAIL, NEW_PASSWORD)[0] or login(ADMIN_EMAIL, ADMIN_PASSWORD)[0]
    assert admin, "cannot sign in for the PDF export validation"
    invalid = admin.post(base + "/pdf-export/", json={})
    assert invalid.status_code == 400, (invalid.status_code, invalid.text[:2000])
    results["pdf_export_invalid_body"] = {"status_code": 400}

    page = one(
        "SELECT p.id, p.name, pp.project_id, w.slug FROM pages p "
        "JOIN workspaces w ON w.id=p.workspace_id "
        "JOIN project_pages pp ON pp.page_id=p.id AND pp.deleted_at IS NULL "
        "WHERE p.deleted_at IS NULL LIMIT 1"
    )
    assert page, "workspace_seed created no project page for the PDF check"
    payload = {
        "pageId": str(page[0]),
        "workspaceSlug": page[3],
        "projectId": str(page[2]),
        "title": page[1] or "WCS PDF Export",
        "noAssets": True,
    }
    pdf = admin.post(base + "/pdf-export/", json=payload)
    pdf_result = {
        "status_code": pdf.status_code,
        "content_type": pdf.headers.get("content-type"),
        "bytes": len(pdf.content),
        "page_id": str(page[0]),
    }
    if pdf.status_code == 200:
        assert pdf.content[:4] == b"%PDF", pdf.content[:20]
        pdf_result["pdf_magic"] = True
        pdf_result["verified_full_export"] = True
    else:
        pdf_result["verified_full_export"] = False
        pdf_result["native_error_body"] = pdf.text[:2000]
    results["pdf_export"] = pdf_result
    save("live-http", results)


# ---------------------------------------------------------------------------
# business
# ---------------------------------------------------------------------------


def business_context():
    instance = one("SELECT is_setup_done, is_telemetry_enabled FROM instances")
    assert instance == (True, False), instance
    admin = one(
        "SELECT id, email, first_name FROM users WHERE email=%s",
        (ADMIN_EMAIL,),
    )
    assert admin, "seeded instance administrator is missing"
    member = one(
        "SELECT id, email FROM users WHERE email=%s",
        (MEMBER_EMAIL,),
    )
    assert member, "seeded workspace member is missing"
    workspace = one(
        "SELECT id, name, slug FROM workspaces WHERE slug=%s AND deleted_at IS NULL",
        (WORKSPACE_SLUG,),
    )
    assert workspace, "seeded workspace is missing"
    assert workspace[1] == WORKSPACE_NAME, workspace
    assert one("SELECT count(*) FROM instance_admins WHERE user_id=%s", (admin[0],))[0] == 1
    project = one(
        "SELECT id, name, identifier FROM projects WHERE workspace_id=%s AND deleted_at IS NULL",
        (workspace[0],),
    )
    assert project, "native workspace_seed project is missing"
    assert project[1] == WORKSPACE_NAME
    return admin, member, workspace, project


def seeded_counts(workspace_id, project_id):
    return {
        "projects": scalar(
            "SELECT count(*) FROM projects WHERE workspace_id=%s AND deleted_at IS NULL",
            (workspace_id,),
        ),
        "states": scalar(
            "SELECT count(*) FROM states WHERE project_id=%s AND deleted_at IS NULL",
            (project_id,),
        ),
        "labels": scalar(
            "SELECT count(*) FROM labels WHERE project_id=%s AND deleted_at IS NULL",
            (project_id,),
        ),
        "cycles": scalar(
            "SELECT count(*) FROM cycles WHERE project_id=%s AND deleted_at IS NULL",
            (project_id,),
        ),
        "modules": scalar(
            "SELECT count(*) FROM modules WHERE project_id=%s AND deleted_at IS NULL",
            (project_id,),
        ),
        "issues": scalar(
            "SELECT count(*) FROM issues WHERE project_id=%s AND deleted_at IS NULL",
            (project_id,),
        ),
        "pages": scalar(
            "SELECT count(*) FROM pages WHERE workspace_id=%s AND deleted_at IS NULL",
            (workspace_id,),
        ),
        "views": scalar(
            "SELECT count(*) FROM issue_views WHERE workspace_id=%s AND deleted_at IS NULL",
            (workspace_id,),
        ),
    }


def business():
    admin, member, workspace, project = business_context()
    workspace_id, _, slug = workspace
    project_id = project[0]

    human_members = rows(
        "SELECT u.email, wm.role, wm.is_active FROM workspace_members wm "
        "JOIN users u ON u.id=wm.member_id "
        "WHERE wm.workspace_id=%s AND wm.deleted_at IS NULL AND u.is_bot=False "
        "ORDER BY wm.role DESC",
        (workspace_id,),
    )
    assert human_members == [
        (ADMIN_EMAIL, 20, True),
        (MEMBER_EMAIL, 15, True),
    ], human_members
    bot_member = scalar(
        "SELECT count(*) FROM workspace_members wm JOIN users u ON u.id=wm.member_id "
        "WHERE wm.workspace_id=%s AND wm.deleted_at IS NULL AND u.is_bot=True",
        (workspace_id,),
    )
    assert bot_member == 1
    project_humans = rows(
        "SELECT u.email, pm.role FROM project_members pm JOIN users u ON u.id=pm.member_id "
        "WHERE pm.project_id=%s AND pm.deleted_at IS NULL AND u.is_bot=False ORDER BY pm.role DESC",
        (project_id,),
    )
    assert project_humans == [(ADMIN_EMAIL, 20), (MEMBER_EMAIL, 15)], project_humans
    counts = seeded_counts(workspace_id, project_id)
    assert all(value and value > 0 for value in counts.values()), counts

    admin_client, _ = login(ADMIN_EMAIL, ADMIN_PASSWORD)
    assert admin_client, "seeded administrator cannot sign in"
    me = admin_client.get(BASE + "/api/users/me/").json()
    assert me["email"] == ADMIN_EMAIL
    assert me["id"] == str(admin[0])
    profile = one(
        "SELECT is_onboarded, last_workspace_id FROM profiles WHERE user_id=%s",
        (admin[0],),
    )
    assert profile and profile[0] is True and str(profile[1]) == str(workspace_id), profile

    state_id = scalar(
        "SELECT id FROM states WHERE project_id=%s AND deleted_at IS NULL ORDER BY sequence LIMIT 1",
        (project_id,),
    )
    assert state_id, "workspace_seed created no state"
    issue_response = api(
        admin_client,
        "POST",
        "/api/workspaces/%s/projects/%s/issues/" % (slug, project_id),
        {"name": MARKER, "state_id": str(state_id), "priority": "medium"},
    )
    assert issue_response.status_code == 201, issue_response.text[:2000]
    issue_id = issue_response.json()["id"]
    issue_row = one(
        "SELECT name, state_id FROM issues WHERE id=%s AND deleted_at IS NULL",
        (issue_id,),
    )
    assert issue_row == (MARKER, state_id), issue_row
    # Upload a real attachment through the application's own presigned flow.
    # The POST/redirect/readback all pass through website.test, and the stored
    # object is checked against PostgreSQL and the bytes returned by the API.
    file_upload = upload_native_attachment(admin_client, slug, project_id, issue_id)

    cycle_response = api(
        admin_client,
        "POST",
        "/api/workspaces/%s/projects/%s/cycles/" % (slug, project_id),
        {"name": MARKER_CYCLE},
    )
    assert cycle_response.status_code == 201, cycle_response.text[:2000]
    cycle_id = cycle_response.json()["id"]
    assert one(
        "SELECT name FROM cycles WHERE id=%s AND deleted_at IS NULL", (cycle_id,)
    ) == (MARKER_CYCLE,)

    token_response = api(
        admin_client, "POST", "/api/users/api-tokens/", {"label": "wcs-plane-acceptance"}
    )
    assert token_response.status_code == 201, token_response.text[:2000]
    api_token = token_response.json()["token"]
    assert api_token
    anonymous = session()
    assert anonymous.get(BASE + "/api/v1/users/me/").status_code == 401
    keyed = session().get(
        BASE + "/api/v1/users/me/", headers={"X-Api-Key": api_token}
    )
    assert keyed.status_code == 200, keyed.text[:2000]
    assert keyed.json()["id"] == str(admin[0])

    invitee_client, _ = signup(INVITEE_EMAIL, INVITEE_PASSWORD)
    invitee = one(
        "SELECT id FROM users WHERE email=%s", (INVITEE_EMAIL,)
    )
    assert invitee, "native sign-up did not create the invitee account"

    before_invitation = message_uids(INVITEE_EMAIL)
    invitation = api(
        admin_client,
        "POST",
        "/api/workspaces/%s/invitations/" % slug,
        {"emails": [{"email": INVITEE_EMAIL, "role": 15}]},
    )
    assert invitation.status_code == 200, invitation.text[:2000]
    invite_row = one(
        "SELECT id, token FROM workspace_member_invites "
        "WHERE email=%s AND deleted_at IS NULL ORDER BY created_at DESC LIMIT 1",
        (INVITEE_EMAIL,),
    )
    assert invite_row, "workspace invitation row missing"
    invitation_message, invitation_link = wait_for_message(
        INVITEE_EMAIL,
        before_invitation,
        "/workspace-invitations/",
        "workspace invitation",
    )
    invitation_content = message_content(invitation_message)
    assert WORKSPACE_NAME in str(invitation_message.get("subject") or "")
    assert WORKSPACE_NAME in invitation_content, invitation_content[:2000]
    # The link delivered by e-mail must carry exactly the invitation the
    # administrator created; the acceptance below uses those e-mail values.
    invitation_query = parse_qs(urlparse(invitation_link).query)
    link_invitation_id = (invitation_query.get("invitation_id") or [""])[0]
    link_slug = (invitation_query.get("slug") or [""])[0]
    link_token = (invitation_query.get("token") or [""])[0]
    assert link_invitation_id == str(invite_row[0]), (link_invitation_id, invite_row)
    assert link_slug == slug, (link_slug, slug)
    assert link_token == invite_row[1], "e-mail token differs from the stored invitation"
    # The invitation is accepted through the real frontend: sign in normally as
    # the invited user, open the HTTP link from the new Mailu message, and click
    # the rendered Accept control.  No token is posted by the test itself.
    invitation_browser = accept_invitation_in_browser(
        invitation_link, INVITEE_EMAIL, INVITEE_PASSWORD
    )
    save(
        "mail-invitation",
        {
            "uid": invitation_message.get("uid"),
            "subject": invitation_message.get("subject"),
            "to": invitation_message.get("to"),
            "link": invitation_link,
            "email_token_matches_stored_invitation": True,
            "browser_accepted": invitation_browser["accepted_in_browser"],
            "browser_membership_confirmed": invitation_browser[
                "membership_confirmed"
            ],
            "browser_join_status": invitation_browser["join_status"],
            "browser_join_response_observed": invitation_browser[
                "join_response_observed"
            ],
            "browser_join_request_seen": invitation_browser["join_request_seen"],
            "browser_final_url": invitation_browser["final_url"],
            "browser_dom": invitation_browser["dom"],
            "browser_screenshot": invitation_browser["screenshot"],
            "browser_network": invitation_browser["network"],
            "interactive_flow": (
                "sign-in normally as the invited user, open the new e-mail link, "
                "click Accept in the browser"
            ),
        },
    )
    joined = one(
        "SELECT role, is_active FROM workspace_members "
        "WHERE workspace_id=%s AND member_id=%s AND deleted_at IS NULL",
        (workspace_id, invitee[0]),
    )
    assert joined == (15, True), joined
    assert scalar(
        "SELECT count(*) FROM workspace_member_invites "
        "WHERE email=%s AND deleted_at IS NULL",
        (INVITEE_EMAIL,),
    ) == 0

    invitee_login, _ = login(INVITEE_EMAIL, INVITEE_PASSWORD)
    assert invitee_login, "invited member cannot sign in"
    members_response = invitee_login.get(
        BASE + "/api/workspaces/%s/members/" % slug
    )
    assert members_response.status_code == 200
    # Native `WorkSpaceAdminPermission` accepts roles Admin and Member, so a
    # Member may invite lower roles; the documented guard is that nobody may
    # invite a role higher than their own (400 before any invite is stored).
    denied = api(
        invitee_login,
        "POST",
        "/api/workspaces/%s/invitations/" % slug,
        {"emails": [{"email": "third@mail.test", "role": 20}]},
    )
    assert denied.status_code == 400, (denied.status_code, denied.text[:2000])
    assert "higher role" in denied.text, denied.text[:2000]
    assert scalar(
        "SELECT count(*) FROM workspace_member_invites "
        "WHERE email=%s AND deleted_at IS NULL",
        ("third@mail.test",),
    ) == 0

    project_member = api(
        admin_client,
        "POST",
        "/api/workspaces/%s/projects/%s/members/" % (slug, project_id),
        {"members": [{"member_id": str(invitee[0]), "role": 15}]},
    )
    assert project_member.status_code == 201, project_member.text[:2000]
    assert one(
        "SELECT role, is_active FROM project_members "
        "WHERE project_id=%s AND member_id=%s AND deleted_at IS NULL",
        (project_id, invitee[0]),
    ) == (15, True)

    before_reset = message_uids(ADMIN_EMAIL)
    forgot = session().post(
        BASE + "/auth/forgot-password/",
        json={"email": ADMIN_EMAIL},
        headers={"Origin": BASE, "Referer": BASE + "/"},
    )
    assert forgot.status_code == 200, forgot.text[:2000]
    reset_message, reset_link = wait_for_message(
        ADMIN_EMAIL, before_reset, "/accounts/reset-password/", "password reset"
    )
    parsed = urlparse(reset_link)
    query = parse_qs(parsed.query)
    assert query.get("email") == [ADMIN_EMAIL]
    # Submit the real reset-password form from the new e-mail link in Chromium.
    # The test never posts the uidb64/token pair itself.
    reset_browser = reset_password_in_browser(reset_link, ADMIN_EMAIL, NEW_PASSWORD)
    save(
        "mail-reset",
        {
            "uid": reset_message.get("uid"),
            "subject": reset_message.get("subject"),
            "to": reset_message.get("to"),
            "link": reset_link,
            "browser_form_submitted": reset_browser["form_submitted"],
            "browser_form_action": reset_browser["form_action"],
            "browser_request_status": reset_browser["request_status"],
            "browser_final_url": reset_browser["final_url"],
            "browser_dom": reset_browser["dom"],
            "browser_screenshot": reset_browser["screenshot"],
            "browser_network": reset_browser["network"],
            "interactive_flow": (
                "open the new e-mail link and submit the rendered reset-password form"
            ),
        },
    )

    old_login, old_response = login(ADMIN_EMAIL, ADMIN_PASSWORD)
    assert old_login is None and "error_code" in str(old_response.url)
    new_login, _ = login(ADMIN_EMAIL, NEW_PASSWORD)
    assert new_login, "the new password does not sign in"
    changed = api(
        new_login, "PATCH", "/api/users/me/", {"first_name": PROFILE_NAME}
    )
    assert changed.status_code == 200, changed.text[:2000]
    assert changed.json()["first_name"] == PROFILE_NAME

    save(
        "business",
        {
            "seeded_admin_and_member": True,
            "seeded_project_states_labels_cycles_modules_issues_pages_views": counts,
            "unique_issue_marker": MARKER,
            "unique_cycle_marker": MARKER_CYCLE,
            "api_token_and_v1": True,
            "api_v1_without_key": 401,
            "invitation_email_used": True,
            "invitation_accepted_in_browser": True,
            "invited_member_role": 15,
            "ordinary_member_cannot_invite_higher_role": 400,
            "project_member_added_without_broken_invitation_api": True,
            "password_reset_email_used": True,
            "password_reset_submitted_in_browser": True,
            "old_password_rejected": True,
            "profile_changed": True,
            "native_file_upload_and_readback": file_upload,
        },
    )


# ---------------------------------------------------------------------------
# persistent / fresh
# ---------------------------------------------------------------------------


def persistent():
    client, _ = login(ADMIN_EMAIL, NEW_PASSWORD)
    assert client, "changed password did not survive stop/up"
    me = client.get(BASE + "/api/users/me/").json()
    assert me["first_name"] == PROFILE_NAME_BROWSER, me
    admin_id = me["id"]
    project = one(
        "SELECT p.id FROM projects p JOIN workspaces w ON w.id=p.workspace_id "
        "WHERE w.slug=%s AND p.deleted_at IS NULL",
        (WORKSPACE_SLUG,),
    )
    assert one(
        "SELECT count(*) FROM issues WHERE name=%s AND project_id=%s AND deleted_at IS NULL",
        (MARKER, project[0]),
    )[0] == 1
    assert one(
        "SELECT count(*) FROM cycles WHERE name=%s AND project_id=%s AND deleted_at IS NULL",
        (MARKER_CYCLE, project[0]),
    )[0] == 1
    assert scalar(
        "SELECT count(*) FROM workspace_members wm JOIN users u ON u.id=wm.member_id "
        "WHERE wm.workspace_id=(SELECT id FROM workspaces WHERE slug=%s AND deleted_at IS NULL) "
        "AND u.email=%s AND wm.role=15 AND wm.deleted_at IS NULL",
        (WORKSPACE_SLUG, INVITEE_EMAIL),
    ) == 1
    assert (
        scalar(
            "SELECT count(*) FROM api_tokens WHERE user_id=%s AND deleted_at IS NULL",
            (admin_id,),
        )
        or 0
    ) >= 1
    assert scalar(
        "SELECT count(*) FROM sessions WHERE user_id=%s", (admin_id,)
    ) > 0
    file_asset = latest_native_file()
    assert file_asset, "native attachment row did not survive stop/up"
    file_readback = readback_native_file(client, file_asset[0])
    save(
        "file-persistent",
        {
            "asset_id": file_readback["asset_id"],
            "readback_bytes_match": file_readback["readback_bytes_match"],
            "presigned_get_host": file_readback["presigned_get_host"],
            "survives_stop_up": True,
        },
    )
    save(
        "persistent",
        {
            "changed_password_survives": True,
            "profile_change_survives": True,
            "issue_and_cycle_markers_survive": True,
            "invited_member_and_token_survive": True,
            "native_db_sessions": True,
            "native_file_asset_survives": True,
        },
    )


def fresh():
    instance = one("SELECT is_setup_done, is_telemetry_enabled FROM instances")
    assert instance == (True, False), instance
    admin, member, workspace, project = business_context()
    human_members = rows(
        "SELECT u.email, wm.role FROM workspace_members wm JOIN users u ON u.id=wm.member_id "
        "WHERE wm.workspace_id=%s AND wm.deleted_at IS NULL AND u.is_bot=False ORDER BY wm.role DESC",
        (workspace[0],),
    )
    assert human_members == [(ADMIN_EMAIL, 20), (MEMBER_EMAIL, 15)], human_members
    counts = seeded_counts(workspace[0], project[0])
    assert all(value and value > 0 for value in counts.values()), counts
    assert one(
        "SELECT is_onboarded, last_workspace_id FROM profiles WHERE user_id=%s",
        (admin[0],),
    ) == (True, workspace[0])
    assert scalar("SELECT count(*) FROM issues WHERE name=%s", (MARKER,)) == 0
    assert scalar("SELECT count(*) FROM cycles WHERE name=%s", (MARKER_CYCLE,)) == 0
    assert scalar(
        "SELECT count(*) FROM issues WHERE name=%s", (BROWSER_ISSUE_MARKER,)
    ) == 0
    assert scalar(
        "SELECT count(*) FROM file_assets WHERE attributes->>'name'=%s",
        (FILE_NAME,),
    ) == 0
    assert scalar(
        "SELECT count(*) FROM users WHERE email=%s",
        (INVITEE_EMAIL,),
    ) == 0
    assert scalar("SELECT count(*) FROM api_tokens WHERE deleted_at IS NULL") == 0
    assert login(ADMIN_EMAIL, ADMIN_PASSWORD)[0] is not None
    assert login(ADMIN_EMAIL, NEW_PASSWORD)[0] is None
    save(
        "fresh",
        {
            "seeded_accounts_and_workspace_restored": True,
            "seeded_resources": counts,
            "markers_absent": True,
            "invitee_and_tokens_absent": True,
            "native_file_assets_absent": True,
            "original_password_restored": True,
            "changed_password_absent": True,
        },
    )


# ---------------------------------------------------------------------------
# real browser: excluded front-end entries and retained pages
# ---------------------------------------------------------------------------

FILL_JS = r"""
const setValue = (selector, value) => {
  const element = document.querySelector(selector);
  if (!element) return false;
  const prototype = element instanceof HTMLTextAreaElement
    ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(prototype, 'value').set;
  setter.call(element, value);
  element.dispatchEvent(new Event('input', { bubbles: true }));
  element.dispatchEvent(new Event('change', { bubbles: true }));
  return true;
};
"""


class Browser:
    def __init__(self):
        self.profile = tempfile.mkdtemp(prefix="wcs-plane-cdp-")
        self.log = (RESULTS / "browser-chrome.log").open("w")
        self.process = subprocess.Popen(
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
                "--remote-debugging-port=9333",
                "--remote-allow-origins=*",
                "--user-data-dir=" + self.profile,
                "--window-size=1280,900",
                "about:blank",
            ],
            stdout=self.log,
            stderr=subprocess.STDOUT,
            env=dict(os.environ, HOME="/workspace", TMPDIR="/tmp"),
            start_new_session=True,
        )
        self.websocket = None
        self.sequence = 0
        self.requests = []
        self.responses = []
        # Request and response streams are not one-to-one, so diagnostics keep
        # their own offsets and correlate through the CDP requestId.
        self.request_records = []
        self.response_records = []

    async def __aenter__(self):
        pages = []
        for _ in range(300):
            try:
                tabs = httpx.get(
                    "http://127.0.0.1:9333/json", trust_env=False, timeout=10
                ).json()
                pages = [tab for tab in tabs if tab.get("type") == "page"]
                if pages:
                    break
            except (httpx.HTTPError, ValueError):
                pass
            await asyncio.sleep(0.2)
        assert pages, "Chromium DevTools endpoint did not start"
        self.websocket = await websockets.connect(
            pages[0]["webSocketDebuggerUrl"], max_size=60_000_000
        )
        await self.call("Page.enable")
        await self.call("Runtime.enable")
        await self.call("Network.enable")
        await self.call("Network.setCacheDisabled", {"cacheDisabled": True})
        return self

    async def __aexit__(self, *_):
        try:
            if self.websocket is not None:
                await self.websocket.close()
        finally:
            self.process.terminate()
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.kill()
            self.log.close()

    async def call(self, method, params=None):
        self.sequence += 1
        identifier = self.sequence
        await self.websocket.send(
            json.dumps({"id": identifier, "method": method, "params": params or {}})
        )
        while True:
            message = json.loads(await self.websocket.recv())
            event = message.get("method")
            if event == "Network.requestWillBeSent":
                params = message["params"]
                self.requests.append(params["request"]["url"])
                self.request_records.append(
                    {
                        "requestId": params.get("requestId"),
                        "url": params["request"]["url"],
                        "method": params["request"].get("method"),
                    }
                )
            elif event == "Network.responseReceived":
                params = message["params"]
                response = params["response"]
                self.responses.append((response.get("url"), response.get("status")))
                self.response_records.append(
                    {
                        "requestId": params.get("requestId"),
                        "url": response.get("url"),
                        "status": response.get("status"),
                    }
                )
            if message.get("id") == identifier:
                assert "error" not in message, message
                return message.get("result", {})

    async def evaluate(self, expression):
        result = await self.call(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
        )
        assert "exceptionDetails" not in result, result
        return result.get("result", {}).get("value")

    async def wait(self, expression, description, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if await self.evaluate(expression):
                    return
            except AssertionError:
                pass
            await asyncio.sleep(0.2)
        (RESULTS / "browser-timeout.html").write_text(
            await self.evaluate("document.documentElement.outerHTML")
        )
        raise AssertionError("browser timed out: " + description)

    async def navigate(self, path, ready=None, settle=0.8):
        result = await self.call("Page.navigate", {"url": BASE + path})
        assert not result.get("errorText"), result
        await self.wait("document.readyState === 'complete'", path)
        if ready:
            await self.wait(ready, ready)
        await asyncio.sleep(settle)
        return await self.evaluate("document.documentElement.outerHTML")

    async def navigate_absolute(self, url, ready=None, settle=0.8):
        result = await self.call("Page.navigate", {"url": url})
        assert not result.get("errorText"), result
        await self.wait("document.readyState === 'complete'", url)
        if ready:
            await self.wait(ready, ready)
        await asyncio.sleep(settle)
        return await self.evaluate("document.documentElement.outerHTML")

    async def screenshot(self, name):
        data = await self.call("Page.captureScreenshot", {"format": "png"})
        (RESULTS / (name + ".png")).write_bytes(base64.b64decode(data["data"]))

    async def fill(self, selector, value):
        expression = (
            "(() => {"
            + FILL_JS
            + "return setValue("
            + json.dumps(selector)
            + ","
            + json.dumps(value)
            + ");})()"
        )
        assert await self.evaluate(expression), selector

    async def app_login(self, email, password):
        await self.navigate("/", 'document.querySelector("input[name=email]") !== null')
        await self.fill("input[name=email]", email)
        await self.evaluate('document.querySelector("form").requestSubmit()')
        await self.wait(
            'document.querySelector("input[name=password]") !== null',
            "password step for " + email,
            timeout=60,
        )
        await self.fill("input[name=password]", password)
        await self.evaluate('document.querySelector("form").requestSubmit()')
        await self.wait(
            'location.pathname.startsWith("/' + WORKSPACE_SLUG + '")',
            "signed-in workspace for " + email,
            timeout=60,
        )

    async def admin_login(self, email, password):
        await self.navigate("/god-mode/", 'document.querySelector("input[name=email]") !== null')
        await self.fill("input[name=email]", email)
        await self.fill('input[name="password"]', password)
        await self.wait(
            '(() => {const e=document.querySelector("input[name=csrfmiddlewaretoken]");'
            "return e && e.value.length > 10;})()",
            "admin csrf token",
            timeout=30,
        )
        await self.evaluate('document.querySelector("form").requestSubmit()')
        await self.wait(
            'location.pathname.startsWith("/god-mode/general")',
            "admin console",
            timeout=90,
        )


async def _login_normally(page, email, password):
    """Two-step sign-in used for an invited user without a workspace yet."""
    await page.navigate("/", 'document.querySelector("input[name=email]") !== null')
    await page.fill("input[name=email]", email)
    await page.evaluate('document.querySelector("form").requestSubmit()')
    await page.wait(
        'document.querySelector("input[name=password]") !== null',
        "password step for " + email,
        timeout=60,
    )
    await page.fill("input[name=password]", password)
    await page.evaluate('document.querySelector("form").requestSubmit()')
    await page.wait(
        'document.querySelector("input[name=password]") === null',
        "signed-in session for " + email,
        timeout=60,
    )


async def _accept_invitation(page, invitation_link, email):
    await page.navigate_absolute(invitation_link)
    await page.wait(
        "document.body.innerText.includes('Accept')",
        "invitation action",
        timeout=90,
    )
    request_offset = len(page.requests)
    response_offset = len(page.responses)
    request_record_offset = len(page.request_records)
    response_record_offset = len(page.response_records)
    clicked = await page.evaluate(
        "(() => {const els=[...document.querySelectorAll('[role=button],button,a,li')];"
        "const e=els.find(x=>{const t=(x.textContent||'').trim();"
        "return t==='Accept' || t.startsWith('Accept');});"
        "if(!e) return false; e.click(); return true;})()"
    )
    assert clicked, "invitation Accept control is missing"
    # The application may route away before the XHR response event is pumped
    # through CDP, so confirm acceptance from the resulting database state:
    # the invited user becomes an active WorkspaceMember and the pending
    # invitation row disappears.  This still requires the real Accept click.
    deadline = time.time() + 90
    membership = (0, 1)
    while time.time() < deadline:
        membership = (
            scalar(
                "SELECT count(*) FROM workspace_members wm JOIN users u "
                "ON u.id=wm.member_id WHERE wm.deleted_at IS NULL AND u.email=%s",
                (email,),
            ),
            scalar(
                "SELECT count(*) FROM workspace_member_invites "
                "WHERE deleted_at IS NULL AND email=%s",
                (email,),
            ),
        )
        if membership[0] > 0 and membership[1] == 0:
            break
        await page.evaluate("document.readyState")
        await asyncio.sleep(0.4)
    if not (membership[0] > 0 and membership[1] == 0):
        (RESULTS / "browser-invitation-timeout.html").write_text(
            await page.evaluate("document.documentElement.outerHTML")
        )
        raise AssertionError(
            "invitation was not accepted in the browser: membership=%s email=%s"
            % (membership, email)
        )
    # Pump any queued CDP events before reading the correlated diagnostics.
    await page.evaluate("document.readyState")
    join_requests = [
        record
        for record in page.request_records[request_record_offset:]
        if "/join/" in (record.get("url") or "")
    ]
    join_request_ids = sorted(
        {record["requestId"] for record in join_requests if record.get("requestId")}
    )
    join_responses = [
        record
        for record in page.response_records[response_record_offset:]
        if record.get("requestId") in set(join_request_ids)
        or "/join/" in (record.get("url") or "")
    ]
    join_statuses = [record.get("status") for record in join_responses]
    await asyncio.sleep(0.5)
    return {
        "accepted_in_browser": True,
        "membership_confirmed": True,
        "workspace_member_rows": membership[0],
        "pending_invitation_rows": membership[1],
        "request_offset": request_offset,
        "response_offset": response_offset,
        "request_record_offset": request_record_offset,
        "response_record_offset": response_record_offset,
        "join_request_ids": join_request_ids,
        "join_response_records": join_responses,
        "join_response_observed": 200 in join_statuses,
        "join_status": join_statuses[-1] if join_statuses else None,
        "join_request_seen": bool(join_requests),
        "requests": page.requests[request_offset:],
        "responses": page.responses[response_offset:],
        "dom": await page.evaluate("document.documentElement.outerHTML"),
        "url": await page.evaluate("location.href"),
    }


def accept_invitation_in_browser(invitation_link, email, password):
    async def run():
        async with Browser() as page:
            await _login_normally(page, email, password)
            result = await _accept_invitation(page, invitation_link, email)
            (RESULTS / "browser-workspace-invitation.html").write_text(result["dom"])
            await page.screenshot("browser-workspace-invitation")
            (RESULTS / "browser-invitation-network.json").write_text(
                json.dumps(
                    {"requests": result["requests"], "responses": result["responses"]},
                    indent=2,
                )
            )
            return {
                "accepted_in_browser": True,
                "membership_confirmed": result["membership_confirmed"],
                "join_status": result["join_status"],
                "join_response_observed": result["join_response_observed"],
                "join_request_seen": result["join_request_seen"],
                "request_offset": result["request_offset"],
                "response_offset": result["response_offset"],
                "request_record_offset": result["request_record_offset"],
                "response_record_offset": result["response_record_offset"],
                "join_request_ids": result["join_request_ids"],
                "join_response_records": result["join_response_records"],
                "final_url": result["url"],
                "dom": "browser-workspace-invitation.html",
                "screenshot": "browser-workspace-invitation.png",
                "network": "browser-invitation-network.json",
            }

    return asyncio.run(run())


async def _reset_password_form(page, reset_link, new_password):
    await page.navigate_absolute(reset_link)
    await page.wait(
        'document.querySelector(\'input[name="password"]\') !== null',
        "reset password form",
        timeout=90,
    )
    await page.wait(
        "(() => {const e=document.querySelector('input[name=csrfmiddlewaretoken]');"
        "return e && e.value.length > 10;})()",
        "reset csrf token",
        timeout=60,
    )
    action = await page.evaluate(
        'document.querySelector("form").getAttribute("action")'
    )
    assert "/auth/reset-password/" in action, action
    await page.fill('input[name="password"]', new_password)
    await page.fill('input[name="confirm_password"]', new_password)
    await page.wait(
        "(() => {const b=document.querySelector('form button[type=submit]');"
        "return b && !b.disabled;})()",
        "reset submit enabled",
        timeout=60,
    )
    request_offset = len(page.requests)
    response_offset = len(page.responses)
    request_record_offset = len(page.request_records)
    response_record_offset = len(page.response_records)
    await page.evaluate('document.querySelector("form").requestSubmit()')
    await page.wait(
        "location.pathname.includes('sign-in') "
        "|| document.querySelector('input[name=email]') !== null",
        "reset form submitted",
        timeout=90,
    )
    await asyncio.sleep(0.5)
    await page.evaluate("document.readyState")
    reset_requests = [
        record
        for record in page.request_records[request_record_offset:]
        if "/auth/reset-password/" in (record.get("url") or "")
    ]
    reset_request_ids = sorted(
        {record["requestId"] for record in reset_requests if record.get("requestId")}
    )
    reset_responses = [
        record
        for record in page.response_records[response_record_offset:]
        if record.get("requestId") in set(reset_request_ids)
        or "/auth/reset-password/" in (record.get("url") or "")
    ]
    statuses = [record.get("status") for record in reset_responses]
    return {
        "form_submitted": True,
        "form_action": action,
        "request_status": statuses[-1] if statuses else None,
        "request_offset": request_offset,
        "response_offset": response_offset,
        "request_record_offset": request_record_offset,
        "response_record_offset": response_record_offset,
        "reset_request_ids": reset_request_ids,
        "reset_response_records": reset_responses,
        "requests": page.requests[request_offset:],
        "responses": page.responses[response_offset:],
        "dom": await page.evaluate("document.documentElement.outerHTML"),
        "url": await page.evaluate("location.href"),
    }


def reset_password_in_browser(reset_link, email, new_password):
    async def run():
        async with Browser() as page:
            result = await _reset_password_form(page, reset_link, new_password)
            (RESULTS / "browser-password-reset.html").write_text(result["dom"])
            await page.screenshot("browser-password-reset")
            (RESULTS / "browser-reset-network.json").write_text(
                json.dumps(
                    {"requests": result["requests"], "responses": result["responses"]},
                    indent=2,
                )
            )
            return {
                "form_submitted": True,
                "form_action": result["form_action"],
                "request_status": result["request_status"],
                "request_offset": result["request_offset"],
                "response_offset": result["response_offset"],
                "request_record_offset": result["request_record_offset"],
                "response_record_offset": result["response_record_offset"],
                "reset_request_ids": result["reset_request_ids"],
                "reset_response_records": result["reset_response_records"],
                "final_url": result["url"],
                "dom": "browser-password-reset.html",
                "screenshot": "browser-password-reset.png",
                "network": "browser-reset-network.json",
            }

    return asyncio.run(run())


def visible_parts(document):
    """Visible text and links only; script/style payloads must not count."""
    soup = BeautifulSoup(document, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    return soup, soup.get_text(" ", strip=True), [
        anchor["href"] for anchor in soup.find_all("a", href=True)
    ]


def _browser_modes():
    return asyncio.run(browser())


async def browser():
    assert login(ADMIN_EMAIL, NEW_PASSWORD)[0], "browser mode requires the business state"
    project = one(
        "SELECT p.id, w.slug FROM projects p JOIN workspaces w ON w.id=p.workspace_id "
        "WHERE w.slug=%s AND p.deleted_at IS NULL",
        (WORKSPACE_SLUG,),
    )
    async with Browser() as page:
        # Anonymous sign-in page must not render any excluded provider entry.
        html_dom = await page.navigate("/", 'document.querySelector("input[name=email]") !== null')
        (RESULTS / "browser-login-anonymous.html").write_text(html_dom)
        await page.screenshot("browser-login-anonymous")
        _, login_text, login_links = visible_parts(html_dom)
        lowered = login_text.lower()
        for word in ("google", "github", "gitlab", "gitea"):
            assert word not in lowered, "OAuth provider entry is still rendered: " + word
        for path in REMOVED_APP_PATHS:
            assert not any(path in link for link in login_links), (path, login_links)
            assert path not in html_dom, path

        # Direct URLs of the excluded providers must hit the native provider
        # gate and return to the sign-in page with an error code; no request
        # may leave for the third-party provider.
        for path, marker in (
            ("/auth/google/", "GOOGLE_NOT_CONFIGURED"),
            ("/auth/github/", "GITHUB_NOT_CONFIGURED"),
            ("/auth/gitlab/", "GITLAB_NOT_CONFIGURED"),
            ("/auth/gitea/", "GITEA_NOT_CONFIGURED"),
        ):
            before_direct = len(page.requests)
            await page.navigate(path, settle=1.0)
            final_url = await page.evaluate("location.href")
            name = "browser-direct" + path.replace("/", "-")
            (RESULTS / (name + ".html")).write_text(
                await page.evaluate("document.documentElement.outerHTML")
            )
            await page.screenshot(name)
            assert marker in final_url, (path, final_url)
            external = [
                url
                for url in page.requests[before_direct:]
                if "accounts.google.com" in url
                or "github.com/login" in url
                or "gitlab.com/oauth" in url
                or "gitea.com/user/oauth" in url
            ]
            assert not external, (path, external)

        # Retained application pages, including the profile form that mounts
        # the image picker.  No excluded Unsplash request may be issued.
        await page.app_login(ADMIN_EMAIL, NEW_PASSWORD)
        before_profile = len(page.requests)
        profile_dom = await page.navigate(
            "/settings/profile/general",
            'document.querySelector("input[name=first_name]") !== null',
            settle=3,
        )
        (RESULTS / "browser-profile-general.html").write_text(profile_dom)
        await page.screenshot("browser-profile-general")
        profile_requests = page.requests[before_profile:]
        offending = [url for url in profile_requests if "/api/unsplash/" in url]
        assert not offending, offending

        # Retained operation 1: edit and save the profile through the real form.
        await page.fill("input[name=display_name]", PROFILE_DISPLAY_BROWSER)
        await page.fill("input[name=first_name]", PROFILE_NAME_BROWSER)
        before_profile_save = len(page.requests)
        saved = await page.evaluate(
            "(() => {const b=[...document.querySelectorAll('form button[type=submit]')]"
            ".find(x=>/save changes/i.test((x.textContent||'').trim()));"
            "if(!b || b.disabled) return false; b.click(); return true;})()"
        )
        assert saved, "profile save control is missing"
        wait_until(
            lambda: one(
                "SELECT first_name FROM users WHERE email=%s", (ADMIN_EMAIL,)
            )
            == (PROFILE_NAME_BROWSER,),
            "profile save persisted",
            timeout=90,
        )
        profile_save_requests = page.requests[before_profile_save:]
        assert any("/api/users/me/" in url for url in profile_save_requests), (
            profile_save_requests
        )
        (RESULTS / "browser-profile-saved.html").write_text(
            await page.evaluate("document.documentElement.outerHTML")
        )
        await page.screenshot("browser-profile-saved")

        # Open the real image picker: no Unsplash tab is rendered and opening
        # it must not issue the excluded request either.
        before_picker = len(page.requests)
        opened = await page.evaluate(
            "(() => {const b=[...document.querySelectorAll('button')]"
            ".find(x=>/change cover/i.test((x.textContent||'').trim()));"
            "if(!b) return false; b.click(); return true;})()"
        )
        assert opened, "profile image picker trigger ('Change cover') is missing"
        await page.wait(
            "(() => {const t=document.body.innerText;"
            "return t.includes('Images') && t.includes('Upload');})()",
            "image picker tabs",
            timeout=30,
        )
        picker_text = await page.evaluate("document.body.innerText")
        (RESULTS / "browser-image-picker.html").write_text(
            await page.evaluate("document.documentElement.outerHTML")
        )
        await page.screenshot("browser-image-picker")
        assert "Unsplash" not in picker_text, picker_text[:2000]
        picker_requests = page.requests[before_picker:]
        assert not [url for url in picker_requests if "/api/unsplash/" in url], (
            picker_requests
        )

        issue_dom = await page.navigate(
            "/%s/projects/%s/issues/" % (project[1], project[0]),
            'document.body.innerText.includes(%s)' % json.dumps(MARKER),
            settle=2,
        )
        (RESULTS / "browser-issue-list.html").write_text(issue_dom)
        await page.screenshot("browser-issue-list")

        # Retained operation 2: create a work item through the native quick-add
        # form in the same list group as the seeded marker issue.  Several
        # elements carry the same label (sidebar and each group); choose the
        # one whose nearest ancestor containing the marker is closest.
        before_issue_create = len(page.requests)
        opened = await page.evaluate(
            "(() => {const marker=" + json.dumps(MARKER) + ";"
            "let all=[...document.querySelectorAll('button,div,span')]"
            ".filter(x=>(x.textContent||'').trim()==='New work item');"
            "const clickable=all.filter(x=>x.tagName==='BUTTON'||"
            "((x.className||'').toString().includes('cursor-pointer')));"
            "if(clickable.length) all=clickable;"
            "let best=null, bestDist=99;"
            "for (const x of all) {let p=x, d=0;"
            "while (p && d<14) {if ((p.textContent||'').includes(marker)) {"
            "if (d<bestDist) {best=x; bestDist=d;} break;} p=p.parentElement; d++;}}"
            "if(!best) return false; best.click(); return true;})()"
        )
        assert opened, "quick-add 'New work item' control is missing"
        await asyncio.sleep(1.0)
        (RESULTS / "browser-quickadd-click.html").write_text(
            await page.evaluate("document.documentElement.outerHTML")
        )
        await page.wait(
            'document.querySelector(\'input[name="name"]\') !== null',
            "quick-add work item form",
            timeout=45,
        )
        await page.fill('input[name="name"]', BROWSER_ISSUE_MARKER)
        await page.evaluate(
            'document.querySelector(\'input[name="name"]\')'
            '.closest("form").requestSubmit()'
        )
        await page.wait(
            "document.body.innerText.includes(%s)" % json.dumps(BROWSER_ISSUE_MARKER),
            "created work item visible",
            timeout=90,
        )
        wait_until(
            lambda: scalar(
                "SELECT count(*) FROM issues WHERE name=%s AND deleted_at IS NULL",
                (BROWSER_ISSUE_MARKER,),
            )
            == 1,
            "work item persisted",
            timeout=60,
        )
        issue_create_requests = page.requests[before_issue_create:]
        assert any("/issues/" in url for url in issue_create_requests), (
            issue_create_requests
        )
        (RESULTS / "browser-issue-created.html").write_text(
            await page.evaluate("document.documentElement.outerHTML")
        )
        await page.screenshot("browser-issue-created")

        await page.call("Network.clearBrowserCookies")
        await page.admin_login(ADMIN_EMAIL, NEW_PASSWORD)
        general_dom = await page.evaluate("document.documentElement.outerHTML")
        _, general_text, general_links = visible_parts(general_dom)
        for removed in ("/authentication/", "/ai/", "/image/"):
            assert not any(link.endswith(removed) for link in general_links), (
                "removed admin entry still in sidebar: " + removed
            )
        for text in ("Authentication", "Artificial intelligence", "Images in Plane"):
            assert text not in general_text, "removed admin menu still visible: " + text
        (RESULTS / "browser-admin-general.html").write_text(general_dom)
        await page.screenshot("browser-admin-general")

        for path, name in zip(
            REMOVED_ADMIN_PATHS,
            ("browser-admin-authentication", "browser-admin-ai", "browser-admin-image"),
        ):
            before = len(page.responses)
            dom = await page.navigate(path, settle=2)
            (RESULTS / (name + ".html")).write_text(dom)
            await page.screenshot(name)
            assert "404 - Page not found" in dom or "Page not found" in dom, (
                "removed admin path is still operable: " + path
            )
            statuses = [s for u, s in page.responses[before:] if u == BASE + path]
            assert statuses and statuses[-1] == 200, statuses
            _, removed_text, _ = visible_parts(dom)
            for text in ("OAuth", "OpenAI", "Unsplash", "Google", "GitHub"):
                assert text not in removed_text, (path, text)

        retained = {}
        for path, words in (
            ("/god-mode/general", ("Instance", "General")),
            ("/god-mode/email", ("Email",)),
            ("/god-mode/workspace", ("Workspace",)),
        ):
            dom = await page.navigate(path, settle=1)
            assert "404 - Page not found" not in dom, path
            assert any(word.lower() in dom.lower() for word in words), path
            retained[path] = True
            (RESULTS / ("browser" + path.replace("/", "-") + ".html")).write_text(dom)
            await page.screenshot("browser" + path.replace("/", "-"))

        # The four direct navigations below are deliberate negative probes: the
        # provider gate redirects them back to sign-in, so they are not
        # evidence of an active OAuth flow.  Everything else must be clean.
        direct_probes = {BASE + path for path in REMOVED_APP_PATHS}
        excluded = [
            url
            for url in page.requests
            if url not in direct_probes
            and (
                "/api/unsplash/" in url
                or "/ai-assistant/" in url
                or any(path in url for path in REMOVED_APP_PATHS)
            )
        ]
        assert not excluded, excluded
        (RESULTS / "browser-network.json").write_text(
            json.dumps(
                {"requests": page.requests, "responses": page.responses}, indent=2
            )
        )
        save(
            "browser",
            {
                "real_browser_login": True,
                "oauth_entries_absent": True,
                "oauth_direct_urls_rejected": True,
                "admin_removed_entries_absent": True,
                "removed_admin_paths_404": list(REMOVED_ADMIN_PATHS),
                "removed_admin_paths_note": (
                    "The SPA catch-all returns 404 for the removed admin pages; "
                    "the excluded API routes are still present in endpoints.raw.json "
                    "and are filtered by rule, so 404 is not reported as route absence."
                ),
                "image_picker_has_no_unsplash_tab": True,
                "retained_admin_pages": retained,
                "retained_profile_and_issue_pages": True,
                "retained_operations": {
                    "profile_edited_and_saved": True,
                    "work_item_created_via_quick_add": True,
                },
                "excluded_api_requests": [],
                "excluded_requests_initiated": [],
                "excluded_requests_absent_in_retained_ui": True,
                "screenshots": [
                    "browser-login-anonymous.png",
                    "browser-profile-general.png",
                    "browser-profile-saved.png",
                    "browser-image-picker.png",
                    "browser-issue-list.png",
                    "browser-issue-created.png",
                    "browser-admin-general.png",
                ],
            },
        )


# ---------------------------------------------------------------------------
# Serena
# ---------------------------------------------------------------------------


async def serena():
    probe = json.loads(Path("/workspace/probe.json").read_text())
    probes = probe.get("probes") or [
        {
            "language": "default",
            "relative_path": probe["relative_path"],
            "symbol": probe["symbol"],
        }
    ]
    results = {}
    async with streamablehttp_client("http://serena.test:9121/mcp") as (
        read,
        write,
        _,
    ):
        async with ClientSession(read, write) as client:
            await client.initialize()
            tools = {tool.name for tool in (await client.list_tools()).tools}
            assert not tools & {
                "search_for_pattern",
                "list_memories",
                "read_memory",
            }, tools
            for item in probes:
                result = await client.call_tool(
                    "find_symbol",
                    {
                        "name_path_pattern": item["symbol"],
                        "relative_path": item["relative_path"],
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
                assert entries, (item, result)
                for entry in entries:
                    source = Path("/source") / entry["relative_path"]
                    assert entry["body"].strip() in source.read_text(), entry[
                        "relative_path"
                    ]
                results[item["language"]] = {
                    "relative_path": item["relative_path"],
                    "symbol": item["symbol"],
                    "matches": len(entries),
                    "bodies_match_ground_source": True,
                }
                save("serena-" + item["language"], results[item["language"]])
    save(
        "serena",
        {
            "excluded_tools_absent": True,
            "languages": results,
            "source_root": "/source",
        },
    )


# ---------------------------------------------------------------------------
# exported schema versus the live PostgreSQL catalog
# ---------------------------------------------------------------------------

KEY_TABLES = ("users", "workspaces", "workspace_members", "projects", "issues")


def schema():
    document = json.loads(Path("/workspace/schema.json").read_text())
    assert document["website"] == "plane"
    assert document["database"]["engine"] == "postgresql"
    assert document["database"]["name"] == "website"
    exported = {table["name"]: table for table in document["tables"]}
    live = {
        name
        for (name,) in rows(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE c.relkind IN ('r','p') AND n.nspname NOT IN "
            "('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%%' "
            "AND n.nspname NOT LIKE 'pg_temp_%%'"
        )
    }
    assert set(exported) == live, sorted(set(exported) ^ live)[:20]
    for name in KEY_TABLES:
        table = exported[name]
        columns = {
            column
            for (column,) in rows(
                "SELECT a.attname FROM pg_attribute a "
                "WHERE a.attrelid=%s::regclass AND a.attnum>0 AND NOT a.attisdropped",
                (name,),
            )
        }
        assert {column["name"] for column in table["columns"]} == columns, name
        primary_key = [
            column
            for (column,) in rows(
                "SELECT a.attname FROM pg_constraint c "
                "JOIN LATERAL unnest(c.conkey) WITH ORDINALITY k(attnum, ord) ON true "
                "JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.attnum "
                "WHERE c.conrelid=%s::regclass AND c.contype='p' ORDER BY k.ord",
                (name,),
            )
        ]
        assert table["primary_key"] == primary_key, name
        foreign_keys = scalar(
            "SELECT count(*) FROM pg_constraint WHERE conrelid=%s::regclass AND contype='f'",
            (name,),
        )
        assert len(table["foreign_keys"]) == foreign_keys, name
        indexes = scalar(
            "SELECT count(*) FROM pg_index i WHERE i.indrelid=%s::regclass", (name,)
        )
        assert len(table["indexes"]) == indexes, name
    save(
        "schema",
        {
            "tables": len(live),
            "key_tables": list(KEY_TABLES),
            "columns_primary_keys_foreign_keys_indexes_match": True,
        },
    )


# ---------------------------------------------------------------------------
# mailbox isolation evidence
# ---------------------------------------------------------------------------


def mail():
    save(
        "mail",
        {
            "admin": len(messages(ADMIN_EMAIL)),
            "member": len(messages(MEMBER_EMAIL)),
            "invitee": len(messages(INVITEE_EMAIL)),
        },
    )


def file_present():
    """First-instance probe: the native attachment is still retrievable."""
    client, _ = login(ADMIN_EMAIL, NEW_PASSWORD)
    assert client, "cannot sign in for the file persistence probe"
    asset = latest_native_file()
    assert asset, "native attachment row is missing"
    readback = readback_native_file(client, asset[0])
    save(
        "file-present",
        {
            "asset_id": readback["asset_id"],
            "asset_key": asset[1],
            "readback_bytes_match": readback["readback_bytes_match"],
            "presigned_get_host": readback["presigned_get_host"],
            "marker": FILE_NAME,
        },
    )


def file_absent():
    """Second/fresh instance probe: no database row for the first instance file."""
    count = scalar(
        "SELECT count(*) FROM file_assets WHERE attributes->>'name'=%s",
        (FILE_NAME,),
    )
    assert count == 0, count
    save("file-absent", {"marker": FILE_NAME, "file_asset_rows": 0})



def project_members_browser():
    """Check project membership through the members UI."""
    password = (
        NEW_PASSWORD if login(ADMIN_EMAIL, NEW_PASSWORD)[0] else ADMIN_PASSWORD
    )
    project = one(
        "SELECT p.id FROM projects p JOIN workspaces w ON w.id=p.workspace_id "
        "WHERE w.slug=%s AND p.deleted_at IS NULL LIMIT 1",
        (WORKSPACE_SLUG,),
    )
    assert project, "seeded project missing"
    path = "/%s/settings/projects/%s/members" % (WORKSPACE_SLUG, project[0])
    api_path = "/api/workspaces/%s/projects/%s/members/" % (
        WORKSPACE_SLUG, project[0]
    )

    async def run():
        async with Browser() as page:
            await page.app_login(ADMIN_EMAIL, password)
            request_offset = len(page.request_records)
            response_offset = len(page.response_records)
            await page.navigate(path)
            await page.wait(
                "[...document.querySelectorAll('button')].some("
                "b=>b.textContent.trim().toLowerCase()==='add member')",
                "retained project Add member entry",
            )
            deadline = time.time() + 45
            responses = []
            while time.time() < deadline:
                await page.evaluate("document.readyState")
                responses = [
                    record for record in page.response_records[response_offset:]
                    if api_path in record.get("url", "")
                    and record.get("status") == 200
                ]
                if responses:
                    break
                await asyncio.sleep(0.3)
            assert responses, "project-member list did not return 200 in browser"
            await page.evaluate(
                "[...document.querySelectorAll('button')].find("
                "b=>b.textContent.trim().toLowerCase()==='add member').click()"
            )
            await page.wait(
                "document.querySelector('[role=dialog] form') !== null",
                "native project member picker opens",
            )
            dom = await page.evaluate("document.documentElement.outerHTML")
            (RESULTS / "project-members-browser.html").write_text(dom)
            await page.screenshot("project-members-browser")
            requests = page.request_records[request_offset:]
            invitation_requests = [
                record for record in requests
                if "/projects/" in record.get("url", "")
                and "/invitations/" in record.get("url", "")
            ]
            assert not invitation_requests, invitation_requests
            save("project-members-browser-network", {
                "requests": requests,
                "responses": page.response_records[response_offset:],
            })
            return {
                "project_member_list_http_200": True,
                "add_member_picker_opened": True,
                "project_invitation_requests_initiated": [],
                "membership_submission_attempted": False,
                "note": "Native member list and picker exercised; no invitation creation or extra member mutation attempted.",
                "dom": "project-members-browser.html",
                "screenshot": "project-members-browser.png",
                "network": "project-members-browser-network.json",
            }

    save("project-members-browser", asyncio.run(run()))


def invitation_methods():
    """Authorized/unauthorized project-invitation read/delete checks.

    The inventory excludes invitation creation and retains collection GET
    and detail GET/DELETE. The harness creates invitation rows through the ORM.
    BaseViewSet requires only IsAuthenticated for these actions, so the test
    records the status returned for a signed-in non-member.
    """
    admin = login(ADMIN_EMAIL, NEW_PASSWORD)[0] or login(ADMIN_EMAIL, ADMIN_PASSWORD)[0]
    assert admin, "admin login failed"
    workspace = one(
        "SELECT id, slug FROM workspaces WHERE slug=%s AND deleted_at IS NULL",
        (WORKSPACE_SLUG,),
    )
    assert workspace, "seeded workspace missing"
    project = one(
        "SELECT id FROM projects WHERE workspace_id=%s AND deleted_at IS NULL LIMIT 1",
        (workspace[0],),
    )
    assert project, "seeded project missing"
    collection = "/api/workspaces/%s/projects/%s/invitations/" % (
        workspace[1],
        project[0],
    )
    admin_invite = one(
        "SELECT id FROM project_member_invites WHERE email=%s AND project_id=%s "
        "ORDER BY created_at DESC LIMIT 1",
        (SYNTHETIC_ADMIN_INVITE, project[0]),
    )
    outsider_invite = one(
        "SELECT id FROM project_member_invites WHERE email=%s AND project_id=%s "
        "ORDER BY created_at DESC LIMIT 1",
        (SYNTHETIC_OUTSIDER_INVITE, project[0]),
    )
    assert admin_invite, "synthetic admin invitation fixture missing"
    assert outsider_invite, "synthetic outsider invitation fixture missing"

    def ids(response):
        body = response.json()
        rows = body.get("results", body) if isinstance(body, dict) else body
        return {str(row.get("id")) for row in rows}

    results = {}
    listed = admin.get(BASE + collection)
    assert listed.status_code == 200, (listed.status_code, listed.text[:2000])
    assert str(admin_invite[0]) in ids(listed), ids(listed)
    detail = collection + str(admin_invite[0]) + "/"
    retrieved = admin.get(BASE + detail)
    assert retrieved.status_code == 200, (retrieved.status_code, retrieved.text[:2000])
    assert str(retrieved.json().get("id")) == str(admin_invite[0])
    deleted = admin.delete(BASE + detail, headers=csrf_headers(admin))
    assert deleted.status_code == 204, (deleted.status_code, deleted.text[:2000])
    after = admin.get(BASE + detail)
    assert after.status_code == 404, (after.status_code, after.text[:2000])
    after_list = admin.get(BASE + collection)
    assert after_list.status_code == 200
    assert str(admin_invite[0]) not in ids(after_list)
    results["admin"] = {
        "collection_get": 200,
        "detail_get": 200,
        "detail_delete": 204,
        "detail_get_after_delete": 404,
    }

    anonymous_detail = collection + str(outsider_invite[0]) + "/"
    anonymous = session()
    results["anonymous"] = {
        "collection_get": anonymous.get(BASE + collection).status_code,
        "detail_get": anonymous.get(BASE + anonymous_detail).status_code,
        "detail_delete": anonymous.delete(BASE + anonymous_detail).status_code,
    }
    assert results["anonymous"]["collection_get"] == 401
    assert results["anonymous"]["detail_get"] == 401
    assert results["anonymous"]["detail_delete"] == 401

    if (
        scalar(
            "SELECT count(*) FROM users WHERE email=%s",
            (SYNTHETIC_OUTSIDER_EMAIL,),
        )
        == 0
    ):
        signup(SYNTHETIC_OUTSIDER_EMAIL, SYNTHETIC_OUTSIDER_PASSWORD)
    outsider, _ = login(SYNTHETIC_OUTSIDER_EMAIL, SYNTHETIC_OUTSIDER_PASSWORD)
    assert outsider, "synthetic outsider cannot sign in"
    results["authenticated_nonmember"] = {
        "collection_get": outsider.get(BASE + collection).status_code,
        "detail_get": outsider.get(BASE + anonymous_detail).status_code,
        "detail_delete": outsider.delete(
            BASE + anonymous_detail, headers=csrf_headers(outsider)
        ).status_code,
    }
    results["native_permission_note"] = (
        "ProjectInvitationsViewset inherits permission_classes=[IsAuthenticated]; "
        "list/retrieve/destroy have no workspace-role decorator. Anonymous access "
        "is 401; the authenticated non-member statuses above are the observed "
        "native semantics, not a claimed authorization denial."
    )
    save("invitation-methods", results)


if __name__ == "__main__":
    RESULTS.mkdir(parents=True, exist_ok=True)
    mode = sys.argv[1]
    if mode == "serena":
        asyncio.run(serena())
    elif mode == "browser":
        _browser_modes()
    else:
        globals()[mode]()
