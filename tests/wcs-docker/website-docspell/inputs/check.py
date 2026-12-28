"""Container-side acceptance checks for the Docspell adaptation.

Modes map to the shared verification contract:

network            DNS, HTTP entry, PostgreSQL 16, SPA and version endpoint
business           zero seed, native registration/login, members, CRUD, async
                   joex processing, PostgreSQL FTS, shares and SMTP setup
persistent         stop/up keeps accounts, marker item, mail settings and share
fresh              website-only down -v returns to the zero-seed schema; mail
                   and analysis projects are unchanged
isolation-seed     fresh second instance has an empty database
isolation          second instance can reuse the same account values but cannot
                   see the first instance's marker
mail               only mail delivered after the business trigger is accepted
websocket          cookie/token WebSocket receives a real server-side job event
exclusions         excluded APIs answer their real status (404, except the
                   unprotected addonrunconfig CRUD which stays 200)
schema             exported schema.json matches the live PostgreSQL catalogs
serena             every probe language returns real find_symbol bodies that
                   also exist in the read-only /source mount
"""

import argparse
import asyncio
import json
import re
import socket
import time
from pathlib import Path

import httpx

from website_checks import BASE, database

RESULTS = Path("/workspace/results")
COLLECTIVE = "wcsdocspell"
LOGIN = "owner"
PASSWORD = "wcs-docspell-example-password"
ACCOUNT = f"{COLLECTIVE}/{LOGIN}"
MEMBER_LOGIN = "member"
MEMBER_PASSWORD = "wcs-docspell-member-password"
MEMBER_NEW_PASSWORD = "wcs-docspell-member-password-changed"
OTHER_COLLECTIVE = "wcsdocspellother"
OTHER_LOGIN = "owner"
OTHER_PASSWORD = "wcs-docspell-other-password"
MARKER = "wcsdocspellmarker"
TAG = "wcs-docspell-tag"
MEMBER_TAG = "wcs-docspell-member-tag"
FOLDER = "wcs-docspell-folder"
PERSON = "WCS Docspell Person"
FIELD = "wcsdocspellfield"
BOOKMARK = "wcs-docspell-bookmark"
SMTP_NAME = "mailtest"
MAIL = "owner@mail.test"
SHARE_NAME = "wcs-docspell-share"
ISO_TAG = "wcsdocspellisolationtag"
UI_TAG = "wcs-docspell-ui-tag"
STATE = RESULTS / "business.json"


def record(name, payload):
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{name}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    )
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def state():
    return json.loads(STATE.read_text())


def client(token=None, share=None, follow=True, timeout=180):
    http = httpx.Client(
        base_url=BASE,
        trust_env=False,
        follow_redirects=follow,
        timeout=timeout,
        # The restserver closes idle keep-alive sockets; reusing one can raise
        # RemoteProtocolError mid-sequence (observed in the exclusions check).
        # A fresh connection per request avoids that transport race.
        limits=httpx.Limits(max_keepalive_connections=0),
    )
    if token:
        http.headers["X-Docspell-Auth"] = token
    if share:
        http.headers["Docspell-Share-Auth"] = share
    return http


def call(http, method, path, expected=(200,), **kwargs):
    response = http.request(method, path, **kwargs)
    assert response.status_code in expected, (
        method,
        path,
        response.status_code,
        response.text[:2000],
    )
    return response


def json_call(http, method, path, expected=(200,), **kwargs):
    return call(http, method, path, expected, **kwargs).json()


def basic(result, label):
    assert result.get("success") is True, (label, result)
    return result


def wait_until(function, label, timeout=120, interval=0.5):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            value = function()
            if value:
                return value
        except AssertionError as error:
            last = error
        time.sleep(interval)
    raise AssertionError(f"timeout waiting for {label}: {last}")


def register(collective, user, password):
    http = client()
    result = json_call(
        http,
        "POST",
        "/api/v1/open/signup/register",
        json={
            "collectiveName": collective,
            "login": user,
            "password": password,
        },
    )
    basic(result, f"register {collective}/{user}")
    return result


def login_result(collective, user, password, remember=False):
    http = client()
    result = json_call(
        http,
        "POST",
        "/api/v1/open/auth/login",
        json={
            "account": f"{collective}/{user}",
            "password": password,
            "rememberMe": remember,
        },
    )
    assert result["success"] is True, result
    assert result["collective"] == collective, result
    assert result["user"] == user, result
    assert result["token"], result
    assert result["validMs"] > 0, result
    return result


