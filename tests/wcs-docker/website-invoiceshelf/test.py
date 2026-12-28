"""Build missing images and exercise a real InvoiceShelf experiment."""

from __future__ import annotations

import fnmatch
import json
import re
import sys
from pathlib import Path

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
sys.path.insert(0, str(SCENE))
sys.path.insert(0, str(SCENE.parents[1]))
from support import (  # noqa: E402
    BUILD_SERVICES,
    DATABASE,
    DEPENDENCY_IMAGES,
    EXPERIMENT,
    EXPORT_AUDIT_FILES,
    EXPORT_FILES,
    EXPORT_SELECTOR,
    OUTPUT,
    WORK,
    cli,
    execute,
    exp,
    isolation,
    logs,
    recreate,
    resource_settings,
    setup,
)
from source_support import verify_source  # noqa: E402

REQUIRED_ENDPOINTS = [
    ("POST", "/api/v1/auth/login"),
    ("GET", "/api/v1/bootstrap"),
    ("POST", "/api/v1/customers"),
    ("POST", "/api/v1/items"),
    ("POST", "/api/v1/estimates"),
    ("POST", "/api/v1/estimates/{estimate}/convert-to-invoice"),
    ("POST", "/api/v1/invoices"),
    ("POST", "/api/v1/invoices/{invoice}/send"),
    ("POST", "/api/v1/payments"),
    ("POST", "/api/v1/expenses"),
    ("GET", "/api/v1/{company:slug}/customer/bootstrap"),
    ("GET", "/api/v1/currencies"),
    ("GET", "/api/v1/currencies/{currency}/exchange-rate"),
    # Local storage stays available on the File Disks page.
    ("GET", "/api/v1/disks"),
    ("POST", "/api/v1/disks"),
    ("GET", "/api/v1/disk/drivers"),
    ("GET", "/api/v1/disk/purposes"),
    ("PUT", "/api/v1/disk/purposes"),
    # Local backups and the manual exchange-rate backfill stay available.
    ("GET", "/api/v1/backups"),
    ("POST", "/api/v1/backups"),
    ("GET", "/api/v1/download-backup"),
    ("POST", "/api/v1/currencies/bulk-update-exchange-rate"),
]
EXPECTED_RAW_ROUTES = 326
EXPECTED_FILTERED_ENTRIES = 244
EXPECTED_FILTERED_METHODS = 396
EXPECTED_RULES = 40
EXPECTED_TABLES = 57


def apply_rules(entries, rules):
    filtered = []
    for entry in entries:
        methods = list(entry["methods"])
        for rule in rules:
            if not fnmatch.fnmatchcase(entry["path"], rule["path"]):
                continue
            removed = {method.upper() for method in rule.get("methods", methods)}
            methods = [method for method in methods if method not in removed]
        if methods:
            row = dict(entry)
            row["methods"] = methods
            filtered.append(row)
    return filtered


def pairs(entries):
    return {
        (entry["path"], method) for entry in entries for method in entry["methods"]
    }


