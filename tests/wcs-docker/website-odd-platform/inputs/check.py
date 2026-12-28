"""ODD Platform acceptance checks executed inside the experiment's ground container.

Modes
-----
network     CoreDNS answers, HTTP entry through the native LOGIN_FORM login page,
            PostgreSQL connectivity and the migrated schema.
business    Native form sign-in, the LOGIN_FORM administrator authority, data
            source registration, ingestion of datasets and a transformer with
            lineage, term creation and linking, chunked attachment upload and
            download, directory/search, and a real alert notification delivered
            to the experiment Mailu (new mail only, with the HTTP link opened).
frontend    Real Chromium over CDP: the login page offers only username/password,
            the shared catalog surfaces still work, and the excluded features
            (Gen AI, Slack data collaboration) expose no entry point and cause no
            request to their API.
persistent  After ``wcs-exp stop/up`` the source, entities, lineage, term,
            attachment bytes and alert are still there, and sign-in works again
            because sessions are IN_MEMORY.
fresh       A website recreated with ``down -v`` has no business data while the
            seed administrator still signs in and the predefined role remains.
serena      Runtime MCP find_symbol for the Java and TypeScript probe symbols;
            the returned bodies are read back from the read-only /source mount.
schema      ``schema.json`` compared with the live PostgreSQL catalogs.

The module is self-contained for the site-specific parts and reuses the shared
``tests/website_checks.py`` only for ``save`` and ``database``.
"""

import asyncio
import base64
import html
import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
import psycopg2
from bs4 import BeautifulSoup
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from website_checks import save

BASE = "http://website.test"
USERNAME = "wcs_owner"
PASSWORD = "example-website-password"
EMAIL = "owner@mail.test"
MARKER = "wcs-odd-platform-marker"
ATTACHMENT_TEXT = "wcs odd-platform attachment"
ATTACHMENT_NAME = "wcs-proof.txt"
TERM_NAME = MARKER + "-term"
DATA_SOURCE_NAME = MARKER + "-source"
DATA_SOURCE_ODDRN = "//postgresql/host/website.test/databases/wcs_odd"
UPSTREAM_ODDRN = DATA_SOURCE_ODDRN + "/tables/wcs_odd_orders"
DOWNSTREAM_ODDRN = DATA_SOURCE_ODDRN + "/tables/wcs_odd_orders_clean"
JOB_ODDRN = DATA_SOURCE_ODDRN + "/jobs/wcs_odd_orders_etl"
RESULTS = Path("/workspace/results")
MAIL_URL = (
    "http://mail.test/api/hacker/v1/mailboxes/" + EMAIL + "/messages?per_page=1024"
)
DB = {
    "host": "database",
    "port": 5432,
    "dbname": "website",
    "user": "website",
    "password": "website",
    "connect_timeout": 5,
}


# --------------------------------------------------------------------------- helpers


def db_rows(sql, args=()):
    with closing(psycopg2.connect(**DB)) as connection, connection.cursor() as cursor:
        cursor.execute(sql, args)
        return cursor.fetchall()


def db_one(sql, args=()):
    rows = db_rows(sql, args)
    return rows[0] if rows else None


def wait_for(check, timeout, description, retry=()):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            value = check()
        except retry as error:  # noqa: PERF203 - explicit retry contract
            last = error
            value = None
        if value:
            return value
        time.sleep(1)
    raise AssertionError(f"timed out waiting for {description}: {last}")


class Client:
    """A real HTTP session against the target, following SPA redirects."""

    def __init__(self, follow=True):
        self.http = httpx.Client(
            trust_env=False,
            timeout=180,
            follow_redirects=follow,
            headers={"User-Agent": "wcs-odd-platform-acceptance"},
        )

    def url(self, path):
        return path if str(path).startswith("http") else BASE + path

    def request(self, method, path, **kwargs):
        return self.http.request(method, self.url(path), **kwargs)

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, path, **kwargs):
        return self.request("POST", path, **kwargs)

    def put(self, path, **kwargs):
        return self.request("PUT", path, **kwargs)


def json_call(client, method, path, **kwargs):
    response = client.request(method, path, **kwargs)
    assert 200 <= response.status_code < 300, (
        method,
        path,
        response.status_code,
        response.text[:1500],
    )
    return response.json() if response.content else None


def wait_ready(timeout=300):
    wait_for(
        lambda: Client(follow=False).get("/login").status_code == 200,
        timeout,
        "the native login page",
        retry=(httpx.HTTPError,),
    )