class AuthClient:
    """Authenticated client that renews the 5-minute session token.

    Docspell's default session lifetime is five minutes; the asynchronous joex
    assertions legitimately run longer, so renew before the deadline instead
    of treating an expired session as a permission failure.
    """

    def __init__(self, result):
        self.http = client(result["token"])
        self.token = result["token"]
        self._schedule(result["validMs"])

    def _schedule(self, valid_ms):
        self.refresh_at = time.time() + max(20, valid_ms / 1000 - 60)

    def refresh(self):
        response = self.http.post("/api/v1/sec/auth/session")
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["success"] is True, payload
        self.token = payload["token"]
        self.http.headers["X-Docspell-Auth"] = self.token
        self._schedule(payload["validMs"])

    def request(self, method, path, **kwargs):
        if time.time() >= self.refresh_at:
            self.refresh()
        response = self.http.request(method, path, **kwargs)
        if response.status_code == 403:
            self.refresh()
            response = self.http.request(method, path, **kwargs)
        return response

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, path, **kwargs):
        return self.request("POST", path, **kwargs)


def auth_client(collective, user, password, remember=False):
    return AuthClient(login_result(collective, user, password, remember))


def login(collective, user, password, remember=False):
    return login_result(collective, user, password, remember)["token"]


def counts():
    return database("select (select count(*) from collective),(select count(*) from user_)")[0]


def fts_ready():
    return database(
        "select (to_regclass('public.ftspsql_search') is not null "
        "and to_regclass('public.flyway_fts_history') is not null)"
    )[0][0]


def wait_fts(timeout=300):
    wait_until(fts_ready, "PostgreSQL FTS schema", timeout)


def mail_messages():
    http = httpx.Client(trust_env=False, timeout=30)
    response = http.get(
        f"http://mail.test/api/hacker/v1/mailboxes/{MAIL}/messages",
        params={"per_page": 1024},
    )
    if response.status_code == 404:
        return {"total": 0, "messages": []}
    assert response.status_code == 200, (response.status_code, response.text)
    return response.json()


def search_ids(http, query=f"content:{MARKER}"):
    document = json_call(
        http,
        "GET",
        "/api/v1/sec/item/search",
        params={"q": query, "withDetails": "true", "limit": 50},
    )
    return [
        item["id"]
        for group in document.get("groups", [])
        for item in group.get("items", [])
    ]


def upload(http, filename, content, *, tag=None, folder=None):
    meta = {
        "multiple": False,
        "direction": "incoming",
        "language": "eng",
    }
    if tag:
        meta["tags"] = {"items": [tag]}
    if folder:
        meta["folder"] = folder
    return json_call(
        http,
        "POST",
        "/api/v1/sec/upload/item",
        files=[
            ("meta", ("meta.json", json.dumps(meta), "application/json")),
            ("file", (filename, content, "text/plain")),
        ],
    )


# --------------------------------------------------------------------------
# network


def network():
    for host in ("website.test", "mail.test", "serena.test", "database"):
        assert socket.gethostbyname(host), host
    version = database("select current_database(),current_user,current_setting('server_version_num')")[0]
    assert version[0] == "website" and version[1] == "website", version
    assert int(version[2]) // 10000 == 16, version
    raw = httpx.get(BASE + "/", trust_env=False, follow_redirects=False, timeout=30)
    assert raw.status_code in (302, 303, 307, 308), raw.status_code
    assert raw.headers["location"].rstrip("/").endswith("/app"), raw.headers["location"]
    http = client()
    app = call(http, "GET", "/app")
    assert "<body" in app.text and "docspell" in app.text.lower()
    service_worker = call(http, "GET", "/sw.js")
    assert service_worker.status_code == 200 and service_worker.content
    version_info = json_call(http, "GET", "/api/info/version")
    assert version_info["version"]
    assert "gitCommit" in version_info and "gitVersion" in version_info
    assert not app.headers.get("Strict-Transport-Security")
    wait_fts()
    record(
        "network",
        {
            "dns": True,
            "postgresql": version[2],
            "redirect_to_app": raw.headers["location"],
            "spa": True,
            "service_worker": True,
            "version": version_info["version"],
            "http_without_hsts": True,
        },
    )


# --------------------------------------------------------------------------
# business


