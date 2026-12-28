"""CKAN acceptance checks, executed inside the experiment Ground container.

Modes follow the shared website scene interface:

``network``     DNS, website entry, main database, DataStore database and the
                read-only role created by ``ckan datastore set-permissions``.
``business``    native login, organization, dataset, CSV upload imported by
                DataPusher into the DataStore, PNG upload, search, password
                reset through Mailu, two real invitations and the admin /
                editor / member permission boundaries; read-only pages and
                the closed self-registration entry points are checked here.
``persistent``  stop/up keeps the marker dataset, uploads, DataStore rows,
                changed password and membership.
``fresh``       a website-only ``down -v`` removes the marker and restores the
                seeded administrator; Mailu history is untouched.
``serena``      real MCP ``find_symbol`` and the same source read from
                ``/source``.
``export``      the exported schema and endpoint inventory are compared with
                the live PostgreSQL catalog and the exclusion rules.

No verification is disabled to make the checks pass: forms are submitted with
their own CSRF tokens, uploads are multipart, and the mail assertions only
accept messages that arrived after the trigger.
"""

from __future__ import annotations

import asyncio
import base64
import fnmatch
import html
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request

from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from website_checks import browser

BASE = "http://website.test"
ADMIN_NAME = "wcs_owner"
ADMIN_EMAIL = "owner@mail.test"
SEED_PASSWORD = "example-website-password"
CHANGED_PASSWORD = "changed-ckan-password-2026"
MEMBER_EMAIL = "member@mail.test"
MEMBER_PASSWORD = "member-ckan-password-2026"
MEMBER2_EMAIL = "member2@mail.test"
MEMBER2_PASSWORD = "member2-ckan-password-2026"
MARKER = "wcs-ckan-acceptance"
MARKER_TITLE = "WCS CKAN acceptance dataset"
MARKER2 = "wcs-ckan-editor-dataset"
MARKER2_TITLE = "WCS CKAN editor dataset"
ORG_NAME = "wcs-ckan-org"
ORG_TITLE = "WCS CKAN organization"
ORG2_NAME = "wcs-ckan-member-org"
ORG2_TITLE = "WCS CKAN member organization"
RESULTS = Path("/workspace/results")
EXPORTS = Path("/workspace/exports")

CSV_BYTES = b"name,value\nwcs-marker,wcs-ckan-acceptance\nsecond,2\n"
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
    "z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg=="
)


def save(name, data):
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / (name + ".json")).write_text(
        json.dumps(data, ensure_ascii=False, indent=2)
    )
    print(json.dumps(data, ensure_ascii=False), flush=True)


def session():
    return CkanSession()


class CkanSession(httpx.Client):
    """HTTP client that also keeps the host-only session cookie CKAN emits.

    CKAN writes the Flask session cookie as ``ckan=...; Domain=; ...`` (the
    ``SESSION_COOKIE_DOMAIN`` declaration has no default and normalizes to an
    empty string). Browsers read an empty ``Domain`` as host-only, but the
    standard cookie jar used by httpx rejects such a cookie, so every request
    would arrive without a session and form posts would fail with
    "The CSRF session token is missing". Adopting the raw ``Set-Cookie`` value
    for the response host, and following redirects one hop at a time so each
    hop's rotated session is kept, matches what a browser does without
    changing the site's configuration.
    """

    def __init__(self, **kwargs):
        kwargs.setdefault("trust_env", False)
        kwargs.setdefault("timeout", None)
        kwargs.setdefault("follow_redirects", False)
        super().__init__(**kwargs)

    def send(self, request, **kwargs):
        response = super().send(request, **kwargs)
        self._adopt_cookies(response)
        return response

    def request(self, method, url, **kwargs):
        response = super().request(method, url, **kwargs)
        for _ in range(10):
            if not response.is_redirect:
                break
            location = urljoin(str(response.url), response.headers["location"])
            if response.status_code in (301, 302, 303):
                method = "GET"
                kwargs = {
                    key: value
                    for key, value in kwargs.items()
                    if key in ("headers", "params", "timeout")
                }
            response = super().request(method, location, **kwargs)
        return response

    def _adopt_cookies(self, response):
        host = urlsplit(str(response.url)).hostname
        if not host:
            return
        for raw in response.headers.get_list("set-cookie"):
            pair = raw.split(";", 1)[0]
            if "=" not in pair:
                continue
            name, value = pair.split("=", 1)
            name, value = name.strip(), value.strip()
            if not name:
                continue
            if value:
                self.cookies.set(name, value, domain=host, path="/")
            else:
                try:
                    self.cookies.delete(name, domain=host, path="/")
                except KeyError:
                    pass


def url(path):
    return path if path.startswith("http") else urljoin(BASE, path)


def soup(response):
    return BeautifulSoup(response.text, "html.parser")


def get(client, path):
    return client.get(url(path))


def get_ok(client, path):
    response = get(client, path)
    assert response.status_code == 200, (
        response.status_code,
        response.url,
        soup(response).get_text(" ", strip=True)[:800],
    )
    return response


def find_form(document, required):
    for form in document.select("form"):
        names = {
            element.get("name")
            for element in form.select("input[name], textarea[name], select[name]")
        }
        if set(required) <= names:
            return form
    raise AssertionError(f"no form with fields {sorted(required)}")


def form_fields(form):
    data = {}
    for element in form.select("input[name], textarea[name]"):
        name = element["name"]
        kind = (element.get("type") or "text").lower()
        if kind in {"submit", "button", "file", "reset", "image"}:
            continue
        if kind in {"checkbox", "radio"}:
            if element.has_attr("checked"):
                data[name] = element.get("value") or "on"
            continue
        if element.name == "textarea":
            data[name] = element.get_text()
        else:
            data[name] = element.get("value") or ""
    for select in form.select("select[name]"):
        option = select.select_one("option[selected]") or select.select_one("option")
        data[select["name"]] = option.get("value", "") if option else ""
    return data


