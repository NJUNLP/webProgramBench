"""Real Redmine checks, executed inside the experiment ground container.

Modes
-----
network     DNS, PostgreSQL connectivity/version, HTTP entry point
business    native login/registration/activation, project/issue/wiki/news/
            document/forum/time/attachment records, native SMTP and the
            password-reset HTTP token flow
browser-reset focused retained-instance actual emailed form submission in Chrome
excluded    excluded UI entries and direct URLs (403 gates vs. filtered export)
api         JSON representation boundary with rest_api_enabled=0
schema      exported schema.json against an independent PostgreSQL catalog query
persistent  business markers survive stop/up and the initializer does not
            overwrite changed accounts
fresh       a website-only down -v removes the markers and restores the seed
serena      real MCP find_symbol against /source for the only target language

Every run re-authenticates in a fresh cookie jar; durable evidence (password,
ids, hashes, mail events) is kept in /workspace/results/state.json.
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from http.cookiejar import CookieJar
from pathlib import Path

from bs4 import BeautifulSoup
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

BASE = "http://website.test"
MAIL = "http://mail.test/api/hacker/v1"
RESULTS = Path("/workspace/results")
FIXTURES = Path("/workspace/fixtures")
STATE_FILE = RESULTS / "state.json"

VALUES = json.loads(Path("/workspace/values.json").read_text())["resources"][
    "InitialAdministratorAccount"
]
ADMIN_LOGIN = VALUES["INITIAL_ADMIN_LOGIN"]
ADMIN_EMAIL = VALUES["INITIAL_ADMIN_EMAIL"]
INITIAL_ADMIN_PASSWORD = VALUES["INITIAL_ADMIN_PASSWORD"]

PROJECT_IDENTIFIER = "wcs-redmine-project"
PROJECT_NAME = "WCS Redmine project"
PRIVATE_IDENTIFIER = "wcs-redmine-private"
ISSUE_SUBJECT = "WCS Redmine issue marker"
JOURNAL_NOTE = "WCS Redmine journal note marker"
WIKI_TITLE = "WCS-Redmine-Wiki"
WIKI_TEXT = "WCS Redmine wiki marker text"
NEWS_TITLE = "WCS Redmine news marker"
DOCUMENT_TITLE = "WCS Redmine document marker"
BOARD_NAME = "WCS Redmine board"
TOPIC_SUBJECT = "WCS Redmine forum topic marker"
TIME_COMMENT = "WCS Redmine time entry marker"
USER_LOGIN = "wcs_reporter"
USER_MAIL = "wcs-reporter@mail.test"
USER_PASSWORD = "example-wcs-reporter-password"
RESET_PASSWORD = "example-redmine-reset-password"
PROFILE_FIRSTNAME = "WcsAdmin"
ATTACHMENTS = ("wcs-redmine.png", "wcs-redmine.pdf", "wcs-redmine.docx")


class Response:
    def __init__(self, url, status, body, headers):
        self.url = url
        self.status = status
        self.body = body
        # Header names are case-insensitive. Python returns them lowercase for
        # HTTPError responses, so normalize the mapping once and use lowercase
        # keys everywhere.
        self.headers = {str(key).lower(): value for key, value in headers.items()}

    @property
    def text(self):
        return self.body.decode("utf-8", "replace")

    def soup(self):
        return BeautifulSoup(self.text, "html.parser")


def save(name, data):
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{name}.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2)
    )
    print(json.dumps(data, ensure_ascii=False), flush=True)


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {}


def save_state(state):
    RESULTS.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2))


def opener():
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(CookieJar())
    )


def http(session, method, path, data=None, headers=None, timeout=180):
    url = path if path.startswith("http") else BASE + path
    payload = None
    merged = {"User-Agent": "wcs-redmine-check"}
    if data is not None:
        payload = urllib.parse.urlencode(data).encode()
        merged["Content-Type"] = "application/x-www-form-urlencoded"
        merged["Origin"] = BASE
        merged["Referer"] = BASE + "/"
    merged.update(headers or {})
    request = urllib.request.Request(url, data=payload, method=method, headers=merged)
    try:
        response = session.open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        response = error
    return Response(
        response.geturl(),
        getattr(response, "status", response.code),
        response.read(),
        dict(response.headers),
    )


def http_multipart(session, method, path, fields, files, timeout=180):
    boundary = "----wcsredmine" + hashlib.sha1(os.urandom(16)).hexdigest()
    parts = []
    for name, value in fields:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
            + str(value).encode()
            + b"\r\n"
        )
    for name, filename, content, content_type in files:
        parts.append(
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; '
                f'filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n'
            ).encode()
            + content
            + b"\r\n"
        )
    body = b"".join(parts) + f"--{boundary}--\r\n".encode()
    request = urllib.request.Request(
        BASE + path,
        data=body,
        method=method,
        headers={
            "User-Agent": "wcs-redmine-check",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Origin": BASE,
            "Referer": BASE + "/",
        },
    )
    try:
        response = session.open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        response = error
    return Response(
        response.geturl(),
        getattr(response, "status", response.code),
        response.read(),
        dict(response.headers),
    )


def form_values(form):
    data = []
    for element in form.select("input[name]"):
        if element.has_attr("disabled"):
            continue
        kind = (element.get("type") or "text").lower()
        if kind in ("submit", "button", "image", "reset", "file"):
            continue
        if kind in ("checkbox", "radio") and not element.has_attr("checked"):
            continue
        data.append((element["name"], element.get("value", "")))
    for select in form.select("select[name]"):
        if select.has_attr("disabled"):
            continue
        options = select.select("option")
        chosen = [option for option in options if option.has_attr("selected")]
        if select.has_attr("multiple"):
            for option in chosen:
                data.append((select["name"], option.get("value", "")))
        else:
            option = (chosen or [o for o in options if o.get("value")])[:1]
            if option:
                data.append((select["name"], option[0].get("value", "")))
    for textarea in form.select("textarea[name]"):
        data.append((textarea["name"], textarea.text))
    return data


def set_value(data, name, values):
    if not isinstance(values, (list, tuple)):
        values = [values]
    data[:] = [(key, value) for key, value in data if key != name]
    for value in values:
        data.append((name, "" if value is None else str(value)))


def remove_value(data, name):
    data[:] = [(key, value) for key, value in data if key != name]


def find_form(document, field):
    for form in document.select("form"):
        if form.select_one(f'[name="{field}"]'):
            return form
    raise AssertionError(f"no form contains {field!r}")


def option_value(form, name, text):
    select = form.select_one(f'select[name="{name}"]')
    assert select is not None, name
    for option in select.select("option"):
        if option.get_text(strip=True) == text:
            return option.get("value", "")
    raise AssertionError(f"{name} has no option {text!r}")


def csrf_token(document):
    meta = document.select_one('meta[name="csrf-token"]')
    if meta is not None:
        return meta["content"]
    hidden = document.select_one('input[name="authenticity_token"]')
    assert hidden is not None, "no CSRF token"
    return hidden.get("value", "")


def sudo_if_needed(session, response, password):
    for _ in range(2):
        if response.status != 200 or 'id="sudo-form"' not in response.text:
            return response
        document = response.soup()
        form = document.select_one("form#sudo-form")
        assert form is not None
        data = form_values(form)
        set_value(data, "sudo_password", password)
        response = http(session, "POST", response.url, data)
    return response


def submit_field(
    session, path, field, values, password, choose=None, remove=(), expected=200
):
    response = http(session, "GET", path)
    assert response.status == 200, (path, response.status)
    document = response.soup()
    form = find_form(document, field)
    data = form_values(form)
    for name in remove:
        remove_value(data, name)
    for name, value in (choose or {}).items():
        set_value(data, name, option_value(form, name, value))
    for name, value in values.items():
        set_value(data, name, value)
    action = urllib.parse.urljoin(response.url, form.get("action") or response.url)
    method = (form.get("method") or "post").upper()
    response = http(session, method, action, data)
    response = sudo_if_needed(session, response, password)
    assert response.status == expected, (path, response.status, response.text[:1500])
    return response


def submit_upload(session, path, field, values, files, password):
    response = http(session, "GET", path)
    assert response.status == 200, (path, response.status)
    document = response.soup()
    form = find_form(document, field)
    data = form_values(form)
    for name, value in values.items():
        set_value(data, name, value)
    action = urllib.parse.urljoin(response.url, form.get("action") or response.url)
    response = http_multipart(session, "POST", action[len(BASE):], data, files)
    response = sudo_if_needed(session, response, password)
    assert response.status == 200, (path, response.status, response.text[:1500])
    return response


def login(login_name, password):
    session = opener()
    page = http(session, "GET", "/login")
    assert page.status == 200
    form = find_form(page.soup(), "username")
    data = form_values(form)
    set_value(data, "username", login_name)
    set_value(data, "password", password)
    action = urllib.parse.urljoin(page.url, form.get("action") or "/login")
    response = http(session, "POST", action, data)
    parsed = urllib.parse.urlparse(response.url)
    ok = response.status == 200 and parsed.path != "/login"
    return session, response, ok


def follow_redirects(session, response, limit=5):
    """Follow a redirect for non-idempotent methods.

    urllib follows 301/302/303 only for GET/HEAD (and turns POST into GET), so
    an actual PUT such as Redmine's ``PUT /users/:id`` leaves the 302 in the
    returned response. Redmine redirects to the record page after a successful
    update; fetching that location with the same cookie jar yields the real
    outcome instead of the redirect status.
    """
    while (
        response.status in (301, 302, 303, 307, 308)
        and response.headers.get("location")
        and limit > 0
    ):
        target = urllib.parse.urljoin(response.url, response.headers["location"])
        response = http(session, "GET", target)
        limit -= 1
    return response


def admin_action(session, method, path, extra, password):
    page = http(session, "GET", "/")
    data = [("authenticity_token", csrf_token(page.soup()))]
    for name, value in extra.items():
        set_value(data, name, value)
    response = http(session, method, path, data)
    response = sudo_if_needed(session, response, password)
    return follow_redirects(session, response)


def database(sql, arguments=()):
    import psycopg2

    with psycopg2.connect(
        host="database", port=5432, dbname="website", user="website", password="website"
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute(sql, arguments)
            return cursor.fetchall()


def database_value(sql, arguments=()):
    rows = database(sql, arguments)
    return rows[0][0] if rows else None


def mail_list(email, missing_ok=False):
    response = http(
        opener(),
        "GET",
        f"{MAIL}/mailboxes/{urllib.parse.quote(email, safe='@')}/messages?per_page=1024",
    )
    if missing_ok and response.status == 404:
        # Mailu creates the Hacker mailbox lazily on first delivery.
        return None
    assert response.status == 200, response.text
    return response


def mail_uids(email):
    response = mail_list(email, missing_ok=True)
    if response is None:
        return set()
    return {message["uid"] for message in response.json_messages()}


def wait_new_mail(
    email, before, trigger, response_at, kind, subject_contains=None, timeout=180
):
    deadline = time.time() + timeout
    while time.time() < deadline:
        response = mail_list(email, missing_ok=True)
        if response is None:
            time.sleep(0.2)
            continue
        new = [m for m in response.json_messages() if m["uid"] not in before]
        if subject_contains:
            new = [
                m
                for m in new
                if subject_contains.lower() in (m.get("subject") or "").lower()
            ]
        if new:
            message = new[0]
            detail = http(
                opener(),
                "GET",
                f"{MAIL}/mailboxes/{urllib.parse.quote(email, safe='@')}/messages/"
                f"{message['uid']}?include_raw=true&include_attachments=true",
            )
            assert detail.status == 200
            body = json.loads(detail.text)
            observed = time.time()
            assert observed >= response_at, "mail arrived before the HTTP response ended"
            event = {
                "kind": kind,
                "mailbox": email,
                "uid": message["uid"],
                "subject": body["subject"],
                "triggered_at": trigger,
                "response_at": response_at,
                "observed_at": observed,
                "date": body["date"],
                "text": body["text"],
                "html": body["html"],
            }
            return event
        time.sleep(0.2)
    raise AssertionError(f"no new mail for {email} after {kind}")


def chrome(path, name):
    flags = [
        "--headless=new",
        "--no-sandbox",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        "--no-first-run",
        "--disable-background-networking",
        "--no-proxy-server",
        f"--user-data-dir=/tmp/chrome-{name}",
        f"--screenshot={RESULTS / (name + '.png')}",
        "--dump-dom",
        BASE + path,
    ]
    result = subprocess.run(
        ["google-chrome", *flags], check=False, capture_output=True, text=True
    )
    (RESULTS / f"{name}.html").write_text(result.stdout)
    (RESULTS / f"{name}.log").write_text(result.stdout + result.stderr)
    assert result.returncode == 0, (result.returncode, result.stderr)
    assert (RESULTS / f"{name}.png").read_bytes().startswith(b"\x89PNG")
    return result.stdout


def network():
    dns = subprocess.run(
        [
            "node",
            "-e",
            r"""
