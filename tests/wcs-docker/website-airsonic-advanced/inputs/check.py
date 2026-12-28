"""Airsonic-Advanced acceptance checks executed inside the Ground container.

The site is a single Spring MVC/JSP process backed by PostgreSQL.  Every
business assertion goes through the application's native HTML forms and
Subsonic REST API; the database is only read to confirm that the native
commands produced their records.  The initial administrator is created by
Liquibase with the migration-default password ``admin``; the image initializer
rotates it to the public value from ``provided_resource_values.json`` and
deletes the migration-seeded ``legacynoop`` credential.

Modes: network, business, persistent, fresh, serena, export.
"""

import asyncio
import fnmatch
import html
import json
import re
import socket
import sys
import time
from pathlib import Path

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from website_checks import browser, database, form, request, save, session

BASE = "http://website.test"
ADMIN = "admin"
ADMIN_PASSWORD = "example-website-password"
MIGRATION_PASSWORD = "admin"
# Titles of real recordings in the offline library (docker/websites/airsonic-advanced/test_media).
PROBE_TITLES = {
    "Waltz no. 18 in E-flat major, Op. posth.",
    "Waltz no. 19 in A minor, Op. posth.",
    "Waltz Op. 70 no. 2 in F minor",
    "Waltz in E minor, B 56",
    "Waltz in A-flat major, Op. 64 No. 3",
    "Waltz in B minor, Op. 69 No. 2",
    "Waltz in C-sharp minor, Op. 64 No. 2",
    "The Wiener Schnitzel Waltz",
}
MEMBER = "member1"
MEMBER_EMAIL = "member1@mail.test"
MEMBER_PASSWORD = "member1-example-password"
MARKER = "wcs-airsonic-advanced-marker"
REST_VERSION = "1.15.0"
REST_CLIENT = "wcs-acceptance"
RESULTS = Path("/workspace/results")
EXPORT_DIR = Path("/workspace/export")
MAIL_URL = (
    "http://mail.test/api/hacker/v1/mailboxes/"
    + MEMBER_EMAIL
    + "/messages?per_page=1024"
)
EXTERNAL_HOSTS = (
    "last.fm",
    "audioscrobbler.com",
    "chartlyrics.com",
    "listenbrainz.org",
    "podcastindex.org",
    "musicbrainz.org",
    "allmusic.com",
    "api.github.com",
)


def payload(response):
    document = response.json()
    if isinstance(document, dict) and "subsonic-response" in document:
        return document["subsonic-response"]
    if isinstance(document, dict) and "subsonicResponse" in document:
        return document["subsonicResponse"]
    return document


def basic(username, password):
    client = session()
    client.auth = (username, password)
    client.headers["Accept"] = "application/json"
    return client


def rest(client, operation, **params):
    params.setdefault("v", REST_VERSION)
    params.setdefault("c", REST_CLIENT)
    params.setdefault("f", "json")
    return payload(
        request(client, "GET", "/rest/" + operation, params=params)
    )


def credential_status(username, password):
    response = session().get(
        BASE + "/rest/ping",
        params={
            "u": username,
            "p": password,
            "v": REST_VERSION,
            "c": REST_CLIENT,
            "f": "json",
        },
    )
    return response.status_code, payload(response)


def rest_status(client, operation, **params):
    """Return (HTTP status, parsed body) without asserting success."""
    params.setdefault("v", REST_VERSION)
    params.setdefault("c", REST_CLIENT)
    params.setdefault("f", "json")
    response = client.get(BASE + "/rest/" + operation, params=params)
    try:
        body = payload(response)
    except ValueError:
        body = {"raw": response.text[:300]}
    return response.status_code, body


def as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def login(username, password):
    client = session()
    response = form(
        client,
        "/login",
        {"j_username": username, "j_password": password},
    )
    assert "/index" in str(response.url), (username, response.url)
    return client


def login_fails(username, password):
    client = session()
    response = form(
        client,
        "/login",
        {"j_username": username, "j_password": password},
    )
    assert "/index" not in str(response.url), (
        "unexpected successful login",
        username,
        response.url,
    )
    return response


