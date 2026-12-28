"""Real Chromium (CDP) acceptance for the GreaterWMS SPA.

The shared ``website_checks.browser()`` only runs ``--dump-dom``; this script
drives a headless Chromium through the DevTools protocol instead so the flows
are actually exercised:

* automatic registration dialog -> native ``POST /register/`` -> dashboard;
* supplier list pagination to page 2;
* API DOCS button target and the rendered ``/api/docs/`` page;
* warehouse local edit/save/readback remains functional while external
  publish/recall controls are absent and produce zero network attempts;
* no links or menu entries for excluded admin/api-auth/myip/robots routes;
* business requests remain same-origin; the documentation window's Google
  Fonts requests are recorded separately, not mislabeled as absent.

Evidence is written to ``/workspace/results`` (the scene copies it out).
"""

import asyncio
import base64
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
import websockets

OUT = Path("/workspace/results")
BASE = "http://website.test"
USERNAME = "wcs_browser"
PASSWORD = "Example-website-123!"
MARKER = "wcs-browser-warehouse"


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    profile = tempfile.mkdtemp(prefix="greaterwms-cdp-")
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
    proxy_args = (
        [
            "--proxy-server=" + proxy,
            "--proxy-bypass-list=" + os.environ.get("NO_PROXY", "").replace(",", ";"),
        ]
        if proxy
        else []
    )
    with (OUT / "chrome.log").open("w") as log:
        chrome = subprocess.Popen(
            [
                "google-chrome",
                "--headless",
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                *proxy_args,
                "--remote-debugging-port=9222",
                "--user-data-dir=" + profile,
                "--window-size=1400,1000",
                "about:blank",
            ],
            stdout=log,
            stderr=log,
        )
        try:
            await run()
        finally:
            chrome.terminate()
            try:
                chrome.wait(timeout=10)
            except subprocess.TimeoutExpired:
                chrome.kill()
                chrome.wait()


