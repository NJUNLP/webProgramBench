"""Real Chromium (CDP) checks for retained Docspell UI and excluded features.

This is not a dump-dom-only check: the browser logs in with the native form,
navigates the SPA, creates a tag through the real UI, observes the actual
network request log and opens the share URL that arrived by mail.
"""

import asyncio
import base64
import json
import subprocess
import tempfile
import time
from pathlib import Path

import httpx
import websockets

BASE = "http://website.test"
RESULTS = Path("/workspace/results")
STATE = json.loads((RESULTS / "business.json").read_text())
ACCOUNT = STATE["account"]
PASSWORD = STATE["password"]
MARKER = "wcsdocspellmarker"
UI_TAG = STATE["ui_tag"]


async def main():
    RESULTS.mkdir(parents=True, exist_ok=True)
    requests = []
    exceptions = []
    with (RESULTS / "chrome.log").open("w") as log:
        process = subprocess.Popen(
            [
                "google-chrome",
                "--headless",
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--no-proxy-server",
                "--remote-debugging-port=9222",
                "--user-data-dir=" + tempfile.mkdtemp(prefix="docspell-cdp-"),
                "about:blank",
            ],
            stdout=log,
            stderr=log,
        )
        try:
            tabs = None
            for _ in range(150):
                try:
                    response = httpx.get(
                        "http://127.0.0.1:9222/json", trust_env=False, timeout=2
                    ).json()
                    tabs = [
                        tab
                        for tab in response
                        if tab.get("type") == "page" and tab.get("url") == "about:blank"
                    ]
                    if tabs:
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.2)
            assert tabs, "Chromium CDP did not start"
            async with websockets.connect(
                tabs[0]["webSocketDebuggerUrl"], max_size=30_000_000
            ) as connection:
                sequence = 0

                async def call(method, params=None):
                    nonlocal sequence
                    sequence += 1
                    identity = sequence
                    await connection.send(
                        json.dumps(
                            {"id": identity, "method": method, "params": params or {}}
                        )
                    )
                    while True:
                        message = json.loads(await connection.recv())
                        if message.get("method") == "Network.requestWillBeSent":
                            requests.append(message["params"]["request"]["url"])
                        elif message.get("method") in (
                            "Runtime.exceptionThrown",
                            "Network.loadingFailed",
                        ):
                            exceptions.append(message)
                        if message.get("id") == identity:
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

                async def wait(expression, label, timeout=60):
                    deadline = time.time() + timeout
                    while time.time() < deadline:
                        if await evaluate(expression):
                            return
                        await asyncio.sleep(0.2)
                    raise AssertionError(
                        f"timeout waiting for {label}: "
                        + str(await evaluate("document.body.innerText"))[:2000]
                    )

                async def navigate(url):
                    result = await call("Page.navigate", {"url": url})
                    assert not result.get("errorText"), result
                    await asyncio.sleep(0.5)

                async def html():
                    return await evaluate("document.documentElement.outerHTML")

                async def shot(name):
                    image = await call("Page.captureScreenshot", {"format": "png"})
                    (RESULTS / name).write_bytes(base64.b64decode(image["data"]))

                async def body():
                    return await evaluate("document.body.innerText")

                await call("Page.enable")
                await call("Emulation.setDeviceMetricsOverride", {
                    "width": 1280,
                    "height": 900,
                    "deviceScaleFactor": 1,
                    "mobile": False,
                })
                await call("Runtime.enable")
                await call("Network.enable")

                # Login page: no OIDC providers, native registration retained.
                await navigate(BASE + "/app/login")
                await wait(
                    "!!document.querySelector('input[name=username]') "
                    "&& !!document.querySelector('input[name=password]')",
                    "native login form",
                )
                login_html = await html()
                (RESULTS / "login.html").write_text(login_html)
                assert await evaluate(
                    "Array.from(document.querySelectorAll('a')).filter(a => "
                    "(a.getAttribute('href') || '').toLowerCase().includes('openid') "
                    "|| (a.textContent || '').toLowerCase().includes('openid')).length === 0"
                ), "OIDC provider links must be hidden"
                assert await evaluate(
                    "!!document.querySelector('a[href*=\"/app/register\"]')"
                ), "native registration link must remain"
                await shot("login.png")

                await evaluate(
                    "(() => { const el=document.querySelector('input[name=username]');"
                    "el.value=" + json.dumps(ACCOUNT) + ";"
                    "el.dispatchEvent(new Event('input',{bubbles:true}));"
                    "el.dispatchEvent(new Event('change',{bubbles:true}));"
                    "const pw=document.querySelector('input[name=password]');"
                    "pw.value=" + json.dumps(PASSWORD) + ";"
                    "pw.dispatchEvent(new Event('input',{bubbles:true}));"
                    "pw.dispatchEvent(new Event('change',{bubbles:true}));"
                    "document.querySelector('form button[type=submit]').click();"
                    "return true; })()"
                )
                await wait(
                    "location.pathname !== '/app/login'", "native login to complete"
                )

                # Manage Data: addon menus are hidden and no addon HTTP fires.
                start = len(requests)
                await navigate(BASE + "/app/managedata")
                await wait(
                    "!!document.querySelector('#sidebar') "
                    "&& document.body.innerText.includes('Manage Data')",
                    "Manage Data page",
                )
                await asyncio.sleep(2)
                manage_requests = requests[start:]
                manage_resources = await evaluate(
                    "performance.getEntriesByType('resource').map(e => e.name)"
                )
                addon_requests = [
                    url
                    for url in [*manage_requests, *manage_resources]
                    if "/api/v1/sec/addon" in url or "/addonrunconfig" in url
                ]
                assert not addon_requests, addon_requests
                addon_tabs = await evaluate(
                    "Array.from(document.querySelectorAll('#sidebar a'))"
                    ".filter(a => /addon/i.test(a.innerText))"
                    ".map(a => ({text:a.innerText, hidden:"
                    "getComputedStyle(a).display==='none'||a.offsetParent===null}))"
                )
                assert all(tab["hidden"] for tab in addon_tabs), addon_tabs
                assert await evaluate(
                    "Array.from(document.querySelectorAll('#sidebar a'))"
                    ".filter(a => a.offsetParent !== null)"
                    ".some(a => /folders|bookmarks|tags/i.test(a.innerText))"
                ), "retained Manage Data menus must stay visible"
                manage_html = await html()
                (RESULTS / "managedata.html").write_text(manage_html)
                await shot("managedata.png")

                # Retained UI operation: create a tag through the native form.
                await evaluate(
                    "(() => { const el=Array.from(document.querySelectorAll('a,button'))"
                    ".find(x => (x.innerText || '').trim().includes('New Tag'));"
                    "if (!el) return false; el.click(); return true; })()"
                )
                await wait(
                    "!!document.querySelector('#tagname')", "native tag form"
                )
                await evaluate(
                    "(() => { const el=document.querySelector('#tagname');"
                    "el.value=" + json.dumps(UI_TAG) + ";"
                    "el.dispatchEvent(new Event('input',{bubbles:true}));"
                    "el.dispatchEvent(new Event('change',{bubbles:true}));"
                    "return true; })()"
                )
                await evaluate(
                    "(() => { const el=Array.from(document.querySelectorAll('a,button'))"
                    ".find(x => (x.innerText || '').trim() === 'Submit');"
                    "if (!el) return false; el.click(); return true; })()"
                )
                await wait(
                    "document.body.innerText.includes(" + json.dumps(UI_TAG) + ")",
                    "UI-created tag to be listed",
                )
                await shot("managedata-tag.png")

                # Collective settings: the integration switch stays hidden when
                # the integration endpoint is disabled.
                start = len(requests)
                await navigate(BASE + "/app/csettings")
                await wait(
                    "document.body.innerText.includes('Collective Settings')",
                    "collective settings page",
                )
                await evaluate(
                    "(() => { const el=Array.from(document.querySelectorAll('#sidebar a'))"
                    ".find(a => (a.innerText || '').trim() === 'Settings');"
                    "if (!el) return false; el.click(); return true; })()"
                )
                await wait(
                    "!!document.querySelector('#int-endpoint-enabled')",
                    "native collective settings form",
                )
                await asyncio.sleep(1)
                settings_requests = requests[start:]
                settings_resources = await evaluate(
                    "performance.getEntriesByType('resource').map(e => e.name)"
                )
                assert not [
                    url
                    for url in [*settings_requests, *settings_resources]
                    if "/api/v1/sec/addon" in url or "/addonrunconfig" in url
                ], settings_requests
                integration = await evaluate(
                    "(() => { const box=document.querySelector('#int-endpoint-enabled');"
                    "if (!box) return null; return {visible: box.offsetParent!==null,"
                    "text: document.body.innerText.includes('Integration Endpoint')}; })()"
                )
                assert integration is None or (
                    integration["visible"] is False and integration["text"] is False
                ), integration
                (RESULTS / "csettings.html").write_text(await html())
                await shot("csettings.png")

                # Item detail: direct URL works; no Run Addon control or request.
                start = len(requests)
                await navigate(BASE + "/app/item/" + STATE["item_id"])
                await wait(
                    "document.body.innerText.toLowerCase().includes('attach') "
                    "|| document.body.innerText.includes("
                    + json.dumps(
                        STATE.get("item_name")
                        or STATE.get("attachment_name")
                        or MARKER
                    )
                    + ") || document.body.innerText.includes("
                    + json.dumps(MARKER)
                    + ")",
                    "item detail page",
                )
                await asyncio.sleep(2)
                item_requests = requests[start:]
                item_resources = await evaluate(
                    "performance.getEntriesByType('resource').map(e => e.name)"
                )
                assert not [
                    url
                    for url in [*item_requests, *item_resources]
                    if "/api/v1/sec/addon" in url or "/addonrunconfig" in url
                ], item_requests
                run_addon = await evaluate(
                    "Array.from(document.querySelectorAll('a,button'))"
                    ".filter(x => /run addon|run an addon/i.test("
                    "(x.innerText||'')+' '+(x.getAttribute('title')||'')))"
                    ".map(x => getComputedStyle(x).display==='none'"
                    "|| x.offsetParent===null)"
                )
                assert all(run_addon), run_addon
                item_html = await html()
                (RESULTS / "item.html").write_text(item_html)
                await shot("item.png")

                # The HTTP share link extracted from the new mail must open and
                # show the shared item without a password prompt.
                share_url = (RESULTS / "mail-share-url.txt").read_text().strip()
                assert share_url == STATE["share_url"], (
                    "browser must follow the link from the new mail",
                    share_url,
                    STATE["share_url"],
                )
                share_condition = (
                    "document.body.innerText.includes(" + json.dumps(MARKER) + ")"
                )
                for value in (STATE.get("item_name"), STATE.get("attachment_name")):
                    if value:
                        share_condition += (
                            " || document.body.innerText.includes("
                            + json.dumps(value)
                            + ")"
                        )
                await navigate(share_url)
                await wait(
                    share_condition,
                    "shared item listing from the mail link",
                    timeout=90,
                )
                share_html = await html()
                (RESULTS / "share.html").write_text(share_html)
                await shot("share.png")
                await navigate(share_url + "/" + STATE["item_id"])
                await wait(
                    "(" + share_condition + ") && "
                    + "!/password required|enter.*password/i.test("
                    "document.body.innerText)",
                    "shared item detail from the mail link",
                    timeout=90,
                )
                await shot("share-item.png")
                share_text = await body()

                addon_all = [
                    url
                    for url in requests
                    if "/api/v1/sec/addon" in url or "/addonrunconfig" in url
                ]
                assert not addon_all, addon_all
                (RESULTS / "browser-network.json").write_text(
                    json.dumps(
                        {
                            "requests": requests,
                            "addon_requests": addon_all,
                            "js_network_or_runtime_events": len(exceptions),
                        },
                        indent=2,
                    )
                    + "\n"
                )
                result = {
                    "real_browser_login": True,
                    "login_page_without_oidc": True,
                    "registration_link_retained": True,
                    "managedata_addon_tabs_hidden": True,
                    "managedata_addon_requests_absent": True,
                    "collective_integration_switch_hidden": True,
                    "ui_created_tag": UI_TAG,
                    "item_detail_direct_url": True,
                    "run_addon_control_hidden": True,
                    "share_link_opened_from_mail": True,
                    "share_page_contains_shared_item": (
                        MARKER in share_text
                        or (STATE.get("attachment_name") or "\0") in share_text
                        or MARKER in (RESULTS / "share.html").read_text()
                    ),
                    "addon_requests_observed": addon_all,
                    "js_exceptions": len(exceptions),
                }
                (RESULTS / "browser.json").write_text(
                    json.dumps(result, indent=2) + "\n"
                )
                print(json.dumps(result, indent=2), flush=True)
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


asyncio.run(main())