def page(client, path):
    response = request(client, "GET", path)
    assert "/login" not in str(response.url) or path.startswith("/login"), (
        path,
        response.url,
    )
    return response


def songs(client, query="Waltz"):
    result = rest(
        client,
        "search3",
        query=query,
        artistCount=0,
        albumCount=0,
        songCount=50,
    )
    assert result.get("status") == "ok", result
    return as_list((result.get("searchResult3") or {}).get("song"))


def user_row(username):
    rows = database(
        "SELECT username,email,roles FROM users WHERE username=%s", (username,)
    )
    return rows[0] if rows else None


def roles_of(row):
    roles = row[2]
    if isinstance(roles, str):
        roles = json.loads(roles)
    return set(roles or [])


def role_set(username):
    row = user_row(username)
    assert row is not None, username
    return roles_of(row)


def mail_messages():
    client = session()
    response = client.get(MAIL_URL)
    if response.status_code == 404:
        return {"total": 0, "messages": []}
    response.raise_for_status()
    document = response.json()
    document.setdefault("messages", [])
    return document


def network():
    for host in ("website.test", "mail.test", "serena.test", "database"):
        assert socket.gethostbyname(host), host
    assert database("SELECT current_database(),current_user") == [
        ("website", "website")
    ]

    anonymous = session()
    login_page = anonymous.get(BASE + "/login")
    assert login_page.status_code == 200, login_page.status_code
    assert "_csrf" in login_page.text

    root = anonymous.get(BASE + "/")
    assert root.status_code == 401, root.status_code
    assert "basic" in (root.headers.get("www-authenticate") or "").lower(), (
        root.headers.get("www-authenticate")
    )
    assert not root.headers.get("Strict-Transport-Security")

    unauth_status, unauth_body = rest_status(anonymous, "ping")
    assert unauth_status == 200, unauth_status
    assert unauth_body.get("status") == "failed", unauth_body

    admin = basic(ADMIN, ADMIN_PASSWORD)
    assert rest(admin, "ping").get("status") == "ok"
    save(
        "network",
        {
            "dns": True,
            "database": "website/website",
            "login_page": 200,
            "anonymous_root_basic_401": True,
            "hsts": False,
            "anonymous_ping_native_failed": unauth_status,
            "authenticated_ping": "ok",
        },
    )


