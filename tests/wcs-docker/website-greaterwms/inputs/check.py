"""Container-side acceptance checks for the GreaterWMS adaptation scene.

Runs inside Ground (``python3 /workspace/check.py <mode>``).  Every assertion is
made against the real HTTP API or PostgreSQL; business failures are read from
the response body because the upstream DRF exception handler always returns
HTTP 200 and carries the real status in ``status_code``/``detail``.

Modes
-----
network         DNS, HTTP entry, PostgreSQL connection, baseurl bytes
business        zero-seed probe, native registration/login, seeded counts,
                token CRUD, CSV export, error semantics, staff check-code
                lockout and administrator unlock, full ASN and DN chain
persistent      stop/up keeps the account, token and business marker
fresh           website down -v recreates zero seed and the native reference
                data (stafftype/binproperty)
serena          real MCP find_symbol for Python *and* JavaScript symbols
register_second second experiment registers the same synthetic username
isolated        first experiment cannot see the second experiment's data
websocket       two native ASGI connections deliver a message to a staff receiver
"""

import asyncio
import json
import socket
import sys
from pathlib import Path
from urllib.parse import urljoin

from website_checks import BASE, database, save, session

USERNAME = "wcs_owner"
PASSWORD = "Example-website-123!"
MARKER = "wcs-greaterwms-persistent"
SECOND_MARKER = "wcs-greaterwms-second"
SECOND_RESULT = Path("/workspace/second.json")
QTY = 7


def call(method, path, *, token=None, operator=None, language="en-US", **kwargs):
    headers = dict(kwargs.pop("headers", {}))
    if token is not None:
        headers["token"] = token
    if operator is not None:
        headers["operator"] = str(operator)
    if language is not None:
        headers["language"] = language
    return session().request(
        method, urljoin(BASE, path), headers=headers, **kwargs
    )


def body(response):
    assert response.status_code == 200, (response.status_code, response.text[:2000])
    return response.json()


def admin_headers(account):
    return {"token": account["openid"], "operator": account["user_id"]}


def login():
    data = body(
        call(
            "POST",
            "/login/",
            json={"name": USERNAME, "password": PASSWORD},
        )
    )
    assert data["code"] == "200", data
    return data["data"]


def zero_seed():
    checks = {
        "auth_user": database("SELECT count(*) FROM auth_user")[0][0],
        "user_profile": database("SELECT count(*) FROM user_profile")[0][0],
        "staff": database("SELECT count(*) FROM staff")[0][0],
        "company": database("SELECT count(*) FROM company")[0][0],
        "warehouse": database("SELECT count(*) FROM warehouse")[0][0],
        "supplier": database("SELECT count(*) FROM supplier")[0][0],
        "stafftype": database(
            "SELECT count(*) FROM stafftype WHERE openid='init_data'"
        )[0][0],
        "binproperty": database(
            "SELECT count(*) FROM binproperty WHERE openid='init_data'"
        )[0][0],
    }
    assert checks == {
        "auth_user": 0,
        "user_profile": 0,
        "staff": 0,
        "company": 0,
        "warehouse": 0,
        "supplier": 0,
        "stafftype": 7,
        "binproperty": 4,
    }, checks
    print("[零 seed] 无账号/租户/业务数据；stafftype=7、binproperty=4。", flush=True)
    return checks


def network():
    for host in ("website.test", "mail.test", "serena.test", "database"):
        assert socket.gethostbyname(host)
    assert database("SELECT current_database(),current_user") == [
        ("website", "website")
    ]
    client = session()
    page = client.get(BASE + "/")
    assert page.status_code == 200, page.status_code
    assert not page.headers.get("Strict-Transport-Security")
    assert "q-app" in page.text or "<div id" in page.text
    baseurl = client.get(BASE + "/statics/baseurl.txt")
    assert baseurl.status_code == 200
    assert baseurl.content == b"http://website.test", baseurl.content
    assert len(baseurl.content) == 19
    save(
        "network",
        {
            "dns": ["website.test", "mail.test", "serena.test", "database"],
            "postgresql": "website/website",
            "http_entry": 200,
            "http_without_hsts": True,
            "baseurl_bytes": baseurl.content.decode(),
            "baseurl_size": len(baseurl.content),
        },
    )