def login(client=None, username=USERNAME, password=PASSWORD):
    """Sign in through the native Spring Security form; return the identity."""
    client = client or Client()
    page = client.get("/login")
    assert page.status_code == 200, (page.status_code, page.text[:500])
    soup = BeautifulSoup(page.text, "html.parser")
    form = soup.select_one("form")
    assert form is not None, page.text[:2000]
    names = {field.get("name") for field in form.select("input[name]")}
    assert {"username", "password"} <= names, names
    action = urljoin(str(page.url), form.get("action") or "/login")
    response = client.request(
        (form.get("method") or "post").upper(),
        action,
        data={"username": username, "password": password},
    )
    assert response.status_code == 200, (response.status_code, response.text[:800])
    assert "/login" not in response.url.path, (
        "native form login did not authenticate",
        str(response.url),
        response.text[:800],
    )
    identity = json_call(client, "GET", "/api/identity/whoami")["identity"]
    assert identity.get("username") == username, identity
    return identity


# --------------------------------------------------------------------------- network


def network():
    import socket

    dns = {}
    for host in ("website.test", "mail.test", "serena.test", "database"):
        dns[host] = socket.gethostbyname(host)
        assert dns[host]
    wait_ready()
    anon = Client(follow=False)
    protected = anon.get("/api/datasources")
    assert protected.status_code in (302, 401), protected.status_code
    home = anon.get("/")
    assert home.status_code in (302, 401), home.status_code
    page = Client().get("/login")
    assert not page.headers.get("Strict-Transport-Security")
    health = Client().get("/actuator/health")
    assert health.status_code == 200 and health.json().get("status") == "UP", health.text[:500]
    assert db_one("SELECT current_database(), current_user") == ("website", "website")
    tables = {
        row[0]
        for row in db_rows(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='public'"
        )
    }
    assert {
        "data_entity",
        "data_source",
        "lineage",
        "term",
        "file",
        "alert",
        "role",
        "policy",
        "namespace",
        "dataset_field",
    } <= tables, sorted(tables)
    assert len(tables) >= 60, len(tables)
    assert db_one("SELECT count(*) FROM role WHERE name='Administrator'") == (1,)
    assert db_one("SELECT count(*) FROM data_source") == (0,)
    assert db_one("SELECT count(*) FROM data_entity") == (0,)
    save(
        "network",
        {
            "dns": dns,
            "business_url": str(page.url),
            "http_without_hsts": True,
            "anonymous_api_status": protected.status_code,
            "anonymous_home_status": home.status_code,
            "database": "website",
            "table_count": len(tables),
            "seed_is_administrator_role_only": True,
        },
    )


# --------------------------------------------------------------------------- business


def _dataset(oddrn, name):
    return {
        "oddrn": oddrn,
        "name": name,
        "type": "TABLE",
        "dataset": {
            "rows_number": 2,
            "field_list": [
                {
                    "oddrn": oddrn + "/fields/id",
                    "name": "id",
                    "type": {
                        "type": "TYPE_STRING",
                        "logical_type": "varchar",
                        "is_nullable": False,
                    },
                },
                {
                    "oddrn": oddrn + "/fields/amount",
                    "name": "amount",
                    "type": {
                        "type": "TYPE_STRING",
                        "logical_type": "varchar",
                        "is_nullable": True,
                    },
                },
            ],
        },
    }


def entities_by_data_source(client, data_source_id, data_source_name):
    form = {
        "query": "",
        "filters": {
            "datasources": [
                {
                    "entity_id": data_source_id,
                    "entity_name": data_source_name,
                    "selected": True,
                }
            ]
        },
    }
    facets = json_call(client, "POST", "/api/search", json=form)
    results = json_call(
        client,
        "GET",
        "/api/search/{}/results".format(facets["search_id"]),
        params={"page": 1, "size": 1000},
    )
    return {item["oddrn"]: item for item in results["items"]}


def mail_messages():
    response = httpx.get(MAIL_URL, trust_env=False, timeout=60)
    if response.status_code == 404:
        return []
    response.raise_for_status()
    return response.json().get("messages", [])


def _recipients(message):
    # The Hacker API exposes the recipient list as `to`; older versions also use
    # `recipients`/`rcpt_tos`. The mailbox the message was listed from is the
    # authoritative evidence, so an absent field is not a failure.
    value = message.get("to") or message.get("recipients") or message.get("rcpt_tos")
    if isinstance(value, list):
        return " ".join(
            item.get("email") or item.get("address") or str(item)
            if isinstance(item, dict)
            else str(item)
            for item in value
        )
    return str(value or "")