def verify_export(destination):
    from collections import Counter

    destination = Path(destination)
    names = {path.name for path in destination.iterdir() if path.is_file()}
    assert set(EXPORT_FILES) <= names, (set(EXPORT_FILES) - names)
    assert set(EXPORT_AUDIT_FILES) <= names, (set(EXPORT_AUDIT_FILES) - names)
    for name in (
        "initial_rsg.json",
        "initial_variables.json",
        "provided_resource_values.json",
    ):
        assert (destination / name).read_bytes() == (
            REPO / "docker/websites/invoiceshelf/input" / name
        ).read_bytes(), name

    raw_document = json.loads((destination / "endpoints.raw.json").read_text())
    filtered_document = json.loads((destination / "endpoints.json").read_text())
    schema = json.loads((destination / "schema.json").read_text())
    crosscheck = json.loads((destination / "routes.crosscheck.json").read_text())
    native = json.loads((destination / "routes.native.json").read_text())
    rules = json.loads(
        (REPO / "docker/websites/invoiceshelf/scripts/endpoint-exclusions.json").read_text()
    )
    raw = raw_document["endpoints"]
    filtered = filtered_document["endpoints"]

    for document, label in (
        (raw_document, "endpoints.raw.json"),
        (filtered_document, "endpoints.json"),
        (crosscheck, "routes.crosscheck.json"),
    ):
        assert document["version"] == 1 and document["website"] == "invoiceshelf", label
        assert document["endpoints"], label
    assert len(raw) == EXPECTED_RAW_ROUTES, len(raw)
    assert len(filtered) == EXPECTED_FILTERED_ENTRIES, len(filtered)
    assert len(rules) == EXPECTED_RULES, len(rules)

    native_pairs = [
        (
            "/" + route["uri"].lstrip("/"),
            tuple(sorted({verb.strip().upper() for verb in route["method"].split("|")})),
        )
        for route in native
    ]
    raw_pairs = [
        (entry["path"], tuple(sorted(set(entry["methods"])))) for entry in raw
    ]
    assert Counter(raw_pairs) == Counter(native_pairs), (
        "endpoints.raw.json is not route:list --json"
    )
    for entry in raw:
        assert entry["path"].startswith("/") and entry["methods"]
        assert entry.get("native_route", {}).get("uri") is not None
        assert entry.get("native_route", {}).get("method") is not None
    assert Counter(
        (entry["path"], tuple(sorted(set(entry["methods"]))), entry.get("name") or "")
        for entry in crosscheck["endpoints"]
    ) == Counter(
        (entry["path"], tuple(sorted(set(entry["methods"]))), entry.get("name") or "")
        for entry in raw
    ), "Route::getRoutes() disagrees with route:list"

    simulated = apply_rules(raw, rules)
    assert Counter(
        (entry["path"], tuple(entry["methods"])) for entry in simulated
    ) == Counter(
        (entry["path"], tuple(entry["methods"])) for entry in filtered
    ), "endpoints.json is not the shared filter applied to raw routes"
    assert len(pairs(filtered)) == EXPECTED_FILTERED_METHODS, len(pairs(filtered))

    for index, rule in enumerate(rules):
        matched = 0
        removed = 0
        for entry in raw:
            if not fnmatch.fnmatchcase(entry["path"], rule["path"]):
                continue
            matched += 1
            # Mirror apply_rules(): a rule without "methods" removes every
            # method on the matched path.
            keep = set(entry["methods"]) - {
                method.upper()
                for method in rule.get("methods", entry["methods"])
            }
            removed += len(entry["methods"]) - len(keep)
            for method in keep:
                assert (
                    entry["path"],
                    method,
                ) in pairs(filtered), (index, rule["path"], method)
        assert matched > 0, f"rule {index} {rule['path']} matched no route"
        assert removed > 0, f"rule {index} {rule['path']} removed no method"

    assert pairs(filtered) >= {
        (path, method) for method, path in REQUIRED_ENDPOINTS
    }, {(path, method) for method, path in REQUIRED_ENDPOINTS} - pairs(filtered)

    tables = {table["name"]: table for table in schema["tables"]}
    assert schema["version"] == 1 and schema["website"] == "invoiceshelf"
    assert schema["database"] == {"engine": "postgresql", "name": "website"}
    assert len(tables) == EXPECTED_TABLES, len(tables)
    assert {
        "users",
        "companies",
        "user_company",
        "company_settings",
        "roles",
        "customers",
        "items",
        "invoices",
        "invoice_items",
        "estimates",
        "estimate_items",
        "payments",
        "payment_allocations",
        "expenses",
        "currencies",
        "countries",
        "recurring_invoices",
    } <= set(tables)
    assert any(
        index.get("unique") and "email" in (index.get("columns") or [])
        for index in tables["users"].get("indexes", [])
    )
    assert any(
        index.get("unique")
        and set(index.get("columns") or []) == {"payment_id", "invoice_id"}
        for index in tables["payment_allocations"].get("indexes", [])
    )
    assert (
        "customer_id",
        "customers",
    ) in {
        (column, key.get("references_table"))
        for key in tables["invoices"].get("foreign_keys", [])
        for column in key.get("columns", [])
    }

    report = json.loads(
        (destination / "diagnostics/endpoint-filter-report.json").read_text()
    )
    assert len(report["rules"]) == len(rules)
    for index, row in enumerate(report["rules"]):
        # The report carries the rule path, not an ordinal.
        assert row["path"] == rules[index]["path"], (index, row["path"])
        assert row["matched_routes"] > 0 and row["removed_methods"] > 0, row
    assert (destination / "diagnostics/openapi-legacy.json").is_file()
    legacy = json.loads((destination / "diagnostics/openapi-legacy.json").read_text())
    assert legacy["status"] == "stale" and "alpha.9" in legacy["note"], legacy

    print(
        f"[通过] {len(raw)} 条原生路由 → {len(filtered)} 条/"
        f"{len(pairs(filtered))} 个 path+method，{len(rules)} 条排除规则全部命中，"
        f"{len(tables)} 张表，三份初始 JSON 逐字节一致。",
        flush=True,
    )
    return {
        "raw": len(raw),
        "filtered": len(filtered),
        "methods": len(pairs(filtered)),
        "rules": len(rules),
        "tables": len(tables),
    }