def business():
    admin = login(ADMIN, ADMIN_PASSWORD)
    api = basic(ADMIN, ADMIN_PASSWORD)
    assert role_set(ADMIN) == {
        "SHARE",
        "PLAYLIST",
        "ADMIN",
        "SETTINGS",
        "JUKEBOX",
        "UPLOAD",
        "COVERART",
        "COMMENT",
        "DOWNLOAD",
        "PODCAST",
        "STREAM",
    }
    assert user_row(ADMIN)[1] is None

    # The offline library's real recordings: six waltzes in four formats.
    waltzes = songs(api)
    assert len(waltzes) >= 6, waltzes
    titles = {song.get("title") for song in waltzes}
    assert PROBE_TITLES <= titles, titles
    by_title = {song.get("title"): song for song in waltzes}
    song_id = by_title["Waltz no. 18 in E-flat major, Op. posth."]["id"]
    assert by_title["Waltz no. 18 in E-flat major, Op. posth."].get("artist") == "Aya Higuchi"
    assert (
        by_title["Waltz no. 18 in E-flat major, Op. posth."].get("album")
        == "Musopen: The Complete Works of Frédéric Chopin"
    )
    assert by_title["Waltz in C-sharp minor, Op. 64 No. 2"].get("suffix") == "oga"
    assert by_title["The Wiener Schnitzel Waltz"].get("suffix") == "mp3"

    created = rest(
        api,
        "createUser",
        username=MEMBER,
        password=MEMBER_PASSWORD,
        email=MEMBER_EMAIL,
        streamRole="true",
        settingsRole="true",
        downloadRole="true",
        shareRole="true",
    )
    assert created.get("status") == "ok", created

    users = as_list(rest(api, "getUsers").get("users", {}).get("user"))
    member = next(user for user in users if user.get("username") == MEMBER)
    assert member.get("email") == MEMBER_EMAIL, member
    assert not member.get("adminRole"), member
    for role in ("streamRole", "settingsRole", "downloadRole", "shareRole"):
        assert member.get(role), (role, member)
    assert not member.get("podcastRole"), member
    assert not member.get("uploadRole"), member

    detail = rest(api, "getUser", username=MEMBER).get("user") or {}
    assert detail.get("email") == MEMBER_EMAIL, detail

    member_session = login(MEMBER, MEMBER_PASSWORD)
    member_api = basic(MEMBER, MEMBER_PASSWORD)
    assert member_session.get(BASE + "/userSettings").status_code == 403
    member_status, member_body = rest_status(member_api, "getUsers")
    assert member_status == 200 and member_body.get("status") == "failed", (
        member_status,
        member_body,
    )
    assert (member_body.get("error") or {}).get("code") == 50, member_body
    denied_status, denied_body = rest_status(
        member_api,
        "createUser",
        username="forbidden",
        password="forbidden-password",
        email="forbidden@mail.test",
    )
    assert denied_status == 200 and denied_body.get("status") == "failed", (
        denied_status,
        denied_body,
    )
    assert (denied_body.get("error") or {}).get("code") == 50, denied_body
    assert user_row("forbidden") is None

    playlist = rest(
        api,
        "createPlaylist",
        name=MARKER,
        songId=str(song_id),
    )
    assert playlist.get("status") == "ok", playlist
    playlists = as_list(
        rest(api, "getPlaylists").get("playlists", {}).get("playlist")
    )
    marker = next(row for row in playlists if row.get("name") == MARKER)
    assert marker.get("owner") in (ADMIN, None), marker
    playlist_id = marker["id"]
    detail_playlist = rest(api, "getPlaylist", id=str(playlist_id)).get(
        "playlist"
    ) or {}
    assert as_list(detail_playlist.get("entry")), detail_playlist
    assert db_playlist_count() == 1

    stream = api.get(
        BASE + "/rest/stream",
        params={"id": song_id, "v": REST_VERSION, "c": REST_CLIENT},
        headers={"Accept": "*/*"},
    )
    assert stream.status_code == 200, stream.status_code
    assert len(stream.content) > 1000, len(stream.content)
    assert "json" not in (stream.headers.get("content-type") or ""), (
        stream.headers.get("content-type")
    )
    download = api.get(
        BASE + "/rest/download",
        params={"id": song_id, "v": REST_VERSION, "c": REST_CLIENT},
        headers={"Accept": "*/*"},
    )
    assert download.status_code == 200, download.status_code
    assert len(download.content) > 1000, len(download.content)
    assert "attachment" in (download.headers.get("content-disposition") or ""), (
        download.headers.get("content-disposition")
    )

    mail_before = mail_messages()
    before = {str(message.get("uid")) for message in mail_before["messages"]}
    recover = form(session(), "/recover", {"usernameOrEmail": MEMBER_EMAIL})
    assert MEMBER_EMAIL in recover.text, recover.text[:1000]
    recovery = wait_for_recovery_mail(before)
    assert recovery["subject"] == "Airsonic Password", recovery
    assert recovery["username"] == MEMBER, recovery
    # The native template contains Username/Password only: no HTTP link and no
    # token.  The operation is completed by authenticating with the new
    # password read from this newly delivered message.
    assert not recovery["links"], recovery["links"]
    login(MEMBER, MEMBER_PASSWORD)
    login(MEMBER, recovery["password"])

    frontend(admin, song_id, playlist_id)
    browser("/login")
    save(
        "business",
        {
            "admin_roles": 11,
            "library_probe_songs": sorted(titles),
            "member_created_with_native_rest": True,
            "member_roles": sorted(
                role
                for role in ("streamRole", "settingsRole", "downloadRole", "shareRole")
                if member.get(role)
            ),
            "non_admin_userSettings": 403,
            "non_admin_rest": "not_authorized",
            "playlist": marker.get("name"),
            "playlist_id": playlist_id,
            "playlist_db_records": db_playlist_count(),
            "stream_bytes": len(stream.content),
            "download_bytes": len(download.content),
            "mail_total_before": mail_before.get("total"),
            "mail_uids_before": sorted(before),
            "recovery_mail_uid": recovery["uid"],
            "recovery_mail_subject": recovery["subject"],
            "recovery_mail_username": recovery["username"],
            "recovery_mail_recipients": recovery["recipients"],
            "recovery_mail_body": recovery["text"][:2000],
            "recovery_mail_http_links": recovery["links"],
            "recovery_completed_by_login": True,
            "member_password_after_recovery": recovery["password"],
            "old_password_still_accepted": True,
        },
    )