def business():
    wait_ready()
    # 1. Authentication is the native form, never DISABLED, and a wrong password fails.
    bad = Client(follow=False)
    failed = bad.post("/login", data={"username": USERNAME, "password": "wrong-password"})
    assert failed.status_code in (302, 401), failed.status_code
    if failed.status_code == 302:
        assert "/login" in failed.headers.get("location", ""), failed.headers
    assert bad.get("/api/identity/whoami").status_code in (302, 401)
    # The upstream default credentials (admin:admin,root:root) must be gone: if the
    # AUTH_LOGINFORMCREDENTIALS binding had silently failed, the app would fall back to
    # the demo accounts in application.yml.
    demo = Client(follow=False)
    demo_login = demo.post("/login", data={"username": "admin", "password": "admin"})
    assert demo_login.status_code in (302, 401), demo_login.status_code
    if demo_login.status_code == 302:
        assert "/login" in demo_login.headers.get("location", ""), demo_login.headers
    assert demo.get("/api/identity/whoami").status_code in (302, 401)
    client = Client()
    identity = login(client)
    permissions = identity.get("permissions") or []
    assert "DATA_SOURCE_CREATE" in permissions, permissions
    assert "TERM_CREATE" in permissions, permissions
    assert len(permissions) > 10, len(permissions)

    # 2. A data source, two datasets and a job that establishes lineage.
    data_source = json_call(
        client,
        "POST",
        "/api/datasources",
        json={
            "name": DATA_SOURCE_NAME,
            "namespace_name": "wcs_odd",
            "oddrn": DATA_SOURCE_ODDRN,
            "description": "WCS ODD Platform acceptance source",
        },
    )
    assert data_source["oddrn"] == DATA_SOURCE_ODDRN
    ingested = client.post(
        "/ingestion/entities",
        json={
            "data_source_oddrn": DATA_SOURCE_ODDRN,
            "items": [
                _dataset(UPSTREAM_ODDRN, MARKER + "-orders"),
                {
                    "oddrn": JOB_ODDRN,
                    "name": MARKER + "-job",
                    "type": "JOB",
                    "data_transformer": {
                        "inputs": [UPSTREAM_ODDRN],
                        "outputs": [DOWNSTREAM_ODDRN],
                    },
                },
                _dataset(DOWNSTREAM_ODDRN, MARKER + "-orders-clean"),
            ],
        },
    )
    assert ingested.status_code == 200, (ingested.status_code, ingested.text[:800])

    def discovered():
        found = entities_by_data_source(
            client, data_source["id"], data_source["name"]
        )
        if {UPSTREAM_ODDRN, JOB_ODDRN, DOWNSTREAM_ODDRN} <= set(found):
            return found
        return None

    entities = wait_for(discovered, 180, "ingested entities in search", retry=(AssertionError,))
    upstream_id = entities[UPSTREAM_ODDRN]["id"]
    job_id = entities[JOB_ODDRN]["id"]
    downstream_id = entities[DOWNSTREAM_ODDRN]["id"]

    # 3. Lineage is readable from both directions.
    upstream_view = json_call(
        client,
        "GET",
        f"/api/dataentities/{downstream_id}/lineage/upstream",
        params={"lineage_depth": 2},
    )
    upstream_ids = {node["id"] for node in upstream_view["upstream"]["nodes"]}
    assert {upstream_id, job_id} <= upstream_ids, sorted(upstream_ids)
    downstream_view = json_call(
        client,
        "GET",
        f"/api/dataentities/{upstream_id}/lineage/downstream",
        params={"lineage_depth": 2},
    )
    downstream_ids = {node["id"] for node in downstream_view["downstream"]["nodes"]}
    assert {job_id, downstream_id} <= downstream_ids, sorted(downstream_ids)

    # 4. Terms, linked to the entity and readable back from the term.
    term = json_call(
        client,
        "POST",
        "/api/terms",
        json={
            "name": TERM_NAME,
            "namespace_name": "wcs_odd",
            "definition": "ODD Platform acceptance term",
        },
    )
    term_id = term["id"]
    assert term["name"] == TERM_NAME
    json_call(
        client,
        "POST",
        f"/api/dataentities/{downstream_id}/terms",
        json={"term_id": term_id},
    )
    linked = json_call(
        client,
        "GET",
        f"/api/terms/{term_id}/linked_entities",
        params={"page": 1, "size": 100},
    )
    assert any(item["id"] == downstream_id for item in linked["items"]), linked

    # 5. Directory and search keep returning the catalog.
    directory = json_call(client, "GET", "/api/directory")["items"]
    prefix = next(item["prefix"] for item in directory if item["prefix"])
    sources = json_call(
        client, "GET", "/api/directory/datasources", params={"prefix": prefix}
    )["items"]
    assert any(item["id"] == data_source["id"] for item in sources), sources
    directory_entities = json_call(
        client,
        "GET",
        f"/api/directory/datasources/{data_source['id']}",
        params={"page": 1, "size": 100},
    )
    assert any(
        item["id"] == downstream_id
        for item in directory_entities["entities"]["items"]
    ), directory_entities["entities"]

    # 6. Chunked attachment upload, listing and byte-identical download.
    content = (ATTACHMENT_TEXT + "\n" + MARKER + "\n").encode()
    upload = json_call(
        client,
        "POST",
        f"/api/dataentities/{downstream_id}/files/uploads",
        json={"fileName": ATTACHMENT_NAME},
    )
    upload_id = upload["id"]
    chunk = client.post(
        f"/api/dataentities/{downstream_id}/files/uploads/{upload_id}/chunks",
        data={"index": "0"},
        files={"file": (ATTACHMENT_NAME, content, "application/octet-stream")},
    )
    assert chunk.status_code == 200, (chunk.status_code, chunk.text[:800])
    completed = json_call(
        client,
        "PUT",
        f"/api/dataentities/{downstream_id}/files/uploads/{upload_id}",
    )
    file_id = completed["id"]
    attachments = json_call(
        client, "GET", f"/api/dataentities/{downstream_id}/attachments"
    )
    assert any(
        item["id"] == file_id and item["name"] == ATTACHMENT_NAME
        for item in attachments["files"]
    ), attachments
    download = client.get(f"/api/dataentities/{downstream_id}/files/{file_id}")
    assert download.status_code == 200 and download.content == content, (
        download.status_code,
        download.content[:200],
    )

    # 7. Alert notification through PostgreSQL logical replication to Mailu.
    before = {str(message["uid"]) for message in mail_messages()}
    started = "2026-01-01T00:00:00"
    created_alert = client.post(
        "/ingestion/alert/alertmanager",
        json={
            "alerts": [
                {
                    "labels": {
                        "alertname": MARKER,
                        "entity_oddrn": DOWNSTREAM_ODDRN,
                        "severity": "warning",
                    },
                    "generatorURL": BASE + "/graph",
                    "startsAt": started,
                }
            ]
        },
    )
    assert created_alert.status_code in (200, 204), (
        created_alert.status_code,
        created_alert.text[:800],
    )

    deadline = time.time() + 300
    delivered = None
    while time.time() < deadline and delivered is None:
        for message in mail_messages():
            if str(message["uid"]) in before:
                continue
            subject = message.get("subject") or ""
            if "ODD Platform" not in subject or "DISTRIBUTION_ANOMALY" not in subject:
                continue
            body = html.unescape(
                (message.get("html") or "") + "\n" + (message.get("text") or "")
            )
            link = f"{BASE}/dataentities/{downstream_id}/alerts"
            if link not in body:
                continue
            recipients = _recipients(message)
            # A `to` header that is present must name the experiment mailbox; the
            # mailbox listing itself already proves routing when it is absent.
            assert not recipients or EMAIL in recipients, recipients
            delivered = {
                "uid": message["uid"],
                "subject": subject,
                "mailbox": EMAIL,
                "recipients": recipients or EMAIL,
                "link": link,
                "body_contains_marker": MARKER in body,
            }
            break
        if delivered is None:
            time.sleep(2)
    assert delivered, "no new ODD Platform alert e-mail reached this experiment's Mailu"
    page = client.get(f"/dataentities/{downstream_id}/alerts")
    assert page.status_code == 200 and 'id="root"' in page.text, page.status_code
    alerts = json_call(
        client,
        "GET",
        f"/api/dataentities/{downstream_id}/alerts/list",
        params={"page": 1, "size": 50},
    )
    alert = next(item for item in alerts if item["type"] == "DISTRIBUTION_ANOMALY")
    assert alert["data_entity"]["id"] == downstream_id, alert

    # 8. The excluded features stay registered but non-functional, and the native
    #    flags that justify the frontend expectations are the real configuration.
    genai = client.post("/api/genai/ask", json={"body": "ping"})
    assert genai.status_code == 400, (genai.status_code, genai.text[:500])
    # The generated default implementation of this excluded ingestion route is not
    # functional.  Depending on how the reactive stack surfaces the missing
    # implementation it answers with a non-2xx status or drops the connection; both
    # prove that the route does not ingest collector alerts.
    try:
        unimplemented = client.post("/ingestion/alerts", json={"items": []})
        unimplemented_status = unimplemented.status_code
        assert not 200 <= unimplemented_status < 300, (
            unimplemented_status,
            unimplemented.text[:500],
        )
    except httpx.HTTPError as error:
        unimplemented_status = f"connection error: {type(error).__name__}"
    features = json_call(client, "GET", "/api/features/active")["items"]
    assert "DATA_COLLABORATION" not in features, features

    save(
        "created",
        {
            "identity": identity,
            "data_source": {"id": data_source["id"], "oddrn": data_source["oddrn"]},
            "upstream_id": upstream_id,
            "job_id": job_id,
            "downstream_id": downstream_id,
            "downstream_name": MARKER + "-orders-clean",
            "term_id": term_id,
            "file_id": file_id,
            "upload_id": upload_id,
            "alert_id": alert["id"],
        },
    )
    save(
        "business",
        {
            "native_form_login": True,
            "wrong_password_rejected": True,
            "upstream_demo_credentials_rejected": True,
            "administrator_permissions": len(permissions),
            "data_source_registered": data_source["id"],
            "entities_ingested": 3,
            "lineage_both_directions": True,
            "term_linked_to_entity": term_id,
            "directory_and_search": True,
            "attachment_chunk_upload_download_bytes_equal": len(content),
            "alert_mail": delivered,
            "alert_visible_in_api": alert["type"],
            "genai_ask_status": genai.status_code,
            "ingestion_alerts_status": unimplemented_status,
            "active_features": features,
            "data_collaboration_disabled": True,
        },
    )


