"""FreeScout HTTP/SMTP, role and persistence checks.

Runs inside the ground container. Its network probe targets the native login
page; record-level assertions cover both application PDO and the generated
shared SQLAlchemy runtime against PostgreSQL.
"""

import asyncio
import hashlib
import hmac
import html
import re
import socket
import sys
import time
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from website_checks import (
    EMAIL,
    PASSWORD,
    browser,
    request,
    save,
    serena,
    session,
)

BASE = "http://website.test"
MARKER = "wcs-adaptation-record"
MAILBOX_EMAIL = "support@mail.test"
CUSTOMER_EMAIL = "customer@mail.test"
MEMBER_EMAIL = "member1@mail.test"
MEMBER_PASSWORD = "example-member-password"
UNGRANTED_EMAIL = "support2@mail.test"
UNGRANTED_NAME = "wcs-ungranted"
# Public fixed test key from docker/websites/freescout/compose.yaml. The Web
# cron hash is derived from it exactly as Helper::getWebCronHash() does.
APP_KEY = "base64:ZXhhbXBsZS1mcmVlc2NvdXQtb25seS1rZXktMDAwMTE="


def post(s, path, values):
    return request(s, "POST", path, data=values)


def form_post(s, path, values, selector="form"):
    page = request(s, "GET", path)
    dom = BeautifulSoup(page.text, "html.parser")
    form = dom.select_one(selector)
    assert form is not None, (path, page.text[:2000])
    # httpx only form-encodes a mapping; a list of tuples is treated as a raw
    # byte stream and fails while sending. No FreeScout form here needs the
    # same field name twice.
    data = {}
    for field in form.select("input[name], textarea[name], select[name]"):
        name = field["name"]
        if field.name == "input" and field.get("type") in (
            "checkbox",
            "radio",
            "submit",
            "button",
        ):
            continue
        if field.name == "textarea":
            data[name] = field.text or ""
        elif field.name == "select":
            selected = field.select_one("option[selected]")
            data[name] = selected["value"] if selected else ""
        else:
            data[name] = field.get("value", "")
    data.update(values)
    response = request(
        s,
        "POST",
        urljoin(str(page.url), form.get("action") or str(page.url)),
        data=data,
        headers={"Referer": str(page.url), "Origin": BASE},
    )
    return response


def login(email=EMAIL, password=PASSWORD):
    s = session()
    response = form_post(
        s,
        "/login",
        {"email": email, "password": password},
        selector='form:has(input[name="password"])',
    )
    assert "/login" not in str(response.url), response.url
    return s


def csrf(s, path):
    page = request(s, "GET", path)
    dom = BeautifulSoup(page.text, "html.parser")
    token = dom.select_one('input[name="_token"]') or dom.select_one(
        'meta[name="csrf-token"]'
    )
    assert token is not None, path
    return token.get("value") or token.get("content")


def messages(email):
    """Mailu creates a Hacker mailbox lazily, so a missing mailbox is empty."""
    response = session().get(
        f"http://mail.test/api/hacker/v1/mailboxes/{email}/messages?per_page=1024"
    )
    if response.status_code == 404:
        return {"total": 0, "messages": []}
    response.raise_for_status()
    return response.json()