def register():
    data = body(
        call(
            "POST",
            "/register/",
            json={"name": USERNAME, "password1": PASSWORD, "password2": PASSWORD},
        )
    )
    assert data["code"] == "200", data
    account = data["data"]
    assert account["openid"] and isinstance(account["user_id"], int)
    return account


def list_rows(path, token, operator):
    separator = "&" if "?" in path else "?"
    data = body(
        call(
            "GET",
            path + separator + "max_page=1000",
            token=token,
            operator=operator,
        )
    )
    assert isinstance(data, dict) and "results" in data, data
    return data


def create_supplier(name, token, operator):
    payload = {
        "supplier_name": name,
        "supplier_city": "shanghai",
        "supplier_address": "WCS adaptation address",
        "supplier_contact": "13000000000",
        "supplier_manager": "WCS Manager",
        "supplier_level": 1,
        "creater": "Admin",
    }
    data = body(call("POST", "/supplier/", json=payload, token=token, operator=operator))
    assert data.get("supplier_name") == name, data
    return data


def excluded_surfaces():
    surfaces = {}
    for path in (
        "/favicon.ico",
        "/css/app.45730797.css",
        "/js/app.38933fe1.js",
        "/statics/baseurl.txt",
        "/media/upload_example/supplier_en.xlsx",
        "/robots.txt",
        "/myip/",
        "/static/admin/css/base.css",
    ):
        surfaces[path] = call("GET", path).status_code
    for path in (
        "/favicon.ico",
        "/css/app.45730797.css",
        "/js/app.38933fe1.js",
        "/statics/baseurl.txt",
        "/media/upload_example/supplier_en.xlsx",
    ):
        assert surfaces[path] == 200, (path, surfaces[path])
    return surfaces


def error_semantics(account):
    headers = admin_headers(account)
    missing = body(call("GET", "/supplier/"))
    assert missing.get("status_code") in (401, 403, 500), missing
    assert "token" in json.dumps(missing).lower(), missing
    absent = body(call("GET", "/supplier/999999/", **headers))
    assert absent.get("status_code") == 404, absent
    method = body(call("PUT", "/supplier/", json={}, **headers))
    assert method.get("status_code") == 405, method
    invalid = body(
        call("POST", "/supplier/", json={"supplier_name": "missing"}, **headers)
    )
    assert invalid.get("status_code") == 400, invalid
    admin = call("GET", "/admin/")
    assert admin.status_code == 200, admin.status_code
    assert "/admin/login/" in str(admin.url), admin.url
    assert 'id="id_username"' in admin.text and 'id="id_password"' in admin.text, (
        admin.text[:1000]
    )
    admin_accounts = database(
        "SELECT count(*) FROM auth_user WHERE is_staff OR is_superuser"
    )[0][0]
    assert admin_accounts == 0, admin_accounts
    schema = call("GET", "/api/")
    docs = call("GET", "/api/docs/")
    assert schema.status_code == 200 and docs.status_code == 200
    return {
        "missing_token": missing.get("status_code"),
        "not_found": absent.get("status_code"),
        "method_not_allowed": method.get("status_code"),
        "validation_error": invalid.get("status_code"),
        "admin_registered_but_unusable": True,
        "admin_staff_accounts": admin_accounts,
        "api_schema": schema.status_code,
        "api_docs": docs.status_code,
    }