# --------------------------------------------------------------------------- persistent


def persistent():
    wait_ready()
    client = Client()
    login(client)
    assert (RESULTS / "created.json").exists(), "business evidence is missing"
    created = json.loads((RESULTS / "created.json").read_text())
    downstream = created["downstream_id"]

    sources = json_call(client, "GET", "/api/datasources", params={"page": 1, "size": 100})
    assert any(item["id"] == created["data_source"]["id"] for item in sources["items"])
    detail = json_call(client, "GET", f"/api/dataentities/{downstream}")
    assert detail["id"] == downstream
    assert detail["oddrn"] == DOWNSTREAM_ODDRN
    term = json_call(client, "GET", f"/api/terms/{created['term_id']}")
    assert term["name"] == TERM_NAME
    attachments = json_call(client, "GET", f"/api/dataentities/{downstream}/attachments")
    assert any(item["id"] == created["file_id"] for item in attachments["files"])
    content = client.get(f"/api/dataentities/{downstream}/files/{created['file_id']}")
    assert content.status_code == 200 and ATTACHMENT_TEXT.encode() in content.content
    alerts = json_call(
        client,
        "GET",
        f"/api/dataentities/{downstream}/alerts/list",
        params={"page": 1, "size": 50},
    )
    assert any(item["type"] == "DISTRIBUTION_ANOMALY" for item in alerts)
    assert db_one(
        "SELECT count(*) FROM lineage WHERE child_oddrn=%s OR parent_oddrn=%s",
        (DOWNSTREAM_ODDRN, DOWNSTREAM_ODDRN),
    )[0] > 0, "lineage rows missing after restart"
    assert db_one("SELECT count(*) FROM file WHERE name=%s", (ATTACHMENT_NAME,)) == (1,)
    save(
        "persistent",
        {
            "relogin_after_stop_up": True,
            "data_source_entity_terms_lineage_attachment_and_alert_preserved": True,
        },
    )


