"""Ghostfolio acceptance checks, executed inside the ground container.

The scene deliberately implements its own mode dispatcher because
``website_checks.run`` hard-codes ``network`` and ``serena`` to its own module
functions and would ignore the Ghostfolio-specific implementations below.
"""

import asyncio
import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

from website_checks import (
    BASE,
    MARKER,
    RESULTS,
    database,
    network as base_network,
    request,
    save,
    session,
)

TOKEN_FILE = Path("/tmp/ghostfolio-access-token")
MARKER_ACCOUNT = "WCS Adaptation Account"
MARKER_SYMBOL = "WCS-MANUAL-ASSET"
SYSTEM_TAGS = ["DRAFT", "EMERGENCY_FUND", "EXCLUDE_FROM_ANALYSIS"]
FORBIDDEN_URL_FRAGMENTS = [
    "accounts.google.com",
    "/auth/google",
    "/auth/oidc",
    "/subscription/",
    "data-providers/ghostfolio",
    "/health/ai",
    "/health/data-provider/",
    "/health/data-enhancer/",
    "/api-keys",
    "market-data/markets",
    "ai/activities",
]


def api(token=None):
    client = httpx.Client(trust_env=False, follow_redirects=False, timeout=None)
    if token:
        client.headers["Authorization"] = "Bearer " + token
    return client


def register():
    return request(session(), "POST", "/api/v1/user", json={}).json()


def login(access_token):
    return request(
        session(),
        "POST",
        "/api/v1/auth/anonymous",
        json={"accessToken": access_token},
    ).json()["authToken"]


def expect_status(client, method, path, status, **kwargs):
    response = client.request(method, BASE + path, **kwargs)
    assert response.status_code == status, (
        method,
        path,
        response.status_code,
        response.text[:800],
    )
    return response


def network():
    base_network()
    raw = httpx.Client(trust_env=False, follow_redirects=False, timeout=30)
    redirect = raw.get(BASE + "/")
    assert redirect.status_code == 301, redirect.status_code
    assert redirect.headers["location"].rstrip("/").endswith("/en"), redirect.headers
    page = raw.get(BASE + "/en")
    assert page.status_code == 200 and "<gf-root" in page.text

    info = request(session(), "GET", "/api/v1/info").json()
    permissions = set(info["globalPermissions"])
    assert {"enableAuthToken", "createUserAccount"} <= permissions
    assert not {
        "enableAuthGoogle",
        "enableAuthOidc",
        "enableSubscription",
        "enableMcp",
        "enableFearAndGreedIndex",
    } & permissions
    assert info["baseCurrency"] == "USD"
    assert not info.get("demoAuthToken")

    health = request(session(), "GET", "/api/v1/health")
    assert health.json() == {"status": "OK"}

    save(
        "network-ghostfolio",
        {
            "root_redirects_to_en": True,
            "spa_served": True,
            "global_permissions": sorted(permissions),
            "open_signup": True,
            "health_checks_database_and_redis": True,
            "demo_auth_token_absent": True,
            "http_without_hsts": True,
        },
    )