def business():
    assert counts() == (0, 0), f"zero-seed database expected, got {counts()}"
    register(COLLECTIVE, LOGIN, PASSWORD)
    assert counts() == (1, 1), counts()
    owner = auth_client(COLLECTIVE, LOGIN, PASSWORD)
    collective = json_call(owner, "GET", "/api/v1/sec/collective")
    assert collective["state"] == "active" and collective["id"] == COLLECTIVE

    stored = database(
        "select password,state,account_source from user_ where login=%s", (LOGIN,)
    )[0]
    assert stored[0] != PASSWORD and stored[1] == "active" and stored[2] == "local", stored
    columns = {
        row[0]
        for row in database(
            "select column_name from information_schema.columns where table_name='user_'"
        )
    }
    assert not columns & {"role", "admin", "owner", "is_admin"}, columns

    # Invalid credentials return a normal 200 with success=false; repeated
    # attempts are not rate limited or locked in this experiment.
    failures = []
    for _ in range(3):
        wrong = json_call(
            client(),
            "POST",
            "/api/v1/open/auth/login",
            json={"account": ACCOUNT, "password": "wrong-password-value"},
        )
        assert wrong["success"] is False and not wrong.get("token"), wrong
        failures.append(wrong)
    # A second member of the same collective: Docspell has no admin/owner role.
    member = json_call(
        owner,
        "POST",
        "/api/v1/sec/user",
        json={
            "id": "ignored",
            "login": MEMBER_LOGIN,
            "state": "active",
            "source": "local",
            "password": MEMBER_PASSWORD,
            "email": "member@mail.test",
            "loginCount": 0,
            "created": 0,
        },
    )
    basic(member, "create collective member")
    users = json_call(owner, "GET", "/api/v1/sec/user")["items"]
    assert {u["login"] for u in users} == {LOGIN, MEMBER_LOGIN}
    assert all(u["state"] == "active" and u["source"] == "local" for u in users)
    assert not any({"role", "admin", "owner"} & set(u) for u in users), users
    member_http = auth_client(COLLECTIVE, MEMBER_LOGIN, MEMBER_PASSWORD)

    # Synchronous CRUD through the native API; both collective members can read
    # and write the same collective data.
    basic(
        json_call(
            owner,
            "POST",
            "/api/v1/sec/tag",
            json={"id": "ignored", "name": TAG, "category": "wcs", "created": 0},
        ),
        "create tag",
    )
    folder = json_call(owner, "POST", "/api/v1/sec/folder", json={"name": FOLDER})
    assert folder["success"] is True and folder["id"], folder
    basic(
        json_call(
            owner,
            "POST",
            "/api/v1/sec/person",
            json={
                "id": "ignored",
                "name": PERSON,
                "address": {"street": "", "zip": "", "city": "", "country": ""},
                "contacts": [],
                "notes": "wcs",
                "use": "both",
                "created": 0,
            },
        ),
        "create person",
    )
    basic(
        json_call(
            owner,
            "POST",
            "/api/v1/sec/customfield",
            json={"name": FIELD, "label": "WCS field", "ftype": "text"},
        ),
        "create custom field",
    )
    basic(
        json_call(
            owner,
            "POST",
            "/api/v1/sec/querybookmark",
            json={
                "id": "ignored",
                "name": BOOKMARK,
                "label": "",
                "query": f"content:{MARKER}",
                "personal": False,
                "created": 0,
            },
        ),
        "create bookmark",
    )
    assert TAG in {t["name"] for t in json_call(member_http, "GET", "/api/v1/sec/tag")["items"]}
    assert FOLDER in {
        f["name"] for f in json_call(member_http, "GET", "/api/v1/sec/folder")["items"]
    }
    persons = json_call(
        member_http, "GET", "/api/v1/sec/person", params={"full": "true"}
    )["items"]
    assert PERSON in {p["name"] for p in persons}
    assert FIELD in {
        f["name"]
        for f in json_call(member_http, "GET", "/api/v1/sec/customfield")["items"]
    }
    assert BOOKMARK in {
        b["name"] for b in json_call(member_http, "GET", "/api/v1/sec/querybookmark")
    }
    basic(
        json_call(
            member_http,
            "POST",
            "/api/v1/sec/tag",
            json={"id": "ignored", "name": MEMBER_TAG, "created": 0},
        ),
        "member writes tag",
    )
    assert MEMBER_TAG in {
        t["name"] for t in json_call(owner, "GET", "/api/v1/sec/tag")["items"]
    }

    for table, name in (
        ("tag", TAG),
        ("folder", FOLDER),
        ("person", PERSON),
        ("custom_field", FIELD),
        ("query_bookmark", BOOKMARK),
    ):
        row = database(f"select count(*) from {table} where name=%s", (name,))[0][0]
        assert row == 1, (table, name, row)

    # Upload a small text document. Joex (a separate process on a private
    # network) must finish processing before assertions are made.
    uploaded = upload(
        owner,
        "wcs-docspell-marker.txt",
        (MARKER + " real document body for asynchronous processing\n").encode(),
        tag=TAG,
        folder=FOLDER,
    )
    assert uploaded["success"] is True and uploaded["jobIds"], uploaded
    job_ids = uploaded["jobIds"]
    wait_fts()
    item_ids = wait_until(
        lambda: search_ids(owner), "item to appear in PostgreSQL FTS search", timeout=600
    )
    item_id = item_ids[0]
    detail = wait_until(
        lambda: (
            lambda document: document
            if document.get("state") in ("created", "confirmed")
            and document.get("attachments")
            else None
        )(json_call(owner, "GET", f"/api/v1/sec/item/{item_id}")),
        "joex to finish item processing",
        timeout=600,
    )
    assert TAG in {t["name"] for t in detail["tags"]}, detail["tags"]
    assert (detail.get("folder") or {}).get("name") == FOLDER, detail.get("folder")

    def extracted_marker():
        for attachment in detail["attachments"]:
            payload = json_call(
                owner,
                "GET",
                f"/api/v1/sec/attachment/{attachment['id']}/extracted-text",
            )
            if MARKER in (payload.get("text") or ""):
                return attachment, payload
        return None

    attachment, extracted = wait_until(
        extracted_marker, "extracted text from joex", timeout=600
    )
    attachment_id = attachment["id"]

    def preview_image():
        for candidate in detail["attachments"]:
            response = owner.get(
                f"/api/v1/sec/attachment/{candidate['id']}/preview"
            )
            if (
                response.status_code == 200
                and response.headers.get("content-type", "").startswith("image/")
                and response.content
            ):
                return candidate, response
        return None

    preview_attachment, preview = wait_until(
        preview_image,
        "attachment preview generated by joex",
        timeout=600,
    )

    placeholders = ",".join(["%s"] * len(job_ids))
    jobs = database(
        f"select jid,state from job where jid in ({placeholders})", tuple(job_ids)
    )
    assert len(jobs) == len(job_ids), (job_ids, jobs)
    assert all(state == "success" for _, state in jobs), jobs
    assert database(
        "select count(*) from item i join collective c on c.id=i.coll_id "
        "where i.itemid=%s and c.name=%s",
        (item_id, COLLECTIVE),
    )[0][0] == 1
    assert database("select count(*) from filemeta")[0][0] > 0
    assert database("select count(*) from filechunk")[0][0] > 0
    fts_rows = database(
        "select text_index::text from ftspsql_search where item_id=%s", (item_id,)
    )
    assert fts_rows, fts_rows
    # The index uses the row's text-search configuration (English stemming),
    # so a raw substring is not the right test; use the native tsquery match.
    fts_matches = database(
        "select count(*) from ftspsql_search "
        "where item_id=%s and text_index @@ plainto_tsquery(fts_config, %s)",
        (item_id, MARKER),
    )[0][0]
    assert fts_matches >= 1, (fts_rows, fts_matches)

    # A second collective in the same instance is the real cross-tenant check;
    # adding another member to one collective is not.
    register(OTHER_COLLECTIVE, OTHER_LOGIN, OTHER_PASSWORD)
    other = auth_client(OTHER_COLLECTIVE, OTHER_LOGIN, OTHER_PASSWORD)
    other_collective = json_call(other, "GET", "/api/v1/sec/collective")
    assert search_ids(other) == [], "other collective must not see the marker item"
    assert database(
        "select count(*) from item i join collective c on c.id=i.coll_id "
        "where c.name=%s",
        (other_collective["id"],),
    )[0][0] == 0
    assert counts() == (2, 3), counts()

    # Native per-user SMTP settings and a native share mail.
    basic(
        json_call(
            owner,
            "POST",
            "/api/v1/sec/email/settings/smtp",
            json={
                "name": SMTP_NAME,
                "smtpHost": "mail.test",
                "smtpPort": 25,
                "from": MAIL,
                "sslType": "none",
                "ignoreCertificates": True,
            },
        ),
        "create SMTP settings",
    )
    smtp = json_call(owner, "GET", "/api/v1/sec/email/settings/smtp")["items"]
    assert any(
        item["name"] == SMTP_NAME and item["smtpHost"] == "mail.test" for item in smtp
    ), smtp
    assert database(
        "select count(*) from useremail ue join user_ u on u.uid=ue.uid "
        "join collective c on c.id=u.coll_id "
        "where c.name=%s and ue.smtp_host=%s and ue.smtp_port=25",
        (COLLECTIVE, "mail.test"),
    )[0][0] == 1

    share = json_call(
        owner,
        "POST",
        "/api/v1/sec/share",
        json={
            "name": SHARE_NAME,
            # Docspell rejects fulltext queries in a share *definition*
            # (ShareRoutes/OShare.QueryWithFulltext); select the tagged item
            # with a structured query instead. Fulltext remains valid for
            # requests performed inside the share.
            "query": f"tag:{TAG}",
            "enabled": True,
            "publishUntil": int(time.time() * 1000) + 7 * 24 * 3600 * 1000,
        },
    )
    assert share["success"] is True and share["id"], share
    share_id = share["id"]
    share_url = f"{BASE}/app/share/{share_id}"
    shares = json_call(owner, "GET", "/api/v1/sec/share")["items"]
    assert any(item["id"] == share_id and item["enabled"] for item in shares), shares
    before_mail = mail_messages()
    before_uids = [message["uid"] for message in before_mail["messages"]]
    subject = "WCS Docspell share"
    body = (
        "Hi,\n\nyou can find the documents here:\n\n    "
        + share_url
        + "\n\nKind regards\n"
    )
    basic(
        json_call(
            owner,
            "POST",
            f"/api/v1/sec/share/email/send/{SMTP_NAME}",
            json={
                "shareId": share_id,
                "recipients": [MAIL],
                "cc": [],
                "bcc": [],
                "subject": subject,
                "body": body,
            },
        ),
        "send share mail",
    )

    # Change the member password; persistent must observe the changed value.
    basic(
        json_call(
            member_http,
            "POST",
            "/api/v1/sec/user/changePassword",
            json={
                "currentPassword": MEMBER_PASSWORD,
                "newPassword": MEMBER_NEW_PASSWORD,
            },
        ),
        "change member password",
    )
    login(COLLECTIVE, MEMBER_LOGIN, MEMBER_NEW_PASSWORD)

    record(
        "business",
        {
            "zero_seed_before": [0, 0],
            "collective": COLLECTIVE,
            "account": ACCOUNT,
            "password": PASSWORD,
            "owner_token": owner.token,
            "member_token": member_http.token,
            "member_new_password": MEMBER_NEW_PASSWORD,
            "other_collective": other_collective["id"],
            "invalid_login_attempts": len(failures),
            "tag": TAG,
            "member_tag": MEMBER_TAG,
            "folder": FOLDER,
            "person": PERSON,
            "custom_field": FIELD,
            "bookmark": BOOKMARK,
            "item_id": item_id,
            "item_name": detail.get("name"),
            "attachment_id": attachment_id,
            "attachment_name": attachment.get("name"),
            "preview_attachment_id": preview_attachment["id"],
            "extracted_text_contains_marker": True,
            "preview_bytes": len(preview.content),
            "job_states": jobs,
            "search_found_marker": True,
            "share_id": share_id,
            "share_url": share_url,
            "share_subject": subject,
            "mail_uids_before": before_uids,
            "smtp": SMTP_NAME,
            "ui_tag": UI_TAG,
        },
    )