# --------------------------------------------------------------------------- fresh


def fresh():
    wait_ready()
    client = Client()
    login(client)
    counts = {
        "data_source": db_one("SELECT count(*) FROM data_source")[0],
        "data_entity": db_one("SELECT count(*) FROM data_entity")[0],
        "term": db_one("SELECT count(*) FROM term")[0],
        "file": db_one("SELECT count(*) FROM file")[0],
        "alert": db_one("SELECT count(*) FROM alert")[0],
        "namespace": db_one("SELECT count(*) FROM namespace")[0],
    }
    assert all(value == 0 for value in counts.values()), counts
    assert db_one("SELECT count(*) FROM role WHERE name='Administrator'") == (1,)
    sources = json_call(client, "GET", "/api/datasources", params={"page": 1, "size": 100})
    assert not sources["items"], sources["items"]
    facets = json_call(
        client, "POST", "/api/search", json={"query": MARKER, "filters": {}}
    )
    results = json_call(
        client,
        "GET",
        f"/api/search/{facets['search_id']}/results",
        params={"page": 1, "size": 100},
    )
    assert not results["items"], results["items"]
    save(
        "fresh",
        {
            "business_tables_empty": counts,
            "seed_administrator_can_sign_in": True,
            "administrator_role_present": True,
            "marker_absent_from_search": True,
        },
    )