def wait_mail(email, predicate, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        document = messages(email)
        for message in document.get("messages", []):
            if predicate(message):
                return message
        time.sleep(0.5)
    raise AssertionError(f"no matching message for {email}")


def body_of(message):
    return (message.get("text") or "") + "\n" + (message.get("html") or "")


def network():
    for host in ("website.test", "mail.test", "serena.test", "database"):
        assert socket.gethostbyname(host)
    # The database-inspect fragment publishes PostgreSQL on the hub.
    with socket.create_connection(("database", 5432), timeout=5):
        pass
    page = request(session(), "GET", "/login")
    assert not page.headers.get("Strict-Transport-Security")
    assert 'name="password"' in page.text
    save(
        "network",
        {
            "dns": True,
            "postgres_endpoint_reachable": True,
            "login_page": True,
            "http_without_hsts": True,
        },
    )


def business():
    admin = login()
    mailbox_page = form_post(
        admin,
        "/mailbox/new",
        {"email": MAILBOX_EMAIL, "name": MARKER},
        selector='form:has(input[name="email"])',
    )
    match = re.search(r"/mailbox/settings/(\d+)", str(mailbox_page.url))
    assert match, mailbox_page.url
    mailbox_id = int(match.group(1))

    # A second mailbox that is never granted to the invited member, so the
    # visibility check below proves filtering rather than "only one exists".
    ungranted_page = form_post(
        admin,
        "/mailbox/new",
        {"email": UNGRANTED_EMAIL, "name": UNGRANTED_NAME},
        selector='form:has(input[name="email"])',
    )
    ungranted_match = re.search(r"/mailbox/settings/(\d+)", str(ungranted_page.url))
    assert ungranted_match, ungranted_page.url
    ungranted_id = int(ungranted_match.group(1))

    form_post(
        admin,
        f"/mailbox/connection-settings/{mailbox_id}/outgoing",
        {
            "out_method": "3",
            "out_server": "mail.test",
            "out_port": "25",
            "out_username": "",
            "out_password": "",
            "out_encryption": "1",
        },
        selector='form:has(input[name="out_method"])',
    )
    outgoing = request(
        admin, "GET", f"/mailbox/connection-settings/{mailbox_id}/outgoing"
    )
    assert 'value="mail.test"' in outgoing.text, "outgoing SMTP settings must be stored"

    user_page = form_post(
        admin,
        "/users/wizard",
        {
            "role": "1",
            "first_name": "Member",
            "last_name": "One",
            "email": MEMBER_EMAIL,
            "send_invite": "1",
            "mailboxes[]": str(mailbox_id),
        },
        selector='form:has(input[name="email"])',
    )
    member_match = re.search(r"/users/profile/(\d+)", str(user_page.url))
    assert member_match, user_page.url
    member_id = int(member_match.group(1))

    page = request(admin, "GET", "/users")
    assert MEMBER_EMAIL in page.text

    permission_token = csrf(admin, f"/mailbox/permissions/{mailbox_id}")
    post(
        admin,
        f"/mailbox/permissions/{mailbox_id}",
        {
            "_token": permission_token,
            "users[]": str(member_id),
            f"managers[{member_id}][access][edit]": "edit",
        },
    )

    invite = wait_mail(
        MEMBER_EMAIL, lambda m: "user-setup" in body_of(m), timeout=60
    )
    links = re.findall(r"http://website\.test/user-setup/[^\s\"'<>]+", body_of(invite))
    assert links, invite
    setup_link = html.unescape(links[0]).rstrip(".")
    setup_path = setup_link.removeprefix(BASE)

    setup = session()
    token = csrf(setup, setup_path)
    post(
        setup,
        setup_path,
        {
            "_token": token,
            "email": MEMBER_EMAIL,
            "password": MEMBER_PASSWORD,
            "password_confirmation": MEMBER_PASSWORD,
            "job_title": "Support agent",
            "phone": "",
            "timezone": "UTC",
            "time_format": "2",
        },
    )
    # Prove the activated account can authenticate with the password it chose.
    member = login(MEMBER_EMAIL, MEMBER_PASSWORD)
    mailboxes = request(member, "GET", "/mailboxes")
    assert MARKER in mailboxes.text, "member must see the mailbox granted by the admin"
    assert UNGRANTED_NAME not in mailboxes.text, (
        "member must not see a mailbox that was not granted"
    )
    assert member.get(BASE + f"/mailbox/{ungranted_id}").status_code in (403, 404), (
        "direct access to an ungranted mailbox must be denied"
    )
    assert member.get(BASE + "/app-settings").status_code in (403, 302)
    assert member.get(BASE + "/users").status_code in (403, 302)

    token = csrf(admin, f"/mailbox/{mailbox_id}/new-ticket")
    conversation = post(
        admin,
        "/conversation/ajax",
        {
            "_token": token,
            "action": "send_reply",
            "mailbox_id": str(mailbox_id),
            "is_create": "1",
            "to[]": CUSTOMER_EMAIL,
            "subject": MARKER,
            "body": "WCS adaptation conversation body",
            "type": "1",
            "status": "1",
        },
    ).json()
    assert conversation.get("status") == "success", conversation

    reply = wait_mail(
        CUSTOMER_EMAIL, lambda m: MARKER in (m.get("subject") or ""), timeout=120
    )
    assert "WCS adaptation conversation body" in body_of(reply)
    save(
        "mail",
        {
            "invite_link_reached_member": True,
            "reply_subject": reply.get("subject"),
            "reply_recipient": CUSTOMER_EMAIL,
        },
    )

    folder = request(admin, "GET", f"/mailbox/{mailbox_id}")
    assert MARKER in folder.text
    assert "wcs-adaptation-record" in folder.text
    excluded = excluded_features(admin, mailbox_id)
    browser("/login")
    save(
        "business",
        {
            "admin_login": True,
            "mailbox_created": mailbox_id,
            "mailbox_outgoing_configured": True,
            "invite_sent_and_activated": True,
            "member_sees_only_granted_mailbox": True,
            "conversation_created_and_emailed": True,
            "excluded_features": excluded,
        },
    )


def excluded_features(admin, mailbox_id):
    """Excluded features must stay unreachable by direct URL, not only hidden.

    Check each entry through the application's own HTTP surface.
    """
    checks = {}

    checks["modules_menu_hidden"] = "Modules" not in request(
        admin, "GET", "/"
    ).text

    for path in ("/modules/list",):
        response = admin.get(BASE + path)
        assert response.status_code == 404, (path, response.status_code)
        checks[path] = response.status_code

    modules_ajax = admin.post(
        BASE + "/modules/ajax",
        data={"_token": csrf(admin, "/"), "action": "module_install", "alias": "x"},
        follow_redirects=False,
    )
    assert modules_ajax.status_code == 404, modules_ajax.status_code
    checks["modules_ajax"] = modules_ajax.status_code

    # Hiding the URL is not enough: the hash is derived from the fixed app key
    # and can be computed, so the action itself must refuse.
    web_cron_hash = hmac.new(
        APP_KEY.encode(), b"web_cron_hash", hashlib.sha512
    ).hexdigest()
    web_cron = admin.get(
        BASE + f"/system/cron/{web_cron_hash}", follow_redirects=False
    )
    assert web_cron.status_code == 404, web_cron.status_code
    checks["web_cron_action_blocked"] = web_cron.status_code

    status_page = request(admin, "GET", "/system/status")
    assert "system/cron/" not in status_page.text, "Web cron URL must not be shown"
    checks["web_cron_url_hidden"] = True
    assert "Update Now" not in status_page.text
    checks["update_controls_hidden"] = True

    update_probe = post(
        admin,
        "/system/ajax",
        {"_token": csrf(admin, "/system/status"), "action": "update"},
    ).json()
    # The disabled branch leaves status="error" (and the controller then fills
    # msg with "Unknown error occurred"), so assert the branch-specific reply
    # instead of merely "not success": a failed update would also be non-success.
    assert update_probe.get("msg_success") == "You have the latest version installed", (
        update_probe
    )
    assert "Error occurred" not in (update_probe.get("msg") or ""), update_probe
    checks["update_action_blocked"] = update_probe.get("msg_success")

    for path in ("/install", "/install/environment"):
        response = admin.get(BASE + path)
        assert response.status_code in (302, 200), (path, response.status_code)
        assert "/install" not in str(response.url), (path, response.url)
    checks["installer_redirected"] = True

    for path in ("/update", "/update/overview", "/update/final"):
        response = admin.get(BASE + path)
        assert response.status_code == 404, (path, response.status_code)
        checks[path] = response.status_code

    for path in (
        f"/mailbox/oauth/{mailbox_id}/out/gw",
        f"/mailbox/oauth/{mailbox_id}/in/ms",
        f"/mailbox/oauth-disconnect/{mailbox_id}/out/ms",
        "/mailbox/oauth",
    ):
        response = admin.get(BASE + path, follow_redirects=False)
        assert response.status_code == 404, (path, response.status_code)
        checks["oauth_disabled"] = response.status_code

    for direction in ("outgoing", "incoming"):
        page = request(
            admin, "GET", f"/mailbox/connection-settings/{mailbox_id}/{direction}"
        )
        assert "Microsoft Exchange" not in page.text, direction
        assert "Google Workspace" not in page.text, direction
    checks["oauth_rows_hidden"] = True
    sending = request(
        admin, "GET", f"/mailbox/connection-settings/{mailbox_id}/outgoing"
    )
    assert 'name="out_server"' in sending.text, "plain SMTP settings must stay"
    incoming = request(
        admin, "GET", f"/mailbox/connection-settings/{mailbox_id}/incoming"
    )
    assert 'name="in_server"' in incoming.text, "plain IMAP settings must stay"
    checks["smtp_imap_settings_available"] = True

    translations = request(admin, "GET", "/translations")
    assert "Publish and Send" not in translations.text
    assert "Publish Translations" in translations.text, (
        "the local publish/download actions must stay available"
    )
    checks["translation_send_hidden_local_actions_kept"] = True

    send_probe = admin.post(
        BASE + "/translations/send",
        data={"_token": csrf(admin, "/translations"), },
        follow_redirects=False,
    )
    assert send_probe.status_code == 404, send_probe.status_code
    checks["translation_send_blocked"] = send_probe.status_code

    return checks


def persistent():
    admin = login()
    mailboxes = request(admin, "GET", "/mailboxes")
    assert MARKER in mailboxes.text
    match = re.search(r"/mailbox/(\d+)", mailboxes.text)
    assert match
    folder = request(admin, "GET", f"/mailbox/{match.group(1)}")
    assert MARKER in folder.text
    assert messages(CUSTOMER_EMAIL)["total"] >= 1
    save("persistent", {"mailbox_and_conversation_survived_restart": True})


def fresh():
    """A freshly rebuilt website has no business data; the seed admin works.

    The same mode also runs in the second instance of the isolation check,
    which owns a separate Mail project, so mail assertions belong to
    ``persistent`` (first instance) and to ``recreate``'s own step instead.
    """
    admin = login()
    mailboxes = request(admin, "GET", "/mailboxes")
    assert MARKER not in mailboxes.text
    users = request(admin, "GET", "/users")
    assert MEMBER_EMAIL not in users.text
    save(
        "fresh",
        {
            "initial_admin_works": True,
            "previous_business_data_removed": True,
        },
    )


def mail():
    """The experiment's Mail project keeps the business reply across a
    website-only reset and across a second instance."""
    document = messages(CUSTOMER_EMAIL)
    assert document["total"] >= 1, "website reset must preserve the mail project"
    assert any(MARKER in (m.get("subject") or "") for m in document["messages"]), (
        "the business reply must still be in this experiment's Mail project"
    )
    save(
        "mail-project",
        {"recipient": CUSTOMER_EMAIL, "total": document["total"], "marker": MARKER},
    )


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "serena":
        asyncio.run(serena())
    else:
        globals()[mode]()