def db_playlist_count():
    return database("SELECT count(*) FROM playlist WHERE name=%s", (MARKER,))[0][0]


def wait_for_recovery_mail(before, timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for message in mail_messages()["messages"]:
            uid = str(message.get("uid"))
            if uid in before:
                continue
            body = html.unescape(
                (message.get("text") or "") + "\n" + (message.get("html") or "")
            )
            subject = message.get("subject") or ""
            if "Airsonic Password" not in subject and "Airsonic Password" not in body:
                continue
            username = re.search(r"Username:\s*([^\s<]+)", body)
            password = re.search(r"Password:\s*([A-Za-z0-9]{32})", body)
            if username and password:
                recipients = message.get("to") or []
                assert recipients, ("recovery mail has no recipient", message)
                assert MEMBER_EMAIL in json.dumps(recipients), recipients
                return {
                    "uid": uid,
                    "subject": subject,
                    "username": username.group(1),
                    "password": password.group(1),
                    "recipients": recipients,
                    "text": message.get("text") or "",
                    "links": re.findall(
                        r"https?://[^\s\"'<>]+", body
                    ),
                }
        time.sleep(1)
    raise AssertionError("The newly triggered password-recovery mail did not arrive")


def frontend(admin, song_id, playlist_id):
    dom = {}
    top = page(admin, "/top").text
    dom["top"] = top
    assert "podcastChannels" not in top, "Podcast navigation entry is still rendered"
    for retained in (
        "home.view",
        "nowPlaying.view",
        "starred.view",
        "playlists.view",
        "bookmarks.view",
        "search.view",
    ):
        assert retained in top, (retained, top[:2000])

    settings = page(admin, "/generalSettings").text
    dom["generalSettings"] = settings
    for removed in ("dlnaSettings.view", "sonosSettings.view", "podcastSettings.view"):
        assert removed not in settings, removed
    for retained in ("generalSettings.view", "personalSettings.view", "userSettings.view"):
        assert retained in settings, retained

    cover = page(admin, "/changeCoverArt?id=%s" % song_id).text
    dom["changeCoverArt"] = cover
    assert "last.fm" not in cover.lower() and "lastfm" not in cover.lower(), (
        "Last.fm cover-art search is still rendered"
    )
    assert "/app/coverart/search" not in cover, (
        "cover-art page still asks the external provider"
    )
    assert re.search(r"name=['\"]url['\"]", cover), "manual cover-art URL form is missing"

    right = page(admin, "/right").text
    dom["right"] = right
    assert "lyrics" not in right.lower(), "lyrics link is still rendered in the right panel"

    personal_text = page(admin, "/personalSettings").text
    dom["personalSettings"] = personal_text
    personal = personal_text.lower()
    for removed in (
        "showartistinfoenabled",
        "artistinfo",
        "finalversionnotificationenabled",
        "lastfmenabled",
        "listenbrainzenabled",
        "podcastindexenabled",
    ):
        assert removed not in personal, removed

    # Entry points that need a third party or a device outside the application
    # are gone from the interface; the pages themselves still load.
    third_party_entries = {
        "/advancedSettings": ("captchaenabled", "recaptchasitekey", "ldapurl", "ldapautoshadowing"),
        "/userSettings?userIndex=0": ("jukeboxrole", "podcastrole", "ldapauthenticated"),
        "/more": ("airsonic.github.io/docs/apps", "go to podcasts"),
        "/playerSettings": ("external player", "jukebox"),
        "/transcodingSettings": ('name="jukeboxcommand" size',),
        "/databaseSettings": ('type="file"', "importdb", "require a restart"),
        "/playQueue": ("chromecast",),
    }
    for path, removed in third_party_entries.items():
        text = page(admin, path).text
        dom["third-party-" + path.strip("/").replace("?", "-")] = text
        assert "<body" in text, (path, text[:500])
        leaked = [item for item in removed if item in text.lower()]
        assert not leaked, (path, leaked)

    lyrics = page(admin, "/lyrics").text
    dom["lyrics"] = lyrics
    assert "/app/lyrics/get" not in lyrics, (
        "lyrics page still requests the external provider"
    )

    playlist_page = page(admin, "/playlist?id=%s" % playlist_id).text
    dom["playlist"] = playlist_page
    assert "createShare.view" in playlist_page, "share entry is missing"
    assert "download.view" in playlist_page, "playlist download entry is missing"
    assert "playlists.view" in playlist_page

    # The pages behind the retained top navigation must still load and be
    # usable, not merely be present as links in the frame header.
    retained_pages = {
        "home": "/home",
        "nowPlaying": "/nowPlaying",
        "starred": "/starred",
        "playlists": "/playlists",
        "bookmarks": "/bookmarks",
        "search": "/search",
    }
    for name, path in retained_pages.items():
        text = page(admin, path).text
        dom["retained-" + name] = text
        assert "<body" in text, (path, text[:500])

    for path in ("/lyrics", "/podcastChannels", "/podcastSettings", "/dlnaSettings", "/sonosSettings"):
        text = page(admin, path).text
        dom[path.strip("/")] = text
        lowered = text.lower()
        leaked = [host for host in EXTERNAL_HOSTS if host in lowered]
        assert not leaked, (path, leaked)
    # Direct requests to excluded REST operations must not start the removed
    # feature flows; these two are hard-coded error responses in the runtime.
    for operation, expected_status in (
        ("getChatMessages", 410),
        ("getVideoInfo", 501),
        ("getCaptions", 501),
    ):
        assert (
            basic(ADMIN, ADMIN_PASSWORD).get(
                BASE + "/rest/" + operation
            ).status_code
            == expected_status
        ), operation

    folder = RESULTS / "dom"
    folder.mkdir(parents=True, exist_ok=True)
    for name, html in dom.items():
        (folder / (name + ".html")).write_text(html)
    save(
        "frontend",
        {
            "dom_files": sorted(name + ".html" for name in dom),
            "external_hosts_scanned": list(EXTERNAL_HOSTS),
            "excluded_pages_without_external_hosts": [
                "/lyrics",
                "/podcastChannels",
                "/podcastSettings",
                "/dlnaSettings",
                "/sonosSettings",
            ],
            "retained_navigation": [
                "home.view",
                "nowPlaying.view",
                "starred.view",
                "playlists.view",
                "bookmarks.view",
                "search.view",
            ],
            "retained_pages_loaded": sorted(retained_pages.values()),
            "excluded_rest_operations": {
                "getChatMessages": 410,
                "getVideoInfo": 501,
                "getCaptions": 501,
            },
        },
    )


def persistent():
    saved = json.loads((RESULTS / "business.json").read_text())
    login(ADMIN, ADMIN_PASSWORD)
    api = basic(ADMIN, ADMIN_PASSWORD)
    login_fails(ADMIN, MIGRATION_PASSWORD)
    status, body = credential_status(ADMIN, MIGRATION_PASSWORD)
    assert status == 200 and body.get("status") == "failed", body
    playlists = as_list(
        rest(api, "getPlaylists").get("playlists", {}).get("playlist")
    )
    assert any(row.get("name") == MARKER for row in playlists), playlists
    assert db_playlist_count() == 1
    assert user_row(MEMBER) is not None
    login(MEMBER, saved["member_password_after_recovery"])
    assert len(role_set(ADMIN)) == 11
    assert user_row(ADMIN)[1] is None
    save(
        "persistent",
        {
            "marker_playlist": True,
            "member_user": True,
            "recovered_member_password": True,
            "admin_public_password": True,
            "migration_password_rejected": True,
            "initializer_did_not_overwrite_runtime_state": True,
        },
    )


def fresh():
    assert db_playlist_count() == 0
    assert user_row(MEMBER) is None
    admin_row = user_row(ADMIN)
    assert admin_row is not None
    assert admin_row[1] is None, admin_row
    assert len(roles_of(admin_row)) == 11, admin_row
    encoders = {
        row[0]
        for row in database(
            "SELECT encoder FROM user_credentials WHERE username=%s", (ADMIN,)
        )
    }
    assert "legacynoop" not in encoders, encoders
    assert any(encoder.startswith("bcrypt") for encoder in encoders), encoders
    folders = {
        row[0]: row[1]
        for row in database("SELECT name,path FROM music_folder")
    }
    assert folders.get("Music") == "/var/music", folders
    assert folders.get("Podcasts") == "/var/podcasts", folders

    login(ADMIN, ADMIN_PASSWORD)
    api = basic(ADMIN, ADMIN_PASSWORD)
    login_fails(ADMIN, MIGRATION_PASSWORD)
    status, body = credential_status(ADMIN, MIGRATION_PASSWORD)
    assert status == 200 and body.get("status") == "failed", body
    titles = {song.get("title") for song in songs(api)}
    assert PROBE_TITLES <= titles, titles
    save(
        "fresh",
        {
            "marker_playlist_absent": True,
            "member_absent": True,
            "admin_eleven_roles": True,
            "admin_email_unset": True,
            "legacy_credential_absent": sorted(encoders),
            "music_folders": folders,
            "library_probe_songs": sorted(titles),
        },
    )


async def serena():
    probe = json.loads(Path("/workspace/probe.json").read_text())
    async with streamablehttp_client("http://serena.test:9121/mcp") as (read, write, _):
        async with ClientSession(read, write) as client:
            await client.initialize()
            tools = await client.list_tools()
            names = {tool.name for tool in tools.tools}
            assert {
                "search_for_pattern",
                "list_memories",
                "read_memory",
            }.isdisjoint(names), names
            assert "find_symbol" in names, names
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
                source = Path("/source") / entry["relative_path"]
                assert entry["body"].strip() in source.read_text()
            save(
                "serena",
                {
                    "symbol": probe["symbol"],
                    "relative_path": probe["relative_path"],
                    "matches": len(entries),
                    "bodies_match_ground_source": True,
                    "excluded_tools_absent": True,
                },
            )


def apply_exclusions(rows, rules):
    kept = []
    for endpoint in rows:
        row = dict(endpoint)
        methods = list(row["methods"])
        for rule in rules:
            if fnmatch.fnmatchcase(row["path"], rule["path"]):
                removed = (
                    {method.upper() for method in rule["methods"]}
                    if "methods" in rule
                    else {method.upper() for method in methods}
                )
                methods = [method for method in methods if method.upper() not in removed]
        if methods:
            row["methods"] = methods
            kept.append(row)
    return kept


def export():
    raw = json.loads((EXPORT_DIR / "endpoints.raw.json").read_text())
    endpoints = json.loads((EXPORT_DIR / "endpoints.json").read_text())
    schema = json.loads((EXPORT_DIR / "schema.json").read_text())
    rules = json.loads(
        (
            Path("/workspace")
            / "check-endpoint-exclusions.json"
        ).read_text()
    )
    assert raw["version"] == 1 and raw["website"] == "airsonic-advanced"
    assert endpoints["version"] == 1 and endpoints["website"] == "airsonic-advanced"
    assert raw["endpoints"] and endpoints["endpoints"]

    for row in raw["endpoints"]:
        assert row["path"].startswith("/"), row
        assert isinstance(row["methods"], list), row
        if not row["methods"]:
            assert any(
                fnmatch.fnmatchcase(row["path"], rule["path"]) for rule in rules
            ), ("native mapping without methods and without exclusion", row)
        assert row.get("handler"), row
        conditions = (row.get("details") or {}).get("requestMappingConditions")
        assert isinstance(conditions, dict), row
        assert conditions.get("patterns"), row
    handlers = raw.get("non_annotated_handlers") or []
    assert handlers, "non-annotated handlers are not recorded"
    assert all(handler.get("handler") for handler in handlers), handlers

    assert apply_exclusions(raw["endpoints"], rules) == endpoints["endpoints"]

    hits = [0] * len(rules)
    removed = [0] * len(rules)
    for row in raw["endpoints"]:
        for index, rule in enumerate(rules):
            if not fnmatch.fnmatchcase(row["path"], rule["path"]):
                continue
            hits[index] += 1
            if "methods" in rule:
                selected = {method.upper() for method in rule["methods"]}
                if any(method.upper() in selected for method in row["methods"]):
                    removed[index] += 1
    for index, rule in enumerate(rules):
        assert hits[index] > 0, ("unmatched exclusion", index, rule["path"])
        if "methods" in rule:
            assert removed[index] > 0, ("method exclusion removes nothing", index)

    kept = {(row["path"], method) for row in endpoints["endpoints"] for method in row["methods"]}
    for row in raw["endpoints"]:
        for index, rule in enumerate(rules):
            if not fnmatch.fnmatchcase(row["path"], rule["path"]):
                continue
            remaining = set(row["methods"])
            for other in rules:
                if not fnmatch.fnmatchcase(row["path"], other["path"]):
                    continue
                selected = (
                    {method.upper() for method in other["methods"]}
                    if "methods" in other
                    else set(remaining)
                )
                remaining -= selected
            for method in remaining:
                assert (row["path"], method) in kept, (row["path"], method)

    paths = {row["path"] for row in endpoints["endpoints"]}
    for retained in (
        "/index",
        "/login",
        "/recover",
        "/rest/ping",
        "/rest/search3",
        "/rest/stream",
        "/rest/download",
        "/rest/createPlaylist",
        "/rest/createUser",
        "/rest/changePassword",
        "/captions",
        "/ext/captions",
    ):
        assert retained in paths, retained
    for excluded in (
        "/lyrics",
        "/podcastChannels",
        "/dlnaSettings",
        "/sonosSettings",
        "/rest/scrobble",
        "/rest/getLyrics",
        "/rest/getChatMessages",
        "/rest/getVideoInfo",
        "/error",
    ):
        assert excluded not in paths, excluded
    actuator = [row for row in raw["endpoints"] if row["path"].startswith("/actuator")]
    assert len(actuator) == 12, len(actuator)
    assert not any(path.startswith("/actuator") for path in paths)

    assert schema["version"] == 1 and schema["website"] == "airsonic-advanced"
    assert schema["database"]["engine"] == "postgresql", schema["database"]
    live_tables = {
        (schema_name, table_name)
        for schema_name, table_name in database(
            "SELECT table_schema,table_name FROM information_schema.tables "
            "WHERE table_schema NOT IN ('pg_catalog','information_schema') "
            "AND table_schema NOT LIKE 'pg_toast%' "
            "AND table_type IN ('BASE TABLE','PARTITIONED TABLE')",
            None,
        )
    }
    exported = {(table["schema"], table["name"]) for table in schema["tables"]}
    assert exported == live_tables, exported ^ live_tables
    assert len(live_tables) == 36, len(live_tables)
    for table in schema["tables"]:
        qualified = '"%s"."%s"' % (table["schema"], table["name"])
        columns = database(
            "SELECT column_name,is_nullable FROM information_schema.columns "
            "WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position",
            (table["schema"], table["name"]),
        )
        assert [column[0] for column in columns] == [
            column["name"] for column in table["columns"]
        ], table["name"]
        assert [column[1] for column in columns] == [
            "YES" if column["nullable"] else "NO" for column in table["columns"]
        ], table["name"]
        primary = [
            row[0]
            for row in database(
                "SELECT a.attname FROM pg_catalog.pg_constraint c "
                "JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, ordinal) ON true "
                "JOIN pg_catalog.pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.attnum "
                "WHERE c.conrelid=%s::regclass AND c.contype='p' ORDER BY k.ordinal",
                (qualified,),
            )
        ]
        assert primary == table["primary_key"], (table["name"], primary)
    save(
        "export",
        {
            "endpoints": len(endpoints["endpoints"]),
            "raw_endpoints": len(raw["endpoints"]),
            "actuator_endpoints": len(actuator),
            "exclusion_rules": len(rules),
            "non_annotated_handlers": len(handlers),
            "tables": len(live_tables),
            "schema_matches_catalog": True,
        },
    )


def run(functions):
    mode = sys.argv[1]
    if mode == "serena":
        asyncio.run(functions["serena"]())
    else:
        functions[mode]()


if __name__ == "__main__":
    run(globals())
