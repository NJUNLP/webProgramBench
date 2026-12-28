#!/usr/bin/env python3
"""Provision the test account and its mail settings through Docspell's native API."""

from __future__ import annotations

import imaplib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

INPUT_DIR = Path(os.environ.get("WCS_INPUT_DIR", "/opt/wcs/input"))
API = "http://127.0.0.1:80"
OPENER = build_opener(ProxyHandler({}))
SETTINGS = "/api/v1/sec/email/settings"
MAIL_HOST = "mail.test"


def request(path, body=None, token=None, *, allow_missing=False):
    headers = {"Accept": "application/json"}
    if token is not None:
        headers["X-Docspell-Auth"] = token
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"

    try:
        with OPENER.open(Request(API + path, data=data, headers=headers), timeout=10) as response:
            return json.load(response)
    except HTTPError as error:
        if allow_missing and error.code == 404:
            return None
        raise RuntimeError(f"{path} returned HTTP {error.code}") from None


def wait_for_restserver():
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        try:
            request("/api/info/version")
            return
        except (URLError, RuntimeError, TimeoutError):
            time.sleep(2)
    raise RuntimeError("Docspell's HTTP server did not become ready")


def seed_exists(account, smtp_name, imap_name):
    # Use a read-only lookup so established accounts can change their passwords
    # without requiring the original credentials on subsequent starts.
    query = """
        SELECT EXISTS (
            SELECT 1 FROM user_ u
            JOIN collective c ON c.id = u.coll_id
            JOIN useremail smtp ON smtp.uid = u.uid AND smtp.name = :'smtp_name'
            JOIN userimap imap ON imap.uid = u.uid AND imap.name = :'imap_name'
            WHERE c.name = :'collective' AND u.login = :'login'
        );
    """
    result = subprocess.run(
        [
            "psql", "-XAtq", "-v", "ON_ERROR_STOP=1",
            "-v", f"collective={account['COLLECTIVE']}",
            "-v", f"login={account['USERNAME']}",
            "-v", f"smtp_name={smtp_name}",
            "-v", f"imap_name={imap_name}",
        ],
        input=query, text=True, stdout=subprocess.PIPE, check=True, timeout=15,
    )
    return result.stdout.strip() == "t"


def login_or_register(account):
    collective = account["COLLECTIVE"]
    username = account["USERNAME"]
    password = account["PASSWORD"]
    credentials = {"account": f"{collective}/{username}", "password": password}
    result = request("/api/v1/open/auth/login", credentials)
    if not result["success"]:
        request("/api/v1/open/signup/register", {
            "collectiveName": collective,
            "login": username,
            "password": password,
        })
        # If another start registered the account concurrently, the login
        # still verifies that it is the expected account.
        result = request("/api/v1/open/auth/login", credentials)
    if not result["success"] or result["requireSecondFactor"] or not result.get("token"):
        raise RuntimeError("could not authenticate the provisioned Docspell account")
    return result["token"]


def verify_mailbox(address, password):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        try:
            with imaplib.IMAP4(MAIL_HOST, 143, timeout=5) as connection:
                connection.login(address, password)
            return
        except (imaplib.IMAP4.error, OSError):
            time.sleep(2)
    raise RuntimeError("could not sign in to the initial Mailu inbox")


def ensure_connection(protocol, settings, token):
    route = f"{SETTINGS}/{protocol}"
    detail = f"{route}/{quote(settings['name'], safe='')}"
    existing = request(detail, token=token, allow_missing=True)
    if existing is not None:
        return existing

    request(route, settings, token)
    saved = request(detail, token=token, allow_missing=True)
    if saved is None:
        raise RuntimeError(f"Docspell did not persist the initial {protocol.upper()} settings")
    return saved


def main():
    raw = (INPUT_DIR / "provided_resource_values.json").read_bytes()
    resources = json.loads(raw)["resources"] if raw else {}
    if not isinstance(resources, dict):
        raise ValueError("provided_resource_values.json must contain a resources object")
    if not resources:
        return
    if set(resources) != {"InitialWebsiteAccount", "InitialSmtpConnection", "InitialImapConnection"}:
        raise ValueError("unexpected initial Docspell resources")

    account = resources["InitialWebsiteAccount"]
    smtp = resources["InitialSmtpConnection"]
    imap = resources["InitialImapConnection"]
    mailbox = imap["MAILBOX_ADDRESS"]
    wait_for_restserver()
    if seed_exists(account, smtp["SMTP_NAME"], imap["IMAP_NAME"]):
        return
    token = login_or_register(account)
    verify_mailbox(mailbox, imap["MAILBOX_PASSWORD"])
    smtp_saved = ensure_connection("smtp", {
        "name": smtp["SMTP_NAME"],
        "smtpHost": MAIL_HOST,
        "smtpPort": 25,
        "from": mailbox,
        "sslType": "none",
        "ignoreCertificates": False,
    }, token)
    imap_saved = ensure_connection("imap", {
        "name": imap["IMAP_NAME"],
        "imapHost": MAIL_HOST,
        "imapPort": 143,
        "imapUser": mailbox,
        "imapPassword": imap["MAILBOX_PASSWORD"],
        "sslType": "none",
        "ignoreCertificates": False,
        "useOAuth": False,
    }, token)
    if smtp_saved["from"] != mailbox or imap_saved["imapUser"] != mailbox:
        raise RuntimeError("initial SMTP and IMAP settings use different mailboxes")
    print("[docspell init] Seeded the test account and SMTP/IMAP settings", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"[docspell init] ERROR: {error}", file=sys.stderr)
        raise SystemExit(1) from None
