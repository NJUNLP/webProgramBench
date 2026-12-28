"""Real Chromium interaction for Crater through CDP.

This is not a DOM-dump check: a headless Chrome is driven over the DevTools
protocol so the SPA performs its own Sanctum login, Vue router navigation and
axios requests. Evidence is written to /workspace/results.
"""

import asyncio
import base64
import json
import subprocess
from pathlib import Path

import httpx
import websockets

BASE = "http://website.test"
EMAIL = "owner@mail.test"
PASSWORD = "Changed-website-456!"
MARKER = "wcs-crater-persistent"
CUSTOMER = "customer@mail.test"
MAIL_SUBJECT = "wcs-crater-mail-test"
MAILU = "http://mail.test/api/hacker/v1"

EXCLUDED_REQUESTS = (
    "/api/v1/modules",
    "/api/v1/check/update",
    "/api/v1/update/",
    "/api/v1/backups",
    "/api/v1/download-backup",
    "/api/v1/exchange-rate-providers",
    "/api/v1/supported-currencies",
)
DIRECT_URLS = (
    "/admin/modules",
    "/admin/settings/update-app",
    "/admin/settings/backup",
    "/admin/settings/exchange-rate-provider",
)
DIALOG = (
    "document.querySelector('[role=dialog]') "
    "|| document.querySelector('.fixed.inset-0.z-20')"
)


def messages(recipient):
    r = httpx.get(
        f"{MAILU}/mailboxes/{recipient}/messages?per_page=1024",
        trust_env=False,
        timeout=30,
    )
    if r.status_code == 404:
        return []
    r.raise_for_status()
    return r.json().get("messages", [])


