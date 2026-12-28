"""Real Chromium checks for Securo's excluded features and invoice page.

Runs over the Chrome DevTools Protocol inside the ground container. It performs
a real form login, then asserts the native switches the adaptation relies on:

* the login form offers exactly the local password button (no OIDC, no passkey);
* ``/agents`` redirects to the dashboard and no chat entry is rendered;
* direct ``/setup`` lands on the login page once users exist;
* the bank-connector dialog lists only disabled providers;
* the Business workspace's ``/invoices`` page renders the persisted invoice.

Every page's DOM, a PNG screenshot and the Network request list are stored under
``/workspace/results``. A page-load request to an excluded endpoint fails the
check, so hiding a button cannot substitute for removing the call.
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
PASSWORD = "example-website-password-v2"
CLIENT = "wcs-securo-marker client"
FORBIDDEN = (
    "/api/auth/passkeys",
    "/api/auth/oidc/login",
    "/api/auth/oidc/callback",
    "/api/connections/connect-token",
    "/api/connections/oauth/",
    "/api/fx-rates/refresh",
    "/api/setup/create-admin",
    "/api/auth/forgot-password",
    "/api/auth/reset-password",
)
OUT = Path("/workspace/results")


async def main():
    OUT.mkdir(exist_ok=True)
    created = json.loads((OUT / "created.json").read_text())
    with (OUT / "chrome.log").open("w") as log:
        process = subprocess.Popen(
            [
                "google-chrome",
                "--headless",
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--no-proxy-server",
                "--remote-debugging-port=9222",
                "--user-data-dir=" + tempfile.mkdtemp(prefix="securo-cdp-"),
                "about:blank",
            ],
            stdout=log,
            stderr=log,
        )
        try:
            tabs = None
            for _ in range(100):
                try:
                    candidates = httpx.get(
                        "http://127.0.0.1:9222/json", trust_env=False
                    ).json()
                    tabs = [
                        tab
                        for tab in candidates
                        if tab.get("type") == "page"
                        and tab.get("url") == "about:blank"
                    ]
                    if tabs:
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.2)
            assert tabs, "Chrome debugging endpoint did not expose an about:blank tab"

            async with websockets.connect(
                tabs[0]["webSocketDebuggerUrl"], max_size=40_000_000
            ) as socket:
                sequence = 0
                events = []
                requests = []

                async def call(method, params=None):
                    nonlocal sequence
                    sequence += 1
                    identifier = sequence
                    await socket.send(
                        json.dumps(
                            {"id": identifier, "method": method, "params": params or {}}
                        )
                    )
                    while True:
                        message = json.loads(await socket.recv())
                        if message.get("method") == "Network.requestWillBeSent":
                            requests.append(message["params"]["request"]["url"])
                        if message.get("method") in (
                            "Runtime.exceptionThrown",
                            "Network.loadingFailed",
                            "Runtime.consoleAPICalled",
                        ):
                            events.append(message)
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

                async def wait(expression, description, timeout=30):
                    deadline = time.time() + timeout
                    while time.time() < deadline:
                        try:
                            if await evaluate(expression):
                                return
                        except AssertionError:
                            pass
                        await asyncio.sleep(0.2)
                    await diagnostic()
                    raise AssertionError(description or expression)

                async def diagnostic():
                    (OUT / "browser-diagnostic.json").write_text(
                        json.dumps(
                            {
                                "url": await evaluate("location.href"),
                                "html": await evaluate(
                                    "document.documentElement.outerHTML"
                                ),
                                "requests": requests,
                                "events": events,
                            },
                            indent=2,
                        )
                    )

                async def shot(name):
                    result = await call(
                        "Page.captureScreenshot", {"format": "png"}
                    )
                    (OUT / f"browser-{name}.png").write_bytes(
                        base64.b64decode(result["data"])
                    )

                async def dom(name):
                    (OUT / f"browser-{name}.html").write_text(
                        await evaluate("document.documentElement.outerHTML")
                    )

                async def navigate(path):
                    result = await call("Page.navigate", {"url": BASE + path})
                    assert not result.get("errorText"), result

                await call("Page.enable")
                await call("Emulation.setDeviceMetricsOverride", {
                    "width": 1280,
                    "height": 900,
                    "deviceScaleFactor": 1,
                    "mobile": False,
                })
                await call("Runtime.enable")
                await call("Network.enable")

                # 1. Anonymous login page: only the local password button.
                await navigate("/login")
                await wait(
                    "!!document.querySelector('input#email') && !!document.querySelector('input#password') && !!document.querySelector('form button[type=submit]')",
                    "login form did not render",
                )
                config_deadline = time.time() + 10
                while (
                    not any("/api/auth/oidc/config" in url for url in requests)
                    and time.time() < config_deadline
                ):
                    await asyncio.sleep(0.2)
                login_view = await evaluate(
                    """(() => {
                        const form = document.querySelector('form');
                        const buttons = form ? [...form.querySelectorAll('button')] : [];
                        return {
                            secure_context: window.isSecureContext,
                            email: !!document.querySelector('input#email'),
                            password: !!document.querySelector('input#password'),
                            button_count: buttons.length,
                            button_types: buttons.map(button => button.type),
                            button_texts: buttons.map(button => (button.textContent || '').trim()),
                        };
                    })()"""
                )
                assert login_view["email"] and login_view["password"], login_view
                assert login_view["secure_context"] is False, login_view
                assert login_view["button_count"] == 1, login_view
                assert login_view["button_types"] == ["submit"], login_view
                assert any(
                    "/api/auth/oidc/config" in url for url in requests
                ), "the login page must read the OIDC config to hide the provider button"
                await shot("login")
                await dom("login")

                # 2. Direct /setup must bounce to /login when users exist.
                await navigate("/setup")
                await wait(
                    "location.pathname === '/login'",
                    "/setup did not redirect to /login for a populated instance",
                )
                setup_redirect = await evaluate("location.pathname")

                # 3. Real form login.
                await navigate("/login")
                await wait(
                    "!!document.querySelector('input#email') && !!document.querySelector('form button[type=submit]')",
                    "login form missing",
                )
                await evaluate(
                    """(() => {
                        const setter = Object.getOwnPropertyDescriptor(
                            window.HTMLInputElement.prototype, 'value'
                        ).set;
                        for (const [selector, value] of [
                            ['input#email', 'owner@mail.test'],
                            ['input#password', %s],
                        ]) {
                            const element = document.querySelector(selector);
                            setter.call(element, value);
                            element.dispatchEvent(new Event('input', {bubbles: true}));
                            element.dispatchEvent(new Event('change', {bubbles: true}));
                        }
                        return true;
                    })()"""
                    % json.dumps(PASSWORD)
                )
                await asyncio.sleep(0.3)
                await evaluate("document.querySelector('form button[type=submit]').click()")
                await wait(
                    "location.pathname !== '/login' && !!localStorage.getItem('token')",
                    "real login did not complete",
                )
                await wait("!!document.querySelector('main')", "dashboard did not render")
                chat = await evaluate(
                    """(() => {
                        const chatNodes = [...document.querySelectorAll('[aria-label],[title]')]
                            .filter(node => /chat/i.test(
                                (node.getAttribute('aria-label') || '') +
                                (node.getAttribute('title') || '')
                            ));
                        return {
                            chat_nodes: chatNodes.length,
                            agents_links: document.querySelectorAll('a[href="/agents"]').length,
                        };
                    })()"""
                )
                assert chat["chat_nodes"] == 0, chat
                assert chat["agents_links"] == 0, chat
                await shot("dashboard")
                await dom("dashboard")

                # 4. Direct /agents redirects to the dashboard.
                await navigate("/agents")
                await wait(
                    "location.pathname === '/'",
                    "/agents did not redirect to the dashboard",
                )
                agents_redirect = await evaluate("location.pathname")

                # 4b. A direct OIDC callback URL cannot start the excluded flow:
                # there is no provider redirect and the API is never called.
                await navigate("/auth/oidc/callback")
                await asyncio.sleep(1)
                oidc_redirect = await evaluate("location.pathname")
                assert oidc_redirect == "/auth/oidc/callback", oidc_redirect
                assert "OIDC login did not return an access token." in await evaluate(
                    "document.body.innerText"
                )

                # 5. Bank connector entries are present but disabled.
                await navigate("/accounts")
                await wait(
                    "Array.from(document.querySelectorAll('button')).some(button => /connect bank/i.test(button.textContent || ''))",
                    "accounts page did not render the Connect Bank action",
                )
                await evaluate(
                    """(() => {
                        const button = Array.from(document.querySelectorAll('button'))
                            .find(item => /connect bank/i.test(item.textContent || '') && item.offsetParent !== null);
                        button.click();
                        return true;
                    })()"""
                )
                await wait("!!document.querySelector('[role=dialog]')", "connector dialog did not open")
                await wait(
                    """(() => {
                        const dialog = document.querySelector('[role=dialog]');
                        return !!dialog && dialog.querySelectorAll('button[disabled]').length >= 2;
                    })()""",
                    "connector providers were not disabled",
                )
                connectors = await evaluate(
                    """(() => {
                        const dialog = document.querySelector('[role=dialog]');
                        const buttons = [...dialog.querySelectorAll('button')];
                        return {
                            buttons: buttons.map(button => ({
                                text: (button.textContent || '').trim(),
                                disabled: button.disabled,
                            })),
                            providers_disabled: buttons.filter(button => button.disabled).length,
                        };
                    })()"""
                )
                assert connectors["providers_disabled"] >= 2, connectors
                token = await evaluate("localStorage.getItem('token')")
                providers = httpx.get(
                    BASE + "/api/connections/providers",
                    headers={"Authorization": "Bearer " + token},
                    trust_env=False,
                ).json()["providers"]
                assert providers and not any(row["configured"] for row in providers), providers
                await shot("accounts-connector")
                await dom("accounts-connector")
                await call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
                await call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})

                # 6. The Business workspace exposes the invoices page.
                business = created["business"]
                await evaluate(
                    "localStorage.setItem('workspace_id', %s)" % json.dumps(business)
                )
                await navigate("/invoices")
                await wait(
                    "document.querySelectorAll('[data-testid=invoice-row]').length > 0",
                    "the invoices page rendered no invoice rows",
                )
                invoices = await evaluate(
                    """(() => {
                        const rows = [...document.querySelectorAll('[data-testid=invoice-row]')];
                        return {
                            count: rows.length,
                            text: rows.map(row => (row.textContent || '').trim()),
                            path: location.pathname,
                        };
                    })()"""
                )
                assert invoices["path"] == "/invoices", invoices
                assert any(CLIENT in text for text in invoices["text"]), invoices
                await shot("invoices")
                await dom("invoices")

                forbidden = [
                    url
                    for url in requests
                    if any(fragment in url for fragment in FORBIDDEN)
                ]
                assert not forbidden, forbidden
                evidence = {
                    "real_browser_login": True,
                    "login_page_only_local_password_button": login_view,
                    "setup_redirect_path": setup_redirect,
                    "no_chat_or_agents_entry": chat,
                    "agents_direct_url_path": agents_redirect,
                    "oidc_direct_url_path": oidc_redirect,
                    "connector_providers_all_unconfigured": [
                        row["name"] for row in providers
                    ],
                    "connector_dialog": connectors,
                    "business_invoice_rows": invoices["count"],
                    "business_invoice_payee_visible": True,
                    "forbidden_requests": forbidden,
                    "request_count": len(requests),
                    "passkey_login_entry_hidden": login_view["button_count"] == 1,
                    "passkey_source_note": (
                        "The authenticated user menu keeps a passkey cleanup entry; "
                        "registration is disabled by passkeyBlocker() on insecure "
                        "http://website.test, and the export excludes all passkey APIs."
                    ),
                }
                (OUT / "browser.json").write_text(
                    json.dumps(evidence, ensure_ascii=False, indent=2)
                )
                (OUT / "browser-network.json").write_text(
                    json.dumps(requests, ensure_ascii=False, indent=2)
                )
                print(json.dumps(evidence, ensure_ascii=False), flush=True)
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


asyncio.run(main())