# --------------------------------------------------------------------------
# persistent / fresh / isolation


def persistent():
    saved = state()
    owner = auth_client(COLLECTIVE, LOGIN, PASSWORD)
    ids = search_ids(owner)
    assert saved["item_id"] in ids, (saved["item_id"], ids)
    detail = json_call(owner, "GET", f"/api/v1/sec/item/{saved['item_id']}")
    assert detail["state"] in ("created", "confirmed"), detail
    extracted = json_call(
        owner,
        "GET",
        f"/api/v1/sec/attachment/{saved['attachment_id']}/extracted-text",
    )
    assert MARKER in extracted["text"]
    smtp = json_call(owner, "GET", "/api/v1/sec/email/settings/smtp")["items"]
    assert any(item["name"] == SMTP_NAME for item in smtp), smtp
    shares = json_call(owner, "GET", "/api/v1/sec/share")["items"]
    assert any(item["id"] == saved["share_id"] for item in shares), shares
    verified = json_call(
        client(),
        "POST",
        "/api/v1/open/share/verify",
        json={"shareId": saved["share_id"]},
    )
    assert verified["success"] is True and verified["token"], verified
    share_http = client(share=verified["token"])
    shared_search = json_call(
        share_http,
        "POST",
        "/api/v1/share/search/query",
        json={"query": f"content:{MARKER}"},
    )
    assert any(group["items"] for group in shared_search["groups"]), shared_search
    login(COLLECTIVE, MEMBER_LOGIN, saved["member_new_password"])
    tags = {tag["name"] for tag in json_call(owner, "GET", "/api/v1/sec/tag")["items"]}
    assert TAG in tags and MEMBER_TAG in tags
    assert ISO_TAG not in tags, "second instance data must not appear in the first"

    renewed_old_token = None
    response = client(saved["owner_token"]).post("/api/v1/sec/auth/session")
    if response.status_code == 200 and response.json().get("success"):
        renewed_old_token = response.json()["token"]
    record(
        "persistent",
        {
            "marker_item_survived": True,
            "share_survived": True,
            "smtp_survived": True,
            "changed_member_password_survived": True,
            "old_session_token_renewable": renewed_old_token is not None,
            "second_instance_marker_absent": True,
        },
    )