async def main():
    out = Path("/workspace/results")
    out.mkdir(exist_ok=True)
    chrome = out / "chrome.log"
    log = chrome.open("w")
    process = subprocess.Popen(
        [
            "google-chrome",
            "--headless",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--no-proxy-server",
            "--remote-debugging-port=9222",
            "--user-data-dir=/tmp/crater-cdp",
            "--window-size=1440,1000",
            "about:blank",
        ],
        stdout=log,
        stderr=log,
    )
    try:
        tabs = None
        for _ in range(150):
            try:
                candidates = httpx.get(
                    "http://127.0.0.1:9222/json", trust_env=False, timeout=5
                ).json()
                tabs = [
                    tab
                    for tab in candidates
                    if tab.get("type") == "page" and tab.get("url") == "about:blank"
                ]
                if tabs:
                    break
            except Exception:
                pass
            await asyncio.sleep(0.2)
        assert tabs, "Chrome DevTools endpoint did not start"

        async with websockets.connect(
            tabs[0]["webSocketDebuggerUrl"], max_size=30_000_000
        ) as ws:
            sequence = 0
            requests = []
            report = {}

            async def call(method, params=None):
                nonlocal sequence
                sequence += 1
                identifier = sequence
                await ws.send(
                    json.dumps(
                        {"id": identifier, "method": method, "params": params or {}}
                    )
                )
                while True:
                    message = json.loads(await ws.recv())
                    if message.get("method") == "Network.requestWillBeSent":
                        requests.append(
                            message["params"]["request"]["url"]
                        )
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

            async def wait_js(expression, timeout=30):
                for _ in range(int(timeout * 5)):
                    try:
                        if await evaluate(expression):
                            return True
                    except AssertionError:
                        pass
                    await asyncio.sleep(0.2)
                return False

            async def navigate(path):
                result = await call("Page.navigate", {"url": BASE + path})
                assert not result.get("errorText"), result
                await asyncio.sleep(0.4)

            async def screenshot(name):
                shot = await call("Page.captureScreenshot", {"format": "png"})
                (out / (name + ".png")).write_bytes(base64.b64decode(shot["data"]))

            async def excluded_requests(step):
                hits = [
                    url
                    for url in requests
                    if any(pattern in url for pattern in EXCLUDED_REQUESTS)
                ]
                assert not hits, (step, hits)
                return hits

            async def api_calls():
                return sorted({url for url in requests if "/api/" in url})

            async def page_text():
                return await evaluate("document.body.innerText")

            await call("Page.enable")
            await call("Runtime.enable")
            await call("Network.enable")

            # 1. Real SPA login with the password changed by the business flow.
            await navigate("/login")
            if not await wait_js(
                "!!document.querySelector('input[name=email]') "
                "&& !!document.querySelector('input[name=password]')"
            ):
                (out / "browser-login-dom.html").write_text(
                    await evaluate("document.documentElement.outerHTML")
                )
                raise AssertionError("login form did not render")
            await evaluate(
                "(() => {"
                f"const values={{email:{json.dumps(EMAIL)},password:{json.dumps(PASSWORD)}}};"
                "for (const [name,value] of Object.entries(values)) {"
                "const element=document.querySelector('input[name='+name+']');"
                "element.value=value;"
                "element.dispatchEvent(new Event('input',{bubbles:true}));"
                "element.dispatchEvent(new Event('change',{bubbles:true}));"
                "}"
                "document.querySelector('form#loginForm').requestSubmit();"
                "return true;})()"
            )
            if not await wait_js(
                "location.pathname === '/admin/dashboard' && "
                "document.body.innerText.includes('Dashboard')",
                45,
            ):
                (out / "browser-login-dom.html").write_text(
                    await evaluate("document.documentElement.outerHTML")
                )
                raise AssertionError(
                    await evaluate("location.href + ' ' + document.body.innerText")
                )
            await asyncio.sleep(1)
            dashboard = await page_text()
            assert "Customers" in dashboard and "Invoices" in dashboard, dashboard[:2000]
            assert "Modules" not in dashboard, dashboard[:2000]
            await excluded_requests("login-dashboard")
            report["dashboard_api_requests"] = await api_calls()
            await screenshot("browser-dashboard")
            (out / "browser-dashboard.html").write_text(
                await evaluate("document.documentElement.outerHTML")
            )

            # 2. Settings menu: excluded entries are gone, shared pages remain.
            requests.clear()
            await navigate("/admin/settings/account-settings")
            assert await wait_js(
                "document.body.innerText.includes('Account Settings')"
            ), "settings page did not render"
            settings_text = await page_text()
            for absent in ("Update App", "Backup", "Exchange Rate"):
                assert absent not in settings_text, (absent, settings_text[:3000])
            for present in ("File Disk", "Mail Configuration"):
                assert present in settings_text, (present, settings_text[:3000])
            await excluded_requests("settings")
            report["settings_page"] = {
                "excluded_entries_absent": True,
                "shared_entries_present": True,
                "api_requests": await api_calls(),
            }
            await screenshot("browser-settings")

            # 3. Direct URLs must land on the SPA 404 without excluded API calls.
            direct = []
            for url in DIRECT_URLS:
                requests.clear()
                await navigate(url)
                ok = await wait_js(
                    "document.body.innerText.includes('Whoops! You got Lost!') "
                    "&& document.body.innerText.includes('404')"
                )
                if not ok:
                    (out / "browser-direct-dom.html").write_text(
                        await evaluate("document.documentElement.outerHTML")
                    )
                    raise AssertionError(
                        url + " " + str(await evaluate("location.href"))
                    )
                path = await evaluate("location.pathname")
                hits = await excluded_requests(url)
                direct.append(
                    {
                        "url": url,
                        "final_path": path,
                        "spa_not_found": True,
                        "excluded_requests": hits,
                    }
                )
            await screenshot("browser-not-found")
            report["excluded_direct_urls"] = direct

            # 4. File Disk keeps the local driver and the PDF switch.
            requests.clear()
            await navigate("/admin/settings/file-disk")
            assert await wait_js(
                "document.body.innerText.includes('Save PDFs to Disk')"
            ), "file disk page did not render"
            drivers = await evaluate(
                "fetch('/api/v1/disk/drivers',"
                "{headers:{Accept:'application/json'}}).then(r=>r.json())"
            )
            assert [driver["value"] for driver in drivers["drivers"]] == [
                "local"
            ], drivers
            assert "local" in (await page_text()).lower()
            await excluded_requests("file-disk")
            await screenshot("browser-file-disk")
            report["file_disk"] = {
                "drivers": drivers["drivers"],
                "save_pdfs_to_disk_visible": True,
                "api_requests": await api_calls(),
            }

            # 5. Mail Configuration shows the Compose SMTP settings and the
            #    real "Test Mail" dialog reaches the experiment Mailu.
            requests.clear()
            await navigate("/admin/settings/mail-configuration")
            assert await wait_js(
                "!!document.querySelector('input[name=mail_host]') "
                "&& document.querySelector('input[name=mail_host]').value === 'mail.test'",
                30,
            ), "mail configuration did not load"
            mail_host = await evaluate(
                "document.querySelector('input[name=mail_host]').value"
            )
            mail_port = await evaluate(
                "document.querySelector('input[name=mail_port]').value"
            )
            mail_config = await evaluate(
                "fetch('/api/v1/mail/config',"
                "{headers:{Accept:'application/json'}}).then(r=>r.json())"
            )
            assert mail_host == "mail.test" and mail_port == "25", (
                mail_host,
                mail_port,
            )
            assert mail_config["mail_driver"] == "smtp", mail_config
            assert "smtp" in (await page_text()).lower()

            before = {str(item["uid"]) for item in messages(CUSTOMER)}
            clicked = await evaluate(
                "(() => {const button=[...document.querySelectorAll('button')]"
                ".find(x=>x.innerText.includes('Test Mail Configuration'));"
                "if (!button) return false; button.click(); return true;})()"
            )
            assert clicked, "test mail button not found"
            assert await wait_js(f"!!({DIALOG})"), (
                "test mail dialog did not open"
            )
            filled = await evaluate(
                "(() => {"
                f"const dialog={DIALOG};"
                "const texts=[...dialog.querySelectorAll('input[type=text]')];"
                "const textarea=dialog.querySelector('textarea');"
                "const submit=dialog.querySelector('button[type=submit]');"
                "if (texts.length < 2 || !textarea || !submit) return false;"
                "const set=(element,value)=>{element.value=value;"
                "element.dispatchEvent(new Event('input',{bubbles:true}));"
                "element.dispatchEvent(new Event('change',{bubbles:true}));};"
                f"set(texts[0], {json.dumps(CUSTOMER)});"
                f"set(texts[1], {json.dumps(MAIL_SUBJECT)});"
                f"set(textarea, {json.dumps(MARKER + ' mail test')});"
                "submit.click(); return true;})()"
            )
            assert filled, "test mail dialog fields not found"
            for _ in range(200):
                if not await evaluate(f"!!({DIALOG})"):
                    break
                await asyncio.sleep(0.2)
            else:
                raise AssertionError("test mail dialog did not close")
            received = None
            for _ in range(200):
                for item in messages(CUSTOMER):
                    if str(item["uid"]) in before:
                        continue
                    if item.get("subject") != MAIL_SUBJECT:
                        continue
                    received = httpx.get(
                        f"{MAILU}/mailboxes/{CUSTOMER}/messages/{item['uid']}"
                        "?include_raw=true",
                        trust_env=False,
                        timeout=30,
                    ).json()
                    break
                if received:
                    break
                await asyncio.sleep(0.25)
            assert received, "test mail did not reach Mailu"
            assert CUSTOMER in json.dumps(received.get("to")), received.get("to")
            assert MARKER in json.dumps(received), "test mail body missing marker"
            await excluded_requests("mail-configuration")
            await screenshot("browser-mail-configuration")
            report["mail_configuration"] = {
                "mail_driver": mail_config["mail_driver"],
                "mail_host": mail_host,
                "mail_port": mail_port,
                "test_mail_delivered": True,
                "api_requests": await api_calls(),
            }

            # 6. The retained invoice creation form still works.
            requests.clear()
            await navigate("/admin/invoices/create")
            assert await wait_js(
                "document.body.innerText.includes('New Invoice')", 30
            ), "invoice create page did not render"
            invoice_text = await page_text()
            assert "New Invoice" in invoice_text
            assert "Add New Item" in invoice_text, invoice_text[:3000]
            await excluded_requests("invoice-create")
            await screenshot("browser-invoice-create")
            report["invoice_create_page"] = {
                "loaded": True,
                "api_requests": await api_calls(),
            }

            (out / "browser-report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2)
            )
            print(json.dumps(report, ensure_ascii=False))
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        log.close()


asyncio.run(main())