def submit(client, path, required, values, files=None, optional=False):
    """GET the page, take its own CSRF token and submit the matching form.

    With ``optional=True`` a page that is not served, or that renders no
    matching form (for example the dataset form for a role that may not
    create datasets), is returned as-is so the caller can assert the denial
    instead of forcing a form submission.
    """
    page = get(client, path)
    if page.status_code != 200:
        return page
    try:
        form = find_form(soup(page), required)
    except AssertionError:
        if optional:
            return page
        raise
    data = form_fields(form)
    data.update(values)
    data = {key: value for key, value in data.items() if value is not None}
    action = form.get("action") or ""
    target = urljoin(str(page.url), action) if action else str(page.url)
    headers = {"Referer": str(page.url), "Origin": BASE}
    return client.post(target, data=data, files=files, headers=headers)


def csrf_token(client):
    # CKAN renders the hidden field under ``WTF_CSRF_FIELD_NAME``, whose
    # default is ``_csrf_token`` (ckan/config/config_declaration.yaml,
    # templates/snippets/csrf_input.html). Match any name ending in
    # ``csrf_token`` so a config override does not break the lookup.
    selector = 'input[name$="csrf_token"]'
    for path in ("/", "/user/login"):
        page = get_ok(client, path)
        field = soup(page).select_one(selector)
        if field is not None:
            return field["value"]
    raise AssertionError("no CSRF field is rendered")


def api(client, action, data=None, method="POST"):
    headers = {"X-CSRFToken": csrf_token(client), "Accept": "application/json"}
    if method == "GET":
        response = client.get(
            f"{BASE}/api/3/action/{action}", params=data or {}, headers=headers
        )
    else:
        response = client.post(
            f"{BASE}/api/3/action/{action}", json=data or {}, headers=headers
        )
    try:
        document = response.json()
    except ValueError:
        document = None
    return response, document


def action(client, name, data=None, method="POST"):
    response, document = api(client, name, data, method)
    assert (
        response.status_code == 200
        and document is not None
        and document.get("success") is True
    ), (name, response.status_code, response.text[:800])
    return document["result"]


def login(username, password):
    client = session()
    response = submit(
        client,
        "/user/login",
        {"login", "password"},
        {"login": username, "password": password},
    )
    assert response.status_code == 200, response.status_code
    assert urlsplit(str(response.url)).path != "/user/login", (
        "login was rejected",
        response.url,
    )
    return client


def login_fails(username, password):
    client = session()
    response = submit(
        client,
        "/user/login",
        {"login", "password"},
        {"login": username, "password": password},
    )
    return response.status_code == 200 and urlsplit(
        str(response.url)
    ).path == "/user/login"