def fresh():
    assert counts() == (0, 0), counts()
    history = database("select count(*) from flyway_schema_history")[0][0]
    assert history > 0
    assert database("select count(*) from item")[0][0] == 0
    wait_fts(timeout=300)
    invalid = client().post(
        "/api/v1/open/auth/login",
        json={"account": ACCOUNT, "password": PASSWORD},
    )
    assert invalid.status_code == 200 and invalid.json()["success"] is False
    messages = mail_messages()
    assert messages["total"] > 0, "website down -v must not reset the mail project"
    record(
        "fresh",
        {
            "accounts": 0,
            "items": 0,
            "flyway_migrations": history,
            "native_login_fails": True,
            "mail_project_preserved": messages["total"],
        },
    )


def isolation_seed():
    assert counts() == (0, 0), counts()
    assert database("select count(*) from flyway_schema_history")[0][0] > 0
    wait_fts(timeout=300)
    record(
        "isolation-seed",
        {"database_is_fresh": True, "accounts": 0, "postgresql_fts": True},
    )


def isolation():
    register(COLLECTIVE, LOGIN, PASSWORD)
    owner = auth_client(COLLECTIVE, LOGIN, PASSWORD)
    assert search_ids(owner) == [], "first instance item leaked into second instance"
    basic(
        json_call(
            owner,
            "POST",
            "/api/v1/sec/tag",
            json={"id": "ignored", "name": ISO_TAG, "created": 0},
        ),
        "create isolation tag",
    )
    assert counts() == (1, 1), counts()
    record(
        "isolation",
        {
            "same_account_values": ACCOUNT,
            "first_instance_marker_absent": True,
            "own_database_accounts": 1,
        },
    )