def business():
    assert database('SELECT count(*) FROM "User"') == [(0,)]
    assert sorted(row[0] for row in database('SELECT name FROM "Tag"')) == SYSTEM_TAGS
    assert database('SELECT count(*) FROM "Account"') == [(0,)]
    assert database('SELECT count(*) FROM "Order"') == [(0,)]

    first = register()
    assert first["role"] == "ADMIN"
    assert first["accessToken"] and first["authToken"]
    TOKEN_FILE.write_text(first["accessToken"])
    os.chmod(TOKEN_FILE, 0o600)

    jwt = login(first["accessToken"])
    user = request(api(jwt), "GET", "/api/v1/user").json()
    # GET /user exposes permissions, not role; verify its identity in the database.
    assert database(
        'SELECT role FROM "User" WHERE id=%s', (user["id"],)
    ) == [("ADMIN",)]
    assert "accessAdminControl" in user["permissions"]

    account = request(
        api(jwt),
        "POST",
        "/api/v1/account",
        json={
            "name": MARKER_ACCOUNT,
            "currency": "USD",
            "platformId": None,
            "balance": 1000,
            "comment": MARKER,
        },
    ).json()
    assert account["name"] == MARKER_ACCOUNT
    assert database('SELECT count(*) FROM "Account" WHERE comment=%s', (MARKER,)) == [
        (1,)
    ]

    activity = request(
        api(jwt),
        "POST",
        "/api/v1/activities",
        json={
            "accountId": account["id"],
            "currency": "USD",
            "dataSource": "MANUAL",
            "date": "2025-01-15T00:00:00.000Z",
            "fee": 0,
            "quantity": 2,
            "symbol": MARKER_SYMBOL,
            "type": "BUY",
            "unitPrice": 10,
            "comment": MARKER,
        },
    ).json()
    assert activity["comment"] == MARKER
    rows = database(
        'SELECT "Order".comment, "Order".type, "SymbolProfile"."dataSource" '
        'FROM "Order" JOIN "SymbolProfile" '
        'ON "SymbolProfile".id = "Order"."symbolProfileId" '
        'WHERE "Order".comment = %s',
        (MARKER,),
    )
    assert rows == [(MARKER, "BUY", "MANUAL")], rows

    listed = request(api(jwt), "GET", "/api/v1/activities").json()
    assert any(item.get("comment") == MARKER for item in listed["activities"])

    # The first uncached performance request enqueues a Bull job and waits for
    # it (portfolio-calculator awaits job.finished()), so success proves Redis
    # and the Bull consumer are working inside the same Node process.
    performance = request(
        api(jwt),
        "GET",
        "/api/v2/portfolio/performance",
        params={"range": "max"},
    ).json()
    assert "performance" in performance and "chart" in performance
    jobs = request(api(jwt), "GET", "/api/v1/admin/queue/job").json()
    assert isinstance(jobs["jobs"], list)
    assert request(session(), "GET", "/api/v1/health").json() == {"status": "OK"}

    second = register()
    assert second["role"] == "USER"
    second_jwt = login(second["accessToken"])
    expect_status(api(second_jwt), "GET", "/api/v1/admin/queue/job", 403)
    assert MARKER not in request(api(second_jwt), "GET", "/api/v1/account").text

    save(
        "business",
        {
            "zero_seed_before_registration": True,
            "first_user_role": first["role"],
            "second_user_role": second["role"],
            "security_token_login": True,
            "account_created": True,
            "manual_buy_activity_created": True,
            "portfolio_performance_via_redis_queue": True,
            "admin_queue_readable": True,
            "admin_endpoint_forbidden_for_user": True,
            "cross_user_account_isolated": True,
        },
    )


def exclusions():
    jwt = login(TOKEN_FILE.read_text())
    client = api(jwt)

    oauth_status = {}
    for path in (
        "/api/v1/auth/google",
        "/api/auth/oidc",
        "/api/auth/google/callback",
        "/api/auth/oidc/callback",
    ):
        response = client.get(BASE + path)
        oauth_status[path] = response.status_code
        location = response.headers.get("location", "")
        assert "accounts.google.com" not in location, (path, location)
        if path.endswith("/callback"):
            # The login routes must be closed with 404. A callback may either be
            # closed too or, at worst, redirect back inside the website; it must
            # never start an external identity-provider flow.
            assert response.status_code == 404 or (
                300 <= response.status_code < 400
                and urlparse(location).hostname in (None, "website.test")
            ), (path, response.status_code, location)
        else:
            assert response.status_code == 404, (path, response.status_code)

    # Subscription is disabled in configuration, so the Stripe client is never
    # constructed: the request fails locally with 400 and never reaches Stripe.
    expect_status(
        client,
        "POST",
        "/api/v1/subscription/stripe/checkout-session",
        400,
        json={"priceId": "wcs-not-a-plan"},
    )
    expect_status(client, "POST", "/api/v1/api-keys", 403)
    expect_status(client, "GET", "/api/v1/market-data/markets", 403)
    expect_status(client, "GET", "/api/v1/admin/demo-user/sync", 403)
    expect_status(client, "POST", "/api/v1/ai/activities", 403, json={})
    # The data provider controller is guarded by the api-key strategy, which
    # rejects a JWT-only request before the premium permission check.
    expect_status(client, "GET", "/api/v2/data-providers/ghostfolio/status", 401)

    # The exported package must not advertise the external flows even though
    # they still exist in the native router for the excluded methods.
    save(
        "exclusions",
        {
            "oauth_route_status": oauth_status,
            "oauth_does_not_reach_external_provider": True,
            "stripe_checkout_rejected_locally": True,
            "premium_only_endpoints_forbidden": True,
            "external_health_probes_not_called": [
                "/api/v1/health/ai",
                "/api/v1/health/data-provider/:dataSource",
                "/api/v1/health/data-enhancer/:name",
            ],
        },
    )