def database(sql, args=()):
    import psycopg2

    with psycopg2.connect(
        host="database",
        port=5432,
        dbname="website",
        user="website",
        password="website",
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute(sql, args)
            return cursor.fetchall()


def datastore(sql, args=(), user="website"):
    import psycopg2

    with psycopg2.connect(
        host="database",
        port=5432,
        dbname="website_datastore",
        user=user,
        password=user,
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute(sql, args)
            return cursor.fetchall()


def mail_messages(email):
    response = session().get(
        "http://mail.test/api/hacker/v1/mailboxes/"
        + email
        + "/messages?per_page=1024"
    )
    if response.status_code == 404:
        return []
    response.raise_for_status()
    return response.json().get("messages", [])


def mail_uids(email):
    return {str(message.get("uid")) for message in mail_messages(email)}


def new_mail(email, before, contains, timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for message in mail_messages(email):
            if str(message.get("uid")) in before:
                continue
            body = html.unescape(
                (message.get("text") or "") + "\n" + (message.get("html") or "")
            )
            if contains in body:
                return message, body
        time.sleep(0.5)
    raise AssertionError(
        f"no new {email} message containing {contains} reached the experiment Mailu"
    )


def reset_link(body):
    links = re.findall(r"http://website\.test/user/reset/[^\s<>\"')]+", body)
    assert links, body[:800]
    assert "https://website.test" not in body, "mail links must use the HTTP entry"
    return links[0].rstrip(".,;")


def accept_link(link, password):
    client = session()
    page = get_ok(client, link)
    assert "password1" in page.text, page.text[:800]
    response = submit(
        client,
        link,
        {"password1", "password2"},
        {"password1": password, "password2": password},
    )
    assert response.status_code == 200, (response.status_code, response.text[:800])
    return client


def user_row(email):
    rows = database('SELECT name, state, sysadmin FROM "user" WHERE email=%s', (email,))
    return rows[0] if rows else None


def group_id(name):
    rows = database('SELECT id FROM "group" WHERE name=%s', (name,))
    assert rows, name
    return rows[0][0]


def role_of(org_name, email):
    rows = database(
        'SELECT m.capacity FROM member m JOIN "user" u ON u.id = m.table_id '
        "WHERE m.group_id=%s AND m.table_name='user' AND m.state='active' "
        "AND u.email=%s",
        (group_id(org_name), email),
    )
    return rows[0][0] if rows else None


def create_org(client, name, title):
    response = submit(
        client,
        "/organization/new",
        {"title", "name"},
        {"title": title, "name": name, "description": "WCS CKAN acceptance"},
    )
    assert response.status_code == 200, (response.status_code, response.text[:800])
    assert urlsplit(str(response.url)).path.rstrip("/") == f"/organization/{name}", (
        response.url,
        response.text[:800],
    )
    return action(client, "organization_show", {"id": name}, "GET")


def create_dataset(client, name, title, org_id):
    response = submit(
        client,
        "/dataset/new",
        {"name", "title", "_ckan_phase"},
        {
            "name": name,
            "title": title,
            "notes": "WCS CKAN acceptance dataset",
            "_ckan_phase": "dataset_new_1",
            "owner_org": org_id,
            "private": "False",
            "save": "go-resource",
        },
        optional=True,
    )
    return response


def upload_resource(client, dataset, filename, content, format_, mimetype):
    response = submit(
        client,
        f"/dataset/{dataset}/resource/new",
        {"upload"},
        {
            "name": filename,
            "format": format_,
            "url": "",
            "url_type": "upload",
            "save": "go-dataset-complete",
        },
        files={"upload": (filename, content, mimetype)},
    )
    assert response.status_code == 200, (response.status_code, response.text[:1500])
    package = action(client, "package_show", {"id": dataset}, "GET")
    matches = [row for row in package["resources"] if row["name"] == filename]
    assert matches, [row["name"] for row in package["resources"]]
    return matches[-1]


def upload_oversize(client, dataset, megabytes=101):
    """Upload a sparse CSV above ``ckan.max_resource_size`` (100 MiB)."""
    path = Path("/workspace/tmp/wcs-oversize.csv")
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.stat().st_size != megabytes * 1024 * 1024:
        with path.open("wb") as stream:
            stream.write(b"region,year,value\n")
            stream.truncate(megabytes * 1024 * 1024)
    with path.open("rb") as stream:
        return submit(
            client,
            f"/dataset/{dataset}/resource/new",
            {"upload"},
            {
                "name": "oversize.csv",
                "format": "CSV",
                "url": "",
                "url_type": "upload",
                "save": "go-dataset-complete",
            },
            files={"upload": ("oversize.csv", stream, "text/csv")},
        )


def wait_datapusher(client, resource_id, timeout=180):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        response, document = api(
            client, "datapusher_status", {"resource_id": resource_id}
        )
        if (
            response.status_code == 200
            and document is not None
            and document.get("success") is True
        ):
            last = document["result"]
            if last.get("status") == "complete":
                return last
            if last.get("status") == "error":
                raise AssertionError(last)
        time.sleep(1)
    raise AssertionError(f"DataPusher did not complete: {last}")


def wait_datastore(client, resource_id, timeout=120):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        response, document = api(
            client, "datastore_search", {"resource_id": resource_id, "limit": 50}, "GET"
        )
        if (
            response.status_code == 200
            and document is not None
            and document.get("success") is True
        ):
            last = document["result"]
            if last.get("records"):
                return last
        time.sleep(1)
    raise AssertionError(f"DataStore did not return rows: {last}")


def download(client, resource):
    response = client.get(url(resource["url"]))
    assert response.status_code == 200, (resource["url"], response.status_code)
    return response.content


def network():
    addresses = {}
    for host in ("website.test", "mail.test", "serena.test", "database"):
        addresses[host] = socket.gethostbyname(host)
        assert addresses[host]
    assert database("SELECT current_database(), current_user") == [
        ("website", "website")
    ]
    assert datastore("SELECT current_database(), current_user") == [
        ("website_datastore", "website")
    ]
    assert datastore("SELECT 1", user="website_ro") == [(1,)]
    import psycopg2

    read_only = psycopg2.connect(
        host="database",
        port=5432,
        dbname="website_datastore",
        user="website_ro",
        password="website_ro",
    )
    read_only.autocommit = True
    try:
        with read_only.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM information_schema.tables")
            cursor.fetchone()
            try:
                cursor.execute("CREATE TABLE wcs_readonly_probe (id integer)")
            except psycopg2.Error:
                read_only_write_denied = True
            else:
                raise AssertionError("website_ro could create a table")
    finally:
        read_only.close()
    assert database('SELECT count(*) FROM "user" WHERE name=%s', (ADMIN_NAME,)) == [
        (1,)
    ]
    page = get_ok(session(), "/")
    assert not page.headers.get("Strict-Transport-Security")
    status = action(session(), "status_show", method="GET")
    assert status["site_url"] == BASE, status
    configured = status["extensions"]
    plugins = set(configured if isinstance(configured, list) else configured.split())
    assert {
        "image_view",
        "text_view",
        "datatables_view",
        "datastore",
        "datapusher",
    } <= plugins, status
    mail = session().get("http://mail.test/api/hacker/v1/health")
    mail.raise_for_status()
    save(
        "network",
        {
            "dns": addresses,
            "http_without_hsts": True,
            "site_url": status["site_url"],
            "plugins": sorted(plugins),
            "main_database": True,
            "datastore_database": True,
            "read_only_role_write_denied": read_only_write_denied,
            "mailu_api": mail.status_code,
        },
    )


def business():
    anonymous = session()
    register = get(anonymous, "/user/register")
    assert register.status_code == 403, register.status_code
    login_html = get_ok(anonymous, "/user/login").text
    assert "Create an Account" not in login_html
    assert "/user/register" not in login_html
    assert "gravatar.com" not in login_html
    assert "recaptcha" not in login_html.lower()

    assert login_fails(ADMIN_NAME, "wrong-password")
    admin = login(ADMIN_NAME, SEED_PASSWORD)

    org = create_org(admin, ORG_NAME, ORG_TITLE)
    org_id = org["id"]

    created = create_dataset(admin, MARKER, MARKER_TITLE, org_id)
    assert created.status_code == 200, (created.status_code, created.text[:1200])
    assert f"/dataset/{MARKER}" in urlsplit(str(created.url)).path, created.url

    csv_resource = upload_resource(
        admin, MARKER, "wcs-rows.csv", CSV_BYTES, "CSV", "text/csv"
    )
    pusher = wait_datapusher(admin, csv_resource["id"])
    rows = wait_datastore(admin, csv_resource["id"])
    assert any(
        MARKER in " ".join(str(value) for value in record.values())
        for record in rows["records"]
    ), rows
    assert download(admin, csv_resource) == CSV_BYTES

    png_resource = upload_resource(
        admin, MARKER, "wcs-marker.png", PNG_BYTES, "PNG", "image/png"
    )
    assert download(admin, png_resource) == PNG_BYTES

    edit = submit(
        admin,
        f"/organization/edit/{ORG_NAME}",
        {"image_upload"},
        {
            "title": ORG_TITLE,
            "name": ORG_NAME,
            "description": "WCS CKAN acceptance",
            "image_url": "",
        },
        files={"image_upload": ("wcs-org.png", PNG_BYTES, "image/png")},
    )
    assert edit.status_code == 200, (edit.status_code, edit.text[:800])
    org_document = action(admin, "organization_show", {"id": ORG_NAME}, "GET")
    image_url = org_document["image_display_url"]
    assert image_url.startswith(BASE + "/uploads/group/"), image_url
    assert download(admin, {"url": image_url}) == PNG_BYTES

    found = action(admin, "package_search", {"q": MARKER, "rows": 10}, "GET")
    assert found["count"] >= 1, found
    assert MARKER_TITLE in get_ok(admin, "/dataset/?q=" + MARKER).text
    get_ok(admin, "/ckan-admin/")
    dataset_edit = get_ok(admin, f"/dataset/edit/{MARKER}").text
    assert "Collaborators" not in dataset_edit
    assert "gravatar.com" not in dataset_edit

    # An oversized resource must fail validation, never a server error.
    oversize_dataset = "wcs-ckan-oversize-probe"
    create_dataset(admin, oversize_dataset, "WCS CKAN oversize probe", org_id)
    oversize = upload_oversize(admin, oversize_dataset)
    assert oversize.status_code < 500, (
        oversize.status_code,
        oversize.text[:800],
    )
    assert "File upload too large" in oversize.text or oversize.status_code == 413, (
        oversize.status_code,
        oversize.text[:800],
    )
    probe = action(admin, "package_show", {"id": oversize_dataset}, "GET")
    assert not [row for row in probe["resources"] if row["name"] == "oversize.csv"], (
        "an oversized upload must not create a resource"
    )

    for missing in (
        "/user/register",
        "/stats",
        "/harvest",
        f"/dataset/collaborators/{MARKER}",
        f"/user/{ADMIN_NAME}/activity",
    ):
        response = get(anonymous, missing)
        assert response.status_code in (403, 404), (missing, response.status_code)
    assert get_ok(anonymous, "/testing/primer").status_code == 200
    assert "/testing/primer" not in dataset_edit

    # Password reset: only a newly delivered message counts.
    before = mail_uids(ADMIN_EMAIL)
    request_reset = submit(
        session(), "/user/reset", {"user"}, {"user": ADMIN_EMAIL}
    )
    assert request_reset.status_code == 200
    reset_message, reset_body = new_mail(ADMIN_EMAIL, before, "/user/reset/")
    assert ADMIN_EMAIL in json.dumps(reset_message.get("to"))
    assert "reset your password" in (reset_message.get("subject") or "").lower()
    accept_link(reset_link(reset_body), CHANGED_PASSWORD)
    assert login_fails(ADMIN_NAME, SEED_PASSWORD)
    admin = login(ADMIN_NAME, CHANGED_PASSWORD)

    # Invite the ordinary account through the native organization member form.
    before = mail_uids(MEMBER_EMAIL)
    invitation = submit(
        admin,
        f"/organization/member_new/{ORG_NAME}",
        {"username", "role", "email"},
        {"username": "", "email": MEMBER_EMAIL, "role": "editor"},
    )
    assert invitation.status_code == 200, (
        invitation.status_code,
        invitation.text[:1200],
    )
    assert urlsplit(str(invitation.url)).path.endswith(f"/organization/manage_members/{ORG_NAME}")
    pending = user_row(MEMBER_EMAIL)
    assert pending is not None and pending[1] == "pending", pending
    invite_message, invite_body = new_mail(MEMBER_EMAIL, before, "/user/reset/")
    assert "invite" in (invite_message.get("subject") or "").lower()
    accept_link(reset_link(invite_body), MEMBER_PASSWORD)
    member_state = user_row(MEMBER_EMAIL)
    assert member_state is not None and member_state[1] == "active", member_state
    member_name = member_state[0]
    assert role_of(ORG_NAME, MEMBER_EMAIL) == "editor"
    member = login(MEMBER_EMAIL, MEMBER_PASSWORD)

    # Editor can create a dataset in the organization.
    editor_created = create_dataset(member, MARKER2, MARKER2_TITLE, org_id)
    assert editor_created.status_code == 200, (
        editor_created.status_code,
        editor_created.text[:1200],
    )
    # Downgrade to member: cannot create or edit organization datasets.
    action(
        admin,
        "organization_member_create",
        {"id": org_id, "username": member_name, "role": "member"},
        "POST",
    )
    assert role_of(ORG_NAME, MEMBER_EMAIL) == "member"
    # The dataset form itself is already refused: CreateView.get checks
    # package_create before rendering, so the browser entry point and the POST
    # are both denied for a plain member.
    blocked = get(member, "/dataset/new")
    assert blocked.status_code == 403, (blocked.status_code, blocked.text[:600])
    blocked_api, blocked_document = api(
        member,
        "package_create",
        {"name": "wcs-ckan-blocked-api", "title": "blocked", "owner_org": org_id},
    )
    assert blocked_api.status_code == 403, blocked_api.text[:600]
    assert (blocked_document or {}).get("success") is False
    blocked_edit = get(member, f"/dataset/edit/{MARKER}")
    assert blocked_edit.status_code == 403, blocked_edit.status_code
    # An ordinary account still creates its own organization and dataset.
    own_org = create_org(member, ORG2_NAME, ORG2_TITLE)
    personal = create_dataset(
        member, "wcs-ckan-personal", "WCS CKAN personal dataset", own_org["id"]
    )
    assert personal.status_code == 200, (personal.status_code, personal.text[:1200])
    assert get(member, "/ckan-admin/").status_code == 403

    # An organization admin that is not a sysadmin has no e-mail invitation
    # box in the UI, but the native user_invite action still works.
    action(
        admin,
        "organization_member_create",
        {"id": org_id, "username": member_name, "role": "admin"},
        "POST",
    )
    member_new = get_ok(member, f"/organization/member_new/{ORG_NAME}")
    assert not soup(member_new).select('input[name="email"]'), (
        "the invite e-mail box must stay hidden for non-sysadmin org admins"
    )
    before = mail_uids(MEMBER2_EMAIL)
    invited = action(
        member,
        "user_invite",
        {"email": MEMBER2_EMAIL, "group_id": org_id, "role": "member"},
        "POST",
    )
    assert invited["state"] == "pending", invited
    message2, body2 = new_mail(MEMBER2_EMAIL, before, "/user/reset/")
    assert "invite" in (message2.get("subject") or "").lower()
    accept_link(reset_link(body2), MEMBER2_PASSWORD)
    member2_state = user_row(MEMBER2_EMAIL)
    assert member2_state is not None and member2_state[1] == "active", member2_state
    assert role_of(ORG_NAME, MEMBER2_EMAIL) == "member"
    assert login(MEMBER2_EMAIL, MEMBER2_PASSWORD)
    action(
        admin,
        "organization_member_create",
        {"id": org_id, "username": member_name, "role": "editor"},
        "POST",
    )

    browser("/user/login")
    browser_dom = (RESULTS / "browser.html").read_text()
    assert "Create an Account" not in browser_dom
    assert "gravatar.com" not in browser_dom

    save(
        "business",
        {
            "admin_login": True,
            "password_reset_mail": True,
            "organization": ORG_NAME,
            "dataset": MARKER,
            "dataset_editor": MARKER2,
            "csv_resource": csv_resource["id"],
            "png_resource": png_resource["id"],
            "datapusher_status": pusher["status"],
            "datastore_rows": rows["total"],
            "search_hits": found["count"],
            "organization_image": image_url,
            "invitations": [MEMBER_EMAIL, MEMBER2_EMAIL],
            "roles_checked": ["admin", "editor", "member"],
            "self_registration": "closed",
            "gravatar": "disabled",
            "recaptcha": "not configured",
        },
    )


def persistent():
    admin = login(ADMIN_NAME, CHANGED_PASSWORD)
    assert login_fails(ADMIN_NAME, SEED_PASSWORD)
    found = action(admin, "package_search", {"q": MARKER, "rows": 5}, "GET")
    assert found["count"] >= 1, found
    package = action(admin, "package_show", {"id": MARKER}, "GET")
    resources = {row["name"]: row for row in package["resources"]}
    assert download(admin, resources["wcs-rows.csv"]) == CSV_BYTES
    assert download(admin, resources["wcs-marker.png"]) == PNG_BYTES
    rows = action(
        admin,
        "datastore_search",
        {"resource_id": resources["wcs-rows.csv"]["id"], "limit": 5},
        "GET",
    )
    assert rows["total"] >= 2, rows
    assert user_row(MEMBER_EMAIL)[1] == "active"
    assert login(MEMBER_EMAIL, MEMBER_PASSWORD)
    assert role_of(ORG_NAME, MEMBER_EMAIL) == "editor"
    assert role_of(ORG_NAME, MEMBER2_EMAIL) == "member"
    assert database('SELECT count(*) FROM "group" WHERE name=%s', (ORG2_NAME,)) == [(1,)]
    assert mail_messages(ADMIN_EMAIL), "Mailu history must survive website stop/up"
    save(
        "persistent",
        {
            "marker_dataset": True,
            "uploads": True,
            "datastore_rows": rows["total"],
            "changed_password_survived": True,
            "roles_survived": True,
            "mailu_history": True,
        },
    )


def fresh():
    admin = login(ADMIN_NAME, SEED_PASSWORD)
    assert login_fails(ADMIN_NAME, CHANGED_PASSWORD)
    assert user_row(ADMIN_EMAIL) is not None and user_row(ADMIN_EMAIL)[2] is True
    assert action(admin, "package_search", {"q": MARKER, "rows": 5}, "GET")["count"] == 0
    assert action(admin, "package_search", {"q": MARKER2, "rows": 5}, "GET")["count"] == 0
    assert database(
        'SELECT count(*) FROM "user" WHERE email IN (%s, %s)',
        (MEMBER_EMAIL, MEMBER2_EMAIL),
    ) == [(0,)]
    for table in ('"group"', "package"):
        assert database(
            f"SELECT count(*) FROM {table} WHERE name LIKE %s", ("wcs-ckan-%",)
        ) == [(0,)], table
    assert datastore(
        "SELECT tablename FROM pg_tables WHERE schemaname='public'"
    ) == []
    assert datastore("SELECT 1", user="website_ro") == [(1,)]
    mail = session().get("http://mail.test/api/hacker/v1/health")
    mail.raise_for_status()
    save(
        "fresh",
        {
            "seed_admin_restored": True,
            "marker_removed": True,
            "member_accounts_removed": True,
            "datastore_reset": True,
            "mail_project_preserved": True,
        },
    )


def serena():
    from website_checks import serena as shared_serena

    asyncio.run(shared_serena())
    probe = json.loads(Path("/workspace/probe.json").read_text())
    source = Path("/source") / probe["relative_path"]
    assert source.is_file(), probe
    assert "class User" in source.read_text()
    template = Path("/source/ckan/templates/user/login.html")
    assert template.is_file() and "Create an Account" in template.read_text()
    save(
        "serena-extra",
        {
            "symbol": probe["symbol"],
            "relative_path": probe["relative_path"],
            "ground_source_exact": True,
            "template_readable": True,
        },
    )


def apply_rules(endpoints, rules):
    current = [
        {"path": row["path"], "methods": list(row["methods"])}
        for row in endpoints
    ]
    for rule in rules:
        for entry in current:
            if not fnmatch.fnmatchcase(entry["path"], rule["path"]):
                continue
            removed = {method.upper() for method in rule["methods"]}
            entry["methods"] = [
                method for method in entry["methods"] if method.upper() not in removed
            ]
    return [entry for entry in current if entry["methods"]]


def export():
    schema = json.loads((EXPORTS / "schema.json").read_text())
    endpoints = json.loads((EXPORTS / "endpoints.json").read_text())["endpoints"]
    raw = json.loads((EXPORTS / "endpoints.raw.json").read_text())["endpoints"]
    report = json.loads((EXPORTS / "endpoint-exclusions-report.json").read_text())
    rules = json.loads((EXPORTS / "endpoint-exclusions.json").read_text())

    assert schema["version"] == 1 and schema["website"] == "ckan"
    assert schema["database"]["engine"] == "postgresql"
    assert schema["database"]["name"] == "website"
    tables = {table["name"]: table for table in schema["tables"]}
    assert tables and "_table_metadata" not in tables
    exported_columns = {
        (table["name"], column["name"])
        for table in schema["tables"]
        for column in table["columns"]
    }
    live_columns = {
        row
        for row in database(
            "SELECT c.table_name, c.column_name "
            "FROM information_schema.columns c "
            "JOIN pg_tables t ON t.schemaname = c.table_schema "
            "AND t.tablename = c.table_name "
            "WHERE c.table_schema='public'"
        )
        if row[0] in tables
    }
    assert exported_columns == live_columns, sorted(
        exported_columns.symmetric_difference(live_columns)
    )[:20]
    for name, table in tables.items():
        primary_key = [
            row[0]
            for row in database(
                """
                SELECT attribute.attname
                FROM pg_constraint constraint_data
                JOIN LATERAL unnest(constraint_data.conkey)
                  WITH ORDINALITY AS key_column(attnum, ordinal) ON true
                JOIN pg_attribute attribute
                  ON attribute.attrelid = constraint_data.conrelid
                 AND attribute.attnum = key_column.attnum
                WHERE constraint_data.conrelid = %s::regclass
                  AND constraint_data.contype = 'p'
                ORDER BY key_column.ordinal
                """,
                (f'public."{name}"',),
            )
        ]
        assert table["primary_key"] == primary_key, (name, table["primary_key"], primary_key)
        if table["indexes"]:
            live_indexes = {
                row[0]
                for row in database(
                    "SELECT indexname FROM pg_indexes WHERE schemaname='public' "
                    "AND tablename=%s",
                    (name,),
                )
            }
            assert {row["name"] for row in table["indexes"]} <= live_indexes, name
    assert any(
        foreign_key["references_table"] == "package"
        for foreign_key in tables["resource"]["foreign_keys"]
    )
    assert any(
        row[0].endswith("package")
        for row in database(
            "SELECT confrelid::regclass::text FROM pg_constraint "
            "WHERE conrelid='public.resource'::regclass AND contype='f'"
        )
    )

    expected = apply_rules(raw, rules)
    expected_pairs = {
        (entry["path"], tuple(sorted(entry["methods"]))) for entry in expected
    }
    actual_pairs = {
        (entry["path"], tuple(sorted(entry["methods"]))) for entry in endpoints
    }
    assert expected_pairs == actual_pairs, (
        sorted(expected_pairs - actual_pairs)[:10],
        sorted(actual_pairs - expected_pairs)[:10],
    )
    assert len(report["rules"]) == len(rules)
    for rule, result in zip(rules, report["rules"]):
        assert result["matched_endpoints"] >= 1 and result["removed_methods"] >= 1, rule
    assert report["raw_endpoints"] == len(raw)
    assert report["filtered_endpoints"] == len(endpoints)

    pairs = {(entry["path"], method) for entry in endpoints for method in entry["methods"]}
    for method, path in (
        ("GET", "/"),
        ("GET", "/dataset/"),
        ("GET", "/organization/"),
        ("POST", "/user/login"),
        ("GET", "/ckan-admin/"),
        ("GET", "/dataset/:id"),
        ("GET", "/dataset/:id/resource/:resource_id/download"),
        # Uploaded files are addressed with the munged file name, so both the
        # filename-less and filename variants must survive filtering.
        ("GET", "/dataset/:id/resource/:resource_id/download/:filename"),
        ("GET", "/api/3/action/status_show"),
        ("POST", "/api/3/action/status_show"),
        ("GET", "/api/3/action/package_search"),
        ("POST", "/api/3/action/package_create"),
        ("GET", "/api/3/action/datastore_search"),
        ("POST", "/api/3/action/datapusher_status"),
    ):
        assert (path, method) in pairs, (method, path)
    for method, path in (
        ("POST", "/api/3/action/package_create"),
        ("POST", "/api/3/action/datapusher_status"),
    ):
        assert method in dict(
            (entry["path"], entry["methods"]) for entry in endpoints
        )[path], (method, path)
    raw_paths = {entry["path"] for entry in raw}
    filtered_paths = {entry["path"] for entry in endpoints}
    for dispatcher in (
        "/api/action/:logic_function",
        "/api/:ver/action/:logic_function",
    ):
        assert dispatcher in raw_paths, dispatcher
        assert dispatcher not in filtered_paths, dispatcher
    # Every configured rule must be a real, matched exclusion.  The static
    # catch-all, webassets, the primer page, locale aliases, the Action API
    # dispatchers and the collaborator actions are the concrete native rules.
    # The i18n/snippet helpers and /util/redirect stay in the inventory: they
    # are active front-end dependencies rather than dead routes.
    for excluded in (
        "/:filename",
        "/webassets/:path",
        "/testing/primer",
        "/no/",
        "/no/:path",
        "/zh_CN/",
        "/zh_CN/:path",
        "/zh_TW/",
        "/zh_TW/:path",
        "/api/3/action/package_collaborator_create",
        "/api/3/action/package_collaborator_delete",
        "/api/3/action/package_collaborator_list",
        "/api/3/action/package_collaborator_list_for_user",
    ):
        assert excluded in raw_paths, excluded
        assert excluded not in filtered_paths, excluded
    # A route that is not excluded keeps its original methods.
    assert "/util/redirect" in filtered_paths
    # SQL search is disabled by configuration, so the action is never
    # registered and must not appear in the inventory either.
    assert "/api/3/action/datastore_search_sql" not in raw_paths
    assert "/api/i18n/:lang" in filtered_paths
    assert "/api/util/snippet/:snippet_path" in filtered_paths
    assert "/api/util/dataset/autocomplete" in filtered_paths
    assert "/api/:ver/util/dataset/autocomplete" in filtered_paths
    save(
        "export",
        {
            "tables_matching_live_catalog": len(tables),
            "endpoints": len(endpoints),
            "raw_endpoints": len(raw),
            "exclusion_rules_matched": len(report["rules"]),
            "dispatchers_expanded": True,
        },
    )


CHROME_QUIET_FLAGS = [
    # Keep the net log limited to page traffic: Chrome's own component
    # updates, variations, autofill server calls and safe-browsing updates
    # would otherwise contact Google hosts even for a local page.
    "--disable-background-networking",
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-breakpad",
    "--disable-client-side-phishing-detection",
    "--disable-component-extensions-with-background-pages",
    "--disable-component-update",
    "--disable-default-apps",
    "--disable-domain-reliability",
    "--disable-extensions",
    "--disable-hang-monitor",
    "--disable-ipc-flooding-protection",
    "--disable-popup-blocking",
    "--disable-prompt-on-repost",
    "--disable-renderer-backgrounding",
    "--disable-sync",
    "--disable-features=Translate,BackForwardCache,AcceptCHFrame,MediaRouter,"
    "OptimizationHints,AutofillServerCommunication,InterestFeedContentSuggestions,"
    "CalculateNativeWinOcclusion,AccountConsistency,NetworkTimeServiceQuerying,"
    "PrivacySandboxSettings4,ChromeWhatsNewUI",
    "--metrics-recording-only",
    "--no-default-browser-check",
    "--no-first-run",
    "--no-pings",
    "--password-store=basic",
    "--use-mock-keychain",
    "--safebrowsing-disable-auto-update",
]


def chrome_proxy_flags():
    # Ground may run behind the experiment proxy; website.test must never be
    # sent through it, so use the same bypass rules as the shared helper.
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
    if not proxy:
        return ["--no-proxy-server"]
    return [
        "--proxy-server=" + proxy,
        "--proxy-bypass-list="
        + os.environ.get("NO_PROXY", "").replace(",", ";"),
    ]


def chrome_with_network(path, name, client=None):
    """Load a page in real Chrome; return DOM, net-log path and page requests.

    The host assertion uses the page target's DevTools ``Network`` events
    rather than the raw net log: the net log also records Chrome's own
    component-update and variations traffic, which the page under test does
    not cause. Passing ``client`` injects its cookies before navigation, which
    is how a signed-in page is captured.
    """
    from websockets.sync.client import connect

    results = RESULTS
    results.mkdir(parents=True, exist_ok=True)
    netlog = results / f"netlog-{name}.json"
    screenshot = results / f"{name}.png"
    profile = Path(f"/tmp/wcs-ckan-chrome-{name}")
    shutil.rmtree(profile, ignore_errors=True)
    flags = [
        "google-chrome",
        "--headless=new",
        "--no-sandbox",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        *CHROME_QUIET_FLAGS,
        "--remote-debugging-port=0",
        f"--user-data-dir={profile}",
        f"--log-net-log={netlog}",
        "--net-log-capture-mode=Default",
        *chrome_proxy_flags(),
        "about:blank",
    ]
    process = subprocess.Popen(
        flags, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    port_file = profile / "DevToolsActivePort"
    deadline = time.time() + 30
    while time.time() < deadline and not port_file.exists():
        time.sleep(0.2)
    assert port_file.exists(), "chrome did not open a debugging port"
    port = int(port_file.read_text().splitlines()[0])
    listing = json.loads(
        urllib.request.build_opener(urllib.request.ProxyHandler({}))
        .open(f"http://127.0.0.1:{port}/json/list", timeout=30)
        .read()
    )
    target = next(
        (
            entry
            for entry in listing
            if entry.get("type") == "page" and entry.get("webSocketDebuggerUrl")
        ),
        None,
    )
    assert target is not None, listing
    requests: list[str] = []
    dom = ""
    try:
        with connect(
            target["webSocketDebuggerUrl"], max_size=None, open_timeout=30
        ) as connection:
            counter = 0

            def note(message):
                if message.get("method") == "Network.requestWillBeSent":
                    requests.append(message["params"]["request"]["url"])

            def call(method, **params):
                nonlocal counter
                counter += 1
                ident = counter
                connection.send(
                    json.dumps({"id": ident, "method": method, "params": params})
                )
                while True:
                    message = json.loads(connection.recv(timeout=30))
                    note(message)
                    if message.get("id") == ident:
                        assert "error" not in message, message
                        return message.get("result", {})

            call("Network.enable")
            call("Page.enable")
            if client is not None:
                cookies = {
                    cookie.name: cookie.value for cookie in client.cookies.jar
                }
                assert cookies, "the signed-in session has no cookies"
                for cookie_name, value in cookies.items():
                    call(
                        "Network.setCookie",
                        name=cookie_name,
                        value=value,
                        url=BASE + "/",
                        path="/",
                        httpOnly=True,
                    )
            call("Page.navigate", url=BASE + path)
            loaded = False
            deadline = time.time() + 60
            while time.time() < deadline and not loaded:
                message = json.loads(connection.recv(timeout=30))
                note(message)
                if message.get("method") == "Page.loadEventFired":
                    loaded = True
            assert loaded, "page did not finish loading"
            time.sleep(2)
            dom = call(
                "Runtime.evaluate",
                expression="document.documentElement.outerHTML",
                returnByValue=True,
            )["result"]["value"]
            shot = call("Page.captureScreenshot", format="png")["data"]
            screenshot.write_bytes(base64.b64decode(shot))
            try:
                call("Browser.close")
            except Exception:
                process.terminate()
    finally:
        if process.poll() is None:
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=30)
        stdout, stderr = process.communicate()
    (results / f"chrome-{name}.log").write_text((stdout or "") + (stderr or ""))
    (results / f"{name}.html").write_text(dom)
    assert "<body" in dom, dom[:2000]
    assert screenshot.read_bytes().startswith(b"\x89PNG")
    return dom, netlog, requests


LOCAL_SCHEMES = {
    "data",
    "chrome",
    "chrome-extension",
    "chrome-untrusted",
    "about",
    "blob",
    "devtools",
    "file",
}


def requested_hosts(urls):
    """Hosts the browser actually contacted, ignoring local-only schemes."""
    hosts = set()
    for raw in urls:
        parts = urlsplit(raw)
        if parts.scheme.lower() in LOCAL_SCHEMES:
            continue
        if parts.hostname:
            hosts.add(parts.hostname)
    return hosts


def assert_site_only(urls, label):
    """Every network request must stay on the experiment entry point."""
    expected = urlsplit(BASE).hostname
    hosts = requested_hosts(urls)
    assert hosts <= {expected}, (label, sorted(hosts - {expected}))
    return hosts


def excluded():
    anonymous = session()
    for path in (
        "/dataset/collaborators/wcs-any",
        f"/dataset/collaborators/{MARKER}",
        "/user/activity",
        "/dataset/activity",
        "/harvest",
    ):
        response = get(anonymous, path)
        assert response.status_code == 404, (path, response.status_code)
    # The development preview page is reachable upstream but nothing links it.
    assert get_ok(anonymous, "/testing/primer").status_code == 200
    # /util/redirect is not an unused helper: it is the POST target of the
    # language selector in snippets/language_selector.html, rendered on every
    # page. It therefore stays in the exported inventory (it is not excluded).
    for path in ("/", "/dataset/", "/organization/", "/user/login", "/about"):
        body = get_ok(anonymous, path).text
        assert "/testing/primer" not in body, path
        assert "gravatar.com" not in body, path
        assert 'action="/util/redirect"' in body, path
    redirected = anonymous.post(
        url("/util/redirect"), data={"url": "/dataset/"}
    )
    assert redirected.status_code == 200
    assert urlsplit(str(redirected.url)).path.rstrip("/") == "/dataset", (
        redirected.url
    )

    admin = login(ADMIN_NAME, CHANGED_PASSWORD)
    edit = get_ok(admin, f"/dataset/edit/{MARKER}").text
    assert "Collaborators" not in edit
    assert "/testing/primer" not in edit

    browser_hosts = set()
    for path, name in (("/dataset/", "excluded-dataset-list"), ("/user/login", "excluded-login")):
        dom, netlog, urls = chrome_with_network(path, name)
        assert not [url for url in urls if "gravatar.com" in url], urls[:20]
        for forbidden in ("/testing/primer", "/collaborators/"):
            assert not [url for url in urls if forbidden in url], (path, forbidden)
        assert "Create an Account" not in dom
        browser_hosts |= assert_site_only(urls, name)

    # A signed-in page must also stay on the experiment host. Chrome is given
    # the real session cookies through the DevTools protocol; the logout entry
    # in the rendered header proves the session was applied.
    profile_dom, profile_netlog, profile_urls = chrome_with_network(
        f"/user/{ADMIN_NAME}", "excluded-profile", admin
    )
    assert "Log out" in profile_dom, profile_dom[:800]
    assert not [url for url in profile_urls if "gravatar.com" in url], (
        profile_urls[:20],
    )
    browser_hosts |= assert_site_only(profile_urls, "excluded-profile")
    save(
        "excluded",
        {
            "collaborator_routes_404": True,
            "activity_and_harvest_404": True,
            "preview_not_linked": True,
            "language_selector_present": True,
            "collaborators_tab_absent": True,
            "gravatar_requests": 0,
            "browser_hosts": sorted(browser_hosts),
            "signed_in_page": f"/user/{ADMIN_NAME}",
            "screenshots": ["excluded-dataset-list.png", "excluded-login.png"],
            "net_logs": ["netlog-excluded-dataset-list.json", "netlog-excluded-login.json"],
        },
    )


def isolation():
    """Second instance of the same assembled: same domain, same seed account."""
    admin = login(ADMIN_NAME, SEED_PASSWORD)
    assert action(admin, "package_search", {"q": MARKER, "rows": 5}, "GET")["count"] == 0
    users = action(admin, "user_list", method="GET")
    assert not {MEMBER_EMAIL, MEMBER2_EMAIL} & {row["email"] for row in users}, users
    names = {row["name"] for row in users}
    org = create_org(admin, ORG_NAME, ORG_TITLE)
    created = create_dataset(admin, MARKER, MARKER_TITLE, org["id"])
    assert created.status_code == 200, (created.status_code, created.text[:800])
    resource = upload_resource(admin, MARKER, "wcs-rows.csv", CSV_BYTES, "CSV", "text/csv")
    wait_datapusher(admin, resource["id"])
    rows = wait_datastore(admin, resource["id"])
    save(
        "isolation",
        {
            "dataset_id": action(admin, "package_show", {"id": MARKER}, "GET")["id"],
            "organization_id": org["id"],
            "user_id": action(admin, "user_show", {"id": ADMIN_NAME}, "GET")["id"],
            "resource_id": resource["id"],
            "datastore_rows": rows["total"],
            "peer_users_visible": sorted(names),
        },
    )


def isolated():
    """First instance after the peer created identically named data."""
    peer = json.loads(Path("/workspace/peer.json").read_text())
    admin = login(ADMIN_NAME, CHANGED_PASSWORD)
    own = action(admin, "package_show", {"id": MARKER}, "GET")
    assert own["id"] != peer["dataset_id"], "datasets must not be shared"
    assert action(admin, "organization_show", {"id": ORG_NAME}, "GET")["id"] != peer["organization_id"]
    assert action(admin, "user_show", {"id": ADMIN_NAME}, "GET")["id"] != peer["user_id"]
    foreign, document = api(
        admin, "datastore_search", {"resource_id": peer["resource_id"]}, "GET"
    )
    assert foreign.status_code == 404, foreign.status_code
    rows = action(
        admin, "datastore_search", {"resource_id": own["resources"][0]["id"], "limit": 5}, "GET"
    )
    assert rows["total"] == 2, rows
    save("isolated", {"peer_ids_differ": True, "peer_datastore_404": True})


if __name__ == "__main__":
    RESULTS.mkdir(parents=True, exist_ok=True)
    mode = sys.argv[1]
    assert mode in {
        "network",
        "business",
        "persistent",
        "fresh",
        "serena",
        "export",
        "excluded",
        "isolation",
        "isolated",
    }, mode
    if mode == "serena":
        serena()
    else:
        globals()[mode]()
