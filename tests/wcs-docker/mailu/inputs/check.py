"""Real SMTP/IMAP/POP3 and unauthenticated Hacker HTTP checks."""

import argparse
import base64
import imaplib
import json
import poplib
import smtplib
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from email.message import EmailMessage
from pathlib import Path

HOST = "mail.test"
BASE = "http://mail.test/api/hacker/v1"
MAILBOX = "ordinary.user@mail.test"
PASSWORD = "example-mailbox-password"
RESULTS = Path("/workspace/results")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def api(path, method="GET", headers=None, expected=200):
    request = urllib.request.Request(BASE + path, method=method, headers=headers or {})
    try:
        response = OPENER.open(request)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        body = json.load(response)
        assert response.status == expected, (path, response.status, body)
        return body


def save(name, body):
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{name}.json").write_text(
        json.dumps(body, indent=2, ensure_ascii=False)
    )
    print(json.dumps(body, ensure_ascii=False), flush=True)


def deliver(label, recipient=MAILBOX):
    message = EmailMessage()
    message["From"] = "sender@mail.test"
    message["To"] = recipient
    message["Subject"] = f"WCS {label}"
    message.set_content(f"Only {label} owns this message.")
    message.add_alternative(
        f"<p>Only <b>{label}</b> owns this message.</p>", subtype="html"
    )
    message.add_attachment(
        b"test attachment",
        maintype="application",
        subtype="octet-stream",
        filename="sample.bin",
    )
    with smtplib.SMTP(HOST, 25) as smtp:
        assert not smtp.send_message(message)


def received(label, recipient=MAILBOX):
    # SMTP success means queued. Wait for the native asynchronous LMTP delivery,
    # without imposing a separate delivery deadline on the experiment.
    while True:
        body = api(f"/mailboxes/{recipient}/messages?per_page=1024")
        if any(message["subject"] == f"WCS {label}" for message in body["messages"]):
            return body
        time.sleep(0.2)


def seed(label):
    assert api("/health") == {"status": "ok", "domain": HOST, "accounts": 0}
    deliver(label)
    body = received(label)
    accounts = api("/mailboxes")
    assert accounts["count"] == 1
    assert accounts["mailboxes"][0]["email"] == MAILBOX
    assert accounts["mailboxes"][0]["claimed"] is False
    assert not {"namespace", "slot", "account_limit"} & accounts.keys()
    # Stale/irrelevant Authorization headers are also ignored.
    assert (
        api("/health", headers={"Authorization": "Bearer obsolete-test-value"})[
            "accounts"
        ]
        == 1
    )
    message = api(
        f"/mailboxes/{MAILBOX}/messages/{body['messages'][0]['uid']}?include_raw=true&include_attachments=true"
    )
    assert label in message["text"] and label in message["html"]
    assert (
        base64.b64decode(message["attachments"][0]["content_base64"])
        == b"test attachment"
    )
    assert b"Subject: WCS " in base64.b64decode(message["raw_base64"])
    # API reads must not claim the initial protocol password.
    assert api("/mailboxes")["mailboxes"][0]["claimed"] is False
    save(
        "seed",
        {
            "label": label,
            "mailbox": MAILBOX,
            "api_unauthenticated": True,
            "unclaimed_after_read": True,
        },
    )


def verify(label):
    body = api(f"/mailboxes/{MAILBOX}/messages?per_page=1024")
    subjects = [message["subject"] for message in body["messages"]]
    assert f"WCS {label}" in subjects
    other = "beta" if label == "alpha" else "alpha"
    assert f"WCS {other}" not in subjects
    save("isolation", {"label": label, "subjects": subjects})