def export_hashes(label):
    names = " ".join(EXPORT_FILES + EXPORT_AUDIT_FILES)
    data = execute(
        EXPORT_SELECTOR,
        ["sh", "-c", f"cd /exports && sha256sum {names}"],
        label,
    )
    result = {}
    for line in Path(data["stdout"]).read_text().splitlines():
        if line.strip():
            digest, name = line.split()
            result[name] = digest
    return result


def app_key_hash(label):
    data = execute(
        EXPORT_SELECTOR,
        ["sh", "-c", "sha256sum /var/www/html/storage/app/.app_key"],
        label,
    )
    return Path(data["stdout"]).read_text().split()[0]


def copy_out(destination, label):
    destination.mkdir(parents=True, exist_ok=True)
    exp(
        [
            "copy",
            "out",
            str(EXPERIMENT),
            EXPORT_SELECTOR,
            "/exports/.",
            str(destination),
        ],
        label,
    )
    return destination


def main():
    pool, ports, prefix = resource_settings()
    print(
        "[测试] InvoiceShelf 源码构建、初始管理员/公司、原生会话登录、多公司隔离、"
        "成员邀请与角色、客户/商品/报价→发票/付款、费用收据、报表与发票 PDF、"
        "客户门户与撤销、Mailu 邮件闭环、s6 调度器循环发票、导出与失败保护、"
        "stop/up 持久化、website down -v 复位、第二实例隔离、Serena 双语言与被排除功能 UI。",
        flush=True,
    )
    print(
        f"[声明] 构建服务={[service for _, service in BUILD_SERVICES]}；"
        f"依赖镜像={DEPENDENCY_IMAGES}；导出 selector={EXPORT_SELECTOR}；"
        f"数据库={DATABASE}；资源池={pool}，宿主端口={ports}，子网前缀=/{prefix}；"
        "业务能力=非零 seed（super admin + Northwind Supply）、多公司、邀请/直接建号、"
        "报价转发票、手工付款、费用收据、报表/发票 PDF、客户门户、循环发票调度、邮件。",
        flush=True,
    )
    setup()
    try:
        for source in (
            REPO / "tests/website_checks.py",
            SCENE / "inputs/check.py",
        ):
            exp(
                [
                    "copy",
                    "in",
                    str(EXPERIMENT),
                    "ground/ground",
                    str(source),
                    "/workspace/" + source.name,
                ],
                "copy-" + source.stem,
            )
        exp(
            [
                "copy",
                "in",
                str(EXPERIMENT),
                "ground/ground",
                str(REPO / "docker/websites/invoiceshelf/serena/probe.json"),
                "/workspace/probe.json",
            ],
            "copy-probe",
        )

        state = exp(["status", str(EXPERIMENT)], "resident-status")
        website = next(p for p in state["projects"] if p["group"] == "website")
        assert {service["service"] for service in website["services"]} == {
            "target",
            "database",
        }
        analysis = next(p for p in state["projects"] if p["group"] == "analysis")
        assert {service["service"] for service in analysis["services"]} == {"serena"}
        assert all(
            service["state"] == "running"
            for project in state["projects"]
            for service in project["services"]
        )
        runtime = execute(
            EXPORT_SELECTOR,
            [
                "sh",
                "-c",
                "id -un; "
                "test -w /var/www/html/storage/app && echo storage-writable; "
                "test -w /exports && echo exports-writable; "
                "ps -o user,args | grep '[s]chedule:work'",
            ],
            "runtime-user",
        )
        runtime_text = Path(runtime["stdout"]).read_text()
        assert "www-data" in runtime_text, runtime_text
        assert "storage-writable" in runtime_text and "exports-writable" in runtime_text
        assert re.search(r"^www-data\s+.*schedule:work", runtime_text, re.MULTILINE), (
            runtime_text
        )

        verify_source(SCENE, EXPERIMENT, execute, exp, "analysis/serena")
        execute("ground/ground", ["python3", "/workspace/check.py", "network"], "network")
        execute("ground/ground", ["python3", "/workspace/check.py", "business"], "business")
        execute("ground/ground", ["python3", "/workspace/check.py", "browser"], "ui-scope")
        execute("ground/ground", ["python3", "/workspace/check.py", "serena"], "serena")

        # Export bundle, second source agreement, exclusion replay and the
        # failure-protection contract.
        execute(EXPORT_SELECTOR, ["sh", "/opt/wcs/export.sh"], "export-metadata")
        baseline = copy_out(WORK / "exports", "copy-metadata")
        summary = verify_export(baseline)

        before = export_hashes("export-hashes-before-failure")
        assert set(before) == set(EXPORT_FILES) | set(EXPORT_AUDIT_FILES)
        failed = execute(
            EXPORT_SELECTOR,
            ["sh", "-c", "WCS_EXPORT_FAIL_AFTER_ROUTES=1 sh /opt/wcs/export.sh"],
            "export-failure",
            1,
        )
        assert failed.get("process_exit_code") == 1
        failure_stderr = (
            Path(failed["stderr"]).read_text() if failed.get("stderr") else ""
        )
        assert "injected failure after route generation" in failure_stderr, failure_stderr[-3000:]
        assert export_hashes("export-hashes-after-failure") == before
        # The active bundle itself is a `batch.*` directory that `current`
        # points at, so "no batch" is wrong: exactly one must remain -- the
        # validated bundle from before the injected failure -- and the failed
        # run's own staging directory must be gone.
        execute(
            EXPORT_SELECTOR,
            [
                "sh",
                "-c",
                "set -e; "
                "active=$(readlink -f /var/lib/wcs-exports/current); "
                "batches=$(find /var/lib/wcs-exports -maxdepth 1 -type d -name 'batch.*'); "
                "test \"$(printf '%s\\n' \"$batches\" | grep -c .)\" -eq 1; "
                "test \"$active\" = \"$batches\"; "
                "test -d \"$active\"",
            ],
            "export-staging-clean",
        )
        print(
            "[通过] 注入导出中途失败后旧包各文件哈希不变，仅保留此前已验证的批次，"
            "失败批次已清理。",
            flush=True,
        )
        execute(EXPORT_SELECTOR, ["sh", "/opt/wcs/export.sh"], "export-retry")
        retry = copy_out(WORK / "exports-retry", "copy-metadata-retry")
        retry_summary = verify_export(retry)

        def content(path):
            document = json.loads(path.read_text())
            document.pop("created", None)
            return document

        for name in ("endpoints.json", "endpoints.raw.json"):
            assert content(baseline / name) == content(retry / name), name
        assert content(baseline / "schema.json") == content(retry / "schema.json")
        for name in (
            "initial_rsg.json",
            "initial_variables.json",
            "provided_resource_values.json",
        ):
            assert (baseline / name).read_bytes() == (retry / name).read_bytes(), name
        assert summary == retry_summary
        print("[通过] 重试导出后完整包来自同一内容批次。", flush=True)

        exp(
            [
                "copy",
                "in",
                str(EXPERIMENT),
                "ground/ground",
                str(retry / "schema.json"),
                "/workspace/schema.json",
            ],
            "copy-schema",
        )
        execute("ground/ground", ["python3", "/workspace/check.py", "schema"], "schema-live")

        isolation()

        key_before = app_key_hash("app-key-before-restart")
        exp(["stop", str(EXPERIMENT)], "stop")
        exp(["up", str(EXPERIMENT)], "resume")
        execute("ground/ground", ["python3", "/workspace/check.py", "persistent"], "persistent")
        key_after = app_key_hash("app-key-after-restart")
        assert key_before == key_after, "APP_KEY changed across stop/up"

        execute(
            EXPORT_SELECTOR,
            [
                "sh",
                "-c",
                "touch /var/www/html/storage/app/wcs-reset-marker",
            ],
            "storage-marker",
        )
        execute(
            "analysis/serena",
            [
                "/opt/serena/bin/python",
                "-c",
                "from pathlib import Path; "
                "Path('/var/lib/wcs/serena/wcs-reset-marker').write_text('retained'); "
                "print('serena state marker written')",
            ],
            "serena-marker",
        )
        recreate()
        execute("ground/ground", ["python3", "/workspace/check.py", "fresh"], "fresh")
        execute(
            "analysis/serena",
            [
                "/opt/serena/bin/python",
                "-c",
                "from pathlib import Path; "
                "assert Path('/var/lib/wcs/serena/wcs-reset-marker').read_text() "
                "== 'retained'; print('Serena state retained through website reset')",
            ],
            "serena-marker-retained",
        )
        key_recreated = app_key_hash("app-key-after-recreate")
        assert key_recreated != key_before, "down -v did not regenerate APP_KEY"
        execute(
            EXPORT_SELECTOR,
            [
                "sh",
                "-c",
                "test ! -e /var/www/html/storage/app/wcs-reset-marker "
                "&& echo 'storage volume reset'",
            ],
            "storage-marker-gone",
        )
        verify_source(
            SCENE, EXPERIMENT, execute, exp, "analysis/serena", label="recreated-source"
        )
        execute("ground/ground", ["python3", "/workspace/check.py", "serena"], "serena-after-recreate")

        evidence = WORK / "evidence"
        evidence.mkdir(exist_ok=True)
        exp(
            [
                "copy",
                "out",
                str(EXPERIMENT),
                "ground/ground",
                "/workspace/results/.",
                str(evidence),
            ],
            "copy-evidence",
        )

        rendered = json.loads((OUTPUT / "render.json").read_text())["data"]
        website_project = next(
            item["name"] for item in rendered["projects"] if item["group"] == "website"
        )
        observed = cli(
            "wcs_resource_manager", ["compose", "actual", website_project], "actual"
        )
        assert all(
            mount["type"] != "bind" or mount["read_only"]
            for container in observed["containers"]
            for mount in container["mounts"]
        ), "网站不应使用可写宿主机挂载"
        from contextlib import closing

        from wcs_resource_manager.connection import docker_connection

        # The Docker SDK client is not a context manager; close it explicitly.
        with closing(docker_connection().client()) as client:
            (target,) = client.containers.list(
                filters={
                    "label": [
                        f"com.docker.compose.project={website_project}",
                        "com.docker.compose.service=target",
                    ]
                }
            )
            assert not target.attrs["HostConfig"].get("PortBindings"), (
                "网站不得发布宿主端口"
            )
            assert not any(
                (target.attrs["NetworkSettings"].get("Ports") or {}).values()
            )

        (OUTPUT / "verification.json").write_text(
            json.dumps(
                {
                    "passed": True,
                    "url": "http://website.test",
                    "test_account": "owner@mail.test / example-website-password",
                    "customer_portal": "http://website.test/northwind-supply/customer/login",
                    "customer_account": "customer@mail.test / customer-portal-password-new",
                    "export_selector": EXPORT_SELECTOR,
                    "database": DATABASE,
                    "resource_pool": pool,
                    "host_port_range": ports,
                    "export": summary,
                },
                indent=2,
            )
        )
        print(
            "[通过] InvoiceShelf 真实功能、邮件闭环、调度器、UI 范围、导出、双实例隔离与 down -v 复位已验证。\n"
            "[入口] http://website.test\n"
            "[测试账号] owner@mail.test / example-website-password\n"
            "[客户门户] http://website.test/northwind-supply/customer/login\n"
            f"[输出] {OUTPUT}\n"
            "环境已保留；释放本场景资源见下方清理入口。",
            flush=True,
        )
    finally:
        logs()
        # Printed on both success and failure: the environment is kept until
        # reset.py releases it explicitly.
        print(
            f"[清理入口] uv run python {SCENE / 'reset.py'}",
            flush=True,
        )


if __name__ == "__main__":
    main()
