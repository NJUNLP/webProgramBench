"""Sulu acceptance checks executed inside the experiment's ground container.

Modes
-----
network     CoreDNS answers, HTTP entry on /en, PostgreSQL connectivity and
            schema, and the seed administrator/role contract.
business    Native administration login, page/tag/media creation, contact +
            user creation with role assignment and a real permission change,
            and a password-reset mail closed loop against this experiment's
            Mailu (new token only, then sign in again).
browser     HTTP + real Chromium over CDP: shared admin resources still exist,
            the removed Examples bundle leaves no menu/view/route/API, the SSO
            entry has no provider, front-end /search and /login are gone, and
            the AudienceTargeting hit endpoint answers instead of 404.
persistent  After wcs-exp stop/up the page, tag, media, editor user and the
            changed administrator password survive; initialization did not
            overwrite them.
fresh       A recreated website has no business records and the seed account,
            homepages, anonymous roles and initial password are restored.
serena      Runtime MCP find_symbol for both declared languages against the
            full read-only /source, plus the disabled-tools contract.
schema      schema.json compared with the live PostgreSQL catalog.

The shared tests/website_checks.py assumes a root URL at ``/``, which the
Sulu portal does not serve; the mode functions here are therefore explicit,
while its HTTP/mail helpers are reused.
"""

import asyncio
import base64
import html
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

import httpx
import psycopg2
import websockets
from bs4 import BeautifulSoup
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

sys.path.insert(0, "/workspace")

from website_checks import (  # noqa: E402
    BASE,
    EMAIL as INITIAL_EMAIL,
    PASSWORD as INITIAL_PASSWORD,
    RESULTS,
    request,
    save,
    session,
)

ADMIN_USERNAME = "admin"
NEW_PASSWORD = "example-website-password-2"
MARKER = "wcs-adaptation-record"
PAGE_SLUG = MARKER
EDITOR_USERNAME = "wcs-editor"
EDITOR_EMAIL = "wcs-editor@mail.test"
EDITOR_PASSWORD = "wcs-editor-password"
ROLE_NAME = "WCS Page Editor"
MAIL_SUBJECT = "Reset your Sulu password"
MAIL_URL = (
    "http://mail.test/api/hacker/v1/mailboxes/"
    + INITIAL_EMAIL
    + "/messages?per_page=1024"
)
STATE = RESULTS / "state.json"
JSON_HEADERS = {"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}
DB = {
    "host": "database",
    "port": 5432,
    "dbname": "website",
    "user": "website",
    "password": "website",
    "connect_timeout": 5,
}
# Minimal valid 1x1 PNG used for the media upload.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAE"
    "hQGAhKmMIQAAAABJRU5ErkJggg=="
)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def db(sql, arguments=()):
    with closing(psycopg2.connect(**DB)) as connection:
        with connection.cursor() as cursor:
            cursor.execute(sql, arguments)
            return cursor.fetchall() if cursor.description else None


def db_one(sql, arguments=()):
    rows = db(sql, arguments)
    return rows[0] if rows else None


def wait_db(timeout=240):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            assert db("SELECT 1") == [(1,)]
            return
        except Exception as error:  # noqa: BLE001 - retried until the deadline
            last = error
            time.sleep(0.5)
    raise AssertionError(f"database did not become ready: {last}")


def wait_http(path, timeout=240, status=200):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            response = session().get(BASE + path)
            if response.status_code == status:
                return response
            last = response.status_code
        except Exception as error:  # noqa: BLE001 - retried until the deadline
            last = error
        time.sleep(0.5)
    raise AssertionError(f"{path} did not return {status}: {last}")


def assert_not_found(path):
    """Sulu's website error controller renders a 404 template with HTTP 200.

    Unknown CMF routes therefore have to be recognised by the rendered body,
    not only the status code; a real HTTP 404 is accepted as well.
    """
    response = session().get(BASE + path)
    assert response.status_code == 404 or (
        response.status_code == 200 and "Error 404: Not Found" in response.text
    ), (path, response.status_code, response.text[:500])


def jrequest(client, method, path, **kwargs):
    headers = dict(JSON_HEADERS)
    headers.update(kwargs.pop("headers", {}))
    return client.request(method, BASE + path, headers=headers, **kwargs)


def api(client, method, path, **kwargs):
    response = jrequest(client, method, path, **kwargs)
    assert response.is_success, (
        method,
        path,
        response.status_code,
        response.text[:4000],
    )
    return response