def protocol():
    with imaplib.IMAP4(HOST, 143) as imap:
        assert imap.login(MAILBOX, PASSWORD)[0] == "OK"
        assert imap.select("INBOX")[0] == "OK"
        # Append more than the old 256-message page cap through native IMAP.
        message = (
            b"From: sender@mail.test\r\nSubject: pagination\r\n\r\nmail content\r\n"
        )
        for _ in range(270):
            assert imap.append("INBOX", None, None, message)[0] == "OK"
    assert api("/mailboxes")["mailboxes"][0]["claimed"] is True
    try:
        with imaplib.IMAP4(HOST, 143) as imap:
            imap.login(MAILBOX, "incorrect-password")
    except imaplib.IMAP4.error:
        pass
    else:
        raise AssertionError("Claimed mailbox must reject an incorrect IMAP password")
    with smtplib.SMTP(HOST, 587) as smtp:
        assert smtp.login("login-first@mail.test", PASSWORD)[0] == 235
        outgoing = EmailMessage()
        outgoing["From"] = "login-first@mail.test"
        outgoing["To"] = MAILBOX
        outgoing["Subject"] = "WCS submission"
        outgoing.set_content("Native authenticated SMTP delivery")
        assert not smtp.send_message(outgoing)
    received("submission")
    try:
        with smtplib.SMTP(HOST, 587) as smtp:
            smtp.login("login-first@mail.test", "incorrect-password")
    except smtplib.SMTPAuthenticationError:
        pass
    else:
        raise AssertionError("Claimed sender must reject an incorrect SMTP password")
    with closing(poplib.POP3(HOST, 110)) as pop:
        pop.user(MAILBOX)
        pop.pass_(PASSWORD)
        assert pop.stat()[0] >= 271
        pop.quit()
    body = api(f"/mailboxes/{MAILBOX}/messages?per_page=1024&summary=true")
    assert len(body["messages"]) >= 271 and body["per_page"] == 1024
    assert "text" not in body["messages"][0]
    assert api(f"/mailboxes/{MAILBOX}/messages?per_page=0", expected=400)
    api("/mailboxes/missing@mail.test/messages", expected=404)
    save(
        "protocol",
        {
            "imap_claimed": True,
            "smtp_first_login": True,
            "pop3": True,
            "messages_in_one_page": len(body["messages"]),
        },
    )


def accounts():
    # Mailbox lookup happens at RCPT TO. RSET avoids queueing hundreds of copies.
    # No namespace registration or wcs- prefix is involved.
    with smtplib.SMTP(HOST, 25) as smtp:
        smtp.ehlo()
        assert smtp.mail("sender@mail.test")[0] == 250
        for number in range(270):
            assert smtp.rcpt(f"ordinary-{number}@mail.test")[0] == 250
        smtp.rset()
    rows = api("/mailboxes")["mailboxes"]
    assert len(rows) > 256
    assert all("namespace" not in row and "slot" not in row for row in rows)
    race = "first-password-wins@mail.test"
    deliver("race", race)
    received("race", race)

    def claim(password):
        try:
            with imaplib.IMAP4(HOST, 143) as imap:
                imap.login(race, password)
            return True
        except imaplib.IMAP4.error:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(claim, ["first-password", "second-password"]))
    assert sum(outcomes) == 1
    save(
        "accounts",
        {
            "accounts": api("/health")["accounts"],
            "more_than_256": True,
            "first_claim_race": outcomes,
        },
    )


def clear():
    body = api(f"/mailboxes/{MAILBOX}", method="DELETE")
    assert body["deleted_accounts"] == [MAILBOX] and body["purged_messages"] >= 271
    assert api("/mailboxes", method="DELETE")["deleted_accounts"] > 256
    assert api("/mailboxes")["count"] == 0
    # Ordinary Mailu admin was never a Hacker account and is not exposed/deleted.
    api("/mailboxes/admin@mail.test/messages", expected=404)
    save(
        "clear",
        {"anonymous_delete_one": True, "anonymous_delete_all": True, "accounts": 0},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "mode", choices=["seed", "verify", "protocol", "accounts", "clear"]
    )
    parser.add_argument("label", nargs="?", default="alpha")
    args = parser.parse_args()
    if args.mode in ("seed", "verify"):
        globals()[args.mode](args.label)
    else:
        globals()[args.mode]()