async def run():
    tabs = None
    for _ in range(150):
        try:
            response = httpx.get("http://127.0.0.1:9222/json", trust_env=False)
            tabs = [
                tab for tab in response.json()
                if tab.get("type") == "page"
            ]
            if tabs:
                break
        except Exception:
            pass
        await asyncio.sleep(0.2)
    assert tabs, "Chrome DevTools endpoint did not start"

    state = {"requests": [], "failures": [], "exceptions": []}
    async with websockets.connect(
        tabs[0]["webSocketDebuggerUrl"], max_size=50_000_000
    ) as websocket:
        sequence = 0

        async def call(method, params=None):
            nonlocal sequence
            sequence += 1
            identity = sequence
            await websocket.send(
                json.dumps({"id": identity, "method": method, "params": params or {}})
            )
            while True:
                message = json.loads(await websocket.recv())
                kind = message.get("method")
                if kind == "Network.requestWillBeSent":
                    state["requests"].append(message["params"]["request"]["url"])
                elif kind == "Network.loadingFailed":
                    state["failures"].append(message["params"].get("errorText"))
                elif kind == "Runtime.exceptionThrown":
                    state["exceptions"].append(
                        message["params"]["exceptionDetails"].get("text")
                    )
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

        async def wait(expression, seconds, label):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                try:
                    if await evaluate(expression):
                        return True
                except AssertionError:
                    raise
                await asyncio.sleep(0.25)
            await diagnostic(label)
            raise AssertionError(label)

        async def navigate(url):
            result = await call("Page.navigate", {"url": url})
            assert not result.get("errorText"), result
            await wait("document.readyState === 'complete'", 60, url)

        async def diagnostic(label):
            try:
                (OUT / "browser-diagnostic.json").write_text(
                    json.dumps(
                        {
                            "label": label,
                            "url": await evaluate("location.href"),
                            "body": (
                                await evaluate("document.body.innerText")
                            )[:8000],
                            "requests": state["requests"][-100:],
                            "failures": state["failures"],
                            "exceptions": state["exceptions"],
                        },
                        indent=2,
                    )
                )
            except Exception:
                pass

        await call("Page.enable")
        await call("Runtime.enable")
        await call("Network.enable")
        await call("Emulation.setDeviceMetricsOverride", {
            "width": 1400,
            "height": 1000,
            "deviceScaleFactor": 1,
            "mobile": False,
        })

        # ---------------------------------------------------------- registration
        await navigate(BASE + "/")
        await wait("document.readyState === 'complete'", 60, "spa-ready")
        await evaluate(
            """
            (() => {
              const visible = [...document.querySelectorAll('.q-dialog')]
                .filter(d => d.getClientRects().length > 0);
              if (visible.some(d => d.innerText.includes('Register'))) return true;
              const button = [...document.querySelectorAll('button')]
                .find(b => b.getClientRects().length > 0 &&
                      b.innerText.trim().toLowerCase() === 'register');
              if (button) { button.click(); return true; }
              return false;
            })()
            """
        )
        await wait(
            """
            [...document.querySelectorAll('.q-dialog')].some(
              d => d.getClientRects().length > 0 && d.innerText.includes('Register')
                   && d.querySelectorAll('input').length >= 3)
            """,
            60,
            "register-dialog",
        )
        inputs = await evaluate(
            """
            (() => {
              const dialog = [...document.querySelectorAll('.q-dialog')]
                .find(d => d.getClientRects().length > 0 && d.innerText.includes('Register'));
              const inputs = [...dialog.querySelectorAll('input')];
              const setter = Object.getOwnPropertyDescriptor(
                window.HTMLInputElement.prototype, 'value').set;
              const set = (element, value) => {
                setter.call(element, value);
                element.dispatchEvent(new Event('input', {bubbles: true}));
                element.dispatchEvent(new Event('change', {bubbles: true}));
              };
              set(inputs[0], %s);
              set(inputs[1], %s);
              set(inputs[2], %s);
              return inputs.length;
            })()
            """ % (
                json.dumps(USERNAME),
                json.dumps(PASSWORD),
                json.dumps(PASSWORD),
            )
        )
        assert inputs >= 3, inputs
        clicked = await evaluate(
            """
            (() => {
              const dialog = [...document.querySelectorAll('.q-dialog')]
                .find(d => d.getClientRects().length > 0 && d.innerText.includes('Register'));
              const button = [...dialog.querySelectorAll('button')]
                .find(b => b.innerText.trim().toLowerCase() === 'register');
              if (!button) return false;
              button.click();
              return true;
            })()
            """
        )
        assert clicked, "Register submit button missing"
        # Quasar v1's LocalStorage plugin prefixes raw values with a type tag
        # (``__q_strn|wcs_browser``, ``__q_numb|1``), so decode before comparing.
        quasar_get = """
        const qget = (key) => {
          const raw = localStorage.getItem(key);
          if (raw === null) return null;
          const index = raw.indexOf('|');
          if (!raw.startsWith('__q_') || index < 0) return raw;
          const kind = raw.slice(0, index);
          const value = raw.slice(index + 1);
          if (kind === '__q_numb') return Number(value);
          if (kind === '__q_bool') return value === 'true';
          if (kind === '__q_json') return JSON.parse(value);
          return value;
        };
        """
        await wait(
            "(function(){ %s return !!qget('openid') && qget('auth') === '1'; })()"
            % quasar_get,
            300,
            "registration-complete",
        )
        openid = await evaluate(
            "(function(){ %s return qget('openid'); })()" % quasar_get
        )
        assert openid, openid
        await wait(
            "document.body.innerText.toLowerCase().includes('dashboard')",
            120,
            "dashboard-visible",
        )

        # ------------------------------------------------------------- pagination
        await navigate(BASE + "/#/baseinfo/supplier")
        await wait(
            "document.body.innerText.toLowerCase().includes('supplier name-') && "
            "document.querySelectorAll('table tbody tr').length > 0",
            90,
            "supplier-list",
        )
        # Quasar v1 QPagination with boundary-links renders first/last arrows and
        # numeric page buttons (no chevron_right when total pages are few), so
        # move to the next page through the "2" page button.
        next_clicked = await evaluate(
            """
            (() => {
              const pagination = document.querySelector('.q-pagination');
              if (!pagination) return false;
              const button = [...pagination.querySelectorAll('button')]
                .find(b => !b.disabled && (b.innerText || '').trim() === '2');
              if (!button) return false;
              button.click();
              return true;
            })()
            """
        )
        assert next_clicked, "pagination page 2 button missing"
        for _ in range(240):
            if any("page=2" in url for url in state["requests"]):
                break
            await asyncio.sleep(0.25)
        else:
            await diagnostic("pagination-page-2")
            raise AssertionError("page 2 was never requested")

        # --------------------------------------------------------------- API docs
        await navigate(BASE + "/")
        await wait("document.body.innerText.toLowerCase().includes('dashboard')", 90, "home")
        await evaluate(
            "window.__wcsOpen = null; "
            "window.open = function (url) { window.__wcsOpen = url; return null; };"
        )
        api_clicked = await evaluate(
            """
            (() => {
              const icon = [...document.querySelectorAll('i')]
                .find(i => i.textContent.trim() === 'api' && i.getClientRects().length > 0);
              if (!icon) return false;
              icon.closest('button').click();
              return true;
            })()
            """
        )
        assert api_clicked, "API DOCS button missing"
        await wait("!!window.__wcsOpen", 30, "api-docs-open")
        api_url = await evaluate("window.__wcsOpen")
        assert "/api/docs/" in api_url, api_url
        docs_start = len(state["requests"])
        await navigate(BASE + "/api/docs/")
        await wait(
            "document.body.innerText.toLowerCase().includes('greaterwms') || "
            "document.body.innerText.toLowerCase().includes('redoc') || "
            "!!document.querySelector('redoc')",
            60,
            "api-docs-rendered",
        )
        # ReDoc loads its web fonts asynchronously; give it a moment so the
        # off-site font evidence is attributed to the docs document window.
        await asyncio.sleep(1)
        docs_end = len(state["requests"])
        docs_requests = set(state["requests"][docs_start:docs_end])

        # -------------------------------------------------------------- warehouse
        await navigate(BASE + "/#/warehouse/warehouseset")
        await wait(
            "document.querySelectorAll('table tbody tr').length > 0 && "
            "document.body.innerText.toLowerCase().includes('center warehouse')",
            90,
            "warehouse-page",
        )
        edit_clicked = await evaluate(
            """
            (() => {
              const icon = [...document.querySelectorAll('i')]
                .find(i => i.textContent.trim() === 'edit' && i.getClientRects().length > 0);
              if (!icon) return false;
              icon.closest('button').click();
              return true;
            })()
            """
        )
        assert edit_clicked, "warehouse edit button missing"
        await wait(
            "[...document.querySelectorAll('table input')]"
            ".filter(e => e.getClientRects().length > 0).length >= 4",
            30,
            "warehouse-edit-row",
        )
        await evaluate(
            """
            (() => {
              const inputs = [...document.querySelectorAll('table input')]
                .filter(e => e.getClientRects().length > 0);
              const setter = Object.getOwnPropertyDescriptor(
                window.HTMLInputElement.prototype, 'value').set;
              const target = inputs[2];
              setter.call(target, %s);
              target.dispatchEvent(new Event('input', {bubbles: true}));
              target.dispatchEvent(new Event('change', {bubbles: true}));
              return target.value;
            })()
            """ % json.dumps(MARKER)
        )
        saved = await evaluate(
            """
            (() => {
              const icon = [...document.querySelectorAll('i')]
                .find(i => i.textContent.trim() === 'check' && i.getClientRects().length > 0);
              if (!icon) return false;
              icon.closest('button').click();
              return true;
            })()
            """
        )
        assert saved, "warehouse save button missing"
        await wait(
            "document.body.innerText.toLowerCase().includes(%s)"
            % json.dumps(MARKER.lower()),
            60,
            "warehouse-updated",
        )

        # The external warehouse-marketplace publish/recall controls are removed
        # from the served SPA. Assert they are unavailable and that no network
        # attempt is made; this is an absence check, NOT a failed/404 request
        # accepted as absence.
        controls = await evaluate(
            """
            (() => {
              const visible = element => element.getClientRects().length > 0;
              const icons = [...document.querySelectorAll('i')].filter(visible);
              const buttons = [...document.querySelectorAll('button')].filter(visible);
              const publish_icons = icons.filter(
                i => i.textContent.trim().toLowerCase() === 'publish');
              const recall_icons = icons.filter(
                i => i.textContent.trim().toLowerCase() === 'backspace');
              const publish_buttons = buttons.filter(
                b => /publish|发布/i.test(b.innerText || ''));
              const recall_buttons = buttons.filter(
                b => /recall|backspace|撤回|回收/i.test(b.innerText || ''));
              return {
                publish_icons: publish_icons.length,
                recall_icons: recall_icons.length,
                publish_buttons: publish_buttons.length,
                recall_buttons: recall_buttons.length,
                publish_dialog_open: [...document.querySelectorAll('.q-dialog')]
                  .some(d => d.getClientRects().length > 0 &&
                             /square_measure|publish|发布|面积/i.test(d.innerText || '')),
              };
            })()
            """
        )
        assert controls == {
            "publish_icons": 0,
            "recall_icons": 0,
            "publish_buttons": 0,
            "recall_buttons": 0,
            "publish_dialog_open": False,
        }, controls

        # -------------------------------------------------------- excluded UI/URL
        excluded = await evaluate(
            """
            (() => {
              const hrefs = [...document.querySelectorAll('a')]
                .map(a => a.getAttribute('href') || '')
                .filter(h => /^(\\/admin|\\/api-auth|\\/myip|\\/robots)/.test(h));
              const html = document.documentElement.outerHTML;
              return {
                excluded_links: hrefs,
                django_admin_page: /Django administration/.test(html),
                admin_menu_entry: [...document.querySelectorAll('a,button')]
                  .some(e => (e.innerText || '').trim().toLowerCase() === 'admin'),
              };
            })()
            """
        )
        assert excluded["excluded_links"] == [], excluded
        assert not excluded["django_admin_page"], excluded
        assert not excluded["admin_menu_entry"], excluded
        retained_menu = await evaluate(
            """
            (() => {
              const text = document.body.innerText.toLowerCase();
              return ['warehouse', 'goods', 'stock', 'dashboard']
                .filter(item => text.includes(item));
            })()
            """
        )
        assert len(retained_menu) >= 3, retained_menu

        # Preserve the retained warehouse page itself (after the local edit and
        # publish/recall attempts) as the DOM/screenshot evidence for the UI
        # checks above, before navigating to the excluded direct URLs.
        (OUT / "browser.html").write_text(
            await evaluate("document.documentElement.outerHTML")
        )
        warehouse_shot = await call("Page.captureScreenshot", {"format": "png"})
        (OUT / "browser.png").write_bytes(
            base64.b64decode(warehouse_shot["data"])
        )
        warehouse_ui = await evaluate(
            """
            (() => ({
              url: location.href,
              marker_visible: document.body.innerText.includes(%s),
              table_rows: document.querySelectorAll('table tbody tr').length,
              edit_button: [...document.querySelectorAll('i')]
                .some(i => i.textContent.trim() === 'edit'),
              publish_button: [...document.querySelectorAll('i')]
                .some(i => i.textContent.trim() === 'publish'),
              recall_button: [...document.querySelectorAll('i')]
                .some(i => i.textContent.trim() === 'backspace'),
            }))()
            """
            % json.dumps(MARKER)
        )
        assert warehouse_ui["marker_visible"], warehouse_ui
        assert warehouse_ui["table_rows"] > 0, warehouse_ui
        assert warehouse_ui["edit_button"], warehouse_ui
        assert not warehouse_ui["publish_button"], warehouse_ui
        assert not warehouse_ui["recall_button"], warehouse_ui

        # Direct URLs of the excluded surfaces must not enter their business
        # flow: /admin/ only reaches the Django login form (public registration
        # creates no staff user), and /api-auth/login/ only renders the DRF
        # session form, which no API view consumes because authentication is the
        # read-only ``token`` header. Record DOM evidence for both.
        await navigate(BASE + "/admin/")
        admin_direct = await evaluate(
            """
            (() => ({
              url: location.href,
              login_form: !!document.querySelector('#id_username') &&
                          !!document.querySelector('#id_password'),
              authenticated_shell: !!document.querySelector('#user-tools'),
              app_list: !!document.querySelector('#content-main .app-list'),
            }))()
            """
        )
        assert "/admin/login/" in admin_direct["url"], admin_direct
        assert admin_direct["login_form"], admin_direct
        assert not admin_direct["authenticated_shell"], admin_direct
        assert not admin_direct["app_list"], admin_direct
        (OUT / "browser-admin.html").write_text(
            await evaluate("document.documentElement.outerHTML")
        )

        await navigate(BASE + "/api-auth/login/")
        api_auth_direct = await evaluate(
            """
            (() => ({
              url: location.href,
              login_form: !!document.querySelector('form input[name="username"]') &&
                          !!document.querySelector('form input[name="password"]'),
              authenticated_shell: !!document.querySelector('#user-tools'),
            }))()
            """
        )
        assert "/api-auth/login/" in api_auth_direct["url"], api_auth_direct
        assert api_auth_direct["login_form"], api_auth_direct
        assert not api_auth_direct["authenticated_shell"], api_auth_direct
        (OUT / "browser-api-auth.html").write_text(
            await evaluate("document.documentElement.outerHTML")
        )

        hosts = set()
        for url in state["requests"]:
            parsed = urlparse(url)
            if parsed.scheme in ("http", "https"):
                hosts.add(parsed.netloc)
        assert "po.56yhz.com" not in hosts, sorted(hosts)
        assert "127.0.0.1:8008" not in hosts, sorted(hosts)
        # drf-spectacular's bundled ReDoc page links Google Fonts. Those font
        # files are the only permitted off-site requests and must be owned by
        # the /api/docs/ document, not by application pages.
        font_hosts = {"fonts.googleapis.com", "fonts.gstatic.com"}
        font_urls = [url for url in state["requests"] if urlparse(url).netloc in font_hosts]
        assert set(font_urls) <= docs_requests, {
            "fonts": sorted(set(font_urls) - docs_requests),
            "docs_requests": sorted(docs_requests),
        }
        business_hosts = hosts - font_hosts
        unexpected = business_hosts - {"website.test"}
        assert not unexpected, sorted(unexpected)
        assert "127.0.0.1:9" not in hosts, sorted(hosts)
        publish_recall_requests = [
            url for url in state["requests"]
            if "127.0.0.1:9" in url or "po.56yhz.com" in url
        ]
        assert publish_recall_requests == [], publish_recall_requests

        result = {
            "real_browser_registration": True,
            "username": USERNAME,
            "openid": openid,
            "pagination_page_2_requested": True,
            "api_docs_clicked": api_url,
            "api_docs_rendered": True,
            "warehouse_edit_marker": MARKER,
            "warehouse_ui": warehouse_ui,
            "warehouse_local_edit_readback": True,
            "publish_recall_controls_absent": True,
            "publish_recall_requests": 0,
            "excluded_ui": excluded,
            "excluded_direct_urls": {
                "/admin/": admin_direct,
                "/api-auth/login/": api_auth_direct,
            },
            "retained_menu": retained_menu,
            "request_hosts": sorted(hosts),
            "external_font_requests": sorted(set(font_urls)),
            "external_fonts_from_api_docs": True,
            "publish_recall_requests": len(publish_recall_requests),
            "request_count": len(state["requests"]),
        }
        (OUT / "browser.json").write_text(json.dumps(result, indent=2) + "\n")
        (OUT / "browser-network.json").write_text(
            json.dumps(
                {
                    "requests": state["requests"],
                    "loading_failures": state["failures"],
                    "exceptions": state["exceptions"],
                },
                indent=2,
            )
            + "\n"
        )
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