def status(client, method, path, **kwargs):
    return jrequest(client, method, path, **kwargs).status_code


def login(username, password):
    client = session()
    response = jrequest(
        client, "POST", "/admin/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, (response.status_code, response.text[:2000])
    document = response.json()
    assert document.get("completed") is True, document
    assert document.get("username") == username, document
    return client


def login_status(username, password):
    return status(
        session(),
        "POST",
        "/admin/login",
        json={"username": username, "password": password},
    )


def wait_login(username, password, timeout=240):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            last = login_status(username, password)
            if last == 200:
                return login(username, password)
        except Exception as error:  # noqa: BLE001 - retried until the deadline
            last = error
        time.sleep(1)
    raise AssertionError(f"{username} could not sign in: {last}")


def load_state():
    return json.loads(STATE.read_text())


def mail_messages(allow_missing=False):
    response = session().get(MAIL_URL)
    if allow_missing and response.status_code == 404:
        # Mailu's Hacker mailbox is created by the first real delivery; before
        # that the address is unknown to this experiment's Mailu.
        return {"total": 0, "messages": []}
    assert response.is_success, (response.status_code, response.text[:1000])
    return response.json()


def mail_uids():
    return {message["uid"] for message in mail_messages(allow_missing=True)["messages"]}


def wait_new_mail(before, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = mail_messages(allow_missing=True)
        new = [message for message in body["messages"] if message["uid"] not in before]
        if new:
            return new[0]
        time.sleep(0.5)
    raise AssertionError("the password-reset mail never reached this experiment's Mailu")


def table_names():
    return {
        row[0]
        for row in db(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
        )
    }


def seed_homepages():
    """Assert the initialized homepages.

    ``sulu:page:initialize`` creates one ``pa_pages`` row per webspace and
    stores each language as a dimension content, so sulu-test contributes a
    single page with en and de rows while sulu-blog contributes one en page:
    two page rows, three published locale homepages.
    """
    rows = db(
        "SELECT p.webspacekey, d.locale, d.title FROM pa_pages p "
        "JOIN pa_page_dimension_contents d ON d.pageuuid = p.uuid "
        "WHERE d.stage = 'live' AND p.parent_id IS NULL"
    )
    homepages = {(webspace, locale, title) for webspace, locale, title in rows}
    assert {
        ("sulu-test", "en", "Sulu Test"),
        ("sulu-test", "de", "Sulu Test"),
        ("sulu-blog", "en", "Sulu Blog"),
    } <= homepages, homepages
    pages = db_one("SELECT count(*) FROM pa_pages")
    assert pages[0] >= 2, pages
    return pages[0]


def admin_seed():
    rows = db(
        "SELECT r.name, p.permissions FROM se_users u "
        "JOIN se_user_roles ur ON ur.idUsers = u.id "
        "JOIN se_roles r ON r.id = ur.idRoles "
        "JOIN se_permissions p ON p.idRoles = r.id "
        "WHERE u.username = %s",
        (ADMIN_USERNAME,),
    )
    assert rows, "the seed administrator has no role"
    names = {row[0] for row in rows}
    permissions = {row[1] for row in rows}
    assert names == {"Administrator"}, names
    assert 127 in permissions, permissions
    enabled = db_one(
        "SELECT enabled FROM se_users WHERE username = %s", (ADMIN_USERNAME,)
    )
    assert enabled == (True,), enabled


# --------------------------------------------------------------------------- #
# network
# --------------------------------------------------------------------------- #
def network():
    for host in ("website.test", "mail.test", "serena.test"):
        assert socket.gethostbyname(host), host
    wait_db()
    wait_login(ADMIN_USERNAME, INITIAL_PASSWORD)
    for path in ("/en", "/de", "/blog"):
        page = wait_http(path)
        assert not page.headers.get("Strict-Transport-Security")
    admin = wait_http("/admin/")
    assert not admin.headers.get("Strict-Transport-Security")
    assert db_one("SELECT current_database(), current_user") == ("website", "website")
    tables = table_names()
    required = {
        "se_users",
        "se_roles",
        "se_user_roles",
        "se_permissions",
        "co_contacts",
        "pa_pages",
        "pa_page_dimension_contents",
        "ta_tags",
        "me_media",
        "me_collections",
    }
    assert required <= tables, sorted(required - tables)
    admin_seed()
    pages = seed_homepages()
    save(
        "network",
        {
            "dns": True,
            "portal_pages": ["/en", "/de", "/blog"],
            "admin_entry": "/admin/",
            "http_without_hsts": True,
            "database": "website",
            "tables": sorted(tables),
            "seed_pages": pages,
            "seed_homepage_locales": ["sulu-test:en", "sulu-test:de", "sulu-blog:en"],
        },
    )


# --------------------------------------------------------------------------- #
# business
# --------------------------------------------------------------------------- #
def create_page(admin):
    response = api(
        admin,
        "POST",
        "/admin/api/pages?locale=en&action=publish&parentId=homepage&webspace=sulu-test",
        json={"template": "example", "title": MARKER, "url": "/" + PAGE_SLUG},
    )
    document = response.json()
    page_id = document["id"]
    stored = api(
        admin, "GET", f"/admin/api/pages/{page_id}?locale=en&webspace=sulu-test"
    ).json()
    assert stored.get("title") == MARKER, stored
    api(
        admin,
        "GET",
        f"/admin/api/pages/{page_id}/versions?page=1&locale=en&webspace=sulu-test"
        "&fields=title,version,changer,id",
    )
    html = request(session(), "GET", "/en/" + PAGE_SLUG)
    assert MARKER in html.text
    # Publishing copies the draft content into a separate STAGE_LIVE row, so
    # the same title legitimately exists more than once for the page.
    assert db_one(
        "SELECT count(*) FROM pa_page_dimension_contents "
        "WHERE pageUuid = %s AND title = %s",
        (page_id, MARKER),
    )[0] >= 1
    return page_id


def create_tag(admin):
    api(admin, "POST", "/admin/api/tags", json={"name": MARKER})
    assert MARKER in api(admin, "GET", "/admin/api/tags").text
    row = db_one("SELECT id FROM ta_tags WHERE name = %s", (MARKER,))
    assert row, "the tag row is missing"
    return row[0]


def create_media(admin):
    collection = api(
        admin,
        "POST",
        "/admin/api/collections?locale=en",
        json={"title": MARKER, "locale": "en"},
    ).json()
    collection_id = collection["id"]
    response = api(
        admin,
        "POST",
        f"/admin/api/media?locale=en&collection={collection_id}",
        files={"fileVersion": ("wcs-adaptation.png", PNG, "image/png")},
        data={
            "title": MARKER,
            "locale": "en",
            "collection": str(collection_id),
        },
    ).json()
    media_id = response["id"]
    versions = response.get("versions") or {}
    assert "1" in versions, versions
    url = versions["1"]["url"]
    assert url.startswith("/media/"), url
    download = request(admin, "GET", url)
    assert download.content == PNG, len(download.content)
    assert download.headers.get("Content-Type", "").startswith("image/"), download.headers
    assert db_one("SELECT count(*) FROM me_media WHERE id = %s", (media_id,)) == (1,)
    assert db_one(
        "SELECT count(*) FROM me_collections WHERE id = %s", (collection_id,)
    ) == (1,)
    return media_id, url, collection_id


def create_role(admin):
    response = api(
        admin,
        "POST",
        "/admin/api/roles",
        json={
            "name": ROLE_NAME,
            "system": "Sulu",
            "permissions": [
                {
                    "context": "sulu.webspaces.sulu-test",
                    "permissions": {
                        "view": True,
                        "add": True,
                        "edit": True,
                        "delete": True,
                    },
                }
            ],
        },
    ).json()
    role_id = response["id"]
    assert db_one("SELECT count(*) FROM se_roles WHERE name = %s", (ROLE_NAME,)) == (1,)
    return role_id


def create_editor(admin, role_id):
    contact = api(
        admin,
        "POST",
        "/admin/api/contacts",
        # formOfAddress is mandatory by the native contact form schema
        # (0 male, 1 female, 2 neutral).
        json={"firstName": "Wcs", "lastName": "Editor", "formOfAddress": 2},
    ).json()
    contact_id = contact["id"]
    user = api(
        admin,
        "POST",
        f"/admin/api/users?contactId={contact_id}",
        json={
            "username": EDITOR_USERNAME,
            "password": EDITOR_PASSWORD,
            "locale": "en",
            "email": EDITOR_EMAIL,
            "userRoles": [{"role": {"id": role_id}, "locales": ["en"]}],
            "enabled": True,
        },
    ).json()
    user_id = user["id"]
    row = db_one(
        "SELECT u.enabled, r.name FROM se_users u "
        "JOIN se_user_roles ur ON ur.idUsers = u.id "
        "JOIN se_roles r ON r.id = ur.idRoles WHERE u.username = %s",
        (EDITOR_USERNAME,),
    )
    assert row == (True, ROLE_NAME), row
    assert db_one(
        "SELECT c.firstName, c.lastName FROM co_contacts c "
        "JOIN se_users u ON u.idContacts = c.id WHERE u.username = %s",
        (EDITOR_USERNAME,),
    ) == ("Wcs", "Editor")
    return contact_id, user_id


def page_visible(client, page_id):
    """Whether the page is listed for this account.

    ``parentId=homepage`` is only a create-time pseudo id: the page list
    compares it against ``parent.uuid``, where the literal string "homepage"
    matches nothing. Omitting the parameter makes the list apply the same
    ``parent.uuid IS NULL`` filter the administration uses for its initial
    tree load, which is where the page created with the pseudo id appears.

    The controller filters rows by the ``sulu.webspaces.sulu-test`` view
    permission, so an account without that context gets an empty page (or a
    403 when an object-level check applies). Both outcomes mean "not
    visible" for the permission-boundary assertions; an account with the
    context must still get a successful listing containing the page.
    """
    response = jrequest(
        client,
        "GET",
        "/admin/api/pages?webspace=sulu-test&locale=en",
    )
    if response.status_code == 403:
        return False
    assert response.is_success, (response.status_code, response.text[:4000])
    return page_id in response.text


PAGE_PERMISSION = {
    "view": True,
    "add": True,
    "edit": True,
    "delete": True,
}
USERS_PERMISSION = {"view": True}


def update_role(admin, role_id, contexts):
    # processSubEntities matches permissions by their id: a payload entry
    # without an id is inserted, and re-sending an existing context would hit
    # the native UNIQUE (context, idroles) constraint. Reuse the ids from the
    # native role GET; contexts left out of the payload are deleted.
    current = api(admin, "GET", f"/admin/api/roles/{role_id}").json()
    ids = {
        permission["context"]: permission["id"]
        for permission in current.get("permissions") or []
    }
    permissions = []
    for context, values in contexts:
        entry = {"context": context, "permissions": values}
        if context in ids:
            entry["id"] = ids[context]
        permissions.append(entry)
    return api(
        admin,
        "PUT",
        f"/admin/api/roles/{role_id}",
        json={
            "name": ROLE_NAME,
            "system": "Sulu",
            "permissions": permissions,
        },
    )


def permission_boundary(admin, role_id, page_id):
    editor = login(EDITOR_USERNAME, EDITOR_PASSWORD)
    assert page_visible(editor, page_id)
    assert status(editor, "GET", "/admin/api/users") == 403
    assert status(editor, "GET", "/admin/api/roles") == 403
    # Granting one context to the same role changes what the same account may
    # read, without touching the account itself.
    update_role(
        admin,
        role_id,
        [
            ("sulu.webspaces.sulu-test", PAGE_PERMISSION),
            ("sulu.security.users", USERS_PERMISSION),
        ],
    )
    upgraded = login(EDITOR_USERNAME, EDITOR_PASSWORD)
    assert status(upgraded, "GET", "/admin/api/users") == 200
    assert page_visible(upgraded, page_id)
    assert status(upgraded, "GET", "/admin/api/roles") == 403
    assert db_one(
        "SELECT count(*) FROM se_permissions WHERE idRoles = %s "
        "AND \"context\" = 'sulu.security.users' AND permissions = 64",
        (role_id,),
    ) == (1,)
    # Removing the page context hides the webspace from the same account again.
    update_role(
        admin, role_id, [("sulu.security.users", USERS_PERMISSION)]
    )
    restricted = login(EDITOR_USERNAME, EDITOR_PASSWORD)
    assert status(restricted, "GET", "/admin/api/users") == 200
    assert not page_visible(restricted, page_id)
    assert db_one(
        "SELECT count(*) FROM se_permissions WHERE idRoles = %s "
        "AND \"context\" = 'sulu.webspaces.sulu-test'",
        (role_id,),
    ) == (0,)
    # Restore both contexts so the remaining modes exercise the editor as a
    # normal page user with user-list access.
    update_role(
        admin,
        role_id,
        [
            ("sulu.webspaces.sulu-test", PAGE_PERMISSION),
            ("sulu.security.users", USERS_PERMISSION),
        ],
    )


def reset_password():
    before = mail_uids()
    response = jrequest(
        session(), "POST", "/admin/security/reset/email", json={"user": INITIAL_EMAIL}
    )
    assert response.status_code == 204, response.status_code
    message = wait_new_mail(before)
    assert message["subject"] == MAIL_SUBJECT, message["subject"]
    assert INITIAL_EMAIL in (message.get("to") or ""), message.get("to")
    assert "noreply@mail.test" in (message.get("from") or ""), message.get("from")
    html = message.get("html") or ""
    # ResettingController builds the link from the ``sulu_admin`` SPA route
    # (``/admin/``) and appends ``#/?forgotPasswordToken=<token>``; the
    # ``/admin/security/reset`` path is the JSON API, not the mail link.
    assert "http://website.test/admin/" in html, html[:1000]
    token = re.search(r"forgotPasswordToken=([A-Za-z0-9_-]+)", html)
    assert token, html[:2000]
    response = jrequest(
        session(),
        "POST",
        "/admin/security/reset",
        json={"token": token.group(1), "password": NEW_PASSWORD},
    )
    assert response.status_code == 200, (response.status_code, response.text[:2000])
    assert response.json().get("user") == ADMIN_USERNAME
    login(ADMIN_USERNAME, NEW_PASSWORD)
    assert login_status(ADMIN_USERNAME, INITIAL_PASSWORD) == 401
    return message["uid"]


def business():
    admin = wait_login(ADMIN_USERNAME, INITIAL_PASSWORD)
    admin_seed()
    page_id = create_page(admin)
    tag_id = create_tag(admin)
    media_id, media_url, collection_id = create_media(admin)
    role_id = create_role(admin)
    contact_id, user_id = create_editor(admin, role_id)
    permission_boundary(admin, role_id, page_id)
    mail_uid = reset_password()
    save(
        "state",
        {
            "page_id": page_id,
            "tag_id": tag_id,
            "media_id": media_id,
            "media_url": media_url,
            "collection_id": collection_id,
            "role_id": role_id,
            "contact_id": contact_id,
            "user_id": user_id,
            "mail_uid": mail_uid,
            "marker": MARKER,
            "new_password": NEW_PASSWORD,
        },
    )
    save(
        "business",
        {
            "page_created": True,
            "tag_created": True,
            "media_uploaded": True,
            "editor_created": True,
            "permission_changed": True,
            "password_reset_mail": True,
        },
    )


# --------------------------------------------------------------------------- #
# browser: HTTP scope checks plus real Chromium over CDP
# --------------------------------------------------------------------------- #
def frontend_http(admin):
    config = api(admin, "GET", "/admin/config").json()["sulu_admin"]
    navigation = json.dumps(config["navigation"])
    routes = json.dumps(config["routes"])
    resources = config["resources"]
    assert "sulu_page.webspaces" in navigation, navigation[:2000]
    assert "sulu_media.media" in navigation, navigation[:2000]
    assert "sulu_security.roles" in navigation, navigation[:2000]
    assert "example_test." not in navigation, navigation[:2000]
    assert "example_test." not in routes, routes[:2000]
    assert "sulu_page.pages_list" in routes, routes[:2000]
    assert "sulu_media.overview" in routes, routes[:2000]
    assert "sulu_security.roles_list" in routes, routes[:2000]
    assert "examples" not in resources, sorted(resources)
    assert status(admin, "GET", "/admin/api/examples") == 404
    assert status(admin, "GET", "/admin/api/examples/1") == 404
    assert status(admin, "GET", "/admin/api/target-groups") == 200
    page = request(session(), "GET", "/admin/")
    element = BeautifulSoup(page.text, "html.parser").select_one("#application")
    assert element is not None, page.text[:2000]
    config_document = json.loads(html.unescape(element["data-config"]))
    assert config_document["hasSingleSignOn"] is False, config_document
    assert "openid" not in page.text.lower()
    redirect = admin.get(BASE + "/admin/security/openid", follow_redirects=False)
    assert redirect.status_code in (301, 302, 303), redirect.status_code
    location = redirect.headers.get("Location", "")
    assert "/admin" in location and "openid" not in location, location
    for path in ("/search", "/login"):
        assert_not_found(path)
    page = request(session(), "GET", "/en")
    assert "/_sulu_target_group_hit" in page.text
    hit = session().post(
        BASE + "/_sulu_target_group_hit",
        headers={"X-Forwarded-URL": str(page.url), "Referer": BASE + "/en"},
    )
    assert hit.status_code == 200, hit.status_code
    save(
        "frontend-http",
        {
            "examples_menu_view_api_absent": True,
            "sso_not_configured": True,
            "audience_targeting_hit": 200,
            "shared_resources": ["pages", "media"],
            "search_and_site_login_absent": True,
        },
    )
    return config_document["hasSingleSignOn"]


async def browser():
    """Load the React administration with the JSON-login cookie in Chromium.

    Dump-dom alone cannot prove an authenticated client-side menu, so a real
    browser records every Network request, renders the navigable admin and
    saves DOM plus screenshots for the anonymous and authenticated views.
    """
    admin = login(ADMIN_USERNAME, NEW_PASSWORD)
    frontend_http(admin)
    cookie = admin.cookies.get("SULUSESSID")
    profile = tempfile.mkdtemp(prefix="wcs-sulu-cdp-")
    log_path = RESULTS / "browser-chrome.log"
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
            "--host-resolver-rules=EXCLUDE website.test, MAP * ~NOTFOUND",
            "--remote-debugging-address=127.0.0.1",
            "--remote-debugging-port=9333",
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
    try:
        pages = []
        for _ in range(200):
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
        async with websockets.connect(
            pages[0]["webSocketDebuggerUrl"], max_size=40_000_000
        ) as websocket:
            sequence = 0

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
                    event = message.get("method")
                    if event == "Network.requestWillBeSent":
                        requests.append(message["params"]["request"]["url"])
                    elif event == "Network.responseReceived":
                        response = message["params"]["response"]
                        responses.append((response.get("url"), response.get("status")))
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

            async def wait(expression, description, timeout=90):
                deadline = time.time() + timeout
                while time.time() < deadline:
                    try:
                        if await evaluate(expression):
                            return
                    except AssertionError:
                        pass
                    await asyncio.sleep(0.25)
                (RESULTS / "browser-failure.html").write_text(
                    await evaluate("document.documentElement.outerHTML")
                )
                raise AssertionError(f"browser timed out: {description}")

            async def navigate(path, ready=None):
                navigation = await call("Page.navigate", {"url": BASE + path})
                assert not navigation.get("errorText"), navigation
                await wait("document.readyState === 'complete'", path)
                if ready:
                    await wait(ready, ready)
                await asyncio.sleep(0.5)
                return await evaluate("document.documentElement.outerHTML")

            async def screenshot(name):
                data = await call("Page.captureScreenshot", {"format": "png"})
                (RESULTS / (name + ".png")).write_bytes(
                    base64.b64decode(data["data"])
                )

            async def wait_response(suffix, expected, timeout=60):
                deadline = time.time() + timeout
                while time.time() < deadline:
                    if any(
                        url and url.endswith(suffix) and code == expected
                        for url, code in responses
                    ):
                        return
                    # Keep draining the CDP socket; events are only collected
                    # while a command response is awaited.
                    await evaluate("1")
                    await asyncio.sleep(0.2)
                raise AssertionError(
                    f"no {expected} response for {suffix}: {responses[-10:]}"
                )

            await call("Page.enable")
            await call("Runtime.enable")
            await call("Network.enable")
            await call("Network.setCacheDisabled", {"cacheDisabled": True})

            anonymous = await navigate(
                "/admin/",
                "!!document.querySelector('input[type=\"password\"]') "
                "&& !!document.querySelector('input[autocomplete=\"username\"]')",
            )
            assert "openid" not in anonymous.lower()
            assert "hasSingleSignOn" in anonymous
            (RESULTS / "browser-anonymous.html").write_text(anonymous)
            await screenshot("browser-anonymous")

            await navigate("/en")
            await wait_response("/_sulu_target_group_hit", 200, timeout=45)
            await screenshot("browser-portal")

            await call(
                "Network.setCookie",
                {
                    "name": "SULUSESSID",
                    "value": cookie,
                    "domain": "website.test",
                    "path": "/",
                    "httpOnly": True,
                },
            )
            admin_html = await navigate(
                "/admin/",
                "Array.from(document.body.innerText.split('\\n'))"
                ".map(s => s.trim()).includes('Webspaces')",
            )
            lines = [line.strip() for line in (await evaluate("document.body.innerText")).splitlines()]
            assert "Webspaces" in lines, lines[:80]
            assert "Examples" not in lines, lines[:80]
            assert not any(
                re.search(r"/admin/api/examples", url) for url in requests
            ), [url for url in requests if "examples" in url]
            assert not any("openid" in url for url in requests)
            assert any(url.endswith("/admin/config") for url in requests), requests
            (RESULTS / "browser-admin.html").write_text(admin_html)
            await screenshot("browser-admin")
    finally:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
        log.close()
    (RESULTS / "browser-network.json").write_text(
        json.dumps({"requests": requests, "responses": responses}, indent=2)
    )
    save(
        "browser",
        {
            "anonymous_login_form": True,
            "no_sso_entry": True,
            "audience_targeting_hit_not_404": True,
            "admin_navigation_without_examples": True,
            "no_examples_api_request": True,
            "screenshots": [
                "browser-anonymous.png",
                "browser-portal.png",
                "browser-admin.png",
            ],
        },
    )


# --------------------------------------------------------------------------- #
# serena
# --------------------------------------------------------------------------- #
PHP_FILE = "src/Sulu/Bundle/SecurityBundle/Entity/User.php"
PHP_SYMBOL = "User"
JS_FILE = "src/Sulu/Bundle/AdminBundle/Resources/js/containers/Login/Login.js"
JS_SYMBOL = "Login"
DISABLED_TOOLS = {"search_for_pattern", "list_memories", "read_memory"}


async def _serena_once():
    async with streamablehttp_client("http://serena.test:9121/mcp") as (
        read,
        write,
        _,
    ):
        async with ClientSession(read, write) as client:
            await client.initialize()
            tools = await client.list_tools()
            tool_names = {tool.name for tool in tools.tools}
            assert not (tool_names & DISABLED_TOOLS), sorted(tool_names & DISABLED_TOOLS)
            found = {}
            for relative_path, symbol in ((PHP_FILE, PHP_SYMBOL), (JS_FILE, JS_SYMBOL)):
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
                assert entries, (relative_path, result)
                source = (Path("/source") / relative_path).read_text()
                for entry in entries:
                    assert entry["body"].strip() in source, relative_path
                found[relative_path] = len(entries)
            return tool_names, found


async def serena():
    deadline = time.time() + 120
    last = None
    while time.time() < deadline:
        try:
            tool_names, found = await _serena_once()
            break
        except Exception as error:  # noqa: BLE001 - retried until the deadline
            last = error
            await asyncio.sleep(1)
    else:
        raise AssertionError(f"Serena MCP did not answer: {last}")
    save(
        "serena",
        {
            "php": PHP_FILE,
            "javascript": JS_FILE,
            "matches": found,
            "bodies_match_ground_source": True,
            "disabled_tools_absent": sorted(DISABLED_TOOLS),
            "tools": len(tool_names),
        },
    )


# --------------------------------------------------------------------------- #
# schema
# --------------------------------------------------------------------------- #
def schema():
    document = json.loads(Path("/workspace/schema.json").read_text())
    assert document["version"] == 1, document.get("version")
    assert document["website"] == "sulu", document.get("website")
    assert document["database"] == {"engine": "postgresql", "name": "website"}
    tables = {table["name"]: table for table in document["tables"]}
    required = {
        "se_users",
        "se_roles",
        "se_user_roles",
        "se_permissions",
        "co_contacts",
        "pa_pages",
        "pa_page_dimension_contents",
        "ta_tags",
        "me_media",
        "me_collections",
    }
    assert required <= set(tables), sorted(required - set(tables))
    live = table_names()
    released = {table["name"] for table in document["tables"] if table["schema"] == "public"}
    assert released == live, (sorted(released - live), sorted(live - released))
    checked = 0
    for name in (
        "se_users",
        "se_roles",
        "pa_pages",
        "ta_tags",
        "me_media",
        "me_collections",
        "co_contacts",
    ):
        columns = db(
            "SELECT column_name, is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = %s "
            "ORDER BY ordinal_position",
            (name,),
        )
        exported = tables[name]["columns"]
        assert [row[0] for row in columns] == [column["name"] for column in exported], name
        assert {row[0]: row[1] for row in columns} == {
            column["name"]: ("YES" if column["nullable"] else "NO")
            for column in exported
        }, name
        primary = db(
            "SELECT attribute.attname FROM pg_index AS index_data "
            "JOIN LATERAL unnest(index_data.indkey) WITH ORDINALITY AS key_column(attnum, ordinal) ON true "
            "JOIN pg_attribute AS attribute "
            "ON attribute.attrelid = index_data.indrelid "
            "AND attribute.attnum = key_column.attnum "
            "WHERE index_data.indrelid = ('public.' || %s)::regclass "
            "AND index_data.indisprimary "
            "ORDER BY key_column.ordinal",
            (name,),
        )
        assert [row[0] for row in primary] == tables[name]["primary_key"], name
        indexes = db(
            "SELECT index_class.relname, index_data.indisunique FROM pg_index AS index_data "
            "JOIN pg_class AS index_class ON index_class.oid = index_data.indexrelid "
            "WHERE index_data.indrelid = ('public.' || %s)::regclass",
            (name,),
        )
        exported_indexes = {
            (index["name"], index["unique"]) for index in tables[name]["indexes"]
        }
        assert exported_indexes == set(indexes), (name, exported_indexes, set(indexes))
        checked += 1
    save(
        "schema",
        {
            "tables": len(live),
            "checked_tables": checked,
            "exported_equals_live_catalog": True,
        },
    )


# --------------------------------------------------------------------------- #
# persistent / fresh / mail history
# --------------------------------------------------------------------------- #
def history():
    body = mail_messages()
    subjects = [message["subject"] for message in body["messages"]]
    assert MAIL_SUBJECT in subjects, subjects
    save("mail-history", {"total": body["total"], "subjects": subjects})


def persistent():
    wait_db()
    state = load_state()
    admin = wait_login(ADMIN_USERNAME, state["new_password"])
    assert login_status(ADMIN_USERNAME, INITIAL_PASSWORD) == 401
    assert MARKER in request(session(), "GET", "/en/" + PAGE_SLUG).text
    stored = api(
        admin,
        "GET",
        f"/admin/api/pages/{state['page_id']}?locale=en&webspace=sulu-test",
    ).json()
    assert stored.get("title") == MARKER, stored
    assert MARKER in api(admin, "GET", "/admin/api/tags").text
    download = request(admin, "GET", state["media_url"])
    assert download.content == PNG
    editor = wait_login(EDITOR_USERNAME, EDITOR_PASSWORD)
    assert status(editor, "GET", "/admin/api/users") == 200
    assert page_visible(editor, state["page_id"])
    # The draft and the published (live) dimension content both carry the
    # title, so a persisted page yields at least one row, not exactly one.
    assert db_one(
        "SELECT count(*) FROM pa_page_dimension_contents WHERE title = %s", (MARKER,)
    )[0] >= 1
    assert db_one("SELECT count(*) FROM ta_tags WHERE name = %s", (MARKER,)) == (1,)
    assert db_one(
        "SELECT count(*) FROM me_media WHERE id = %s", (state["media_id"],)
    ) == (1,)
    assert db_one(
        "SELECT count(*) FROM se_users WHERE username = %s", (EDITOR_USERNAME,)
    ) == (1,)
    admin_seed()
    history()
    save(
        "persistent",
        {
            "page": True,
            "tag": True,
            "media": True,
            "editor": True,
            "changed_password": True,
            "initialization_did_not_overwrite": True,
        },
    )


def fresh():
    wait_db()
    wait_http("/en")
    wait_login(ADMIN_USERNAME, INITIAL_PASSWORD)
    assert login_status(ADMIN_USERNAME, NEW_PASSWORD) == 401
    for path in ("/en", "/de", "/blog"):
        assert session().get(BASE + path).status_code == 200, path
    assert_not_found("/en/" + PAGE_SLUG)
    assert db_one(
        "SELECT count(*) FROM pa_page_dimension_contents WHERE title = %s", (MARKER,)
    ) == (0,)
    assert db_one("SELECT count(*) FROM ta_tags WHERE name = %s", (MARKER,)) == (0,)
    assert db_one("SELECT count(*) FROM me_media") == (0,)
    assert db_one(
        "SELECT count(*) FROM se_users WHERE username = %s", (EDITOR_USERNAME,)
    ) == (0,)
    assert db_one("SELECT count(*) FROM se_roles WHERE name = %s", (ROLE_NAME,)) == (0,)
    assert db_one("SELECT count(*) FROM se_roles WHERE anonymous = true")[0] >= 2
    admin_seed()
    seed_homepages()
    save(
        "fresh",
        {
            "business_rows_removed": True,
            "seed_account_restored": True,
            "homepages_restored": True,
            "anonymous_roles_restored": True,
            "initial_password_restored": True,
        },
    )


def main():
    mode = sys.argv[1]
    if mode == "serena":
        asyncio.run(serena())
    elif mode == "browser":
        asyncio.run(browser())
    else:
        globals()[mode]()


if __name__ == "__main__":
    main()