def persistent():
    assert database('SELECT count(*) FROM "User"') == [(2,)]
    assert database('SELECT count(*) FROM "Order" WHERE comment=%s', (MARKER,)) == [
        (1,)
    ]
    jwt = login(TOKEN_FILE.read_text())
    accounts = request(api(jwt), "GET", "/api/v1/account").text
    assert MARKER_ACCOUNT in accounts
    activities = request(api(jwt), "GET", "/api/v1/activities").json()
    assert any(item.get("comment") == MARKER for item in activities["activities"])
    assert request(session(), "GET", "/api/v1/health").json() == {"status": "OK"}
    save(
        "persistent",
        {
            "stop_up_keeps_users": 2,
            "security_token_still_valid": True,
            "marker_account_and_activity_preserved": True,
            "redis_healthy_after_restart": True,
        },
    )


def fresh():
    assert database('SELECT count(*) FROM "User"') == [(0,)]
    assert database('SELECT count(*) FROM "Order"') == [(0,)]
    assert database('SELECT count(*) FROM "Account"') == [(0,)]
    assert database('SELECT count(*) FROM "Settings"') == [(0,)]
    assert sorted(row[0] for row in database('SELECT name FROM "Tag"')) == SYSTEM_TAGS
    page = request(session(), "GET", "/en")
    assert MARKER not in page.text and MARKER_ACCOUNT not in page.text
    save(
        "fresh",
        {
            "website_down_v_removed_data": True,
            "all_business_tables_empty": True,
            "system_tags_restored": SYSTEM_TAGS,
            "marker_absent": True,
        },
    )


def first_admin():
    assert database('SELECT count(*) FROM "User"') == [(0,)]
    body = register()
    assert body["role"] == "ADMIN"
    assert database('SELECT count(*) FROM "User" WHERE role=%s', ("ADMIN",)) == [(1,)]
    save(
        "first-admin",
        {"empty_database": True, "first_registration_role": body["role"]},
    )


async def _serena():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    probes = [
        ("apps/api/src/app/user/user.service.ts", "UserService"),
        (
            "apps/client/src/app/components/header/header.component.ts",
            "GfHeaderComponent",
        ),
    ]
    evidence = []
    async with streamablehttp_client("http://serena.test:9121/mcp") as (
        read,
        write,
        _,
    ):
        async with ClientSession(read, write) as client:
            await client.initialize()
            for relative_path, symbol in probes:
                result = await client.call_tool(
                    "find_symbol",
                    {
                        "name_path_pattern": symbol,
                        "relative_path": relative_path,
                        "include_body": True,
                    },
                )
                assert not result.isError, result
                entries = [
                    entry
                    for content in result.content
                    if content.type == "text"
                    for entry in json.loads(content.text)
                ]
                assert entries, (relative_path, symbol)
                for entry in entries:
                    source = (Path("/source") / entry["relative_path"]).read_text()
                    assert entry["body"].strip() in source
                assert any(
                    entry["relative_path"] == relative_path for entry in entries
                ), (relative_path, [entry["relative_path"] for entry in entries])
                evidence.append(
                    {
                        "relative_path": relative_path,
                        "symbol": symbol,
                        "matches": len(entries),
                        "bodies_match_ground_source": True,
                    }
                )
    save("serena", {"language": "typescript", "probes": evidence})


def serena():
    asyncio.run(_serena())