# --------------------------------------------------------------------------
# mail


def mail():
    saved = state()
    before = set(saved["mail_uids_before"])
    message = wait_until(
        lambda: next(
            (
                item
                for item in mail_messages()["messages"]
                if item["uid"] not in before
            ),
            None,
        ),
        "new share mail delivered by Mailu",
        timeout=180,
    )
    payload = json.dumps(message, ensure_ascii=False)
    assert message["subject"] == saved["share_subject"], message
    assert MAIL in payload, payload
    assert "https://website.test" not in payload
    # Take the HTTP link out of the newly delivered message body itself. The
    # browser step opens exactly this URL, so the frontend flow is proven from
    # the mail, not merely from a URL recorded before sending.
    links = re.findall(r"http://website\.test/app/share/[A-Za-z0-9_-]+", payload)
    assert saved["share_url"] in links, (saved["share_url"], links, payload)
    delivered_url = links[0]
    (RESULTS / "mail-share-url.txt").write_text(delivered_url + "\n")
    record(
        "mail",
        {
            "uid": message["uid"],
            "subject": message["subject"],
            "recipient": MAIL,
            "share_url": delivered_url,
            "share_url_extracted_from_new_mail": True,
            "new_message_only": True,
        },
    )


# --------------------------------------------------------------------------
# websocket