const dns = require('node:dns/promises');
(async () => {
  const a = {};
  for (const name of ['website.test', 'mail.test', 'serena.test']) {
    a[name] = await dns.resolve4(name);
    if (a[name].length !== 1) throw Error('Expected one reserved IPv4: ' + name);
  }
  const mx = await dns.resolveMx('mail.test');
  const txt = await dns.resolveTxt('mail.test');
  if (!mx.some(r => r.exchange === 'mail.test' && r.priority === 10)) throw Error('MX');
  if (!txt.some(r => r.join('') === 'v=spf1 mx -all')) throw Error('TXT');
  try {
    await dns.resolve6('website.test');
    throw Error('Expected NODATA for AAAA');
  } catch (e) { if (e.code !== 'ENODATA') throw e; }
  const database = await dns.lookup('database', {family: 4});
  const publicA = await dns.resolve4('example.org');
  if (!publicA.length) throw Error('Upstream forwarding');
  console.log(JSON.stringify({a, mx, txt, database, publicA}));
})().catch(e => {console.error(e); process.exitCode = 1;});
""",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    adapter = database(
        "SELECT current_database(), current_user, current_setting('server_version_num')"
    )[0]
    assert adapter[0] == "website" and adapter[1] == "website"
    assert int(adapter[2]) >= 170000, adapter
    tables = {row[0] for row in database(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema='public' AND table_type='BASE TABLE'"
    )}
    assert {"users", "projects", "issues", "attachments", "roles", "settings"} <= tables
    response = http(opener(), "GET", "/login")
    assert response.status == 200
    assert urllib.parse.urlparse(response.url).netloc == "website.test"
    assert not response.headers.get("strict-transport-security")
    assert "Redmine" in response.text
    save(
        "network",
        {
            "dns": json.loads(dns.stdout),
            "database": {
                "name": adapter[0],
                "user": adapter[1],
                "server_version_num": int(adapter[2]),
                "engine": "postgresql",
            },
            "http": {
                "url": response.url,
                "status": response.status,
                "hsts": False,
                "port_published_by_host": False,
            },
        },
    )


def password_reset_with_browser(password, new_password=RESET_PASSWORD):
    """Use a newly delivered mail link and complete reset/login in Chrome."""
    from browser_reset import reset_in_browser

    evidence = RESULTS / "password-reset-browser"
    evidence.mkdir(parents=True, exist_ok=True)
    before = mail_uids(ADMIN_EMAIL)
    trigger = time.time()
    response = submit_field(
        opener(), "/account/lost_password", "mail", {"mail": ADMIN_EMAIL}, password,
    )
    response_at = time.time()
    reset_mail = wait_new_mail(
        ADMIN_EMAIL, before, trigger, response_at, "password_reset", subject_contains="password"
    )
    assert reset_mail["uid"] not in before
    body = reset_mail["text"] + reset_mail["html"]
    link = re.search(r"http://website\.test/account/lost_password\?token=[^\s\"'<>]+", body)
    assert link, body[:2000]
    (evidence / "received-mail.json").write_text(json.dumps({
        "before_uids": sorted(before), "new_message": reset_mail,
        "actual_http_link": link.group(0),
    }, indent=2))
    browser = reset_in_browser(link.group(0), ADMIN_LOGIN, password, new_password, evidence)
    # Independent HTTP login checks supplement, never replace, browser checks.
    _, _, old_ok = login(ADMIN_LOGIN, password)
    assert not old_ok, "the old password must stop working after a reset"
    admin_session, admin_landing, admin_ok = login(ADMIN_LOGIN, new_password)
    assert admin_ok, admin_landing.text[:1200]
    assert http(admin_session, "GET", "/my/account").status == 200
    return reset_mail, admin_session, browser


def focused_browser_reset():
    """Target only the retained instance; accept its known public current password."""
    state = load_state()
    candidates = list(dict.fromkeys([
        state.get("admin_password", INITIAL_ADMIN_PASSWORD),
        INITIAL_ADMIN_PASSWORD, RESET_PASSWORD, RESET_PASSWORD + "-review",
    ]))
    password = next((candidate for candidate in candidates if login(ADMIN_LOGIN, candidate)[2]), None)
    assert password is not None, "No known synthetic current administrator password works"
    new_password = RESET_PASSWORD if password != RESET_PASSWORD else RESET_PASSWORD + "-review"
    reset_mail, _, browser = password_reset_with_browser(password, new_password)
    state.update(admin_password=new_password, focused_browser_reset=browser)
    save_state(state)
    save("browser-reset-review", {
        "passed": True, "browser": browser, "new_mail_uid": reset_mail["uid"],
        "old_password_rejected_http": True, "new_password_accepted_http": True,
        "current_synthetic_password": new_password,
        "evidence_directory": str(RESULTS / "password-reset-browser"),
    })


def business():
    state = load_state()
    password = state.get("admin_password", INITIAL_ADMIN_PASSWORD)

    # A wrong password is rejected without locking the account.
    session = opener()
    page = http(session, "GET", "/login")
    form = find_form(page.soup(), "username")
    wrong = form_values(form)
    set_value(wrong, "username", ADMIN_LOGIN)
    set_value(wrong, "password", "definitely-not-the-password")
    rejected = http(
        session, "POST", urllib.parse.urljoin(page.url, form.get("action") or "/login"), wrong
    )
    assert rejected.status == 200 and "/login" in urllib.parse.urlparse(rejected.url).path
    assert "Invalid user or password" in rejected.text
    session, landing, logged_in = login(ADMIN_LOGIN, password)
    assert logged_in, landing.text[:1200]
    state["admin_password"] = password
    save_state(state)

    # Project with all ten default modules.
    response = submit_field(
        session,
        "/projects/new",
        "project[name]",
        {
            "project[name]": PROJECT_NAME,
            "project[identifier]": PROJECT_IDENTIFIER,
            "project[description]": "WCS Redmine native project",
            "project[is_public]": "1",
        },
        password,
    )
    assert PROJECT_IDENTIFIER in response.url, response.url
    project_id = database_value(
        "SELECT id FROM projects WHERE identifier=%s", (PROJECT_IDENTIFIER,)
    )
    assert project_id, "project row missing"
    modules = {
        row[0]
        for row in database(
            "SELECT name FROM enabled_modules WHERE project_id=%s", (project_id,)
        )
    }
    assert modules == {
        "boards",
        "calendar",
        "documents",
        "files",
        "gantt",
        "issue_tracking",
        "news",
        "repository",
        "time_tracking",
        "wiki",
    }, modules

    # Issue with tracker/status/priority and a journal note.
    response = submit_field(
        session,
        f"/projects/{PROJECT_IDENTIFIER}/issues/new",
        "issue[subject]",
        {
            "issue[subject]": ISSUE_SUBJECT,
            "issue[description]": "WCS Redmine native issue description",
        },
        password,
        choose={
            "issue[tracker_id]": "Bug",
            "issue[status_id]": "New",
            "issue[priority_id]": "High",
        },
    )
    match = re.search(r"/issues/(\d+)", response.url)
    assert match, response.url
    issue_id = int(match.group(1))
    issue_row = database(
        "SELECT tracker_id, status_id, priority_id FROM issues WHERE id=%s", (issue_id,)
    )[0]
    assert issue_row[0] == database_value("SELECT id FROM trackers WHERE name='Bug'")
    assert issue_row[1] == database_value("SELECT id FROM issue_statuses WHERE name='New'")
    assert issue_row[2] == database_value("SELECT id FROM enumerations WHERE type='IssuePriority' AND name='High'")
    response = submit_field(
        session,
        f"/issues/{issue_id}/edit",
        "issue[notes]",
        {"issue[notes]": JOURNAL_NOTE},
        password,
    )
    assert JOURNAL_NOTE in response.text
    assert database_value(
        "SELECT count(*) FROM journals WHERE journalized_type='Issue' AND journalized_id=%s AND notes=%s",
        (issue_id, JOURNAL_NOTE),
    ) == 1

    # Wiki page.
    response = submit_field(
        session,
        f"/projects/{PROJECT_IDENTIFIER}/wiki/new",
        "title",
        {"title": WIKI_TITLE},
        password,
    )
    response = submit_field(
        session,
        f"/projects/{PROJECT_IDENTIFIER}/wiki/{WIKI_TITLE}",
        "content[text]",
        {"content[text]": WIKI_TEXT, "content[comments]": "WCS seed"},
        password,
    )
    assert WIKI_TEXT in response.text
    assert database_value(
        "SELECT count(*) FROM wiki_contents WHERE text LIKE %s", (f"%{WIKI_TEXT}%",)
    ) == 1

    # News, document, forum and time entry.
    response = submit_field(
        session,
        f"/projects/{PROJECT_IDENTIFIER}/news/new",
        "news[title]",
        {
            "news[title]": NEWS_TITLE,
            "news[summary]": "WCS Redmine native news",
            "news[description]": "WCS Redmine native news description",
        },
        password,
    )
    assert NEWS_TITLE in response.text
    response = submit_field(
        session,
        f"/projects/{PROJECT_IDENTIFIER}/documents/new",
        "document[title]",
        {
            "document[title]": DOCUMENT_TITLE,
            "document[description]": "WCS Redmine native document",
        },
        password,
    )
    assert DOCUMENT_TITLE in response.text
    response = submit_field(
        session,
        f"/projects/{PROJECT_IDENTIFIER}/boards/new",
        "board[name]",
        {"board[name]": BOARD_NAME, "board[description]": "WCS Redmine native board"},
        password,
    )
    board_id = database_value(
        "SELECT id FROM boards WHERE name=%s AND project_id=%s", (BOARD_NAME, project_id)
    )
    assert board_id
    response = submit_field(
        session,
        f"/boards/{board_id}/topics/new",
        "message[subject]",
        {
            "message[subject]": TOPIC_SUBJECT,
            "message[content]": "WCS Redmine native forum topic",
        },
        password,
    )
    assert TOPIC_SUBJECT in response.text
    response = submit_field(
        session,
        f"/projects/{PROJECT_IDENTIFIER}/time_entries/new",
        "time_entry[hours]",
        {
            "time_entry[spent_on]": date.today().isoformat(),
            "time_entry[hours]": "2.5",
            "time_entry[comments]": TIME_COMMENT,
            "time_entry[issue_id]": str(issue_id),
        },
        password,
        # The nested project route fixes the project (the form renders a hidden
        # project_id field), so only the activity is a select choice here.
        choose={"time_entry[activity_id]": "Development"},
    )
    assert database_value(
        "SELECT count(*) FROM time_entries WHERE comments=%s AND hours=2.5",
        (TIME_COMMENT,),
    ) == 1

    # Attachments on the issue: PNG, PDF and DOCX with native previews.
    files = []
    content_types = {
        "wcs-redmine.png": "image/png",
        "wcs-redmine.pdf": "application/pdf",
        "wcs-redmine.docx": (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ),
    }
    hashes = {}
    for index, name in enumerate(ATTACHMENTS):
        content = (FIXTURES / name).read_bytes()
        hashes[name] = hashlib.sha256(content).hexdigest()
        files.append(
            (f"attachments[{index}][file]", name, content, content_types[name])
        )
    response = submit_upload(
        session,
        f"/issues/{issue_id}/edit",
        "issue[subject]",
        {"issue[notes]": ""},
        files,
        password,
    )
    attachments = database(
        "SELECT id, filename FROM attachments WHERE container_type='Issue' AND container_id=%s ORDER BY id",
        (issue_id,),
    )
    assert {row[1] for row in attachments} == set(ATTACHMENTS), attachments
    by_name = {row[1]: row[0] for row in attachments}
    for name in ATTACHMENTS:
        download = http(session, "GET", f"/attachments/download/{by_name[name]}/{name}")
        assert download.status == 200, (name, download.status)
        assert hashlib.sha256(download.body).hexdigest() == hashes[name], name
    thumbnail = http(session, "GET", f"/attachments/thumbnail/{by_name['wcs-redmine.png']}")
    assert thumbnail.status == 200 and thumbnail.body.startswith(b"\x89PNG")
    pdf = http(session, "GET", f"/attachments/{by_name['wcs-redmine.pdf']}/wcs-redmine.pdf")
    assert pdf.status == 200 and 'type="application/pdf"' in pdf.text
    docx = http(
        session, "GET", f"/attachments/{by_name['wcs-redmine.docx']}/wcs-redmine.docx"
    )
    assert docx.status == 200 and "WCS Redmine DOCX preview" in docx.text

    # Public registration -> administrator activation -> login.
    before = mail_uids(ADMIN_EMAIL)
    trigger = time.time()
    registration = opener()
    response = submit_field(
        registration,
        "/account/register",
        "user[login]",
        {
            "user[login]": USER_LOGIN,
            "user[password]": USER_PASSWORD,
            "user[password_confirmation]": USER_PASSWORD,
            "user[firstname]": "Wcs",
            "user[lastname]": "Reporter",
            "user[mail]": USER_MAIL,
        },
        password,
    )
    response_at = time.time()
    assert "/login" in urllib.parse.urlparse(response.url).path
    assert database_value(
        "SELECT status FROM users WHERE login=%s", (USER_LOGIN,)
    ) == 2
    _, pending, pending_ok = login(USER_LOGIN, USER_PASSWORD)
    assert not pending_ok and "pending" in pending.text.lower()
    activation_mail = wait_new_mail(
        ADMIN_EMAIL,
        before,
        trigger,
        response_at,
        "account_activation_request",
        subject_contains="account activation request",
    )
    assert "account activation request" in activation_mail["subject"].lower()
    assert USER_LOGIN in activation_mail["text"]

    response = http(session, "GET", "/users?status=2")
    assert response.status == 200 and USER_LOGIN in response.text
    user_id = database_value("SELECT id FROM users WHERE login=%s", (USER_LOGIN,))
    response = admin_action(
        session, "PUT", f"/users/{user_id}", {"user[status]": "1"}, password
    )
    assert response.status == 200
    assert database_value("SELECT status FROM users WHERE id=%s", (user_id,)) == 1
    activated_mail = wait_new_mail(
        USER_MAIL,
        set(),
        trigger,
        response_at,
        "account_activated",
        subject_contains="account activation",
    )
    assert "account activation" in activated_mail["subject"].lower()
    user_session, user_landing, user_ok = login(USER_LOGIN, USER_PASSWORD)
    assert user_ok, user_landing.text[:1200]

    # Reporter vs Manager: the member can create issues but not edit settings.
    reporter_role = database_value("SELECT id FROM roles WHERE name='Reporter'")
    manager_role = database_value("SELECT id FROM roles WHERE name='Manager'")
    response = admin_action(
        session,
        "POST",
        f"/projects/{project_id}/memberships",
        {
            "membership[user_ids][]": str(user_id),
            "membership[role_ids][]": str(reporter_role),
        },
        password,
    )
    assert response.status == 200
    member_id = database_value(
        "SELECT id FROM members WHERE project_id=%s AND user_id=%s",
        (project_id, user_id),
    )
    assert member_id
    assert database_value(
        "SELECT count(*) FROM member_roles WHERE member_id=%s AND role_id=%s",
        (member_id, reporter_role),
    ) == 1
    assert http(user_session, "GET", f"/projects/{PROJECT_IDENTIFIER}/issues/new").status == 200
    denied = http(user_session, "GET", f"/projects/{PROJECT_IDENTIFIER}/settings")
    assert denied.status == 403, denied.status
    response = admin_action(
        session,
        "PUT",
        f"/memberships/{member_id}",
        {"membership[role_ids][]": str(manager_role)},
        password,
    )
    assert response.status == 200
    assert database_value(
        "SELECT count(*) FROM member_roles WHERE member_id=%s AND role_id=%s",
        (member_id, manager_role),
    ) == 1
    allowed = http(user_session, "GET", f"/projects/{PROJECT_IDENTIFIER}/settings")
    assert allowed.status == 200, allowed.status

    # Private project and issue for the JSON boundary checks.
    response = submit_field(
        session,
        "/projects/new",
        "project[name]",
        {
            "project[name]": "WCS Redmine private",
            "project[identifier]": PRIVATE_IDENTIFIER,
            "project[description]": "private",
            # Project#initialize defaults is_public from the global setting, so
            # the checkbox must be submitted explicitly as "0" (unchecked).
            "project[is_public]": "0",
        },
        password,
    )
    assert PRIVATE_IDENTIFIER in response.url
    assert database_value(
        "SELECT is_public FROM projects WHERE identifier=%s", (PRIVATE_IDENTIFIER,)
    ) is False
    response = submit_field(
        session,
        f"/projects/{PRIVATE_IDENTIFIER}/issues/new",
        "issue[subject]",
        {"issue[subject]": "WCS Redmine private issue"},
        password,
        choose={"issue[tracker_id]": "Bug", "issue[status_id]": "New", "issue[priority_id]": "Normal"},
    )
    private_issue_id = int(re.search(r"/issues/(\d+)", response.url).group(1))

    # Change the administrator profile; a later start must not overwrite it.
    response = submit_field(
        session,
        "/my/account",
        "user[firstname]",
        {"user[firstname]": PROFILE_FIRSTNAME},
        password,
    )
    assert PROFILE_FIRSTNAME in response.text
    assert database_value(
        "SELECT firstname FROM users WHERE id=%s",
        (database_value("SELECT id FROM users WHERE login=%s", (ADMIN_LOGIN,)),),
    ) == PROFILE_FIRSTNAME

    # The emailed form and both login checks run in the same real Chrome profile.
    reset_mail, admin_session, browser_reset = password_reset_with_browser(password)

    state.update(
        {
            "admin_password": RESET_PASSWORD,
            "project_id": project_id,
            "project_identifier": PROJECT_IDENTIFIER,
            "private_identifier": PRIVATE_IDENTIFIER,
            "issue_id": issue_id,
            "private_issue_id": private_issue_id,
            "user_id": user_id,
            "user_login": USER_LOGIN,
            "user_password": USER_PASSWORD,
            "member_id": member_id,
            "reporter_role_id": reporter_role,
            "manager_role_id": manager_role,
            "attachment_hashes": hashes,
            "profile_firstname": PROFILE_FIRSTNAME,
            "mail_events": [activation_mail, activated_mail, reset_mail],
            "mail_verified": True,
            "password_reset_browser": browser_reset,
        }
    )
    save_state(state)
    save(
        "business",
        {
            "administrator_login": True,
            "wrong_password_rejected_without_lockout": True,
            "project_modules": sorted(modules),
            "issue_id": issue_id,
            "wiki": WIKI_TITLE,
            "news": NEWS_TITLE,
            "document": DOCUMENT_TITLE,
            "forum_topic": TOPIC_SUBJECT,
            "time_entry": TIME_COMMENT,
            "attachments": {name: hashes[name] for name in ATTACHMENTS},
            "png_thumbnail": True,
            "pdf_preview": True,
            "docx_preview": True,
            "registration_status": "registered -> active",
            "roles_verified": ["Reporter", "Manager"],
            "password_reset": True,
            "password_reset_browser": browser_reset,
        },
    )


def excluded():
    state = load_state()
    password = state.get("admin_password", INITIAL_ADMIN_PASSWORD)
    session, landing, ok = login(ADMIN_LOGIN, password)
    assert ok, landing.text[:1200]
    user_id = state.get("user_id") or database_value(
        "SELECT id FROM users WHERE login=%s", (USER_LOGIN,)
    )
    project = state.get("project_identifier", PROJECT_IDENTIFIER)

    account = http(session, "GET", "/my/account")
    assert account.status == 200
    admin_page = http(session, "GET", "/admin")
    assert admin_page.status == 200
    user_edit = http(session, "GET", f"/users/{user_id}/edit") if user_id else None
    assert user_edit is not None and user_edit.status == 200
    (RESULTS / "excluded-my-account.html").write_text(account.text)
    (RESULTS / "excluded-admin.html").write_text(admin_page.text)
    (RESULTS / "excluded-user-edit.html").write_text(user_edit.text)

    hidden_hrefs = [
        "/oauth/authorized",
        "/oauth/applications",
        "/webhooks",
        "/my/twofa",
    ]
    for label, page in (
        ("account", account),
        ("admin", admin_page),
        ("user-edit", user_edit),
    ):
        for href in hidden_hrefs:
            assert href not in page.text, (label, href)
    for text in (
        "Authorized applications",
        "Webhooks",
        "Two-factor authentication",
        "API access key",
    ):
        assert text not in account.text, text

    token = csrf_token(account.soup())
    cases = []

    def record(name, method, path, expected, data=None):
        payload = None
        if method != "GET":
            payload = [("authenticity_token", token)]
            for key, value in (data or {}).items():
                set_value(payload, key, value)
        response = http(session, method, path, payload)
        cases.append({"method": method, "path": path, "status": response.status})
        assert response.status in expected, (name, response.status)

    record("applications", "GET", "/oauth/applications", {403})
    record("webhooks", "GET", "/webhooks", {403})
    record("webhook-new", "GET", "/webhooks/new", {403})
    record("sys-projects", "GET", "/sys/projects", {403})
    record("sys-fetch", "POST", "/sys/fetch_changesets", {403}, {"key": "invalid"})
    record("mail-handler", "GET", "/mail_handler", {403})
    record("mail-handler-post", "POST", "/mail_handler", {403}, {"key": "invalid"})
    record("twofa-select", "GET", "/my/twofa/select_scheme", {403})
    record("twofa-activate", "POST", "/my/twofa/activate/init", {403})
    if user_id:
        record(
            "twofa-admin",
            "POST",
            f"/users/{user_id}/twofa/deactivate",
            {403},
        )
    home = http(session, "GET", "/account/activate?token=invalid")
    assert home.status == 200 and urllib.parse.urlparse(home.url).path == "/"
    cases.append({"method": "GET", "path": "/account/activate?token=invalid", "status": 200, "redirected_home": True})
    home = http(session, "GET", "/account/activation_email")
    assert home.status == 200 and urllib.parse.urlparse(home.url).path == "/"
    cases.append({"method": "GET", "path": "/account/activation_email", "status": 200, "redirected_home": True})
    record("plugin-settings", "GET", "/settings/plugin/none", {404})
    record("memberships-index", "GET", f"/users/{user_id}/memberships", {404})
    record("memberships-show", "GET", f"/users/{user_id}/memberships/1", {404})
    record("auth-source-show", "GET", "/auth_sources/1", {404})
    record("health", "GET", "/up", {200})
    record("robots", "GET", "/robots.txt", {200})
    cable = http(session, "GET", "/cable")
    cases.append({"method": "GET", "path": "/cable", "status": cable.status, "business": False})

    retained = {
        "register": http(opener(), "GET", "/account/register"),
        "lost_password": http(opener(), "GET", "/account/lost_password"),
        "my_account": account,
        "my_password": http(session, "GET", "/my/password"),
        "my_api_key": http(session, "GET", "/my/api_key"),
        "auth_sources": http(session, "GET", "/auth_sources"),
    }
    for name, response in retained.items():
        assert response.status == 200, (name, response.status)
    repository = http(session, "GET", f"/projects/{project}/repository")
    api_key = database_value(
        "SELECT t.value FROM tokens t JOIN users u ON u.id=t.user_id "
        "WHERE u.login=%s AND t.action='api' ORDER BY t.id DESC LIMIT 1",
        (ADMIN_LOGIN,),
    )
    if api_key:
        assert api_key in retained["my_api_key"].text
    chrome("/login", "excluded-login")
    save(
        "excluded",
        {
            "hidden_hrefs": hidden_hrefs,
            "direct_urls": cases,
            "retained_operations": {
                name: response.status for name, response in retained.items()
            },
            "repository_without_scm": repository.status,
            "two_factor_setting": database_value(
                "SELECT value FROM settings WHERE name='twofa'"
            ),
            "rest_api_setting": database_value(
                "SELECT value FROM settings WHERE name='rest_api_enabled'"
            ),
            "dom_saved": True,
            "screenshot_saved": True,
        },
    )


def api():
    state = load_state()
    password = state.get("admin_password", INITIAL_ADMIN_PASSWORD)
    session, landing, ok = login(ADMIN_LOGIN, password)
    assert ok, landing.text[:1200]
    anonymous = opener()
    public = http(anonymous, "GET", "/projects.json")
    assert public.status == 200
    payload = json.loads(public.text)
    identifiers = {row["identifier"] for row in payload["projects"]}
    project = state.get("project_identifier", PROJECT_IDENTIFIER)
    private = state.get("private_identifier", PRIVATE_IDENTIFIER)
    assert project in identifiers, identifiers
    assert private not in identifiers
    private_project = http(anonymous, "GET", f"/projects/{private}.json")
    assert private_project.status == 403, private_project.status
    private_issue = http(
        anonymous, "GET", f"/issues/{state.get('private_issue_id')}.json"
    )
    assert private_issue.status == 403, private_issue.status
    public_project = http(anonymous, "GET", f"/projects/{project}.json")
    assert public_project.status == 200
    my_account = http(session, "GET", "/my/account")
    assert "API access key" not in my_account.text
    direct_key = http(session, "GET", "/my/api_key")
    assert direct_key.status == 200
    token = database_value(
        "SELECT t.value FROM tokens t JOIN users u ON u.id=t.user_id "
        "WHERE u.login=%s AND t.action='api' ORDER BY t.id DESC LIMIT 1",
        (ADMIN_LOGIN,),
    )
    if token:
        assert token in direct_key.text
    save(
        "api",
        {
            "rest_api_enabled": database_value(
                "SELECT value FROM settings WHERE name='rest_api_enabled'"
            ),
            "anonymous_public_projects": public.status,
            "public_identifiers": sorted(identifiers),
            "private_project_json": private_project.status,
            "private_issue_json": private_issue.status,
            "my_api_key_direct": direct_key.status,
            "api_key_hidden_in_ui": True,
            "api_not_absent": True,
        },
    )


def schema():
    document = json.loads(Path("/workspace/exports/schema.json").read_text())
    assert document["database"]["engine"] == "postgresql"
    assert document["database"]["name"] == "website"
    asserted = json.loads(Path("/workspace/exports/endpoints.json").read_text())
    assert asserted["website"] == "redmine"

    db_tables = {
        row[0]
        for row in database(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='public' AND table_type='BASE TABLE'"
        )
    }
    exported = {table["name"]: table for table in document["tables"]}
    assert set(exported) == db_tables, (
        sorted(set(exported) - db_tables),
        sorted(db_tables - set(exported)),
    )

    for name, table in exported.items():
        columns = [
            list(row)
            for row in database(
                """
                SELECT a.attname,
                       pg_catalog.format_type(a.atttypid, a.atttypmod),
                       NOT a.attnotnull
                FROM pg_catalog.pg_attribute a
                JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname='public' AND c.relname=%s
                  AND a.attnum > 0 AND NOT a.attisdropped
                ORDER BY a.attnum
                """,
                (name,),
            )
        ]
        expected_columns = [
            [column["name"], column["type"], column["nullable"]]
            for column in table["columns"]
        ]
        assert columns == expected_columns, name
        primary = [
            row[0]
            for row in database(
                """
                SELECT a.attname
                FROM pg_catalog.pg_constraint con
                JOIN LATERAL unnest(con.conkey) WITH ORDINALITY k(attnum, ord) ON true
                JOIN pg_catalog.pg_attribute a
                  ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                WHERE con.conrelid = %s::regclass AND con.contype = 'p'
                ORDER BY k.ord
                """,
                (name,),
            )
        ]
        assert primary == table["primary_key"], name
        foreign_rows = database(
            """
            SELECT con.conname, target.relname, src.attname, tgt.attname, k.ord
            FROM pg_catalog.pg_constraint con
            JOIN LATERAL unnest(con.conkey, con.confkey)
              WITH ORDINALITY k(src_attnum, tgt_attnum, ord) ON true
            JOIN pg_catalog.pg_attribute src
              ON src.attrelid = con.conrelid AND src.attnum = k.src_attnum
            JOIN pg_catalog.pg_attribute tgt
              ON tgt.attrelid = con.confrelid AND tgt.attnum = k.tgt_attnum
            JOIN pg_catalog.pg_class target ON target.oid = con.confrelid
            WHERE con.conrelid = %s::regclass AND con.contype = 'f'
            ORDER BY con.conname, k.ord
            """,
            (name,),
        )
        grouped = {}
        for constraint, target, source_column, target_column, _ in foreign_rows:
            grouped.setdefault((constraint, target), ([], []))
            grouped[(constraint, target)][0].append(source_column)
            grouped[(constraint, target)][1].append(target_column)
        expected_foreign = {
            (row["references_table"], tuple(row["columns"]), tuple(row["references_columns"]))
            for row in table["foreign_keys"]
        }
        actual_foreign = {
            (target, tuple(columns), tuple(references))
            for (_, target), (columns, references) in grouped.items()
        }
        assert actual_foreign == expected_foreign, name
        indexes = {
            (row[0], bool(row[1]))
            for row in database(
                """
                SELECT ic.relname, i.indisunique
                FROM pg_catalog.pg_index i
                JOIN pg_catalog.pg_class ic ON ic.oid = i.indexrelid
                WHERE i.indrelid = %s::regclass
                """,
                (name,),
            )
        }
        exported_indexes = {(row["name"], bool(row["unique"])) for row in table["indexes"]}
        assert indexes == exported_indexes, name

    save(
        "schema",
        {
            "engine": "postgresql",
            "tables": len(exported),
            "columns": sum(len(table["columns"]) for table in exported.values()),
            "foreign_keys": sum(len(table["foreign_keys"]) for table in exported.values()),
            "indexes": sum(len(table["indexes"]) for table in exported.values()),
            "matches_live_catalog": True,
        },
    )


async def serena():
    probe = json.loads(Path("/workspace/probe.json").read_text())
    async with streamablehttp_client("http://serena.test:9121/mcp") as (read, write, _):
        async with ClientSession(read, write) as client:
            await client.initialize()
            tools = {tool.name for tool in (await client.list_tools()).tools}
            assert not tools & {"search_for_pattern", "list_memories", "read_memory"}, tools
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
            template = next(Path("/source/app/views").rglob("*.html.erb"))
            assert template.read_text()
            save(
                "serena",
                {
                    "symbol": probe["symbol"],
                    "relative_path": probe["relative_path"],
                    "matches": len(entries),
                    "tools_excluded": True,
                    "bodies_match_ground_source": True,
                    "template_path": str(template),
                },
            )


def persistent():
    state = load_state()
    assert state, "persistent check needs the business state"
    password = state["admin_password"]
    session, landing, ok = login(ADMIN_LOGIN, password)
    assert ok, landing.text[:1200]
    assert http(session, "GET", "/my/account").text.find(PROFILE_FIRSTNAME) >= 0
    assert database_value(
        "SELECT firstname FROM users WHERE login=%s", (ADMIN_LOGIN,)
    ) == PROFILE_FIRSTNAME
    assert database_value(
        "SELECT must_change_passwd FROM users WHERE login=%s", (ADMIN_LOGIN,)
    ) in (False, None)
    assert database_value(
        "SELECT address FROM email_addresses "
        "WHERE user_id=(SELECT id FROM users WHERE login=%s) AND is_default=true",
        (ADMIN_LOGIN,),
    ) == ADMIN_EMAIL
    assert {
        name: database_value("SELECT value FROM settings WHERE name=%s", (name,))
        for name in ("host_name", "protocol", "mail_from", "twofa", "rest_api_enabled")
    } == {
        "host_name": "website.test",
        "protocol": "http",
        "mail_from": "noreply@mail.test",
        "twofa": "0",
        "rest_api_enabled": "0",
    }
    project = state["project_identifier"]
    issue_id = state["issue_id"]
    assert database_value(
        "SELECT count(*) FROM projects WHERE identifier=%s", (project,)
    ) == 1
    assert database_value(
        "SELECT count(*) FROM projects WHERE identifier='wcs-redmine-isolation'"
    ) == 0, "the second instance must be isolated"
    assert database_value(
        "SELECT count(*) FROM issues WHERE subject=%s", (ISSUE_SUBJECT,)
    ) == 1
    assert database_value(
        "SELECT count(*) FROM journals WHERE journalized_id=%s AND notes=%s",
        (issue_id, JOURNAL_NOTE),
    ) == 1
    assert database_value(
        "SELECT count(*) FROM wiki_contents WHERE text LIKE %s", (f"%{WIKI_TEXT}%",)
    ) == 1
    assert database_value("SELECT count(*) FROM news WHERE title=%s", (NEWS_TITLE,)) == 1
    assert database_value(
        "SELECT count(*) FROM documents WHERE title=%s", (DOCUMENT_TITLE,)
    ) == 1
    assert database_value(
        "SELECT count(*) FROM messages WHERE subject=%s", (TOPIC_SUBJECT,)
    ) == 1
    assert database_value(
        "SELECT count(*) FROM time_entries WHERE comments=%s", (TIME_COMMENT,)
    ) == 1
    assert database_value(
        "SELECT count(*) FROM users WHERE login=%s AND status=1 AND admin=false", (USER_LOGIN,)
    ) == 1
    assert database_value(
        "SELECT count(*) FROM members WHERE id=%s", (state["member_id"],)
    ) == 1
    rows = database(
        "SELECT id, filename FROM attachments WHERE container_type='Issue' AND container_id=%s",
        (issue_id,),
    )
    assert {row[1] for row in rows} == set(ATTACHMENTS)
    for attachment_id, filename in rows:
        download = http(
            session, "GET", f"/attachments/download/{attachment_id}/{filename}"
        )
        assert download.status == 200
        assert (
            hashlib.sha256(download.body).hexdigest()
            == state["attachment_hashes"][filename]
        )
    page = http(session, "GET", f"/issues/{issue_id}")
    assert ISSUE_SUBJECT in page.text and JOURNAL_NOTE in page.text
    save(
        "persistent",
        {
            "administrator_password_preserved": True,
            "profile_preserved": PROFILE_FIRSTNAME,
            "projects_issues_wiki_news_document_forum_time_attachments": True,
            "registered_user_and_role_membership_preserved": True,
        },
    )


def isolate():
    """Create a marker only in the second instance; the first must not see it."""
    session, landing, ok = login(ADMIN_LOGIN, INITIAL_ADMIN_PASSWORD)
    assert ok, landing.text[:1200]
    response = submit_field(
        session,
        "/projects/new",
        "project[name]",
        {
            "project[name]": "WCS Redmine isolation marker",
            "project[identifier]": "wcs-redmine-isolation",
            "project[description]": "second instance only",
            "project[is_public]": "1",
        },
        INITIAL_ADMIN_PASSWORD,
    )
    assert "wcs-redmine-isolation" in response.url
    assert database_value(
        "SELECT count(*) FROM projects WHERE identifier='wcs-redmine-isolation'"
    ) == 1
    save("isolate", {"second_instance_marker": "wcs-redmine-isolation"})


def fresh():
    state = load_state() if STATE_FILE.exists() else {}
    session, landing, ok = login(ADMIN_LOGIN, INITIAL_ADMIN_PASSWORD)
    assert ok, landing.text[:1200]
    assert database_value("SELECT count(*) FROM projects") == 0
    assert database_value("SELECT count(*) FROM issues") == 0
    # Migrations always create the two built-in group pseudo-users
    # (GroupAnonymous / GroupNonMember); only the administrator is a regular
    # User account. AnonymousUser may be created lazily by the login request,
    # so it is not evidence of business data.
    assert database_value("SELECT count(*) FROM users WHERE type='User'") == 1
    assert database_value("SELECT count(*) FROM users WHERE login=%s", (ADMIN_LOGIN,)) == 1
    assert database_value("SELECT count(*) FROM attachments") == 0
    assert database_value("SELECT count(*) FROM members") == 0
    assert database_value("SELECT count(*) FROM users WHERE login=%s", (USER_LOGIN,)) == 0
    assert database_value(
        "SELECT count(*) FROM roles WHERE builtin=0"
    ) == 3
    assert database_value("SELECT count(*) FROM trackers") == 3
    assert database_value("SELECT count(*) FROM issue_statuses") == 6
    assert database_value(
        "SELECT count(*) FROM enumerations WHERE type='IssuePriority'"
    ) == 5
    assert database_value(
        "SELECT count(*) FROM enumerations WHERE type='DocumentCategory'"
    ) == 2
    assert database_value(
        "SELECT count(*) FROM enumerations WHERE type='TimeEntryActivity'"
    ) == 2
    assert http(session, "GET", "/projects").status == 200
    assert PROJECT_NAME not in http(session, "GET", "/projects").text
    mail_preserved = None
    if state.get("mail_verified"):
        messages = mail_list(ADMIN_EMAIL)
        assert messages.json_messages(), "website reset must preserve the mail project"
        mail_preserved = True
    save(
        "fresh",
        {
            "initial_administrator_password_works": True,
            "previous_business_markers_removed": True,
            "seed_roles_trackers_statuses_priorities_restored": True,
            "mail_project_preserved": mail_preserved,
        },
    )


def run(mode):
    if mode == "browser-reset":
        focused_browser_reset()
    elif mode == "business":
        business()
    elif mode == "excluded":
        excluded()
    elif mode == "api":
        api()
    elif mode == "schema":
        schema()
    elif mode == "serena":
        asyncio.run(serena())
    elif mode == "persistent":
        persistent()
    elif mode == "fresh":
        fresh()
    elif mode == "isolate":
        isolate()
    elif mode == "network":
        network()
    else:  # pragma: no cover
        raise SystemExit(f"unknown mode {mode}")


def _json_messages(self):
    return json.loads(self.text)["messages"]


Response.json_messages = _json_messages


if __name__ == "__main__":
    for folder in ("results", "tmp"):
        Path("/workspace", folder).mkdir(exist_ok=True)
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "mode",
        choices=[
            "network",
            "business",
            "browser-reset",
            "excluded",
            "api",
            "schema",
            "serena",
            "persistent",
            "fresh",
            "isolate",
        ],
    )
    run(parser.parse_args().mode)
