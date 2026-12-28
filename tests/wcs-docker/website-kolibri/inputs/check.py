"""Kolibri acceptance checks executed inside the experiment's ground container.

Modes
-----
network     CoreDNS answers, HTTP entry, redirect chain and zipcontent port,
            plus PostgreSQL connectivity/schema readiness.
business    Native administrator login with CSRF, classroom/learner/coach
            creation with real roles and membership, native self-signup,
            denial of administrator operations for a learner, the initial
            state contract, and the mutations that later phases re-check.
persistent  Marked records, the changed administrator password/name, the coach
            role and the changed facility settings survive wcs-exp stop/up.
fresh       A recreated website loses all business records and restores the
            provisioned facility, administrator, roles, permissions and
            settings; it does not inherit the first instance's changes.
ui          Real Chromium over CDP: anonymous/authenticated pages, excluded
            entries and direct URLs, DOM/screenshot/network evidence.
serena      Runtime MCP find_symbol against the read-only /source mount, plus
            the native excluded_tools contract.
schema      schema.json compared with the live PostgreSQL catalogs.

Kolibri has no mail subsystem (no SMTP client, no email templates, no email
field on FacilityUser), so there is no mailbox phase. The source evidence for
that decision is asserted in ``business`` and recorded in the evidence JSON.
"""

import asyncio
import base64
import json
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urljoin

import httpx
import psycopg2
import websockets
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

BASE = "http://website.test"
ZIP_CONTENT = "http://website.test:8081"
FACILITY_NAME = "Kolibri"
RENAMED_FACILITY = "Kolibri WCS"
ADMIN = "wcs_admin"
PASSWORD = "example-website-password"
NEW_PASSWORD = "example-website-password-v2"
ADMIN_RENAMED = "WCS Administrator Renamed"
MARKER_CLASS = "wcs-kolibri-classroom"
COACH = "wcs_kolibri_coach"
LEARNER = "wcs_kolibri_learner"
SIGNUP = "wcs_kolibri_signup"
USER_PASSWORD = "example-website-password"
RESULTS = Path("/workspace/results")
DATABASE = {
    "host": "database",
    "port": 5432,
    "dbname": "website",
    "user": "website",
    "password": "website",
    "connect_timeout": 5,
}
FORBIDDEN_REQUEST_PATHS = (
    "/api/morango/",
    "/api/discovery/",
    "/api/public/",
    "/api/device/usersyncstatus",
    "/api/auth/portal/",
    "/profile/api/onmyownsetup",
    "/profile/api/loginmergeduser",
)


def save(name, data):
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / (name + ".json")).write_text(
        json.dumps(data, ensure_ascii=False, indent=2)
    )
    print(json.dumps(data, ensure_ascii=False), flush=True)


def db_rows(sql, args=()):
    with psycopg2.connect(**DATABASE) as connection:
        with connection.cursor() as cursor:
            cursor.execute(sql, args)
            return cursor.fetchall()


def db_one(sql, args=()):
    rows = db_rows(sql, args)
    return rows[0] if rows else None


def wait_for(check, timeout, description, retry=()):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            value = check()
        except retry:
            value = None
        if value:
            return value
        time.sleep(1)
    raise AssertionError("timed out waiting for " + description)


def as_list(document):
    if isinstance(document, dict):
        return document.get("results") or []
    return document or []


class Api:
    """A native Kolibri HTTP session with the real CSRF token."""

    def __init__(self):
        self.http = httpx.Client(
            trust_env=False, timeout=120, follow_redirects=False
        )
        self.token = None

    def bootstrap(self):
        page = self.http.get(BASE + "/en/auth/")
        assert page.status_code == 200, (page.status_code, page.text[:1000])
        # The session viewset decorates dispatch with ensure_csrf_cookie, so a
        # 405 on GET is expected and still installs kolibri_csrftoken.
        self.http.get(BASE + "/api/auth/session/")
        self.token = self.http.cookies.get("kolibri_csrftoken")
        assert self.token, "kolibri_csrftoken was not issued"
        return self

    def refresh(self):
        # Django rotates the CSRF token on login, so re-read the cookie after
        # every successful sign-in/signup instead of reusing the bootstrap one.
        self.token = self.http.cookies.get("kolibri_csrftoken") or self.token
        return self

    def headers(self):
        return {
            "X-CSRFToken": self.token,
            "Referer": BASE + "/en/auth/",
            "Origin": BASE,
        }

    def login(self, username, password):
        return self.http.post(
            BASE + "/api/auth/session/",
            json={"username": username, "password": password},
            headers=self.headers(),
        )

    def call(self, method, path, *, expected=200, **kwargs):
        response = self.http.request(
            method, BASE + path, headers=self.headers(), **kwargs
        )
        assert response.status_code == expected, (
            method,
            path,
            response.status_code,
            response.text[:2000],
        )
        return response