def websocket():
    saved = state()
    token = login(COLLECTIVE, LOGIN, PASSWORD)
    import websockets

    async def run():
        async with websockets.connect(
            "ws://website.test/api/v1/sec/ws",
            additional_headers={"X-Docspell-Auth": token},
            proxy=None,
            open_timeout=20,
            max_size=2_000_000,
        ) as socket_connection:
            first = json.loads(
                await asyncio.wait_for(socket_connection.recv(), timeout=20)
            )
            assert first["tag"] == "jobs-waiting", first
            events = [first]

            def submit():
                http = client(token)
                return upload(
                    http,
                    "wcs-docspell-socket.txt",
                    (MARKER + " websocket event trigger\n").encode(),
                )

            uploaded = await asyncio.to_thread(submit)
            assert uploaded["success"] is True and uploaded["jobIds"], uploaded
            while True:
                message = json.loads(
                    await asyncio.wait_for(socket_connection.recv(), timeout=180)
                )
                events.append(message)
                if message.get("tag") in ("job-submitted", "job-done"):
                    return first, events, uploaded["jobIds"]

    first, events, job_ids = asyncio.run(run())
    record(
        "websocket",
        {
            "authenticated": True,
            "initial_event": first["tag"],
            "server_events": [event.get("tag") for event in events],
            "trigger_jobs": job_ids,
        },
    )


# --------------------------------------------------------------------------
# excluded API statuses


def exclusions():
    http = auth_client(COLLECTIVE, LOGIN, PASSWORD)
    checks = [
        ("GET", "/api/v1/open/auth/openid/default", None, 404),
        ("GET", "/api/v1/open/auth/openid/default/resume", None, 404),
        ("GET", "/api/v1/open/integration/item/wcsdocspell", None, 404),
        ("GET", "/api/v1/open/integration/checkfile/wcsdocspell/abc", None, 404),
        ("GET", "/api/v1/sec/addon/archive", None, 404),
        ("GET", "/api/v1/sec/addon/run-config", None, 404),
        ("POST", "/api/v1/sec/addon/run/existingitem", {}, 404),
        ("GET", "/api/v1/admin/info/system", None, 404),
        ("POST", "/internal/pubsub", {}, 404),
    ]
    observed = {}
    for method, path, payload, expected in checks:
        response = http.request(method, path, json=payload) if payload is not None else http.request(method, path)
        assert response.status_code == expected, (method, path, response.status_code)
        observed[f"{method} {path}"] = response.status_code
    # addonrunconfig is not in OpenAPI, is not protected by the addons switch,
    # and is therefore genuinely reachable. It must be recorded as 200, not as
    # absent or 404.
    addon_config = call(http, "GET", "/api/v1/sec/addonrunconfig")
    observed["GET /api/v1/sec/addonrunconfig"] = addon_config.status_code
    assert addon_config.status_code == 200
    retained = call(http, "GET", "/api/v1/sec/share")
    assert retained.status_code == 200
    observed["GET /api/v1/sec/share"] = retained.status_code
    record("exclusions", observed)


# --------------------------------------------------------------------------
# exported schema vs live PostgreSQL


def _table_columns(name):
    return database(
        "select a.attname, pg_catalog.format_type(a.atttypid,a.atttypmod), "
        "not a.attnotnull from pg_catalog.pg_attribute a "
        "join pg_catalog.pg_class c on c.oid=a.attrelid "
        "join pg_catalog.pg_namespace n on n.oid=c.relnamespace "
        "where n.nspname='public' and c.relname=%s and a.attnum>0 "
        "and not a.attisdropped order by a.attnum",
        (name,),
    )


def _table_pk(name):
    return [
        row[0]
        for row in database(
            "select a.attname from pg_catalog.pg_constraint con "
            "join lateral unnest(con.conkey) with ordinality k(attnum,ord) on true "
            "join pg_catalog.pg_attribute a on a.attrelid=con.conrelid "
            "and a.attnum=k.attnum where con.conrelid=%s::regclass "
            "and con.contype='p' order by k.ord",
            (f"public.{name}",),
        )
    ]


def _table_fks(name):
    return {
        (tuple(row[0]), row[1])
        for row in database(
            "select array_agg(a.attname order by k.ord), rt.relname "
            "from pg_catalog.pg_constraint con "
            "join lateral unnest(con.conkey) with ordinality k(attnum,ord) on true "
            "join pg_catalog.pg_attribute a on a.attrelid=con.conrelid "
            "and a.attnum=k.attnum join pg_catalog.pg_class rt on rt.oid=con.confrelid "
            "where con.conrelid=%s::regclass and con.contype='f' "
            "group by con.oid, rt.relname",
            (f"public.{name}",),
        )
    }


def _table_indexes(name):
    return {
        row[0]
        for row in database(
            "select indexname from pg_indexes where schemaname='public' and tablename=%s",
            (name,),
        )
    }