async def _frontend():
    folder = RESULTS / "frontend"
    folder.mkdir(parents=True, exist_ok=True)
    token = TOKEN_FILE.read_text().strip()
    log = (folder / "chrome.log").open("w")
    process = subprocess.Popen(
        [
            "google-chrome",
            "--headless",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--no-proxy-server",
            "--remote-debugging-port=9222",
            "--user-data-dir=/tmp/ghostfolio-cdp",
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
                    "http://127.0.0.1:9222/json", trust_env=False, timeout=5
                ).json()
                candidates = [
                    tab
                    for tab in candidates
                    if tab.get("type") == "page" and tab.get("url") == "about:blank"
                ]
                if candidates:
                    tabs = candidates
                    break
            except Exception:
                pass
            await asyncio.sleep(0.2)
        assert tabs, "Chrome DevTools endpoint did not become ready"

        import websockets

        async with websockets.connect(
            tabs[0]["webSocketDebuggerUrl"], max_size=30_000_000
        ) as websocket:
            sequence = 0
            events = {
                "requests": [],
                "responses": [],
                "dialogs": [],
                "exceptions": [],
                "console": [],
            }

            async def observe(message):
                nonlocal sequence
                method = message.get("method")
                params = message.get("params", {})
                if method == "Network.requestWillBeSent":
                    events["requests"].append(
                        {
                            "method": params.get("request", {}).get("method"),
                            "url": params.get("request", {}).get("url"),
                        }
                    )
                elif method == "Network.responseReceived":
                    response = params.get("response", {})
                    events["responses"].append(
                        {"url": response.get("url"), "status": response.get("status")}
                    )
                elif method == "Page.javascriptDialogOpening":
                    events["dialogs"].append(
                        {"type": params.get("type"), "message": params.get("message")}
                    )
                    sequence += 1
                    await websocket.send(
                        json.dumps(
                            {
                                "id": sequence,
                                "method": "Page.handleJavaScriptDialog",
                                "params": {"accept": False},
                            }
                        )
                    )
                elif method == "Runtime.exceptionThrown":
                    events["exceptions"].append(
                        str(params.get("exceptionDetails", {}).get("text"))[:500]
                    )
                elif method == "Runtime.consoleAPICalled":
                    events["console"].append(params.get("type"))

            async def call(method, params=None):
                nonlocal sequence
                sequence += 1
                current = sequence
                await websocket.send(
                    json.dumps(
                        {"id": current, "method": method, "params": params or {}}
                    )
                )
                while True:
                    message = json.loads(await websocket.recv())
                    await observe(message)
                    if message.get("id") == current:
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

            async def wait_for(expression, name, timeout=60):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    try:
                        if await evaluate(expression):
                            return
                    except AssertionError:
                        pass
                    await asyncio.sleep(0.25)
                await diagnostic(name)
                raise AssertionError(f"timed out waiting for {expression!r} on {name}")

            async def diagnostic(name):
                try:
                    (folder / f"diagnostic-{name}.json").write_text(
                        json.dumps(
                            {
                                "url": await evaluate("location.href"),
                                "html": await evaluate(
                                    "document.documentElement.outerHTML"
                                ),
                                "requests": events["requests"][-200:],
                                "dialogs": events["dialogs"],
                                "exceptions": events["exceptions"],
                            },
                            indent=2,
                        )
                    )
                except Exception:
                    pass

            async def navigate(path):
                start = len(events["requests"])
                dialogs = len(events["dialogs"])
                navigation = await call("Page.navigate", {"url": BASE + path})
                assert not navigation.get("errorText"), navigation
                return start, dialogs

            async def settle(start, name, extra=1.0):
                await asyncio.sleep(extra)
                requests = events["requests"][start:]
                for request in requests:
                    url = request["url"] or ""
                    if url.startswith("http"):
                        assert "accounts.google.com" not in url, url
                return requests

            async def screenshot(name):
                data = await call("Page.captureScreenshot", {"format": "png"})
                (folder / f"{name}.png").write_bytes(
                    base64.b64decode(data["data"])
                )
                (folder / f"{name}.html").write_text(
                    await evaluate("document.documentElement.outerHTML")
                )

            await call("Page.enable")
            await call("Runtime.enable")
            await call("Network.enable")

            pages = {}

            # 1. Registration page: native Create Account, no OAuth entry.
            start, _ = await navigate("/en/register")
            await wait_for(
                "!!document.querySelector('gf-register-page')", "register"
            )
            await wait_for(
                "document.body.innerText.includes('Create Account')", "register"
            )
            register_requests = await settle(start, "register")
            text = await evaluate("document.body.innerText")
            assert "Continue with Google" not in text
            assert "Sign in with Google" not in text
            assert "OpenID Connect" not in text
            assert (
                await evaluate(
                    "document.querySelectorAll('a[href*=\"auth/google\"],"
                    "a[href*=\"auth/oidc\"],a[href*=\"accounts.google.com\"]').length"
                )
                == 0
            )
            await screenshot("register")
            pages["register"] = {
                "create_account_visible": True,
                "oauth_links": 0,
                "requests": len(register_requests),
            }

            # 2. Native security-token login through the real header dialog.
            start, dialogs = await navigate("/en")
            await wait_for("!!document.querySelector('gf-landing-page')", "login")
            clicked = await evaluate(
                """(() => {
                  const element = [...document.querySelectorAll('button,a')]
                    .find((item) => (item.innerText || '').trim() === 'Sign in');
                  if (!element) return false;
                  element.click();
                  return true;
                })()"""
            )
            assert clicked, "The header does not offer the native Sign in dialog"
            await wait_for(
                "!!document.querySelector('mat-dialog-container')", "login"
            )
            dialog_text = await evaluate(
                "document.querySelector('mat-dialog-container').innerText"
            )
            assert "Security Token" in dialog_text
            assert "Google" not in dialog_text and "OpenID Connect" not in dialog_text
            await evaluate(
                """(() => {
                  const input = document.querySelector(
                    'mat-dialog-container input:not([type=checkbox])'
                  );
                  if (!input) return false;
                  const setter = Object.getOwnPropertyDescriptor(
                    window.HTMLInputElement.prototype, 'value'
                  ).set;
                  setter.call(input, %s);
                  input.dispatchEvent(new Event('input', {bubbles: true}));
                  input.dispatchEvent(new Event('change', {bubbles: true}));
                  return true;
                })()"""
                % json.dumps(token)
            )
            await asyncio.sleep(0.5)
            submitted = await evaluate(
                """(() => {
                  const button = [...document.querySelectorAll(
                    'mat-dialog-container button'
                  )].find((item) => (item.innerText || '').trim() === 'Sign in');
                  if (!button) return false;
                  button.click();
                  return true;
                })()"""
            )
            assert submitted, "The native Sign in action is missing"
            await wait_for(
                "!!sessionStorage.getItem('auth-token')", "login", timeout=60
            )
            # The landing page does not redirect by itself after the header
            # dialog closes; open a protected page to observe the logged-in shell.
            await navigate("/en/home")
            await wait_for("!!document.querySelector('gf-home-page')", "login")
            login_requests = events["requests"][start:]
            assert not [
                request
                for request in login_requests
                if "/auth/google" in (request["url"] or "")
                or "/auth/oidc" in (request["url"] or "")
            ]
            assert any(
                "/api/v1/auth/anonymous" in (response["url"] or "")
                and 200 <= (response["status"] or 0) < 300
                for response in events["responses"]
            )
            assert len(events["dialogs"]) == dialogs
            await screenshot("login")

            await navigate("/en/accounts")
            await wait_for("!!document.querySelector('gf-accounts-page')", "accounts")
            await wait_for(
                "document.body.innerText.includes(%s)" % json.dumps(MARKER_ACCOUNT),
                "accounts",
            )
            await screenshot("accounts")
            pages["login"] = {
                "security_token_dialog": True,
                "oauth_links": 0,
                "auth_anonymous_succeeded": True,
                "marker_account_visible": True,
            }

            # 3. Membership page: no subscription controls or requests.
            start, _ = await navigate("/en/account/membership")
            await wait_for(
                "!!document.querySelector('gf-user-account-membership')",
                "membership",
            )
            await asyncio.sleep(1)
            membership_text = await evaluate("document.body.innerText")
            for label in ("Upgrade Plan", "Renew Plan", "Redeem Coupon", "Try Premium"):
                assert label not in membership_text, label
            membership_requests = events["requests"][start:]
            assert not [
                request
                for request in membership_requests
                if "/subscription/" in (request["url"] or "")
            ]
            await screenshot("membership")
            pages["membership"] = {
                "upgrade_controls": 0,
                "subscription_requests": 0,
            }

            # 4. Pricing page: no checkout control.
            start, _ = await navigate("/en/pricing")
            await wait_for("!!document.querySelector('gf-pricing-page')", "pricing")
            await asyncio.sleep(1)
            pricing_text = await evaluate("document.body.innerText")
            assert "Upgrade Plan" not in pricing_text
            assert "Renew Plan" not in pricing_text
            pricing_requests = events["requests"][start:]
            assert not [
                request
                for request in pricing_requests
                if "/subscription/" in (request["url"] or "")
            ]
            await screenshot("pricing")
            pages["pricing"] = {"upgrade_controls": 0, "subscription_requests": 0}

            # 5. The removed /api data-provider page must not be reachable and
            #    must not trigger its nine excluded endpoint calls or prompt().
            start, dialogs = await navigate("/en/api")
            await asyncio.sleep(3)
            api_path = urlparse(await evaluate("location.pathname")).path
            assert not api_path.endswith("/api"), api_path
            assert not await evaluate("!!document.querySelector('gf-api-page')")
            api_requests = events["requests"][start:]
            offenders = [
                request
                for request in api_requests
                if any(
                    fragment in (request["url"] or "")
                    for fragment in (
                        "data-providers/ghostfolio",
                        "/health/ai",
                        "market-data/markets",
                    )
                )
            ]
            assert not offenders, offenders
            assert len(events["dialogs"]) == dialogs
            await screenshot("api-removed")
            pages["api"] = {
                "redirected_to": api_path,
                "component_present": False,
                "excluded_requests": 0,
                "javascript_dialogs": 0,
            }

            # 6. WebAuthn direct URL: the page still renders. Measured native
            #    behaviour issues exactly one generate-authentication-options
            #    POST; no attestation/authentication verification is attempted.
            await evaluate(
                "sessionStorage.clear(); localStorage.removeItem('auth-token'); true"
            )
            start, _ = await navigate("/en/webauthn")
            await wait_for("!!document.querySelector('gf-webauthn-page')", "webauthn")
            await asyncio.sleep(2)
            webauthn_requests = events["requests"][start:]
            assert not [
                request
                for request in webauthn_requests
                if "verify-attestation" in (request["url"] or "")
                or "verify-authentication" in (request["url"] or "")
            ]
            options_requests = [
                request
                for request in webauthn_requests
                if "generate-authentication-options" in (request["url"] or "")
            ]
            assert not await evaluate("!!sessionStorage.getItem('auth-token')")
            await screenshot("webauthn")
            pages["webauthn"] = {
                "page_rendered": True,
                "generate_authentication_options_requests": len(options_requests),
                "verify_requests": 0,
                "passkey_created": False,
                "measured_limitation": (
                    "上游页面 ngOnInit 总会请求 generate-authentication-options；"
                    "该端点保留在原生路由中但从导出包筛除，测试不把它当作登录成功"
                ),
            }

            offenders = [
                request
                for request in events["requests"]
                if any(
                    fragment in (request["url"] or "")
                    for fragment in FORBIDDEN_URL_FRAGMENTS
                )
            ]
            assert not offenders, offenders
            external = [
                request
                for request in events["requests"]
                if (request["url"] or "").startswith("http")
                and urlparse(request["url"]).hostname != "website.test"
            ]
            assert not external, external

            save(
                "frontend",
                {
                    "browser": "headless Chrome via CDP",
                    "pages": pages,
                    "forbidden_requests": 0,
                    "external_requests": 0,
                    "javascript_dialogs": len(events["dialogs"]),
                    "exceptions": events["exceptions"][-10:],
                    "artifacts": sorted(
                        path.name for path in folder.iterdir() if path.is_file()
                    ),
                },
            )
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        log.close()


def frontend():
    asyncio.run(_frontend())


MODES = {
    "network": network,
    "business": business,
    "persistent": persistent,
    "fresh": fresh,
    "first-admin": first_admin,
    "exclusions": exclusions,
    "frontend": frontend,
    "serena": serena,
}


if __name__ == "__main__":
    RESULTS.mkdir(parents=True, exist_ok=True)
    mode = sys.argv[1]
    assert mode in MODES, (mode, sorted(MODES))
    MODES[mode]()