def sign_in(username, password):
    api = Api().bootstrap()
    response = api.login(username, password)
    assert response.status_code == 200, (username, response.status_code, response.text[:2000])
    document = response.json()
    assert document.get("username") == username, document
    api.refresh()
    return api, document


def facility_row(api):
    rows = as_list(api.call("GET", "/api/auth/facility/").json())
    assert len(rows) == 1, rows
    return rows[0]


def initial_contract():
    """Assert the native provisioning seed through the live database."""
    facility = db_one(
        "SELECT c.name, d.preset, d.learner_can_sign_up "
        "FROM kolibriauth_collection c "
        "JOIN kolibriauth_facilitydataset d ON d.id = c.dataset_id "
        "WHERE c.kind = 'facility'"
    )
    assert facility is not None, "the provisioned facility is missing"
    assert facility[0] == FACILITY_NAME, facility
    assert facility[1] == "nonformal", facility
    assert facility[2] is True, facility

    admin = db_one(
        "SELECT u.username, u.full_name, u.facility_id, "
        "dp.is_superuser, dp.can_manage_content "
        "FROM kolibriauth_facilityuser u "
        "LEFT JOIN device_devicepermissions dp ON dp.user_id = u.id "
        "WHERE u.username = %s",
        (ADMIN,),
    )
    assert admin is not None, "the provisioned administrator is missing"
    assert admin[0] == ADMIN
    assert admin[3] is True and admin[4] is True, admin

    assert db_one(
        "SELECT count(*) FROM kolibriauth_facilityuser WHERE date_deleted IS NULL"
    )[0] == 1, "the seed contains unexpected additional users"

    roles = db_rows(
        "SELECT r.kind, c.kind, c.name FROM kolibriauth_role r "
        "JOIN kolibriauth_collection c ON c.id = r.collection_id "
        "JOIN kolibriauth_facilityuser u ON u.id = r.user_id "
        "WHERE u.username = %s ORDER BY r.kind, c.kind",
        (ADMIN,),
    )
    assert roles == [("admin", "facility", FACILITY_NAME)], roles

    settings = db_one(
        "SELECT is_provisioned, language_id, landing_page, allow_guest_access, "
        "allow_other_browsers_to_connect, allow_learner_unassigned_resource_access, "
        "name FROM device_devicesettings"
    )
    assert settings is not None, "device settings are missing"
    assert settings[0] is True, settings
    assert settings[1] == "en", settings
    assert settings[2] == "sign-in", settings
    assert all(value is True for value in settings[3:6]), settings
    assert settings[6] == FACILITY_NAME, settings

    assert db_one("SELECT count(*) FROM content_channelmetadata")[0] == 0
    return {
        "facility": {
            "name": facility[0],
            "preset": facility[1],
            "learner_can_sign_up": facility[2],
        },
        "administrator": {
            "username": admin[0],
            "is_superuser": admin[3],
            "can_manage_content": admin[4],
        },
        "roles": roles,
        "device": {
            "language_id": settings[1],
            "landing_page": settings[2],
            "name": settings[6],
        },
        "channels": 0,
    }