def schema():
    document = json.loads(Path("/workspace/exports-schema.json").read_text())
    assert document["version"] == 1
    assert document["database"] == {"engine": "postgresql", "name": "website"}
    tables = {table["name"]: table for table in document["tables"]}
    actual_tables = {
        row[0]
        for row in database(
            "select table_name from information_schema.tables "
            "where table_schema='public' and table_type='BASE TABLE'"
        )
    }
    assert set(tables) == actual_tables, (
        sorted(set(tables) - actual_tables),
        sorted(actual_tables - set(tables)),
    )
    for name, table in tables.items():
        expected_columns = [
            (column["name"], column["type"], column["nullable"])
            for column in table["columns"]
        ]
        assert _table_columns(name) == expected_columns, name
        assert _table_pk(name) == table["primary_key"], (name, _table_pk(name))
        expected_fks = {
            (tuple(fk["columns"]), fk["references_table"])
            for fk in table["foreign_keys"]
        }
        assert _table_fks(name) == expected_fks, (name, _table_fks(name))
        assert _table_indexes(name) == {
            index["name"] for index in table["indexes"]
        }, name
    for name in (
        "flyway_schema_history",
        "collective",
        "user_",
        "item",
        "filemeta",
        "filechunk",
        "job",
        "ftspsql_search",
        "flyway_fts_history",
    ):
        assert name in tables, name
    assert tables["collective"]["primary_key"] == ["id"]
    assert tables["user_"]["primary_key"] == ["uid"]
    assert tables["item"]["primary_key"] == ["itemid"]
    assert tables["filechunk"]["primary_key"] == ["file_id", "chunk_nr"]
    assert "coll_id" in {column["name"] for column in tables["user_"]["columns"]}
    assert "coll_id" in {column["name"] for column in tables["item"]["columns"]}
    assert "ftspsql_search_ftsidx" in {
        index["name"] for index in tables["ftspsql_search"]["indexes"]
    }
    record(
        "schema",
        {
            "tables": len(tables),
            "columns_and_types_match": True,
            "primary_keys_match": True,
            "foreign_keys_match": True,
            "indexes_match": True,
            "postgresql_fts_index": "ftspsql_search_ftsidx",
        },
    )


# --------------------------------------------------------------------------
# serena


async def serena():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    probe = json.loads(Path("/workspace/probe.json").read_text())
    probes = probe.get("probes") or [probe]
    results = []
    async with streamablehttp_client("http://serena.test:9121/mcp") as (read, write, _):
        async with ClientSession(read, write) as session_connection:
            await session_connection.initialize()
            tools = {tool.name for tool in (await session_connection.list_tools()).tools}
            assert not tools & {
                "search_for_pattern",
                "list_memories",
                "read_memory",
            }, tools
            for entry in probes:
                result = await session_connection.call_tool(
                    "find_symbol",
                    {
                        "name_path_pattern": entry["symbol"],
                        "relative_path": entry["relative_path"],
                        "include_body": True,
                    },
                )
                assert not result.isError, result
                symbols = [
                    symbol
                    for content in result.content
                    if content.type == "text"
                    for symbol in json.loads(content.text)
                ]
                assert symbols, (entry, result)
                for symbol in symbols:
                    path = Path("/source") / symbol["relative_path"]
                    assert path.is_file(), path
                    assert symbol["body"].strip() in path.read_text(), (
                        entry["language"],
                        symbol["relative_path"],
                    )
                results.append(
                    {
                        "language": entry["language"],
                        "symbol": entry["symbol"],
                        "relative_path": entry["relative_path"],
                        "matches": len(symbols),
                        "bodies_match_source": True,
                    }
                )
    assert {item["language"] for item in results} >= {"scala", "elm"}, results
    record(
        "serena",
        {
            "languages": sorted({item["language"] for item in results}),
            "probes": results,
            "disabled_tools_absent": True,
        },
    )


MODES = {
    "network": network,
    "business": business,
    "persistent": persistent,
    "fresh": fresh,
    "isolation-seed": isolation_seed,
    "isolation": isolation,
    "mail": mail,
    "websocket": websocket,
    "exclusions": exclusions,
    "schema": schema,
}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=[*MODES, "serena"])
    mode = parser.parse_args().mode
    RESULTS.mkdir(parents=True, exist_ok=True)
    if mode == "serena":
        asyncio.run(serena())
    else:
        MODES[mode]()