def staff_lock(account):
    headers = admin_headers(account)
    name = "wcs-lock-probe"
    created = body(
        call(
            "POST",
            "/staff/",
            json={"staff_name": name, "staff_type": "Manager", "check_code": 4321},
            **headers,
        )
    )
    staff_id = created["id"]
    for _ in range(3):
        wrong = body(
            call(
                "GET",
                "/staff/?staff_name={}&check_code=1111".format(name),
                **headers,
            )
        )
        assert "incorrect" in json.dumps(wrong).lower(), wrong
    locked = body(
        call(
            "GET",
            "/staff/?staff_name={}&check_code=4321".format(name),
            **headers,
        )
    )
    assert "locked" in json.dumps(locked).lower(), locked
    assert database("SELECT is_lock FROM staff WHERE id=%s", (staff_id,)) == [(True,)]
    unlocked = body(
        call("PATCH", "/staff/{}/".format(staff_id), json={"is_lock": False}, **headers)
    )
    assert unlocked.get("is_lock") is False, unlocked
    accepted = body(
        call(
            "GET",
            "/staff/?staff_name={}&check_code=4321".format(name),
            **headers,
        )
    )
    assert accepted.get("count", 0) >= 1, accepted
    return {"lock_after_fourth_attempt": True, "admin_unlock": True}


def asn_and_dn_flow(account):
    headers = admin_headers(account)
    supplier = "Supplier Name-1"
    customer = "Customer Name-1"
    goods = "A00001"
    bin_name = "A010101"

    asn = body(call("POST", "/asn/list/", json={"creater": "Admin"}, **headers))
    asn_code = asn["asn_code"]
    asn_id = asn["id"]
    detail = body(
        call(
            "POST",
            "/asn/detail/",
            json={
                "asn_code": asn_code,
                "supplier": supplier,
                "goods_code": [goods],
                "goods_qty": [QTY],
            },
            **headers,
        )
    )
    assert detail.get("detail") == "success", detail
    for stage in ("preload", "presort"):
        body(call("POST", "/asn/{}/{}/".format(stage, asn_id), json={}, **headers))
    sorted_result = body(
        call(
            "POST",
            "/asn/sorted/{}/".format(asn_id),
            json={
                "asn_code": asn_code,
                "supplier": supplier,
                "goodsData": [{"goods_code": goods, "goods_actual_qty": QTY}],
            },
            **headers,
        )
    )
    assert sorted_result.get("detail") == "success", sorted_result
    details = list_rows(
        "/asn/detail/?asn_code={}".format(asn_code), account["openid"], account["user_id"]
    )["results"]
    detail_id = next(row["id"] for row in details if row["goods_code"] == goods)
    moved = body(
        call(
            "POST",
            "/asn/movetobin/{}/".format(detail_id),
            json={
                "asn_code": asn_code,
                "goods_code": goods,
                "bin_name": bin_name,
                "qty": QTY,
            },
            **headers,
        )
    )
    assert moved.get("detail") == "success", moved
    stock = list_rows(
        "/stock/list/?goods_code={}".format(goods),
        account["openid"],
        account["user_id"],
    )["results"]
    assert stock and stock[0]["onhand_stock"] == QTY, stock
    assert stock[0]["can_order_stock"] == QTY, stock

    dn = body(call("POST", "/dn/list/", json={"creater": "Admin"}, **headers))
    dn_code = dn["dn_code"]
    dn_id = dn["id"]
    dn_detail = body(
        call(
            "POST",
            "/dn/detail/",
            json={
                "dn_code": dn_code,
                "customer": customer,
                "goods_code": [goods],
                "goods_qty": [QTY],
            },
            **headers,
        )
    )
    assert dn_detail.get("detail") == "success", dn_detail
    new_order = body(call("POST", "/dn/neworder/{}/".format(dn_id), json={}, **headers))
    assert new_order.get("dn_status") == 2, new_order
    released = body(call("POST", "/dn/orderrelease/", json={}, **headers))
    assert released.get("detail") == "success", released
    picking = body(call("GET", "/dn/pickinglist/{}/".format(dn_id), **headers))
    assert picking, "orderrelease produced no picking list"
    picked = body(
        call(
            "POST",
            "/dn/picked/{}/".format(dn_id),
            json={
                "dn_code": dn_code,
                "customer": customer,
                "goodsData": [
                    {
                        "goods_code": row["goods_code"],
                        "t_code": row["t_code"],
                        "pick_qty": row["pick_qty"],
                    }
                    for row in picking
                ],
            },
            **headers,
        )
    )
    assert picked.get("Detail") == "success", picked
    dispatched = body(
        call(
            "POST",
            "/dn/dispatch/{}/".format(dn_id),
            json={"dn_code": dn_code, "driver": "Driver Name-1"},
            **headers,
        )
    )
    assert dispatched.get("detail") == "success", dispatched
    pod = body(
        call(
            "POST",
            "/dn/pod/{}/".format(dn_id),
            json={
                "dn_code": dn_code,
                "customer": customer,
                "goodsData": [
                    {
                        "goods_code": goods,
                        "intransit_qty": row["pick_qty"],
                        "delivery_damage_qty": 0,
                    }
                    for row in picking
                ],
            },
            **headers,
        )
    )
    assert pod.get("detail") == "success", pod
    status = database(
        "SELECT dn_status FROM dnlist WHERE openid=%s AND dn_code=%s",
        (account["openid"], dn_code),
    )
    assert status == [(6,)], status
    detail_status = database(
        "SELECT dn_status FROM dndetail WHERE openid=%s AND dn_code=%s",
        (account["openid"], dn_code),
    )
    assert detail_status and all(row[0] == 6 for row in detail_status), detail_status
    return {
        "asn_code": asn_code,
        "asn_status": database(
            "SELECT asn_status FROM asnlist WHERE openid=%s AND asn_code=%s",
            (account["openid"], asn_code),
        )[0][0],
        "dn_code": dn_code,
        "dn_status": 6,
        "picked_rows": len(picking),
        "onhand_after_movetobin": QTY,
    }