# --------------------------------------------------------------------------- serena


async def serena():
    probe = json.loads(Path("/workspace/probe.json").read_text())
    probes = probe.get("probes") or [probe]
    languages = []
    async with streamablehttp_client("http://serena.test:9121/mcp") as (read, write, _):
        async with ClientSession(read, write) as client:
            await client.initialize()
            tools = {tool.name for tool in (await client.list_tools()).tools}
            assert not tools & {'search_for_pattern', 'list_memories', 'read_memory'}, tools
            for entry in probes:
                result = await client.call_tool(
                    "find_symbol",
                    {
                        "relative_path": entry["relative_path"],
                        "name_path_pattern": entry["symbol"],
                        "include_body": True,
                    },
                )
                assert not result.isError, result
                matches = [
                    item
                    for content in result.content
                    if content.type == "text"
                    for item in json.loads(content.text)
                ]
                assert matches, (entry, result)
                for match in matches:
                    source = (Path("/source") / match["relative_path"]).read_text()
                    assert match["body"].strip() in source, match["relative_path"]
                languages.append(entry.get("language") or entry["symbol"])
    assert len(languages) >= 2, languages
    save(
        "serena",
        {
            "languages": languages,
            "bodies_match_ground_source": True,
            "runtime_mcp": True,
        },
    )


# --------------------------------------------------------------------------- schema


def schema():
    document = json.loads(Path("/workspace/schema.json").read_text())
    assert document.get("website") == "odd-platform", document.get("website")
    assert document["database"]["engine"] == "postgresql"
    tables = {table["name"]: table for table in document["tables"]}
    assert len(tables) >= 60, len(tables)
    with closing(psycopg2.connect(**DB)) as connection, connection.cursor() as cursor:
        # Compare against the same catalog expression the exporter used
        # (format_type with the attribute typmod), not information_schema's
        # length-less data_type spelling.
        cursor.execute(
            "SELECT c.relname, a.attname, a.attnotnull, "
            "       pg_catalog.format_type(a.atttypid, a.atttypmod) "
            "FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_catalog.pg_attribute a "
            "  ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
            "WHERE n.nspname='public' AND c.relkind IN ('r','p')"
        )
        live_columns = {}
        for table, column, not_null, data_type in cursor.fetchall():
            live_columns.setdefault(table, {})[column] = (
                "NO" if not_null else "YES",
                data_type,
            )
        cursor.execute(
            "SELECT c.relname, a.attname "
            "FROM pg_catalog.pg_constraint con "
            "JOIN pg_catalog.pg_class c ON c.oid = con.conrelid "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord) "
            "  ON true "
            "JOIN pg_catalog.pg_attribute a "
            "  ON a.attrelid = c.oid AND a.attnum = k.attnum "
            "WHERE con.contype='p' AND n.nspname='public' "
            "ORDER BY c.relname, k.ord"
        )
        live_primary = {}
        for table, column in cursor.fetchall():
            live_primary.setdefault(table, []).append(column)
        cursor.execute(
            "SELECT t.relname, i.relname, ix.indisunique "
            "FROM pg_index ix "
            "JOIN pg_class i ON i.oid = ix.indexrelid "
            "JOIN pg_class t ON t.oid = ix.indrelid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "WHERE n.nspname='public'"
        )
        live_indexes = {}
        for table, index, unique in cursor.fetchall():
            live_indexes.setdefault(table, {})[index] = unique
        cursor.execute(
            "SELECT c.relname, rt.relname "
            "FROM pg_catalog.pg_constraint con "
            "JOIN pg_catalog.pg_class c ON c.oid = con.conrelid "
            "JOIN pg_catalog.pg_class rt ON rt.oid = con.confrelid "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE con.contype='f' AND n.nspname='public'"
        )
        live_foreign = {}
        for table, target in cursor.fetchall():
            live_foreign.setdefault(table, set()).add(target)

    for name, table in tables.items():
        assert name in live_columns, f"documented table {name} is missing from PostgreSQL"
        documented = {
            column["name"]: (
                "YES" if column["nullable"] else "NO",
                column["type"],
            )
            for column in table["columns"]
        }
        live = live_columns[name]
        assert set(documented) == set(live), (
            name,
            sorted(set(documented) - set(live)),
            sorted(set(live) - set(documented)),
        )
        for column, (nullable, data_type) in documented.items():
            assert live[column][0] == nullable, (name, column, nullable, live[column])
            assert live[column][1] == data_type, (name, column, data_type, live[column])
        assert table["primary_key"] == live_primary.get(name, []), (
            name,
            table["primary_key"],
            live_primary.get(name),
        )
        documented_indexes = {
            index["name"]: index["unique"] for index in table["indexes"]
        }
        assert documented_indexes == live_indexes.get(name, {}), (
            name,
            documented_indexes,
            live_indexes.get(name),
        )
        documented_foreign = {
            foreign["references_table"] for foreign in table["foreign_keys"]
        }
        assert documented_foreign == live_foreign.get(name, set()), (
            name,
            documented_foreign,
            live_foreign.get(name),
        )
    required = {
        "data_entity",
        "lineage",
        "file",
        "term",
        "data_entity_to_term",
        "alert",
        "data_source",
        "namespace",
        "dataset_field",
        "role",
        "policy",
        "search_entrypoint",
    }
    assert required <= set(tables), sorted(required - set(tables))
    save(
        "schema",
        {
            "tables": len(tables),
            "columns_primary_keys_indexes_and_foreign_keys_match_postgresql": True,
        },
    )


