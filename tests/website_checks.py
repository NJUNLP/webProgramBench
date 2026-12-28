"""Container-side HTTP/MCP helpers used by website scene inputs."""

import asyncio
import json
import os
import socket
import struct
import subprocess
import time
import zlib
from pathlib import Path
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

BASE = "http://website.test"
EMAIL = "owner@mail.test"
PASSWORD = "example-website-password"
MARKER = "wcs-adaptation-record"
RESULTS = Path("/workspace/results")


def png_bytes():
    def chunk(kind, payload):
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    raw = b"".join(
        b"\0" + bytes(v for x in range(64) for v in (x * 3, y * 3, 180))
        for y in range(48)
    )
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 48, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def save(name, data):
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / (name + ".json")).write_text(
        json.dumps(data, ensure_ascii=False, indent=2)
    )
    print(json.dumps(data, ensure_ascii=False), flush=True)


def session():
    return httpx.Client(trust_env=False, follow_redirects=True, timeout=None)


def request(s, method, path, **kwargs):
    r = s.request(method, urljoin(BASE, path), **kwargs)
    assert r.is_success, (
        r.status_code,
        r.url,
        BeautifulSoup(r.text, "html.parser").get_text(" ", strip=True)[:3000],
    )
    return r


def form(s, path, values, selector="form", method="POST"):
    page = request(s, "GET", path)
    dom = BeautifulSoup(page.text, "html.parser")
    f = dom.select_one(selector)
    assert f is not None, (path, page.text[:2000])
    data = {
        x["name"]: x.get("value", "")
        for x in f.select("input[name]")
        if x.get("type") not in ("checkbox", "radio", "submit", "button")
    }
    data.update(values)
    headers = {"Referer": str(page.url), "Origin": BASE}
    if dom.body:
        headers.update(
            json.loads(
                dom.body.get("hx-headers")
                or dom.body.get("hx-headers:inherited")
                or "{}"
            )
        )
    return request(
        s,
        method,
        urljoin(str(page.url), f.get("action") or str(page.url)),
        data=data,
        headers=headers,
    )


def database(sql, args=()):
    import psycopg2

    with psycopg2.connect(
        host="database", port=5432, dbname="website", user="website", password="website"
    ) as c:
        with c.cursor() as cursor:
            cursor.execute(sql, args)
            return cursor.fetchall()


def network():
    for host in ["website.test", "mail.test", "serena.test", "database"]:
        assert socket.gethostbyname(host)
    assert database("SELECT current_database(),current_user") == [
        ("website", "website")
    ]
    r = request(session(), "GET", "/")
    assert not r.headers.get("Strict-Transport-Security")
    save(
        "network",
        {
            "business_url": str(r.url),
            "private_database": True,
            "dns": True,
            "http_without_hsts": True,
        },
    )


def browser(path="/"):
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
    flags = (
        [
            "--proxy-server=" + proxy,
            "--proxy-bypass-list=" + os.environ.get("NO_PROXY", "").replace(",", ";"),
        ]
        if proxy
        else ["--no-proxy-server"]
    )
    p = subprocess.run(
        [
            "google-chrome",
            "--headless",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--user-data-dir=/tmp/wcs-website-check-profile",
            *flags,
            "--dump-dom",
            BASE + path,
        ],
        text=True,
        capture_output=True,
    )
    assert p.returncode == 0, p.stderr
    assert "<body" in p.stdout and "ERR_NAME_NOT_RESOLVED" not in p.stdout
    (RESULTS / "browser.html").write_text(p.stdout)
    save("browser", {"headed_browser_dependency_works": True, "url": BASE + path})


def mailbox(email=EMAIL):
    s = session()
    for _ in range(150):
        messages = request(
            s,
            "GET",
            "http://mail.test/api/hacker/v1/mailboxes/"
            + email
            + "/messages?per_page=1024",
        ).json()
        if messages["total"]:
            save("mail", messages)
            return messages
        time.sleep(0.2)
    raise AssertionError("Application mail did not reach its per-experiment Mailu")


async def serena():
    probe = json.loads(Path("/workspace/probe.json").read_text())
    async with streamablehttp_client("http://serena.test:9121/mcp") as (read, write, _):
        async with ClientSession(read, write) as client:
            await client.initialize()
            tools = {tool.name for tool in (await client.list_tools()).tools}
            assert not tools & {'search_for_pattern', 'list_memories', 'read_memory'}, tools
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
                for c in result.content
                if c.type == "text"
                for entry in json.loads(c.text)
            ]
            assert entries, result
            for entry in entries:
                assert (
                    entry["body"].strip()
                    in (Path("/source") / entry["relative_path"]).read_text()
                )
            save(
                "serena",
                {
                    "symbol": probe["symbol"],
                    "matches": len(entries),
                    "bodies_match_ground_source": True,
                },
            )


def run(functions):
    import sys

    RESULTS.mkdir(exist_ok=True)
    mode = sys.argv[1]
    if mode == "network":
        network()
    elif mode == "serena":
        asyncio.run(serena())
    else:
        functions[mode]()