def business():
    zero_seed()
    account = register()
    headers = admin_headers(account)
    duplicate = body(
        call(
            "POST",
            "/register/",
            json={"name": USERNAME, "password1": PASSWORD, "password2": PASSWORD},
        )
    )
    assert duplicate["code"] == "1022", duplicate
    wrong = body(call("POST", "/login/", json={"name": USERNAME, "password": "wrong"}))
    assert wrong["code"] == "1011", wrong
    logged_in = login()
    assert logged_in["openid"] == account["openid"], logged_in
    assert logged_in["user_id"] == account["user_id"], logged_in

    counts = {
        "auth_user": database("SELECT count(*) FROM auth_user")[0][0],
        "user_profile": database("SELECT count(*) FROM user_profile")[0][0],
        "staff": database("SELECT count(*) FROM staff")[0][0],
        "admin": database("SELECT count(*) FROM staff WHERE staff_type='Admin'")[0][0],
        "company": database("SELECT count(*) FROM company")[0][0],
        "warehouse": database("SELECT count(*) FROM warehouse")[0][0],
        "supplier": database("SELECT count(*) FROM supplier")[0][0],
        "customer": database("SELECT count(*) FROM customer")[0][0],
        "driver": database("SELECT count(*) FROM driver")[0][0],
        "capital": database("SELECT count(*) FROM capital")[0][0],
        "goods": database("SELECT count(*) FROM goods")[0][0],
        "binset": database("SELECT count(*) FROM binset")[0][0],
        "binsize": database("SELECT count(*) FROM binsize")[0][0],
        "freight": database("SELECT count(*) FROM transportationfee")[0][0],
    }
    assert counts == {
        "auth_user": 1,
        "user_profile": 1,
        "staff": 80,
        "admin": 1,
        "company": 1,
        "warehouse": 1,
        "supplier": 41,
        "customer": 41,
        "driver": 41,
        "capital": 41,
        "goods": 41,
        "binset": 12,
        "binsize": 4,
        "freight": 144,
    }, counts

    for path, expected in (
        ("/supplier/", 41),
        ("/goods/", 41),
        ("/customer/", 41),
        ("/driver/", 41),
        ("/warehouse/", 1),
        ("/staff/", 80),
        ("/binproperty/", 4),
        ("/staff/type/", 7),
    ):
        rows = list_rows(path, account["openid"], account["user_id"])
        assert rows["count"] == expected, (path, rows["count"])
    create_supplier(MARKER, account["openid"], account["user_id"])
    filtered = list_rows(
        "/supplier/?supplier_name={}".format(MARKER),
        account["openid"],
        account["user_id"],
    )
    assert filtered["count"] == 1, filtered

    csv = call("GET", "/supplier/file/", token=account["openid"], operator=account["user_id"])
    assert csv.status_code == 200
    assert "text/csv" in csv.headers.get("content-type", "")
    first_line = csv.text.splitlines()[0]
    assert "Supplier Name" in first_line and "Supplier City" in first_line, first_line
    assert MARKER in csv.text, "created supplier missing from CSV export"

    errors = error_semantics(account)
    surfaces = excluded_surfaces()
    lock = staff_lock(account)
    flow = asn_and_dn_flow(account)
    multiple = body(call("GET", "/warehouse/multiple/"))
    assert multiple["count"] >= 1, multiple

    account.update(
        username=USERNAME,
        password=PASSWORD,
        marker=MARKER,
        counts=counts,
    )
    save("account", account)
    save(
        "business",
        {
            "zero_seed": True,
            "native_registration": True,
            "duplicate_registration_code": duplicate["code"],
            "wrong_password_code": wrong["code"],
            "login_token_semantics": True,
            "seeded_counts": counts,
            "list_counts": True,
            "marker_supplier_created_and_read": True,
            "csv_export": True,
            "error_semantics": errors,
            "asset_and_diagnostic_surfaces": surfaces,
            "staff_check_code_lockout": lock,
            "asn_inbound_to_stock": flow,
            "dn_outbound_to_pod": flow,
            "warehouse_multiple_anonymous_cross_tenant": multiple["count"],
        },
    )