# --------------------------------------------------------------------------- frontend


async def frontend():
    created = json.loads((RESULTS / "created.json").read_text())
    entity_id = created["downstream_id"]
    entity_name = created["downstream_name"]
    wait_ready()
    profile = tempfile.mkdtemp(prefix="wcs-odd-platform-cdp-")
    log_path = RESULTS / "browser-chrome.log"
    RESULTS.mkdir(exist_ok=True)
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
    failures = []
    try:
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
        async with _websocket(pages[0]["webSocketDebuggerUrl"]) as websocket:
            sequence = 0

            async def call(method, params=None):
                nonlocal sequence
                sequence += 1
                identifier = sequence
                await websocket.send(
                    json.dumps({"id": identifier, "method": method, "params": params or {}})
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
                    await asyncio.sleep(0.2)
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
                await asyncio.sleep(0.8)
                return await evaluate("document.documentElement.outerHTML")

            async def screenshot(name):
                data = await call("Page.captureScreenshot", {"format": "png"})
                (RESULTS / (name + ".png")).write_bytes(base64.b64decode(data["data"]))

            async def sign_in():
                await evaluate(
                    """(() => {
                      const user = document.querySelector('input[name="username"]');
                      const password = document.querySelector('input[name="password"]');
                      user.value = "%s";
                      password.value = "%s";
                      user.dispatchEvent(new Event('input', {bubbles: true}));
                      password.dispatchEvent(new Event('input', {bubbles: true}));
                      const form = user.closest('form');
                      form.requestSubmit();
                      return true;
                    })()"""
                    % (USERNAME, PASSWORD)
                )
                await wait(
                    "location.pathname !== '/login' && "
                    "document.querySelector('#root') && "
                    "document.querySelector('#root').innerText.trim().length > 100",
                    "native form sign in",
                )

            await call("Page.enable")
            await call("Runtime.enable")
            await call("Network.enable")
            await call("Network.setCacheDisabled", {"cacheDisabled": True})

            # The login page must be the native username/password form only.
            before_login = len(requests)
            login_html = await navigate("/login")
            login_form = BeautifulSoup(login_html, "html.parser").select_one("form")
            assert login_form is not None, login_html[:2000]
            fields = {
                field.get("name")
                for field in login_form.select("input[name]")
            }
            assert {"username", "password"} <= fields, fields
            providers = await evaluate(
                "document.querySelectorAll("
                "'a[href*=\"oauth2/authorization\"], a[href*=\"ldap\"], "
                "button[data-provider]').length"
            )
            assert providers == 0, providers
            assert "Sign in with" not in login_html
            assert_website_only(requests[before_login:], "login")
            (RESULTS / "browser-login.html").write_text(login_html)
            await screenshot("browser-login")

            await sign_in()
            before_home = len(requests)
            home_html = await navigate(
                "/",
                "document.querySelector('#root').innerText.trim().length > 100",
            )
            assert "Platform" in home_html
            assert_website_only(requests[before_home:], "home")
            (RESULTS / "browser-home.html").write_text(home_html)
            await screenshot("browser-home")

            before_catalog = len(requests)
            await navigate(
                "/search",
                "document.body.innerText.includes('Catalog')",
            )
            assert_website_only(requests[before_catalog:], "catalog")

            # Entity details: the shared surfaces still work, excluded controls do not exist.
            before_entity = len(requests)
            entity_html = await navigate(
                f"/dataentities/{entity_id}/overview",
                "document.body.innerText.includes(%s)" % json.dumps(entity_name),
            )
            await wait(
                "document.body.innerText.includes(%s)"
                % json.dumps(ATTACHMENT_NAME),
                "the attachment list of the retained overview page",
            )
            entity_html = await evaluate("document.documentElement.outerHTML")
            entity_requests = requests[before_entity:]
            assert not [url for url in entity_requests if "/api/genai/" in url]
            assert not [url for url in entity_requests if "/api/datacollaboration/" in url]
            assert_website_only(entity_requests, "entity")
            share = await evaluate(
                "[...document.querySelectorAll('button')]"
                ".filter(b => b.innerText.trim() === 'Share').length"
            )
            assert share == 0, "the Slack Share control must be hidden"
            assert "Open in Slack" not in entity_html
            no_genai = await evaluate(
                "[...document.querySelectorAll('button, a, li')]"
                ".filter(e => /gen\\s*ai|ask\\s*ai/i.test(e.innerText || '')).length"
            )
            assert no_genai == 0, "no Gen AI entry point may be rendered"
            assert ATTACHMENT_NAME in entity_html, (
                "the retained attachments surface must render the uploaded file"
            )
            (RESULTS / "browser-entity.html").write_text(entity_html)
            await screenshot("browser-entity")

            # Management is another full SPA page and must not pull third-party assets.
            before_management = len(requests)
            await navigate(
                "/management/datasources",
                "document.body.innerText.includes('Datasources')",
            )
            assert_website_only(requests[before_management:], "management")

            # The Discussions tab is a Slack-only surface. With data collaboration
            # disabled it must not be rendered, and a direct URL must redirect to
            # the overview page without mounting the discussion UI.
            discussions_tabs = await evaluate(
                "[...document.querySelectorAll('a, button, li')]"
                ".filter(e => (e.innerText || '').trim() === 'Discussions' "
                "&& e.offsetParent !== null).length"
            )
            assert discussions_tabs == 0, "the Slack-only Discussions tab must not be visible"
            before_discussions = len(requests)
            discussions_html = await navigate(
                f"/dataentities/{entity_id}/discussions",
                "location.pathname.endsWith('/overview')",
            )
            discussions_html = await evaluate("document.documentElement.outerHTML")
            discussions_requests = requests[before_discussions:]
            assert not [
                url for url in discussions_requests if "/api/datacollaboration/" in url
            ], discussions_requests
            assert "Select a message to see discussions" not in discussions_html
            assert "Open in Slack" not in discussions_html
            assert_website_only(discussions_requests, "discussions-redirect")
            (RESULTS / "browser-discussions.html").write_text(discussions_html)
            await screenshot("browser-discussions")

            (RESULTS / "browser-network.json").write_text(
                json.dumps(
                    {"requests": requests, "responses": responses, "failures": failures},
                    indent=2,
                )
            )
            save(
                "frontend",
                {
                    "native_login_form_only": True,
                    "no_oauth_or_ldap_buttons": True,
                    "genai_has_no_entry_point_and_no_request": True,
                    "share_and_open_in_slack_hidden": True,
                    "discussions_tab_hidden_and_direct_url_redirects": True,
                    "all_page_requests_stay_on_website_test": True,
                    "attachments_surface_still_renders_uploaded_file": True,
                    "screenshots": [
                        "browser-login.png",
                        "browser-home.png",
                        "browser-entity.png",
                        "browser-discussions.png",
                    ],
                },
            )
    finally:
        process.terminate()
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
        log.close()



def assert_website_only(urls, label):
    """Every browser request must stay on the internal website origin."""
    for url in urls:
        parsed = urlparse(url)
        if parsed.scheme in ("data", "blob", "about"):
            continue
        assert parsed.hostname == "website.test", (label, url)

def _websocket(url):
    import websockets

    return websockets.connect(url, max_size=40_000_000)


# --------------------------------------------------------------------------- entry


def run():
    mode = sys.argv[1]
    RESULTS.mkdir(exist_ok=True)
    if mode == "serena":
        asyncio.run(serena())
    elif mode == "frontend":
        asyncio.run(frontend())
    else:
        globals()[mode]()


if __name__ == "__main__":
    run()