def network():
    for host in ("website.test", "mail.test", "serena.test", "database"):
        assert socket.gethostbyname(host), host

    wait_for(
        lambda: db_one("SELECT count(*) FROM django_migrations")[0] or None,
        180,
        "database migrations",
        retry=(psycopg2.Error,),
    )
    wait_for(
        lambda: db_one(
            "SELECT count(*) FROM kolibriauth_facilityuser WHERE username = %s",
            (ADMIN,),
        )[0]
        or None,
        180,
        "native provisioning seed",
        retry=(psycopg2.Error,),
    )
    assert db_one("SELECT current_database(), current_user") == (
        "website",
        "website",
    )

    anonymous = httpx.Client(trust_env=False, follow_redirects=False, timeout=30)
    root = anonymous.get(BASE + "/")
    assert root.status_code in (301, 302), root.status_code
    assert "/en/" in root.headers.get("location", ""), root.headers
    login_page = anonymous.get(BASE + "/en/auth/")
    assert login_page.status_code == 200, login_page.status_code
    assert not login_page.headers.get("Strict-Transport-Security")

    with socket.create_connection(("website.test", 8081), timeout=10) as connection:
        connection.sendall(
            b"GET / HTTP/1.1\r\nHost: website.test:8081\r\nConnection: close\r\n\r\n"
        )
        response = connection.recv(128)
    assert response.startswith(b"HTTP/1."), response

    save(
        "network",
        {
            "dns": ["website.test", "mail.test", "serena.test", "database"],
            "root_redirect": root.headers.get("location"),
            "login_status": login_page.status_code,
            "zipcontent_8081": True,
            "http_without_hsts": True,
            "database": "website/website",
        },
    )


def mail_evidence():
    settings = Path("/source/kolibri/deployment/default/settings/base.py").read_text()
    models = Path("/source/kolibri/core/auth/models.py").read_text()
    assert "EMAIL_HOST" not in settings
    assert "EMAIL_BACKEND" not in settings
    assert "email = models." not in models
    return {
        "mail_applicable": False,
        "reason": "Kolibri 0.19.5 has no SMTP client, email template or email field on FacilityUser",
        "settings_has_email_backend": False,
        "facilityuser_has_email_field": False,
    }


def business_records(facility_name=FACILITY_NAME):
    classroom = db_one(
        "SELECT id FROM kolibriauth_collection WHERE kind = 'classroom' AND name = %s",
        (MARKER_CLASS,),
    )
    assert classroom is not None, "the marked classroom is missing"
    classroom_id = classroom[0]

    users = db_rows(
        "SELECT username FROM kolibriauth_facilityuser "
        "WHERE username IN (%s, %s, %s) AND date_deleted IS NULL ORDER BY username",
        (COACH, LEARNER, SIGNUP),
    )
    assert [row[0] for row in users] == [COACH, LEARNER, SIGNUP], users

    roles = db_rows(
        "SELECT r.kind, c.kind, c.name FROM kolibriauth_role r "
        "JOIN kolibriauth_collection c ON c.id = r.collection_id "
        "JOIN kolibriauth_facilityuser u ON u.id = r.user_id "
        "WHERE u.username = %s ORDER BY r.kind, c.kind",
        (COACH,),
    )
    assert ("coach", "classroom", MARKER_CLASS) in roles, roles
    assert ("classroom assignable coach", "facility", facility_name) in roles, roles

    membership = db_one(
        "SELECT count(*) FROM kolibriauth_membership m "
        "JOIN kolibriauth_facilityuser u ON u.id = m.user_id "
        "WHERE m.collection_id = %s AND u.username = %s",
        (classroom_id, LEARNER),
    )
    assert membership[0] == 1, membership
    return {
        "classroom": MARKER_CLASS,
        "coach_role": "coach@classroom",
        "facility_role": "classroom assignable coach@facility",
        "learner_membership": True,
    }


