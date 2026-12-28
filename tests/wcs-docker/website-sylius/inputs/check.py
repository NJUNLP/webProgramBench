"""Sylius acceptance checks executed inside the experiment ground container.

Modes
-----
network, business, persistent, fresh, serena, catalog,
isolation-register <a|b>, isolation-cross <a|b>, isolation-verify <a|b>

Everything is exercised through the real HTTP entry ``http://website.test``.
Business state is verified directly in this experiment's PostgreSQL database.
Business mail is read from this experiment's Mailu Hacker API and every message
is checked to be *new* after the trigger before its HTTP link is loaded in real
Chrome through the DevTools protocol.  No validation or CSRF protection is
disabled for the tests.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from html import unescape
from pathlib import Path
from urllib.parse import quote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from website_checks import BASE, database, png_bytes, save, session

RESULTS = Path("/workspace/results")
OWNER_EMAIL = "owner@mail.test"
OWNER_USERNAME = "owner"
OWNER_PASSWORD = "example-website-password"
MEMBER_EMAIL = "member@mail.test"
MEMBER_PASSWORD = "member-website-password"
MEMBER_NEW_PASSWORD = "member-website-password-2"
STALE_EMAIL = "stale@mail.test"
FRESH_EMAIL = "fresh@mail.test"
ISOLATION_EMAIL = "isolation@mail.test"
CSRF_EMAIL = "csrf-rejected@mail.test"
MARKER_CODE = "WCS_ADAPTATION_RECORD"
MARKER_NAME = "wcs-adaptation-record"
LOCALE = "/en_US"
CHECKOUT_PRODUCT_CODE = "CHECKOUT_TEST"
CHECKOUT_PRODUCT_NAME = "Checkout test product"
CHECKOUT_PRODUCT_SLUG = "checkout-test-product"
CHECKOUT_PRODUCT_PATH = f"{LOCALE}/products/{CHECKOUT_PRODUCT_SLUG}"
MAIL_API = "http://mail.test/api/hacker/v1/mailboxes/{email}/messages?per_page=1024"
EXCLUDED_PATHS = (
    "/payment-methods/unknown",
    "/payment-requests/unknown",
    "/payment/authorize/unknown",
    "/payment/notify/unknown",
    "/payment/notify/unsafe/offline",
)
EXCLUDED_PREFIXES = (
    "/payment-methods/",
    "/payment-requests/",
    "/payment/authorize/",
    "/payment/notify/",
)


# ---------------------------------------------------------------------------
# Generic HTTP / form / database helpers
# ---------------------------------------------------------------------------
def get(client, path, expected=200, **kwargs):
    response = client.get(BASE + path, **kwargs)
    assert response.status_code == expected, (
        path,
        response.status_code,
        BeautifulSoup(response.text, "html.parser").get_text(" ", strip=True)[:1500],
    )
    return response


def dom(response):
    return BeautifulSoup(response.text, "html.parser")


def find_form(document, needle):
    for form in document.select("form"):
        for field in form.select("input[name],select[name],textarea[name]"):
            if needle in (field.get("name") or ""):
                return form
    return None


def form_payload(form):
    data = {}
    for field in form.select("input[name]"):
        kind = (field.get("type") or "text").lower()
        if kind in ("submit", "button", "image", "file", "reset"):
            continue
        if kind in ("checkbox", "radio"):
            if field.has_attr("checked"):
                data[field["name"]] = field.get("value", "1")
            continue
        data[field["name"]] = field.get("value", "")
    for field in form.select("textarea[name]"):
        data[field["name"]] = field.text or ""
    for field in form.select("select[name]"):
        option = field.select_one("option[selected]") or field.select_one("option[value]")
        data[field["name"]] = option.get("value", "") if option else ""
    return data


def submit(client, page, form, updates=None, files=None, **kwargs):
    payload = form_payload(form)
    payload.update(updates or {})
    action = urljoin(str(page.url), form.get("action") or str(page.url))
    headers = {"Referer": str(page.url), "Origin": BASE}
    headers.update(kwargs.pop("headers", {}))
    return client.post(
        action, data=payload, files=files, headers=headers, **kwargs
    )


def rows(sql, arguments=()):
    return database(sql, arguments)


def one(sql, arguments=()):
    result = rows(sql, arguments)
    assert result, (sql, arguments)
    return result[0]


def scalar(sql, arguments=()):
    return one(sql, arguments)[0]


def shop_user(email):
    result = rows(
        "SELECT u.id, u.enabled, u.verified_at, u.email_verification_token, "
        "u.password_reset_token, c.id "
        "FROM sylius_shop_user u JOIN sylius_customer c ON c.id = u.customer_id "
        "WHERE c.email = %s",
        (email,),
    )
    return result[0] if result else None


def assert_initial_state():
    admin = one(
        "SELECT email, username, enabled, roles::text FROM sylius_admin_user"
    )
    assert admin[0] == OWNER_EMAIL and admin[1] == OWNER_USERNAME and admin[2]
    assert "ROLE_ADMINISTRATION_ACCESS" in admin[3]
    assert "ROLE_API_ACCESS" in admin[3]
    channel = one(
        "SELECT code, hostname, enabled, account_verification_required "
        "FROM sylius_channel"
    )
    assert channel == ("WCS_WEB", "website.test", True, True), channel
    assert scalar("SELECT count(*) FROM sylius_shop_user") == 0
    assert one("SELECT code FROM sylius_locale") == ("en_US",)
    assert one("SELECT code FROM sylius_currency") == ("USD",)
    assert scalar("SELECT count(*) FROM sylius_product") == 0
    assert scalar("SELECT count(*) FROM sylius_product_variant") == 0
    payment = one(
        "SELECT pm.code, pm.is_enabled, gc.factory_name, gc.use_payum "
        "FROM sylius_payment_method pm "
        "JOIN sylius_gateway_config gc ON gc.id = pm.gateway_config_id"
    )
    assert payment == ("wcs_cash_on_delivery", True, "offline", True), payment
    shipping = one(
        "SELECT code, is_enabled, calculator FROM sylius_shipping_method"
    )
    assert shipping == ("wcs_flat_rate", True, "flat_rate"), shipping
    print("[通过] 初始目录无商品，管理员、渠道、支付与配送配置已就位。", flush=True)


# ---------------------------------------------------------------------------
# Mail: only newly added messages count; the link is loaded in real Chrome
# ---------------------------------------------------------------------------
def mail_messages(email):
    response = session().get(MAIL_API.format(email=email))
    if response.status_code == 404:
        return []
    response.raise_for_status()
    return response.json().get("messages", [])


def mail_uids(email):
    return {str(message["uid"]) for message in mail_messages(email)}


def mail_body(message):
    return unescape((message.get("html") or "") + "\n" + (message.get("text") or ""))


def mail_receipt_name(email, phase, fragment, uid):
    """Keep each recipient/phase/message receipt distinct, without path separators."""
    return "mail-{}-{}-{}-uid-{}".format(
        *(quote(str(value), safe="") for value in (email, phase, fragment.strip("/"), uid))
    )


def new_mail(email, before, fragment, timeout=240, *, phase):
    deadline = time.time() + timeout
    while time.time() < deadline:
        messages = mail_messages(email)
        for message in messages:
            if str(message["uid"]) in before:
                continue
            body = mail_body(message)
            links = re.findall(r"http://website\.test[^\s<>\"')]+", body)
            links = [link for link in links if fragment in link]
            if not links:
                continue
            assert "https://website.test" not in body, (
                "business mail must use the insecure website.test origin"
            )
            assert "localhost" not in body and "127.0.0.1" not in body, (
                "business mail must not point at localhost"
            )
            link = links[0]
            assert message.get("subject"), "new business mail must have a subject"
            if message.get("to"):
                assert email in json.dumps(message["to"]), message["to"]
            receipt_name = mail_receipt_name(email, phase, fragment, message["uid"])
            save(
                receipt_name,
                {
                    "uid": message["uid"],
                    "phase": phase,
                    "before_uids": sorted(str(uid) for uid in before),
                    "subject": message.get("subject"),
                    "to": message.get("to"),
                    "link": link,
                    "recipient": email,
                    "body": body,
                    "message": message,
                },
            )
            return {
                "message": message, "link": link, "body": body,
                "receipt": receipt_name + ".json",
            }
        time.sleep(1)
    raise AssertionError(f"No new {fragment} mail for {email}")


# ---------------------------------------------------------------------------
# Real Chrome through the DevTools protocol (same session as httpx cookies)
# ---------------------------------------------------------------------------
class Chrome:
    def __init__(self):
        self.profile = tempfile.mkdtemp(prefix="wcs-sylius-chrome-")
        log_path = RESULTS / "chrome.log"
        RESULTS.mkdir(exist_ok=True)
        self.log = log_path.open("a")
        self.process = subprocess.Popen(
            [
                "google-chrome",
                "--headless=new",
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--no-first-run",
                "--disable-background-networking",
                "--no-proxy-server",
                "--host-resolver-rules=EXCLUDE website.test, MAP * ~NOTFOUND",
                "--remote-debugging-port=0",
                "--remote-debugging-address=127.0.0.1",
                "--remote-allow-origins=*",
                f"--user-data-dir={self.profile}",
                "--window-size=1400,1000",
                "about:blank",
            ],
            stdout=self.log,
            stderr=subprocess.STDOUT,
            env=dict(os.environ, HOME="/workspace", TMPDIR="/tmp"),
            start_new_session=True,
        )
        port_file = Path(self.profile) / "DevToolsActivePort"
        deadline = time.time() + 60
        while time.time() < deadline and not port_file.exists():
            time.sleep(0.2)
        assert port_file.exists(), "Chrome did not expose a DevTools port"
        port = int(port_file.read_text().splitlines()[0])
        listing = httpx.get(
            f"http://127.0.0.1:{port}/json/list", trust_env=False, timeout=30
        ).json()
        target = next(
            item
            for item in listing
            if item.get("type") == "page" and item.get("webSocketDebuggerUrl")
        )
        from websockets.sync.client import connect

        self.connection = connect(
            target["webSocketDebuggerUrl"], max_size=None, open_timeout=30
        )
        self.counter = 0
        self.requests = []
        self.responses = []
        self.call("Network.enable")
        self.call("Page.enable")
        self.call("Runtime.enable")

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        self.close()

    def close(self):
        try:
            self.connection.close()
        finally:
            self.process.terminate()
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.process.kill()
            self.log.close()
            shutil.rmtree(self.profile, ignore_errors=True)

    def call(self, method, **parameters):
        self.counter += 1
        identifier = self.counter
        self.connection.send(
            json.dumps({"id": identifier, "method": method, "params": parameters})
        )
        while True:
            message = json.loads(self.connection.recv(timeout=60))
            event = message.get("method")
            if event == "Network.requestWillBeSent":
                self.requests.append(message["params"]["request"]["url"])
            elif event == "Network.responseReceived":
                response = message["params"]["response"]
                self.responses.append(
                    (response.get("url"), response.get("status"))
                )
            if message.get("id") == identifier:
                assert "error" not in message, message
                return message.get("result", {})

    def evaluate(self, expression):
        result = self.call(
            "Runtime.evaluate",
            expression=expression,
            awaitPromise=True,
            returnByValue=True,
        )
        assert "exceptionDetails" not in result, result["exceptionDetails"]
        return result.get("result", {}).get("value")

    def set_cookies(self, cookies):
        for cookie in cookies.jar:
            parameters = {
                "name": cookie.name,
                "value": cookie.value,
                "url": BASE + "/",
            }
            if cookie.domain:
                parameters["domain"] = cookie.domain
                parameters["path"] = cookie.path or "/"
            try:
                self.call("Network.setCookie", **parameters)
            except AssertionError:
                self.call(
                    "Network.setCookie",
                    name=cookie.name,
                    value=cookie.value,
                    url=BASE + "/",
                )

    def wait_ready(self, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if (
                    self.evaluate("document.readyState") == "complete"
                    and str(self.evaluate("location.href")).startswith("http")
                ):
                    time.sleep(0.2)
                    return self.evaluate("location.href")
            except Exception:
                pass
            time.sleep(0.2)
        raise AssertionError("Chrome page did not finish loading")

    def goto(self, url, timeout=60):
        result = self.call("Page.navigate", url=url)
        assert not result.get("errorText"), result
        return self.wait_ready(timeout)

    def wait_url(self, fragment, timeout=90):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                href = str(self.evaluate("location.href"))
                if fragment in href and self.evaluate("document.readyState") == "complete":
                    return href
            except Exception:
                pass
            time.sleep(0.3)
        raise AssertionError(f"Chrome URL never contained {fragment!r}")

    def wait_condition(self, expression, timeout=90):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self.evaluate(expression):
                    return True
            except Exception:
                pass
            time.sleep(0.3)
        return False

    def html(self):
        return self.evaluate("document.documentElement.outerHTML")

    def screenshot(self, name):
        result = self.call("Page.captureScreenshot", format="png")
        (RESULTS / f"{name}.png").write_bytes(
            base64.b64decode(result["data"])
        )

    def dump(self, name):
        text = self.evaluate("document.documentElement.outerHTML")
        (RESULTS / f"{name}.html").write_text(text)
        return text

    def fill(self, values):
        expression = """(function(values){
          const unmatched=[];
          for (const [suffix,value] of Object.entries(values)){
            let found=false;
            document.querySelectorAll('input,select,textarea').forEach(el=>{
              if(!el.name || !el.name.endsWith(suffix)) return;
              found=true;
              if(el.tagName==='SELECT'){
                el.value=value;
                if(el.value!==value){
                  const option=[...el.options].find(o=>o.text.trim()===value);
                  if(option) el.value=option.value;
                }
              } else {
                el.value=value;
              }
              el.dispatchEvent(new Event('input',{bubbles:true}));
              el.dispatchEvent(new Event('change',{bubbles:true}));
            });
            if(!found) unmatched.push(suffix);
          }
          return unmatched;
        })(%s)""" % json.dumps(values)
        return self.evaluate(expression)

    def check(self, suffix):
        return self.evaluate(
            """(function(suffix){
              let done=false;
              document.querySelectorAll('input[type=checkbox],input[type=radio]').forEach(el=>{
                if(el.name && el.name.endsWith(suffix)){ el.checked=true;
                  el.dispatchEvent(new Event('input',{bubbles:true}));
                  el.dispatchEvent(new Event('change',{bubbles:true})); done=true; }
              });
              return done;
            })(%s)"""
            % json.dumps(suffix)
        )

    def submit(self, selector=None):
        expression = """(function(selector){
          let form=selector?document.querySelector(selector):null;
          if(!form) form=document.querySelector('form');
          if(!form) throw new Error('no form found');
          const button=form.querySelector(
            'button[type=submit], input[type=submit], button:not([type])'
          );
          if(button){button.click();return true;}
          form.requestSubmit();
          return true;
        })(%s)""" % json.dumps(selector)
        return self.evaluate(expression)

    def click_radio(self, label=None, suffix="[method]"):
        expression = """(function(label,suffix){
          const radios=[...document.querySelectorAll('input[type=radio]')]
            .filter(r=>r.name && r.name.endsWith(suffix));
          if(!radios.length) return false;
          let target=radios[0];
          if(label){
            target=radios.find(r=>{
              const holder=r.closest('label')||r.parentElement||r;
              return (holder.innerText||'').toLowerCase().includes(label.toLowerCase());
            })||target;
          }
          target.click();
          return true;
        })(%s,%s)""" % (json.dumps(label), json.dumps(suffix))
        return self.evaluate(expression)

    def add_to_cart(self):
        if not self.wait_condition(
            "!!document.querySelector('form[data-live-action-param=\"addToCart\"]')",
            timeout=60,
        ):
            return False
        return self.evaluate(
            """(function(){
              const form=document.querySelector('form[data-live-action-param="addToCart"]');
              const button=form.querySelector(
                'button[type=submit], button:not([type]), input[type=submit]'
              );
              if(button){button.click();return true;}
              form.requestSubmit();
              return true;
            })()"""
        )


# ---------------------------------------------------------------------------
# Authentication helpers
# ---------------------------------------------------------------------------
def admin_login():
    client = session()
    page = get(client, "/admin/login")
    form = find_form(dom(page), "_csrf_admin_security_token")
    assert form is not None, page.text[:2000]
    assert form.select_one('input[name="_csrf_admin_security_token"]'), (
        "admin login must render its native CSRF field"
    )
    response = submit(
        client,
        page,
        form,
        {"_username": OWNER_EMAIL, "_password": OWNER_PASSWORD},
    )
    assert "/login" not in str(response.url), response.text[:2000]
    assert get(client, "/admin/").status_code == 200
    return client


def missing_csrf_admin():
    client = session()
    page = get(client, "/admin/login")
    form = find_form(dom(page), "_csrf_admin_security_token")
    payload = form_payload(form)
    payload["_username"] = OWNER_EMAIL
    payload["_password"] = OWNER_PASSWORD
    payload.pop("_csrf_admin_security_token", None)
    action = urljoin(str(page.url), form.get("action") or str(page.url))
    response = client.post(
        str(action),
        data=payload,
        headers={"Referer": str(page.url), "Origin": BASE},
    )
    assert response.status_code != 429
    assert "/login" in str(get(client, "/admin/").url), (
        "admin login without the CSRF token must not authenticate"
    )


def shop_login(email, password, *, expect_success=True):
    client = session()
    page = get(client, f"{LOCALE}/login")
    form = find_form(dom(page), "_csrf_shop_security_token")
    assert form is not None, page.text[:2000]
    assert form.select_one('input[name="_csrf_shop_security_token"]'), (
        "shop login must render its native CSRF field"
    )
    response = submit(
        client,
        page,
        form,
        {"_username": email, "_password": password},
    )
    assert response.status_code != 429
    dashboard = get(client, f"{LOCALE}/account/dashboard")
    authenticated = "/login" not in str(dashboard.url)
    if expect_success:
        assert authenticated, dashboard.text[:2500]
    else:
        assert not authenticated
    return client


def missing_csrf_shop(email, password):
    client = session()
    page = get(client, f"{LOCALE}/login")
    form = find_form(dom(page), "_csrf_shop_security_token")
    payload = form_payload(form)
    payload["_username"] = email
    payload["_password"] = password
    payload.pop("_csrf_shop_security_token", None)
    action = urljoin(str(page.url), form.get("action") or str(page.url))
    response = client.post(
        str(action),
        data=payload,
        headers={"Referer": str(page.url), "Origin": BASE},
    )
    assert response.status_code != 429
    assert "/login" in str(get(client, f"{LOCALE}/account/dashboard").url), (
        "shop login without the CSRF token must not authenticate"
    )


def register(email, password, first, last, *, csrf=True):
    client = session()
    page = get(client, f"{LOCALE}/register")
    form = find_form(dom(page), "[firstName]")
    assert form is not None, page.text[:3000]
    assert form.select_one('input[name$="[_token]"]'), (
        "registration must render its native CSRF field"
    )
    payload = {
        "sylius_shop_customer_registration[firstName]": first,
        "sylius_shop_customer_registration[lastName]": last,
        "sylius_shop_customer_registration[email]": email,
        "sylius_shop_customer_registration[phoneNumber]": "555-0100",
        "sylius_shop_customer_registration[user][plainPassword][first]": password,
        "sylius_shop_customer_registration[user][plainPassword][second]": password,
    }
    if not csrf:
        current = form_payload(form)
        current.update(payload)
        for name in list(current):
            if name.endswith("[_token]"):
                current.pop(name)
        action = urljoin(str(page.url), form.get("action") or str(page.url))
        return client, client.post(
            str(action),
            data=current,
            headers={"Referer": str(page.url), "Origin": BASE},
        )
    response = submit(client, page, form, payload)
    return client, response


def taxon_marker(client):
    response = get(client, "/admin/taxons/new")
    form = find_form(dom(response), "[code]")
    assert form is not None, response.text[:3000]
    assert form.select_one('input[name$="[_token]"]'), (
        "admin taxon form must render its native CSRF field"
    )
    updates = {}
    for field in form.select("input[name],textarea[name],select[name]"):
        name = field.get("name") or ""
        if name.endswith("[code]"):
            updates[name] = MARKER_CODE
        elif name.endswith("[translations][en_US][name]") or (
            "[translations]" in name and name.endswith("][name]")
        ):
            updates[name] = MARKER_NAME
        elif name.endswith("[translations][en_US][slug]") or (
            "[translations]" in name and name.endswith("][slug]")
        ):
            updates[name] = MARKER_NAME
        elif "[translations]" in name and name.endswith("][description]"):
            updates[name] = "WCS adaptation marker"
        elif name.endswith("[enabled]"):
            updates[name] = "1"
        elif name.endswith("[parent]"):
            updates[name] = ""
    result = submit(client, response, form, updates)
    assert result.status_code in (200, 302), result.text[:2000]
    taxon = rows(
        "SELECT id FROM sylius_taxon WHERE code = %s", (MARKER_CODE,)
    )
    assert len(taxon) == 1
    edit = get(client, f"/admin/taxons/{taxon[0][0]}/edit")
    assert MARKER_NAME in edit.text
    (RESULTS / "admin-taxon.html").write_text(edit.text)
    print("[通过] 管理员通过真实 CSRF 表单创建唯一 taxon 标记。", flush=True)
    return MARKER_CODE


def avatar_upload(client):
    admin_id = scalar(
        "SELECT id FROM sylius_admin_user WHERE email = %s", (OWNER_EMAIL,)
    )
    page = get(client, f"/admin/users/{admin_id}/edit")
    document = dom(page)
    form = None
    for candidate in document.select("form"):
        if candidate.select_one('input[name$="[avatar][file]"]'):
            form = candidate
            break
    assert form is not None, page.text[:4000]
    assert form.select_one('input[name$="[_token]"]'), (
        "admin user form must render its native CSRF field"
    )
    file_name = next(
        field["name"]
        for field in form.select("input[type=file]")
    )
    action = urljoin(str(page.url), form.get("action") or str(page.url))
    payload = form_payload(form)
    headers = {"Referer": str(page.url), "Origin": BASE}
    response = client.post(
        str(action),
        data=payload,
        files={file_name: ("wcs-avatar.png", png_bytes(), "image/png")},
        headers=headers,
    )
    assert response.status_code in (200, 302), response.text[:3000]
    path = scalar(
        "SELECT path FROM sylius_avatar_image WHERE owner_id = %s", (admin_id,)
    )
    assert path, "admin avatar was not stored"
    image = session().get(f"{BASE}/media/image/{path}")
    assert image.status_code == 200, image.status_code
    assert image.headers.get("content-type", "").startswith("image/")
    assert image.content.startswith(b"\x89PNG")
    roles = one(
        "SELECT roles::text FROM sylius_admin_user WHERE id = %s", (admin_id,)
    )[0]
    assert "ROLE_ADMINISTRATION_ACCESS" in roles and "ROLE_API_ACCESS" in roles
    print(
        f"[通过] 管理员真实 multipart 头像上传：/media/image/{path} 可读取，角色保持。",
        flush=True,
    )
    return path


def reset_link(client, email, before, *, phase):
    page = get(client, f"{LOCALE}/forgotten-password")
    form = find_form(dom(page), "[email]")
    assert form is not None, page.text[:3000]
    assert form.select_one('input[name$="[_token]"]'), (
        "forgotten-password form must render its native CSRF field"
    )
    name = next(
        field["name"]
        for field in form.select("input[name]")
        if (field.get("name") or "").endswith("[email]")
    )
    response = submit(client, page, form, {name: email})
    assert response.status_code < 500
    return new_mail(email, before, "/forgotten-password/", phase=phase)


# ---------------------------------------------------------------------------
# Business flow
# ---------------------------------------------------------------------------
def create_checkout_product(client, token):
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/ld+json",
        "Content-Type": "application/ld+json",
    }
    product = client.post(
        BASE + "/api/v2/admin/products",
        headers=headers,
        json={
            "code": CHECKOUT_PRODUCT_CODE,
            "enabled": True,
            "channels": ["/api/v2/admin/channels/WCS_WEB"],
            "translations": {
                "en_US": {
                    "name": CHECKOUT_PRODUCT_NAME,
                    "slug": CHECKOUT_PRODUCT_SLUG,
                },
            },
        },
    )
    assert product.status_code == 201, product.text[:3000]
    variant = client.post(
        BASE + "/api/v2/admin/product-variants",
        headers=headers,
        json={
            "product": product.json()["@id"],
            "code": CHECKOUT_PRODUCT_CODE + "_VARIANT",
            "enabled": True,
            "tracked": True,
            "onHand": 10,
            "shippingRequired": True,
            "channelPricings": {"WCS_WEB": {"price": 1000, "channelCode": "WCS_WEB"}},
        },
    )
    assert variant.status_code == 201, variant.text[:3000]
    assert CHECKOUT_PRODUCT_NAME in get(client, CHECKOUT_PRODUCT_PATH).text
    print("[通过] 通过管理员 API 创建商品和定价规格，前台可访问。", flush=True)


def upload_checkout_product_image(admin):
    product_id = scalar(
        "SELECT id FROM sylius_product WHERE code = %s", (CHECKOUT_PRODUCT_CODE,)
    )
    field = "#sylius_admin_product input[type=file][name*='[images]']"
    with tempfile.TemporaryDirectory() as directory, Chrome() as chrome:
        image = Path(directory) / "checkout-product.png"
        image.write_bytes(png_bytes())
        chrome.set_cookies(admin.cookies)
        chrome.goto(f"{BASE}/admin/products/{product_id}/edit")
        chrome.evaluate("document.querySelector('#sylius_admin_product_images_add').click()")
        assert chrome.wait_condition(f"!!document.querySelector({json.dumps(field)})")
        root = chrome.call("DOM.getDocument")["root"]["nodeId"]
        node = chrome.call("DOM.querySelector", nodeId=root, selector=field)["nodeId"]
        chrome.call("DOM.setFileInputFiles", nodeId=node, files=[str(image)])
        chrome.evaluate("window.wcsProductEdit = true")
        assert chrome.submit("#sylius_admin_product")
        assert chrome.wait_condition(
            "!window.wcsProductEdit && document.readyState === 'complete'"
        )
    path = scalar(
        "SELECT path FROM sylius_product_image WHERE owner_id = %s", (product_id,)
    )
    storefront = session()
    product_page = get(storefront, CHECKOUT_PRODUCT_PATH)
    image = dom(product_page).select_one("#main-image")
    assert image is not None and path in image["src"], image
    response = storefront.get(urljoin(BASE, image["src"]))
    assert response.status_code == 200, response.status_code
    assert response.headers["content-type"].startswith("image/"), response.headers
    print("[通过] 顾客商品页引用的缩略图地址返回图片。", flush=True)


def business():
    assert_initial_state()
    admin = admin_login()
    missing_csrf_admin()
    marker = taxon_marker(admin)
    avatar_path = avatar_upload(admin)

    # Missing CSRF registration must not create a customer.
    _, rejected = register(
        CSRF_EMAIL, "csrf-rejected-password", "Csrf", "Rejected", csrf=False
    )
    assert "/register/thank-you" not in str(rejected.url)
    assert shop_user(CSRF_EMAIL) is None

    # Real registration -> new verification mail -> browser HTTP link.
    before = mail_uids(MEMBER_EMAIL)
    _, registration = register(
        MEMBER_EMAIL, MEMBER_PASSWORD, "WCS", "Member"
    )
    assert "/register/thank-you" in str(registration.url), registration.text[:3000]
    user = shop_user(MEMBER_EMAIL)
    assert user is not None
    assert user[1] is False and user[2] is None and user[3]
    verification = new_mail(MEMBER_EMAIL, before, "/verify/", phase="business-registration")
    with Chrome() as chrome:
        chrome.goto(verification["link"])
        chrome.screenshot("email-verification")
        chrome.dump("email-verification")
    user = shop_user(MEMBER_EMAIL)
    assert user[1] is True and user[2] is not None and user[3] is None, user

    member = shop_login(MEMBER_EMAIL, MEMBER_PASSWORD)
    assert shop_user(MEMBER_EMAIL)[2] is not None

    # Missing CSRF login must not authenticate.
    missing_csrf_shop(MEMBER_EMAIL, MEMBER_PASSWORD)

    # Real forgotten-password mail -> browser form with CSRF -> new password.
    before = mail_uids(MEMBER_EMAIL)
    recovery = reset_link(session(), MEMBER_EMAIL, before, phase="business-password-reset")
    with Chrome() as chrome:
        chrome.goto(recovery["link"])
        assert chrome.wait_condition(
            "!!document.querySelector('input[name$=\"[password][first]\"]')"
            " && !!document.querySelector('input[name$=\"[_token]\"]')"
        ), "reset link did not render the native CSRF form"
        chrome.screenshot("password-reset-form")
        unmatched = chrome.fill(
            {
                "[password][first]": MEMBER_NEW_PASSWORD,
                "[password][second]": MEMBER_NEW_PASSWORD,
            }
        )
        assert not unmatched, unmatched
        chrome.submit('form:has(input[name$="[password][first]"])')
        chrome.wait_url("/login")
        chrome.screenshot("password-reset-done")
        chrome.dump("password-reset-done")
    assert shop_user(MEMBER_EMAIL)[4] is None
    shop_login(MEMBER_EMAIL, MEMBER_NEW_PASSWORD)
    shop_login(MEMBER_EMAIL, MEMBER_PASSWORD, expect_success=False)

    # No native throttling or lockout: repeated failures keep the account usable.
    for _ in range(5):
        shop_login(MEMBER_EMAIL, "definitely-wrong-password", expect_success=False)
    shop_login(MEMBER_EMAIL, MEMBER_NEW_PASSWORD)

    # JWT API v2: shop customer and admin administrator tokens.
    customer_id = scalar(
        "SELECT id FROM sylius_customer WHERE email = %s", (MEMBER_EMAIL,)
    )
    token_client = session()
    shop_token_response = token_client.post(
        BASE + "/api/v2/shop/customers/token",
        json={"email": MEMBER_EMAIL, "password": MEMBER_NEW_PASSWORD},
        headers={"Accept": "application/json"},
    )
    assert shop_token_response.status_code == 200, shop_token_response.text[:2000]
    shop_token = shop_token_response.json()["token"]
    profile = token_client.get(
        f"{BASE}/api/v2/shop/customers/{customer_id}",
        headers={
            "Authorization": "Bearer " + shop_token,
            "Accept": "application/ld+json",
        },
    )
    assert profile.status_code == 200, profile.text[:2000]
    assert MEMBER_EMAIL in profile.text

    admin_token_response = token_client.post(
        BASE + "/api/v2/admin/administrators/token",
        json={"email": OWNER_EMAIL, "password": OWNER_PASSWORD},
        headers={"Accept": "application/json"},
    )
    assert admin_token_response.status_code == 200, admin_token_response.text[:2000]
    admin_token = admin_token_response.json()["token"]
    admin_api = token_client.get(
        f"{BASE}/api/v2/admin/administrators?itemsPerPage=10",
        headers={
            "Authorization": "Bearer " + admin_token,
            "Accept": "application/ld+json",
        },
    )
    assert admin_api.status_code == 200, admin_api.text[:2000]
    assert OWNER_EMAIL in admin_api.text
    print("[通过] shop/admin JWT token 均可访问受保护 API v2 资源。", flush=True)

    # Cart + offline Payum checkout, driven in real Chrome with the real session.
    create_checkout_product(token_client, admin_token)
    upload_checkout_product_image(admin)
    member = shop_login(MEMBER_EMAIL, MEMBER_NEW_PASSWORD)
    checkout = checkout_flow(member)

    # Keep unused stale tokens for the fresh boundary.
    stale_before = mail_uids(STALE_EMAIL)
    _, stale_registration = register(
        STALE_EMAIL, "stale-website-password", "Stale", "Token"
    )
    assert "/register/thank-you" in str(stale_registration.url)
    stale = new_mail(STALE_EMAIL, stale_before, "/verify/", phase="stale-verification-setup")
    reset_before = mail_uids(MEMBER_EMAIL)
    stale_reset = reset_link(session(), MEMBER_EMAIL, reset_before, phase="stale-reset-setup")

    # Excluded external gateway callbacks: record controller responses and UI.
    excluded = exclusion_evidence(admin, member, checkout)

    save(
        "business",
        {
            "initial_state": True,
            "admin_csrf_login": True,
            "marker_taxon": marker,
            "avatar_path": avatar_path,
            "registration_verification_link": verification["link"],
            "registration_mail_receipt": verification["receipt"],
            "password_reset_link": recovery["link"],
            "password_reset_mail_receipt": recovery["receipt"],
            "password_reset_new_password": MEMBER_NEW_PASSWORD,
            "member_email": MEMBER_EMAIL,
            "member_password": MEMBER_NEW_PASSWORD,
            "api_shop_token": True,
            "api_admin_token": True,
            "checkout": checkout,
            "excluded": excluded,
            "stale_verification_link": stale["link"],
            "stale_verification_mail_receipt": stale["receipt"],
            "stale_reset_link": stale_reset["link"],
            "stale_reset_mail_receipt": stale_reset["receipt"],
        },
    )
    print(
        "[通过] 真实注册→新邮件 HTTP 验证→登录→遗忘密码邮件→浏览器表单重置→"
        "新密码登录；5 次错误登录无 429/锁定。",
        flush=True,
    )


def checkout_flow(member):
    print(
        "[测试] 真实 Chrome 加入购物车并走 offline Payum 结账，"
        "记录 /payment/capture 与 after-pay 请求证据。",
        flush=True,
    )
    with Chrome() as chrome:
        chrome.set_cookies(member.cookies)
        # CDP Page.navigate requires an absolute URL; the site entry is BASE.
        chrome.goto(BASE + CHECKOUT_PRODUCT_PATH)
        assert CHECKOUT_PRODUCT_NAME in chrome.html()
        assert chrome.wait_condition(
            "document.querySelector('#main-image')?.naturalWidth > 0"
        )
        chrome.screenshot("product")
        assert chrome.add_to_cart(), "add-to-cart LiveComponent form is missing"
        time.sleep(3)
        chrome.goto(f"{BASE}{LOCALE}/cart")
        cart_html = chrome.html()
        assert CHECKOUT_PRODUCT_NAME in cart_html, (
            "the product was not added to the cart\n" + cart_html[:4000]
        )
        chrome.screenshot("cart")
        chrome.dump("cart")

        chrome.goto(f"{BASE}{LOCALE}/checkout/address")
        # The channel does not require a shipping address, so Sylius treats
        # billing as primary and copies it to shipping (and vice versa when the
        # flag is on).  Fill both address subforms with the same valid address.
        address = {
            "[firstName]": "WCS",
            "[lastName]": "Buyer",
            "[phoneNumber]": "5550100",
            "[street]": "1 WCS Street",
            "[city]": "Testville",
            "[postcode]": "12345",
            "[countryCode]": "US",
        }
        unmatched = chrome.fill(
            {
                f"[shippingAddress]{suffix}": value
                for suffix, value in address.items()
            }
            | {
                f"[billingAddress]{suffix}": value
                for suffix, value in address.items()
            }
        )
        assert not unmatched, unmatched
        chrome.screenshot("checkout-address")
        chrome.submit('form:has(input[name*="[billingAddress][firstName]"])')
        chrome.wait_url("/select-shipping")

        assert chrome.click_radio("flat rate"), "no shipping method radio"
        chrome.screenshot("checkout-shipping")
        chrome.submit('form:has(input[name*="[shipments]"])')
        chrome.wait_url("/select-payment")

        assert chrome.click_radio("cash on delivery"), "no payment method radio"
        chrome.screenshot("checkout-payment")
        chrome.submit('form:has(input[name*="[payments]"])')
        chrome.wait_url("/checkout/complete")

        chrome.screenshot("checkout-complete")
        chrome.submit('form:has(textarea[name$="[notes]"])')
        deadline = time.time() + 120
        while time.time() < deadline:
            try:
                href = str(chrome.evaluate("location.href"))
                if (
                    "/checkout/" not in href
                    and "/payment/capture" not in href
                    and chrome.evaluate("document.readyState") == "complete"
                ):
                    break
            except Exception:
                pass
            time.sleep(0.5)
        final_url = str(chrome.evaluate("location.href"))
        chrome.screenshot("checkout-after-pay")
        chrome.dump("checkout-after-pay")

    requests = chrome.requests
    assert any("/payment/capture/" in url for url in requests), (
        "offline checkout never reached /payment/capture/{payum_token}"
    )
    assert any("after-pay" in url for url in requests), (
        "offline checkout never reached the after-pay step"
    )
    # The retained checkout must not touch any of the excluded external
    # gateway callback endpoints while the user completes the flow.
    leaked = [
        url
        for url in requests
        if any(urlparse(url).path.startswith(prefix) for prefix in EXCLUDED_PREFIXES)
    ]
    assert not leaked, leaked
    assert "/checkout/" not in final_url, final_url
    order = one(
        "SELECT id, state, checkout_state, payment_state, total "
        "FROM sylius_order ORDER BY id DESC LIMIT 1"
    )
    assert order[4] == 1500, order
    assert order[2] == "completed", order
    # Native Sylius semantics: the Payum offline gateway always converts with
    # paid=false (src/Sylius/Bundle/PayumBundle/Action/Offline/
    # ConvertPaymentAction.php), so capture records status=pending and the
    # order deliberately stays awaiting payment until delivery.  The checkout
    # itself must complete and reach after-pay; it must not fake a paid state.
    assert order[3] == "awaiting_payment", order
    payment = one(
        "SELECT state, amount, details::text "
        "FROM sylius_payment ORDER BY id DESC LIMIT 1"
    )
    assert payment[1] == 1500, payment
    assert payment[0] in ("new", "pending"), payment
    assert json.loads(payment[2]).get("status") == "pending", payment
    items = scalar(
        "SELECT count(*) FROM sylius_order_item WHERE order_id = %s", (order[0],)
    )
    assert items == 1, items
    print(
        f"[通过] 结账完成：order={order[0]} state={order[1]} "
        f"payment_state={order[3]}（原生 offline gateway 保留待付款）；"
        f"最终 URL={final_url}。",
        flush=True,
    )
    return {
        "final_url": final_url,
        "order_id": order[0],
        "order_total": order[4],
        "payment_state": payment[0],
        "requests": [url for url in requests if any(
            part in url for part in ("/cart", "/checkout", "/payment/", "/order/")
        )],
    }


def _excluded_ui_references(client, path):
    page = get(client, path)
    document = dom(page)
    references = []
    for node in document.select("a[href], form[action]"):
        target = node.get("href") or node.get("action") or ""
        resolved = urlparse(urljoin(BASE + "/", target)).path
        for prefix in EXCLUDED_PREFIXES:
            if resolved.startswith(prefix):
                references.append({"page": path, "target": target})
    return references


def exclusion_evidence(admin, member, checkout):
    # Use fresh sessions: the long business flow can outlive a PHP session.
    admin = admin_login()
    member = shop_login(MEMBER_EMAIL, MEMBER_NEW_PASSWORD)
    evidence = {"direct_responses": [], "ui_references": []}
    anonymous = httpx.Client(
        trust_env=False, follow_redirects=True, timeout=30
    )
    for path in EXCLUDED_PATHS:
        try:
            response = anonymous.get(BASE + path)
        except httpx.HTTPError as error:
            evidence["direct_responses"].append(
                {
                    "path": path,
                    "transport_error": type(error).__name__,
                    "note": "Controller timeout/error recorded, not route absence.",
                }
            )
            continue
        body = BeautifulSoup(response.text, "html.parser").get_text(" ", strip=True)
        evidence["direct_responses"].append(
            {
                "path": path,
                "status": response.status_code,
                "final_url": str(response.url),
                "body_excerpt": body[:500],
                "note": (
                    "Controller response for an unknown token/code; a 404 here "
                    "does not mean the route is unregistered."
                ),
            }
        )
    for path in (
        f"{LOCALE}/",
        CHECKOUT_PRODUCT_PATH,
        f"{LOCALE}/cart",
        "/admin/",
    ):
        client = admin if path == "/admin/" else member
        evidence["ui_references"].extend(_excluded_ui_references(client, path))
    anonymous.close()
    assert not evidence["ui_references"], evidence["ui_references"]
    assert evidence["direct_responses"]
    save("excluded", evidence)
    return evidence


# ---------------------------------------------------------------------------
# Persistent / fresh
# ---------------------------------------------------------------------------
def _load_business():
    return json.loads((RESULTS / "business.json").read_text())


def persistent():
    business_document = _load_business()
    marker = business_document["marker_taxon"]
    avatar = business_document["avatar_path"]
    assert scalar(
        "SELECT count(*) FROM sylius_taxon WHERE code = %s", (marker,)
    ) == 1
    assert scalar("SELECT count(*) FROM sylius_avatar_image") == 1
    admin = admin_login()
    member = shop_login(MEMBER_EMAIL, business_document["member_password"])
    image = session().get(f"{BASE}/media/image/{avatar}")
    assert image.status_code == 200 and image.content.startswith(b"\x89PNG")
    taxon_id = scalar(
        "SELECT id FROM sylius_taxon WHERE code = %s", (marker,)
    )
    assert MARKER_NAME in get(admin, f"/admin/taxons/{taxon_id}/edit").text
    user = shop_user(MEMBER_EMAIL)
    assert user[1] is True and user[2] is not None
    admin = one("SELECT username, roles::text FROM sylius_admin_user")
    assert admin[0] == OWNER_USERNAME
    assert "ROLE_ADMINISTRATION_ACCESS" in admin[1]
    assert "ROLE_API_ACCESS" in admin[1]
    channel = one(
        "SELECT code, hostname, account_verification_required FROM sylius_channel"
    )
    assert channel == ("WCS_WEB", "website.test", True)
    save(
        "persistent",
        {
            "marker_taxon": marker,
            "avatar_path": avatar,
            "member_login": True,
            "admin_login": True,
            "seed_not_overwritten": True,
        },
    )
    print(
        "[通过] stop/up 后 marker、头像文件、顾客与修改后的密码仍在，初始化未覆盖。",
        flush=True,
    )


def fresh():
    business_document = _load_business()
    assert scalar(
        "SELECT count(*) FROM sylius_taxon WHERE code = %s",
        (business_document["marker_taxon"],),
    ) == 0
    assert scalar("SELECT count(*) FROM sylius_avatar_image") == 0
    assert shop_user(MEMBER_EMAIL) is None
    assert shop_user(STALE_EMAIL) is None
    assert_initial_state()

    # Old verification/reset links belong to deleted rows and must not work.
    stale_checks = []
    anonymous = session()
    for label, link in (
        ("verification", business_document["stale_verification_link"]),
        ("reset", business_document["stale_reset_link"]),
    ):
        response = anonymous.get(link)
        stale_checks.append(
            {
                "kind": label,
                "status": response.status_code,
                "final_url": str(response.url),
                "reset_form_rendered": bool(
                    BeautifulSoup(response.text, "html.parser").select_one(
                        'input[name$="[password][first]"]'
                    )
                ),
            }
        )
        assert not stale_checks[-1]["reset_form_rendered"]
    assert shop_user(MEMBER_EMAIL) is None

    before = mail_uids(FRESH_EMAIL)
    _, registration = register(
        FRESH_EMAIL, "fresh-website-password", "Fresh", "Member"
    )
    assert "/register/thank-you" in str(registration.url)
    verification = new_mail(FRESH_EMAIL, before, "/verify/", phase="fresh-registration")
    with Chrome() as chrome:
        chrome.goto(verification["link"])
        chrome.screenshot("fresh-verification")
        chrome.dump("fresh-verification")
    user = shop_user(FRESH_EMAIL)
    assert user[1] is True and user[2] is not None and user[3] is None
    shop_login(FRESH_EMAIL, "fresh-website-password")
    get(session(), CHECKOUT_PRODUCT_PATH, expected=404)
    save(
        "fresh",
        {
            "marker_removed": True,
            "avatar_removed": True,
            "member_removed": True,
            "seed_restored": True,
            "stale_links": stale_checks,
            "fresh_registration_verified": True,
            "verification_mail_receipt": verification["receipt"],
        },
    )
    print(
        "[通过] down -v 后标记/头像/顾客消失、seed 恢复、旧 token 不可用、"
        "新注册与新邮件验证仍可完成。",
        flush=True,
    )


# ---------------------------------------------------------------------------
# Isolation
# ---------------------------------------------------------------------------
def isolation_register(role):
    label = "IsolationA" if role == "a" else "IsolationB"
    if role == "b":
        # Give the second instance its own image in its own media volume.
        avatar_upload(admin_login())
    before = mail_uids(ISOLATION_EMAIL)
    _, registration = register(
        ISOLATION_EMAIL, "isolation-website-password", label, "Instance"
    )
    assert "/register/thank-you" in str(registration.url)
    mail = new_mail(ISOLATION_EMAIL, before, "/verify/", phase=f"isolation-registration-{role}")
    token = mail["link"].rsplit("/", 1)[-1]
    user = shop_user(ISOLATION_EMAIL)
    assert user is not None and user[1] is False and user[3] == token
    marker = scalar(
        "SELECT count(*) FROM sylius_taxon WHERE code = %s", (MARKER_CODE,)
    )
    avatar = scalar("SELECT count(*) FROM sylius_avatar_image")
    avatar_path = (
        scalar("SELECT path FROM sylius_avatar_image LIMIT 1") if avatar else None
    )
    total = len(mail_messages(ISOLATION_EMAIL))
    document = {
        "role": role,
        "email": ISOLATION_EMAIL,
        "token": token,
        "link": mail["link"],
        "user_id": user[0],
        "marker_taxa": marker,
        "avatar_path": avatar_path,
        "mail_total": total,
        "mail_uid": mail["message"]["uid"],
        "mail_receipt": mail["receipt"],
    }
    save("isolation-register", document)
    print(
        f"[通过] 实例 {role} 注册 {ISOLATION_EMAIL}，收到本实例的新验证邮件，"
        f"mail_total={total}，marker={marker}。",
        flush=True,
    )


def isolation_cross(role):
    own = json.loads((RESULTS / "isolation-register.json").read_text())
    peer = json.loads(Path("/workspace/peer-isolation.json").read_text())
    assert own["token"] != peer["token"]
    response = session().get(peer["link"])
    user = shop_user(ISOLATION_EMAIL)
    assert user is not None
    verified = user[2] is not None
    token_unchanged = user[3] == own["token"]
    assert verified is False and token_unchanged
    marker = scalar(
        "SELECT count(*) FROM sylius_taxon WHERE code = %s", (MARKER_CODE,)
    )
    avatar = scalar("SELECT count(*) FROM sylius_avatar_image")
    expected_marker = 1 if role == "a" else 0
    assert marker == expected_marker, (role, marker)
    assert avatar == 1, (role, avatar)
    avatar_path = scalar("SELECT path FROM sylius_avatar_image LIMIT 1")
    assert avatar_path and avatar_path != peer["avatar_path"], (
        role,
        avatar_path,
        peer["avatar_path"],
    )
    total = len(mail_messages(ISOLATION_EMAIL))
    assert total == 1, (role, total)
    save(
        "isolation-cross",
        {
            "role": role,
            "own_token": own["token"],
            "peer_token": peer["token"],
            "peer_response_status": response.status_code,
            "peer_token_verified_this_instance": verified,
            "own_token_unchanged": token_unchanged,
            "marker_taxa": marker,
            "avatar_images": avatar,
            "avatar_path": avatar_path,
            "mail_total": total,
        },
    )
    print(
        f"[通过] 实例 {role}：对端 token 未验证本实例账号；marker/头像/邮件等于本实例状态。",
        flush=True,
    )


def isolation_verify(role):
    own = json.loads((RESULTS / "isolation-register.json").read_text())
    with Chrome() as chrome:
        chrome.goto(own["link"])
        chrome.screenshot(f"isolation-verify-{role}")
        chrome.dump(f"isolation-verify-{role}")
    user = shop_user(ISOLATION_EMAIL)
    assert user[1] is True and user[2] is not None and user[3] is None

    # Verifying the account makes Sylius send its native welcome mail
    # ("User registration") in addition to the verification message, so this
    # instance's mailbox must end with exactly those two messages: no mail from
    # the peer instance can leak into this Mailu.
    deadline = time.time() + 60
    total = len(mail_messages(ISOLATION_EMAIL))
    while total != 2 and time.time() < deadline:
        time.sleep(1)
        total = len(mail_messages(ISOLATION_EMAIL))
    assert total == 2, (role, total)
    subjects = sorted(
        str(message.get("subject")) for message in mail_messages(ISOLATION_EMAIL)
    )
    assert subjects == ["Email address verification", "User registration"], subjects
    save(
        "isolation-verify",
        {
            "role": role,
            "own_token_verified": True,
            "verified_at": str(user[2]),
            "mail_total": total,
            "mail_subjects": subjects,
        },
    )
    print(f"[通过] 实例 {role} 仅用本实例 mail 中的链接完成验证。", flush=True)


# ---------------------------------------------------------------------------
# Network
# ---------------------------------------------------------------------------
def network():
    import socket

    for host in ("website.test", "mail.test", "serena.test", "database"):
        assert socket.gethostbyname(host)
    database_info = one("SELECT current_database(), current_user")
    assert database_info == ("website", "website")
    version = one("SHOW server_version_num")[0]
    assert int(version) >= 160000, version
    response = get(session(), "/")
    assert "/en_US/" in str(response.url), str(response.url)
    assert not response.headers.get("Strict-Transport-Security")
    save(
        "network",
        {
            "dns": True,
            "database": {"engine": "postgresql", "version": int(version)},
            "database_name": database_info[0],
            "database_user": database_info[1],
            "business_url": str(response.url),
            "http_without_hsts": True,
        },
    )
    print(
        f"[通过] DNS/HTTP/数据库：PostgreSQL {int(version) // 10000}."
        f"{int(version) % 10000}，入口 {response.url}，无 HSTS。",
        flush=True,
    )


# ---------------------------------------------------------------------------
# Live catalog (independent second source for schema.json)
# ---------------------------------------------------------------------------
def catalog():
    import psycopg2

    with psycopg2.connect(
        host="database",
        port=5432,
        dbname="website",
        user="website",
        password="website",
    ) as connection:
        with connection.cursor() as cursor:

            def query(sql, arguments=()):
                cursor.execute(sql, arguments)
                return cursor.fetchall()

            tables = query(
                "SELECT n.nspname, c.relname FROM pg_catalog.pg_class c "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relkind IN ('r','p') "
                "AND n.nspname NOT IN ('pg_catalog','information_schema') "
                "AND n.nspname NOT LIKE 'pg_toast%%' "
                "AND n.nspname NOT LIKE 'pg_temp_%%' "
                "ORDER BY n.nspname, c.relname"
            )
            documents = []
            for schema, name in tables:
                qualified = f'"{schema}"."{name}"'
                columns = [
                    {
                        "name": row[0],
                        "type": row[1],
                        "nullable": row[2],
                        "default": row[3],
                    }
                    for row in query(
                        "SELECT a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod), "
                        "NOT a.attnotnull, pg_catalog.pg_get_expr(d.adbin, d.adrelid) "
                        "FROM pg_catalog.pg_attribute a "
                        "LEFT JOIN pg_catalog.pg_attrdef d "
                        "ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
                        "WHERE a.attrelid = %s::regclass AND a.attnum > 0 "
                        "AND NOT a.attisdropped ORDER BY a.attnum",
                        (qualified,),
                    )
                ]
                primary_key = [
                    row[0]
                    for row in query(
                        "SELECT a.attname FROM pg_catalog.pg_constraint con "
                        "JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord) ON true "
                        "JOIN pg_catalog.pg_attribute a "
                        "ON a.attrelid = con.conrelid AND a.attnum = k.attnum "
                        "WHERE con.conrelid = %s::regclass AND con.contype = 'p' "
                        "ORDER BY k.ord",
                        (qualified,),
                    )
                ]
                foreign_keys = [
                    {
                        "columns": [
                            item[0]
                            for item in query(
                                "SELECT a.attname FROM pg_catalog.pg_constraint con "
                                "JOIN LATERAL unnest(con.conkey, con.confkey) "
                                "WITH ORDINALITY AS k(sattnum, tattnum, ord) ON true "
                                "JOIN pg_catalog.pg_attribute a "
                                "ON a.attrelid = con.conrelid AND a.attnum = k.sattnum "
                                "WHERE con.conname = %s AND con.conrelid = %s::regclass "
                                "ORDER BY k.ord",
                                (row[0], qualified),
                            )
                        ],
                        "references_table": row[1],
                        "references_columns": [
                            item[0]
                            for item in query(
                                "SELECT a.attname FROM pg_catalog.pg_constraint con "
                                "JOIN LATERAL unnest(con.conkey, con.confkey) "
                                "WITH ORDINALITY AS k(sattnum, tattnum, ord) ON true "
                                "JOIN pg_catalog.pg_attribute a "
                                "ON a.attrelid = con.confrelid AND a.attnum = k.tattnum "
                                "WHERE con.conname = %s AND con.conrelid = %s::regclass "
                                "ORDER BY k.ord",
                                (row[0], qualified),
                            )
                        ],
                        "on_delete": row[2],
                        "on_update": row[3],
                    }
                    for row in query(
                        "SELECT con.conname, target.relname, "
                        "CASE con.confdeltype WHEN 'a' THEN 'no_action' "
                        "WHEN 'r' THEN 'restrict' WHEN 'c' THEN 'cascade' "
                        "WHEN 'n' THEN 'set_null' ELSE 'unknown' END, "
                        "CASE con.confupdtype WHEN 'a' THEN 'no_action' "
                        "WHEN 'r' THEN 'restrict' WHEN 'c' THEN 'cascade' "
                        "WHEN 'n' THEN 'set_null' ELSE 'unknown' END "
                        "FROM pg_catalog.pg_constraint con "
                        "JOIN pg_catalog.pg_class target ON target.oid = con.confrelid "
                        "WHERE con.conrelid = %s::regclass AND con.contype = 'f' "
                        "ORDER BY con.conname",
                        (qualified,),
                    )
                ]
                checks = [
                    {"name": row[0], "expression": row[1]}
                    for row in query(
                        "SELECT con.conname, pg_catalog.pg_get_constraintdef(con.oid, true) "
                        "FROM pg_catalog.pg_constraint con "
                        "WHERE con.conrelid = %s::regclass AND con.contype = 'c' "
                        "ORDER BY con.conname",
                        (qualified,),
                    )
                ]
                indexes = [
                    {
                        "name": row[0],
                        "columns": [
                            item[0]
                            for item in query(
                                "SELECT pg_catalog.pg_get_indexdef(i.indexrelid, series.pos, true) "
                                "FROM pg_catalog.pg_index i "
                                "CROSS JOIN generate_series(1, i.indnkeyatts) AS series(pos) "
                                "WHERE i.indexrelid = %s ORDER BY series.pos",
                                (row[2],),
                            )
                        ],
                        "unique": row[1],
                    }
                    for row in query(
                        "SELECT ic.relname, i.indisunique, i.indexrelid "
                        "FROM pg_catalog.pg_index i "
                        "JOIN pg_catalog.pg_class ic ON ic.oid = i.indexrelid "
                        "WHERE i.indrelid = %s::regclass ORDER BY ic.relname",
                        (qualified,),
                    )
                ]
                documents.append(
                    {
                        "schema": schema,
                        "name": name,
                        "columns": columns,
                        "primary_key": primary_key,
                        "foreign_keys": foreign_keys,
                        "checks": checks,
                        "indexes": indexes,
                    }
                )
    (RESULTS / "catalog.json").write_text(
        json.dumps({"tables": documents}, indent=2)
    )
    print(
        f"[通过] 实时 PostgreSQL catalog 读取 {len(documents)} 张表，"
        "供 schema.json 独立对照。",
        flush=True,
    )


# ---------------------------------------------------------------------------
# Serena: one native MCP find_symbol per indexed language
# ---------------------------------------------------------------------------
async def serena():
    """Query every configured language and compare bodies with Ground /source.

    ``probe.json`` is maintained by this site and is a list of probes (php and
    typescript). Keeping the multi-language loop here, next to the site scene,
    leaves the shared ``tests/website_checks.py`` single-symbol contract intact.
    """
    probe = json.loads(Path("/workspace/probe.json").read_text())
    probes = probe if isinstance(probe, list) else probe.get("probes") or [probe]
    async with streamablehttp_client("http://serena.test:9121/mcp") as (
        read,
        write,
        _,
    ):
        async with ClientSession(read, write) as client:
            await client.initialize()
            tools = {tool.name for tool in (await client.list_tools()).tools}
            assert not tools & {
                "search_for_pattern",
                "list_memories",
                "read_memory",
            }, tools
            checked = []
            for entry in probes:
                result = await client.call_tool(
                    "find_symbol",
                    {
                        "name_path_pattern": entry["symbol"],
                        "relative_path": entry["relative_path"],
                        "include_body": True,
                    },
                )
                assert not result.isError, result
                matches = [
                    item
                    for content in result.content
                    if content.type == "text"
                    for item in json.loads(content.text)
                ]
                assert matches, result
                for match in matches:
                    assert (
                        match["body"].strip()
                        in (Path("/source") / match["relative_path"]).read_text()
                    )
                checked.append(
                    {
                        "language": entry.get("language"),
                        "symbol": entry["symbol"],
                        "relative_path": entry["relative_path"],
                        "matches": len(matches),
                    }
                )
            summary = {
                "probes": checked,
                "matches": sum(item["matches"] for item in checked),
                "bodies_match_ground_source": True,
            }
            if len(checked) == 1:
                summary["symbol"] = checked[0]["symbol"]
            save("serena", summary)


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------
FUNCTIONS = {
    "business": business,
    "persistent": persistent,
    "fresh": fresh,
    "network": network,
    "catalog": catalog,
    "isolation-register": isolation_register,
    "isolation-cross": isolation_cross,
    "isolation-verify": isolation_verify,
}

if __name__ == "__main__":
    RESULTS.mkdir(parents=True, exist_ok=True)
    mode = sys.argv[1]
    if mode == "serena":
        asyncio.run(serena())
    elif mode in ("isolation-register", "isolation-cross", "isolation-verify"):
        FUNCTIONS[mode](sys.argv[2])
    elif mode in FUNCTIONS:
        FUNCTIONS[mode]()
    else:
        raise SystemExit(f"unknown mode {mode}")