def persistent():
    account = json.loads(Path("/workspace/results/account.json").read_text())
    logged_in = login()
    assert logged_in["openid"] == account["openid"], logged_in
    rows = list_rows(
        "/supplier/?supplier_name={}".format(MARKER),
        logged_in["openid"],
        logged_in["user_id"],
    )
    assert rows["count"] == 1, rows
    assert database("SELECT count(*) FROM auth_user")[0][0] >= 1
    assert database(
        "SELECT count(*) FROM user_profile WHERE openid=%s", (account["openid"],)
    ) == [(1,)]
    save(
        "persistent",
        {
            "account_and_token_preserved": True,
            "marker_preserved": True,
            "database_volume_preserved": True,
        },
    )


def fresh():
    zero_seed()
    assert database("SELECT count(*) FROM supplier WHERE supplier_name=%s", (MARKER,)) == [
        (0,)
    ]
    assert database(
        "SELECT count(*) FROM supplier WHERE supplier_name=%s", (SECOND_MARKER,)
    ) == [(0,)]
    save(
        "fresh",
        {
            "zero_users_and_business_marker_gone": True,
            "native_reference_data_restored": True,
        },
    )


def register_second():
    zero_seed()
    account = register()
    headers = admin_headers(account)
    create_supplier(SECOND_MARKER, account["openid"], account["user_id"])
    created = {
        "openid": account["openid"],
        "user_id": account["user_id"],
        "username": USERNAME,
        "marker": SECOND_MARKER,
    }
    save("created-second", created)
    save(
        "second-instance",
        {
            "same_username": USERNAME,
            "zero_seed_before_registration": True,
            "marker": SECOND_MARKER,
            "openid": account["openid"],
        },
    )