def business():
    seed = initial_contract()
    api, session = sign_in(ADMIN, PASSWORD)
    facility = facility_row(api)
    facility_id = facility["id"]

    classroom = api.call(
        "POST",
        "/api/auth/classroom/",
        expected=201,
        json={"name": MARKER_CLASS, "parent": facility_id},
    ).json()
    coach = api.call(
        "POST",
        "/api/auth/facilityuser/",
        expected=201,
        json={
            "username": COACH,
            "password": USER_PASSWORD,
            "full_name": "WCS Coach",
            "facility": facility_id,
        },
    ).json()
    learner = api.call(
        "POST",
        "/api/auth/facilityuser/",
        expected=201,
        json={
            "username": LEARNER,
            "password": USER_PASSWORD,
            "full_name": "WCS Learner",
            "facility": facility_id,
        },
    ).json()
    api.call(
        "POST",
        "/api/auth/role/",
        expected=201,
        json={"user": coach["id"], "collection": classroom["id"], "kind": "coach"},
    )
    api.call(
        "POST",
        "/api/auth/membership/",
        expected=201,
        json={"user": learner["id"], "collection": classroom["id"]},
    )

    # Native self-registration through the provisioned nonformal facility.
    signup_client = Api().bootstrap()
    signup = signup_client.http.post(
        BASE + "/api/auth/signup/",
        json={"username": SIGNUP, "password": USER_PASSWORD, "facility": facility_id},
        headers=signup_client.headers(),
    )
    assert signup.status_code == 201, (signup.status_code, signup.text[:2000])
    signup_client.refresh()
    signup_session = signup_client.http.post(
        BASE + "/api/auth/session/",
        json={"username": SIGNUP, "password": USER_PASSWORD},
        headers=signup_client.headers(),
    )
    assert signup_session.status_code == 200, signup_session.text[:2000]
    assert signup_session.json()["kind"] == ["learner"], signup_session.json()

    # A learner cannot perform administrator operations.
    learner_api, _ = sign_in(SIGNUP, USER_PASSWORD)
    learner_api.call(
        "POST",
        "/api/auth/classroom/",
        expected=403,
        json={"name": "wcs-kolibri-forbidden", "parent": facility_id},
    )
    learner_api.call(
        "POST",
        "/api/auth/facilityuser/",
        expected=403,
        json={
            "username": "wcs_kolibri_forbidden",
            "password": USER_PASSWORD,
            "facility": facility_id,
        },
    )

    records = business_records()

    # Mutate state that the entrypoint must not overwrite on a plain restart.
    admin_id = session["user_id"]
    api.call(
        "PATCH",
        "/api/auth/facilityuser/" + admin_id + "/",
        json={"password": NEW_PASSWORD, "full_name": ADMIN_RENAMED},
    )
    api.call(
        "PATCH",
        "/api/auth/facility/" + facility_id + "/",
        json={"name": RENAMED_FACILITY},
    )
    api.call(
        "PATCH",
        "/api/auth/facilitydataset/" + facility["dataset"]["id"] + "/",
        json={"learner_can_sign_up": False},
    )
    assert Api().bootstrap().login(ADMIN, PASSWORD).status_code == 401
    _, changed_session = sign_in(ADMIN, NEW_PASSWORD)
    assert changed_session["full_name"] == ADMIN_RENAMED, changed_session

    save(
        "business",
        {
            "seed": seed,
            "records": records,
            "native_signup": True,
            "learner_denied_admin": True,
            "admin_password_changed": True,
            "facility_settings_changed": True,
            "mail": mail_evidence(),
        },
    )


def persistent():
    api, session = sign_in(ADMIN, NEW_PASSWORD)
    assert session["full_name"] == ADMIN_RENAMED, session
    assert Api().bootstrap().login(ADMIN, PASSWORD).status_code == 401

    facility = facility_row(api)
    assert facility["name"] == RENAMED_FACILITY, facility["name"]
    assert facility["dataset"]["learner_can_sign_up"] is False, facility["dataset"]

    records = business_records(RENAMED_FACILITY)
    roles = db_rows(
        "SELECT r.kind, c.kind, c.name FROM kolibriauth_role r "
        "JOIN kolibriauth_collection c ON c.id = r.collection_id "
        "JOIN kolibriauth_facilityuser u ON u.id = r.user_id "
        "WHERE u.username = %s ORDER BY r.kind, c.kind",
        (ADMIN,),
    )
    assert ("admin", "facility", RENAMED_FACILITY) in roles, roles
    admin = db_one(
        "SELECT dp.is_superuser, dp.can_manage_content "
        "FROM kolibriauth_facilityuser u "
        "JOIN device_devicepermissions dp ON dp.user_id = u.id "
        "WHERE u.username = %s",
        (ADMIN,),
    )
    assert admin == (True, True), admin
    assert db_one("SELECT count(*) FROM content_channelmetadata")[0] == 0
    save(
        "persistent",
        {
            "records": records,
            "facility": facility["name"],
            "learner_can_sign_up": False,
            "admin_full_name": session["full_name"],
            "admin_role": True,
            "device_permissions": True,
        },
    )


