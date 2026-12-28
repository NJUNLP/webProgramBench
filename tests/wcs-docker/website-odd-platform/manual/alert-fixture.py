#!/usr/bin/env python3
"""Raise one alert through the native ingestion endpoint for manual mail testing.

Run from the experiment's ground container after manual-fixture.py:

    uv run wcs-exp exec workspace/odd-platform/manual ground/ground -- \
        python3 /workspace/alert-fixture.py

The native alertmanager ingest route requires the administrator session (it is
not part of the anonymous ingestion API), so this script signs in first. The
notification subscriber reads PostgreSQL logical replication and sends an e-mail
through the experiment Mailu to owner@mail.test. Delivery can take a minute;
inspect the mailbox with the URL printed at the end.
"""

import http.cookiejar
import json
import urllib.error
import urllib.parse
import urllib.request

BASE = "http://website.test"
USERNAME = "wcs_owner"
PASSWORD = "example-website-password"
MARKER = "manual-test"
ODDRN = "//postgresql/host/website.test/databases/manual_test/tables/orders_clean"


class Client:
    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def open(self, request):
        try:
            with self.opener.open(request, timeout=60) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def login(self):
        status, _ = self.open(
            urllib.request.Request(
                BASE + "/login",
                data=urllib.parse.urlencode(
                    {"username": USERNAME, "password": PASSWORD}
                ).encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
        )
        assert status in (200, 302), status
        status, body = self.open(urllib.request.Request(BASE + "/api/identity/whoami"))
        assert status == 200 and b'"username":"' + USERNAME.encode() in body, (
            status,
            body[:200],
        )


def main():
    client = Client()
    client.login()
    payload = {
        "alerts": [
            {
                "labels": {
                    "alertname": MARKER,
                    "entity_oddrn": ODDRN,
                    "severity": "warning",
                },
                "generatorURL": BASE + "/graph",
                "startsAt": "2026-01-01T00:00:00",
            }
        ]
    }
    status, body = client.open(
        urllib.request.Request(
            BASE + "/ingestion/alert/alertmanager",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
    )
    assert status in (200, 204), (status, body[:500])
    print(f"alert accepted (HTTP {status}) for {ODDRN}")
    print(f"open in the browser: {BASE}/alerts")
    print("mailbox: http://mail.test/api/hacker/v1/mailboxes/owner@mail.test/messages")


if __name__ == "__main__":
    main()