def isolated():
    peer = json.loads(SECOND_RESULT.read_text())
    account = json.loads(Path("/workspace/results/account.json").read_text())
    logged_in = login()
    assert logged_in["openid"] == account["openid"], logged_in
    assert logged_in["openid"] != peer["openid"], (logged_in["openid"], peer["openid"])
    first = list_rows(
        "/supplier/?supplier_name={}".format(MARKER),
        logged_in["openid"],
        logged_in["user_id"],
    )
    assert first["count"] == 1, first
    second = list_rows(
        "/supplier/?supplier_name={}".format(peer["marker"]),
        logged_in["openid"],
        logged_in["user_id"],
    )
    assert second["count"] == 0, second
    assert database(
        "SELECT count(*) FROM supplier WHERE openid=%s", (peer["openid"],)
    ) == [(0,)]
    assert database(
        "SELECT count(*) FROM user_profile WHERE openid=%s", (peer["openid"],)
    ) == [(0,)]
    assert database(
        "SELECT count(*) FROM user_profile WHERE openid=%s", (account["openid"],)
    ) == [(1,)]
    save(
        "isolated",
        {
            "same_domain": "website.test",
            "same_username": USERNAME,
            "different_openid": True,
            "first_marker_visible_only_in_first": True,
            "second_openid_absent_from_first_database": True,
        },
    )


async def serena():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    symbols = [
        ("utils/auth.py", "Authtication"),
        ("templates/src/boot/axios_request.js", "getBaseUrl"),
    ]
    async with streamablehttp_client("http://serena.test:9121/mcp") as (read, write, _):
        async with ClientSession(read, write) as client:
            await client.initialize()
            tools = {tool.name for tool in (await client.list_tools()).tools}
            assert not tools & {
                "search_for_pattern",
                "list_memories",
                "read_memory",
            }, tools
            results = {}
            for relative_path, symbol in symbols:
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
                    source = Path("/source") / entry["relative_path"]
                    assert source.is_file(), (entry, source)
                    assert entry["body"].strip() in source.read_text(), (
                        entry["relative_path"],
                        symbol,
                    )
                results[symbol] = {
                    "relative_path": relative_path,
                    "matches": len(entries),
                }
            assert set(results) == {"Authtication", "getBaseUrl"}, results
            save(
                "serena",
                {
                    "languages": ["python", "javascript"],
                    "symbols": results,
                    "bodies_match_ground_source": True,
                    "disabled_tools_absent": True,
                },
            )


async def websocket():
    """Real native ASGI WebSocket message delivery, not just a handshake."""
    import websockets
    from urllib.parse import urlencode

    account = json.loads(Path("/workspace/results/account.json").read_text())
    openid = account["openid"]
    sender = account["username"]
    receiver = "wcs-lock-probe"
    marker = "wcs-websocket-delivery-" + openid[:8]
    receiver_url = "ws://website.test/?" + urlencode({"openid": openid, "sender": receiver})
    sender_url = "ws://website.test/?" + urlencode(
        {"openid": openid, "sender": sender, "receiver": receiver}
    )
    async with websockets.connect(receiver_url, open_timeout=30) as receiver_socket:
        async with websockets.connect(sender_url, open_timeout=30) as sender_socket:
            await sender_socket.send(marker)
            received = await asyncio.wait_for(receiver_socket.recv(), timeout=30)
    assert marker in received, received
    assert sender in received, received
    assert receiver in received, received
    save(
        "websocket",
        {
            "sender": sender,
            "receiver": receiver,
            "delivered": True,
            "detail_contains_marker": True,
            "received": received[:600],
        },
    )


MODES = {
    "network": network,
    "business": business,
    "persistent": persistent,
    "fresh": fresh,
    "register_second": register_second,
    "isolated": isolated,
}


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "serena":
        asyncio.run(serena())
    elif mode == "websocket":
        asyncio.run(websocket())
    else:
        MODES[mode]()