def fresh():
    api, session = sign_in(ADMIN, PASSWORD)
    assert session["full_name"] != ADMIN_RENAMED, session
    assert Api().bootstrap().login(ADMIN, NEW_PASSWORD).status_code == 401
    seed = initial_contract()

    assert db_one(
        "SELECT count(*) FROM kolibriauth_collection WHERE kind = 'classroom'"
    )[0] == 0
    assert db_one(
        "SELECT count(*) FROM kolibriauth_facilityuser "
        "WHERE username IN (%s, %s, %s)",
        (COACH, LEARNER, SIGNUP),
    )[0] == 0
    facility = facility_row(api)
    assert facility["name"] == FACILITY_NAME, facility["name"]
    assert facility["dataset"]["learner_can_sign_up"] is True, facility["dataset"]
    save("fresh", {"seed": seed, "business_records_absent": True})


def chrome_binary():
    return "google-chrome"


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


async def ui():
    """Drive real Chromium over CDP with a native authenticated session.

    The login itself is the native HTTP session (``Api``); its cookies are
    installed into Chromium so every page load is a real authenticated browser
    request. DOM, screenshots and Network events are saved as evidence.
    """
    admin, _ = sign_in(ADMIN, NEW_PASSWORD)
    profile = tempfile.mkdtemp(prefix="wcs-kolibri-cdp-")
    port = free_port()
    log = (RESULTS / "browser-chrome.log").open("w")
    process = subprocess.Popen(
        [
            chrome_binary(),
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--no-first-run",
            "--disable-background-networking",
            "--no-proxy-server",
            "--remote-debugging-address=127.0.0.1",
            "--remote-debugging-port=" + str(port),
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
        pages = []
        for _ in range(200):
            try:
                tabs = httpx.get(
                    "http://127.0.0.1:%d/json" % port, trust_env=False, timeout=5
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
                    elif event == "Network.loadingFailed":
                        failures.append(message["params"])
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
                html = await evaluate("document.documentElement.outerHTML")
                (RESULTS / "browser-timeout.html").write_text(html)
                raise AssertionError("browser timed out: " + description)

            async def text():
                return await evaluate("document.body ? document.body.innerText : ''")

            async def navigate(path, ready=None, name=None):
                navigation = await call("Page.navigate", {"url": BASE + path})
                assert not navigation.get("errorText"), navigation
                await wait("document.readyState === 'complete'", path)
                if ready:
                    await wait(ready, ready)
                await asyncio.sleep(0.8)
                html = await evaluate("document.documentElement.outerHTML")
                if name:
                    (RESULTS / (name + ".html")).write_text(html)
                    data = await call("Page.captureScreenshot", {"format": "png"})
                    (RESULTS / (name + ".png")).write_bytes(
                        base64.b64decode(data["data"])
                    )
                return html

            await call("Page.enable")
            await call("Runtime.enable")
            await call("Network.enable")
            await call("Network.setCacheDisabled", {"cacheDisabled": True})

            # Anonymous entry first, then install the native session cookies.
            # Kolibri 0.19.5 asks for the username first ("Next"), so the
            # stable marker is the native sign-in form rather than a button
            # label from the bundled translations.
            await navigate(
                "/en/auth/",
                "!!document.querySelector("
                "'form.login-form input[autocomplete=\"username\"]'"
                ")",
                "ui-anonymous-auth",
            )
            assert "username" in (await text()).casefold(), await text()
            for cookie in admin.http.cookies.jar:
                await call(
                    "Network.setCookie",
                    {
                        "name": cookie.name,
                        "value": cookie.value,
                        "url": BASE,
                        "path": cookie.path or "/",
                        "sameSite": "Lax",
                    },
                )

            await navigate(
                "/en/device/#/facilities",
                "document.body.innerText.toLowerCase().includes('facilities')",
                "ui-device-facilities",
            )
            facilities_text = await text()
            facilities_lower = facilities_text.casefold()
            # Kolibri renders KButton labels in upper case through CSS
            # text-transform, so compare case-insensitively.
            assert "sync all" not in facilities_lower, facilities_text[:2000]
            assert (
                await evaluate(
                    "Array.from(document.querySelectorAll('button'))"
                    ".some(b => b.innerText.trim().toLowerCase() === 'sync')"
                )
                is False
            )
            assert RENAMED_FACILITY.casefold() in facilities_lower, facilities_text[:2000]

            await navigate(
                "/en/facility/#/data",
                "document.body.innerText.toLowerCase().includes('export usage data')",
                "ui-facility-data",
            )
            data_text = await text()
            data_lower = data_text.casefold()
            assert "sync facility data" not in data_lower, data_text[:2000]
            assert "generate" in data_lower, data_text[:2000]

            await navigate(
                "/en/device/#/content",
                "document.body.innerText.toLowerCase().includes('channels')",
                "ui-device-content",
            )
            clicked = await evaluate(
                """(() => {
                  const button = Array.from(document.querySelectorAll('button'))
                    .find(item => item.innerText.trim().toLowerCase() === 'import');
                  if (!button) return false;
                  button.click();
                  return true;
                })()"""
            )
            if not clicked:
                labels = await evaluate(
                    "Array.from(document.querySelectorAll('button'))"
                    ".map(item => item.innerText.trim())"
                )
                print("buttons on device content:", labels, flush=True)
            assert clicked, "the Import button is missing"
            await wait(
                "document.body.innerText.toLowerCase().includes('kolibri studio')",
                "import source modal",
            )
            modal_text = await text()
            modal_lower = modal_text.casefold()
            assert "kolibri studio" in modal_lower, modal_text[:2000]
            assert (
                "attached drive or memory card" in modal_lower
            ), modal_text[:2000]
            assert "local network or internet" not in modal_lower, modal_text[:2000]
            (RESULTS / "ui-import-source.html").write_text(
                await evaluate("document.documentElement.outerHTML")
            )
            shot = await call("Page.captureScreenshot", {"format": "png"})
            (RESULTS / "ui-import-source.png").write_bytes(
                base64.b64decode(shot["data"])
            )

            await navigate(
                "/en/profile/#/",
                "document.body.innerText.toLowerCase().includes('profile')",
                "ui-profile",
            )
            profile_text = await text()
            profile_lower = profile_text.casefold()
            assert "change learning facility" not in profile_lower, profile_text[:2000]
            assert ADMIN.casefold() in profile_lower, profile_text[:2000]
            assert "edit" in profile_lower, profile_text[:2000]

            await navigate("/en/profile/#/change_facility")
            await asyncio.sleep(2)
            change_text = await text()
            change_lower = change_text.casefold()
            assert "change learning facility" not in change_lower, change_text[:2000]
            assert "select a facility" not in change_lower, change_text[:2000]

            await navigate(
                "/en/facility/#/settings",
                "document.body.innerText.toLowerCase().includes('facility')",
                "ui-facility-settings",
            )
            settings_text = await text()
            assert "users" in settings_text.casefold(), settings_text[:2000]

            await navigate(
                "/en/device/#/settings",
                "document.body.innerText.toLowerCase().includes('settings')",
                "ui-device-settings",
            )
            assert (
                await evaluate(
                    "Array.from(document.querySelectorAll('button'))"
                    ".some(b => /restart/i.test(b.innerText))"
                )
                is False
            )
            assert (
                await evaluate(
                    "Array.from(document.querySelectorAll('a'))"
                    ".some(a => /restart/i.test(a.innerText))"
                )
                is False
            )

            # Drain late Network events before closing the debugger socket.
            await asyncio.sleep(1)
            await evaluate("1")

        forbidden = [
            url
            for url in requests
            if any(marker in url for marker in FORBIDDEN_REQUEST_PATHS)
        ]
        assert not forbidden, forbidden

        setup_response = httpx.get(
            BASE + "/en/setup/", trust_env=False, follow_redirects=False, timeout=30
        )
        assert setup_response.status_code in (301, 302), setup_response.status_code
        assert "/redirectuser/" in setup_response.headers.get("location", "")

        save(
            "ui",
            {
                "authenticated_browser": True,
                "excluded_entries_absent": True,
                "import_sources": ["Kolibri Studio", "Attached drive or memory card"],
                "network_requests": len(requests),
                "forbidden_requests": forbidden,
                "setup_redirect": setup_response.headers.get("location"),
                "saved": [
                    name
                    for name in (
                        "ui-anonymous-auth",
                        "ui-device-facilities",
                        "ui-facility-data",
                        "ui-device-content",
                        "ui-import-source",
                        "ui-profile",
                        "ui-facility-settings",
                        "ui-device-settings",
                    )
                    if (RESULTS / (name + ".html")).exists()
                ],
                "responses": responses,
                "failures": failures,
            },
        )
    finally:
        process.terminate()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
        log.close()


async def serena():
    probe = json.loads(Path("/workspace/probe.json").read_text())
    async with streamablehttp_client("http://serena.test:9121/mcp") as (
        read,
        write,
        _,
    ):
        async with ClientSession(read, write) as client:
            await client.initialize()
            tools = await client.list_tools()
            names = {tool.name for tool in tools.tools}
            for excluded in ("search_for_pattern", "list_memories", "read_memory"):
                assert excluded not in names, names
            probes = [
                (probe["symbol"], probe["relative_path"], "python"),
                (
                    "useDevices",
                    "kolibri/plugins/learn/frontend/composables/useDevices.js",
                    "typescript",
                ),
            ]
            matches = {}
            for symbol, relative_path, language in probes:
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
                assert entries, (symbol, result)
                for entry in entries:
                    source = Path("/source") / entry["relative_path"]
                    assert source.is_file(), source
                    assert entry["body"].strip() in source.read_text()
                matches[language] = len(entries)
    save(
        "serena",
        {
            "probes": {
                language: {"symbol": symbol, "relative_path": path}
                for symbol, path, language in probes
            },
            "matches": matches,
            "bodies_match_ground_source": True,
            "excluded_tools_absent": True,
        },
    )


def schema():
    document = json.loads(Path("/workspace/schema.json").read_text())
    assert document["version"] == 1
    assert document["website"] == "kolibri"
    assert document["database"] == {"engine": "postgresql", "name": "website"}

    live = {
        row[0]
        for row in db_rows(
            "SELECT c.relname FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relkind IN ('r', 'p') "
            "AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
            "AND n.nspname NOT LIKE 'pg_toast%%' "
            "AND n.nspname NOT LIKE 'pg_temp_%%'"
        )
    }
    exported = {table["name"] for table in document["tables"]}
    assert exported == live, (sorted(exported - live), sorted(live - exported))

    required = {
        "django_migrations",
        "kolibriauth_collection",
        "kolibriauth_facilitydataset",
        "kolibriauth_facilityuser",
        "kolibriauth_role",
        "device_devicesettings",
        "device_devicepermissions",
        "content_channelmetadata",
    }
    assert required <= exported, required - exported
    assert 70 <= len(exported) <= 200, len(exported)

    for table in document["tables"]:
        name = table["name"]
        table_schema = table["schema"]
        columns = [
            row[0]
            for row in db_rows(
                "SELECT a.attname FROM pg_attribute a "
                "JOIN pg_class c ON c.oid = a.attrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relname = %s AND n.nspname = %s "
                "AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum",
                (name, table_schema),
            )
        ]
        assert [column["name"] for column in table["columns"]] == columns, name
        primary_key = [
            row[0]
            for row in db_rows(
                "SELECT a.attname FROM pg_constraint co "
                "JOIN unnest(co.conkey) WITH ORDINALITY AS k(attnum, ordinal) "
                "ON true JOIN pg_attribute a "
                "ON a.attrelid = co.conrelid AND a.attnum = k.attnum "
                "JOIN pg_class c ON c.oid = co.conrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relname = %s AND n.nspname = %s "
                "AND co.contype = 'p' ORDER BY k.ordinal",
                (name, table_schema),
            )
        ]
        assert table["primary_key"] == primary_key, (name, table["primary_key"], primary_key)

    save(
        "schema",
        {
            "tables": len(exported),
            "columns_verified": True,
            "primary_keys_verified": True,
            "database": document["database"],
        },
    )


def run(functions):
    import sys

    RESULTS.mkdir(exist_ok=True)
    mode = sys.argv[1]
    if mode == "ui":
        asyncio.run(ui())
    elif mode == "serena":
        asyncio.run(serena())
    elif mode in functions:
        functions[mode]()
    else:
        raise SystemExit("unknown mode: " + mode)


if __name__ == "__main__":
    run(globals())
