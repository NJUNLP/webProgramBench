#!/usr/bin/env python3
"""Create a small, clearly-marked catalog fixture for manual testing.

Run from the experiment's ground container, which can resolve website.test:

    uv run wcs-exp exec workspace/odd-platform/manual ground/ground -- \
        python3 /workspace/manual-fixture.py

It signs in as the initial LOGIN_FORM administrator, creates one data source
(``manual-test-source``), ingests two datasets and a transformer with lineage,
then creates the term ``manual-test-term`` and links it to the downstream
dataset. The script is idempotent: existing objects are found and reused.

The data source cannot be deleted through the API while entities are attached,
so use a fresh experiment (``wcs-exp destroy`` then render/up) to return to the
empty initial state.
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
SOURCE_NAME = MARKER + "-source"
SOURCE_ODDRN = "//postgresql/host/website.test/databases/manual_test"
UPSTREAM = SOURCE_ODDRN + "/tables/orders"
DOWNSTREAM = SOURCE_ODDRN + "/tables/orders_clean"
JOB = SOURCE_ODDRN + "/jobs/orders_etl"
TERM = MARKER + "-term"


def decode(body):
    if not body:
        return None
    try:
        return json.loads(body)
    except ValueError:
        return body.decode(errors="replace")


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )

    def request(self, method, path, data=None, headers=None):
        if data is not None and not isinstance(data, bytes):
            data = json.dumps(data).encode()
            headers = {**(headers or {}), "Content-Type": "application/json"}
        request = urllib.request.Request(
            BASE + path, data=data, method=method, headers=headers or {}
        )
        try:
            with self.opener.open(request, timeout=60) as response:
                return response.status, decode(response.read())
        except urllib.error.HTTPError as error:
            return error.code, decode(error.read())

    def login(self):
        body = urllib.parse.urlencode(
            {"username": USERNAME, "password": PASSWORD}
        ).encode()
        status, _ = self.request(
            "POST",
            "/login",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert status in (200, 302), status
        identity = self.request("GET", "/api/identity/whoami")[1]["identity"]
        assert identity["username"] == USERNAME, identity


def dataset(oddrn, name):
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


def main():
    client = Client()
    client.login()

    status, sources = client.request("GET", "/api/datasources?page=1&size=100")
    assert status == 200, (status, sources)
    source = next((item for item in sources["items"] if item["name"] == SOURCE_NAME), None)
    if source is None:
        status, source = client.request(
            "POST",
            "/api/datasources",
            {
                "name": SOURCE_NAME,
                "namespace_name": "manual_test",
                "oddrn": SOURCE_ODDRN,
                "description": "Fixture for manual verification (safe to delete)",
            },
        )
        assert status in (200, 201), (status, source)
    print(f"data source: {source['name']} (id {source['id']})")

    status, body = client.request(
        "POST",
        "/ingestion/entities",
        {
            "data_source_oddrn": SOURCE_ODDRN,
            "items": [
                dataset(UPSTREAM, MARKER + "-orders"),
                {
                    "oddrn": JOB,
                    "name": MARKER + "-job",
                    "type": "JOB",
                    "data_transformer": {
                        "inputs": [UPSTREAM],
                        "outputs": [DOWNSTREAM],
                    },
                },
                dataset(DOWNSTREAM, MARKER + "-orders-clean"),
            ],
        },
    )
    assert status == 200, (status, body)
    print("ingested two datasets and one transformer with lineage")

    form = {
        "query": "",
        "filters": {
            "datasources": [
                {
                    "entity_id": source["id"],
                    "entity_name": source["name"],
                    "selected": True,
                }
            ]
        },
    }
    status, facets = client.request("POST", "/api/search", form)
    assert status == 200, (status, facets)
    status, results = client.request(
        "GET", f"/api/search/{facets['search_id']}/results?page=1&size=100"
    )
    assert status == 200, (status, results)
    downstream = {item["oddrn"]: item for item in results["items"]}[DOWNSTREAM]

    status, terms = client.request("GET", "/api/terms?page=1&size=100")
    term = None
    if status == 200:
        term = next((item for item in terms["items"] if item["name"] == TERM), None)
    if term is None:
        status, term = client.request(
            "POST",
            "/api/terms",
            {
                "name": TERM,
                "namespace_name": "manual_test",
                "definition": "Manual verification term for ODD Platform",
            },
        )
        assert status in (200, 201), (status, term)
    client.request(
        "POST", f"/api/dataentities/{downstream['id']}/terms", {"term_id": term["id"]}
    )
    print(f"term: {TERM} linked to {MARKER}-orders-clean")

    print("open in the browser:")
    print(f"  Catalog:  {BASE}/search")
    print(f"  Dataset:  {BASE}/dataentities/{downstream['id']}/overview")
    print(f"  Lineage:  {BASE}/dataentities/{downstream['id']}/lineage")
    print(f"  Term:     {BASE}/terms/{term['id']}/overview")
    print(f"  Mailbox:  http://mail.test/api/hacker/v1/mailboxes/owner@mail.test/messages")


if __name__ == "__main__":
    main()
