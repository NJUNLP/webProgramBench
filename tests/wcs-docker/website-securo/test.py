"""Build missing images and exercise a real Securo experiment."""

import fnmatch
import hashlib
import json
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
    EXPORT_FILES,
    EXPORT_SELECTOR,
    HOST_PORT_RANGE,
    OUTPUT,
    RESOURCE_POOL,
    WEBSITE_SERVICES,
    WORK,
    execute,
    exp,
    isolation,
    logs,
    recreate,
    setup,
)
from source_support import verify_source  # noqa: E402

HTTP_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
INITIAL_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
EXCLUDED_PAIRS = {
    ("/api/auth/oidc/login", "GET"),
    ("/api/auth/oidc/callback", "GET"),
    ("/api/auth/passkeys", "GET"),
    ("/api/connections/connect-token", "POST"),
    ("/api/connections/oauth/url", "POST"),
    ("/api/connections/oauth/callback", "POST"),
    ("/api/fx-rates/refresh", "POST"),
    ("/api/setup/create-admin", "POST"),
    ("/api/auth/forgot-password", "POST"),
    ("/api/auth/reset-password", "POST"),
}
REQUIRED_PAIRS = {
    ("/api/health", "GET"),
    ("/api/info", "GET"),
    ("/api/setup/status", "GET"),
    ("/api/auth/oidc/config", "GET"),
    ("/api/auth/login", "POST"),
    ("/api/auth/register", "POST"),
    ("/api/workspaces", "GET"),
    ("/api/workspaces/{workspace_id}/members", "POST"),
    ("/api/accounts", "POST"),
    ("/api/transactions", "POST"),
    ("/api/transactions/import/preview", "POST"),
    ("/api/transactions/import", "POST"),
    ("/api/transactions/{transaction_id}/attachments", "POST"),
    ("/api/budgets", "POST"),
    ("/api/payees", "POST"),
    ("/api/invoices", "POST"),
    ("/api/invoices/{invoice_id}/issue", "POST"),
    ("/api/invoices/{invoice_id}/pdf", "GET"),
    ("/api/invoices/{invoice_id}/attachments", "POST"),
    ("/api/invoices/{invoice_id}/share", "POST"),
    ("/api/public/invoices/{token}", "GET"),
    ("/api/public/invoices/{token}/pdf", "GET"),
    ("/api/invoice-schedules", "POST"),
    ("/api/connections/providers", "GET"),
    ("/api/fx-rates/status", "GET"),
}
CORE_TABLES = {
    "public.users",
    "public.workspaces",
    "public.workspace_members",
    "public.accounts",
    "public.transactions",
    "public.categories",
    "public.rules",
    "public.budgets",
    "public.payees",
    "public.invoices",
    "public.invoice_lines",
    "public.invoice_attachments",
    "public.transaction_attachments",
    "public.invoice_schedules",
    "public.invoice_schedule_terms",
    "public.recurring_transactions",
}


def apply_rules(entries, rules):
    expected = set()
    for entry in entries:
        methods = list(entry["methods"])
        for rule in rules:
            if not fnmatch.fnmatchcase(entry["path"], rule["path"]):
                continue
            removed = {method.upper() for method in rule.get("methods", methods)}
            methods = [method for method in methods if method.upper() not in removed]
        for method in methods:
            expected.add((entry["path"], method.upper()))
    return expected


def pairs(entries):
    return {(entry["path"], method.upper()) for entry in entries for method in entry["methods"]}


def verify_export(destination):
    destination = Path(destination)
    names = {path.name for path in destination.iterdir() if path.is_file()}
    assert names == set(EXPORT_FILES), (names - set(EXPORT_FILES), set(EXPORT_FILES) - names)
    for name in INITIAL_FILES:
        assert (destination / name).read_bytes() == (
            REPO / "docker/websites/securo/input" / name
        ).read_bytes(), name

    registry_document = json.loads((destination / "endpoints.registry.json").read_text())
    raw_document = json.loads((destination / "endpoints.raw.json").read_text())
    final_document = json.loads((destination / "endpoints.json").read_text())
    coverage = json.loads((destination / "native-coverage.json").read_text())
    openapi = json.loads((destination / "openapi.native.json").read_text())
    schema_document = json.loads((destination / "schema.json").read_text())
    crosscheck = json.loads((destination / "schema-crosscheck.json").read_text())
    rules = json.loads(
        (REPO / "docker/websites/securo/scripts/endpoint-exclusions.json").read_text()
    )

    for document in (registry_document, raw_document, final_document):
        assert document["version"] == 1
        assert document["website"] == "securo"
    assert (
        registry_document["created"]
        == raw_document["created"]
        == final_document["created"]
    ), "the exported batch mixes artifacts from different runs"

    raw = raw_document["endpoints"]
    registry = registry_document["endpoints"]
    final = final_document["endpoints"]
    raw_pairs = pairs(raw)
    registry_pairs = pairs(registry)
    final_pairs = pairs(final)
    assert len(raw_pairs) == sum(len(entry["methods"]) for entry in raw)
    assert raw_pairs == registry_pairs, "reconciled endpoints differ from the runtime registry"

    native_pairs = {
        (path, method.upper())
        for path, item in openapi["paths"].items()
        for method in item
        if method.lower() in HTTP_METHODS
    }
    assert native_pairs == registry_pairs, "OpenAPI operations differ from the runtime registry"
    assert coverage["recovered_operations"] == [], coverage["recovered_operations"]
    assert coverage["unmatched_native_operations"] == []
    assert coverage["native_operations"] == len(native_pairs)
    assert coverage["runtime_operations"] == len(registry_pairs)

    expected_pairs = apply_rules(raw, rules)
    assert final_pairs == expected_pairs, (
        "delivered endpoints differ from the documented exclusions: "
        f"missing={sorted(expected_pairs - final_pairs)} "
        f"extra={sorted(final_pairs - expected_pairs)}"
    )
    assert not (final_pairs & EXCLUDED_PAIRS), final_pairs & EXCLUDED_PAIRS
    assert REQUIRED_PAIRS <= final_pairs, sorted(REQUIRED_PAIRS - final_pairs)

    hits = {}
    for rule in rules:
        removed = 0
        for entry in raw:
            if not fnmatch.fnmatchcase(entry["path"], rule["path"]):
                continue
            allowed = {method.upper() for method in rule.get("methods", entry["methods"])}
            removed += sum(
                1 for method in entry["methods"] if method.upper() in allowed
            )
        hits[rule["path"]] = removed
        assert removed > 0, f"exclusion rule matched no operation: {rule['path']}"

    raw_by_path = {}
    for entry in raw:
        raw_by_path.setdefault(entry["path"], []).append(entry)
    for entry in final:
        assert any(
            set(entry["methods"]) <= set(original["methods"])
            and all(
                value == original.get(key)
                for key, value in entry.items()
                if key not in ("methods", "path")
            )
            for original in raw_by_path[entry["path"]]
        ), f"native metadata was not preserved for {entry['path']}"

    tables = {
        f"{table['schema']}.{table['name']}": table
        for table in schema_document["tables"]
    }
    assert schema_document["version"] == 1 and schema_document["website"] == "securo"
    assert schema_document["database"]["engine"] == "postgresql"
    assert CORE_TABLES <= set(tables), sorted(CORE_TABLES - set(tables))
    assert set(crosscheck["tables"]) == set(tables), (
        sorted(set(tables) - set(crosscheck["tables"])),
        sorted(set(crosscheck["tables"]) - set(tables)),
    )
    for name, table in tables.items():
        assert {column["name"] for column in table["columns"]} == set(
            crosscheck["tables"][name]
        ), name
        assert {index["name"] for index in table["indexes"]} == set(
            crosscheck["indexes"].get(name, [])
        ), name
        assert list(table["primary_key"]) == list(
            crosscheck["primary_keys"].get(name, [])
        ), name
    schema_foreign_keys = {
        (
            name,
            tuple(foreign_key["columns"]),
            foreign_key["references_table"],
            tuple(foreign_key["references_columns"]),
        )
        for name, table in tables.items()
        for foreign_key in table["foreign_keys"]
    }
    catalog_foreign_keys = {
        (
            foreign_key["table"],
            tuple(foreign_key["columns"]),
            foreign_key["references_table"],
            tuple(foreign_key["references_columns"]),
        )
        for foreign_key in crosscheck["foreign_keys"]
    }
    assert schema_foreign_keys == catalog_foreign_keys, (
        sorted(schema_foreign_keys - catalog_foreign_keys),
        sorted(catalog_foreign_keys - schema_foreign_keys),
    )
    for table in tables.values():
        assert table["columns"], table["name"]
        for index in table["indexes"]:
            assert index["name"] and isinstance(index["columns"], list), table["name"]

    print(
        f"[通过] {len(final_pairs)} 个 path+method、{len(tables)} 张表、"
        f"{len(rules)} 条筛除规则全部命中；OpenAPI 与运行时注册表一致。",
        flush=True,
    )
    return {
        "endpoints": len(final_pairs),
        "raw_endpoints": len(raw_pairs),
        "tables": len(tables),
        "rules": len(rules),
        "hits": hits,
    }


def verify_topology():
    state = exp(["status", str(EXPERIMENT)], "resident-status")
    website = next(project for project in state["projects"] if project["group"] == "website")
    analysis = next(project for project in state["projects"] if project["group"] == "analysis")
    assert {service["service"] for service in website["services"]} == WEBSITE_SERVICES
    assert {service["service"] for service in analysis["services"]} == {"serena"}
    assert all(
        service["state"] == "running"
        for project in state["projects"]
        for service in project["services"]
    ), "all experiment services must be running"
    project = website["name"]

    from wcs_resource_manager.connection import docker_connection

    client = docker_connection().client()
    try:
        containers = client.containers.list(
            filters={"label": f"com.docker.compose.project={project}"}
        )
        by_service = {
            container.labels["com.docker.compose.service"]: container
            for container in containers
        }
        assert set(by_service) == WEBSITE_SERVICES, set(by_service)
        assert len(
            {
                by_service[service].attrs["Image"]
                for service in ("api", "worker", "scheduler")
            }
        ) == 1, "api/worker/scheduler must share the API image"
        assert (
            by_service["target"].attrs["Image"] != by_service["api"].attrs["Image"]
        ), "target and api are separate images"
        for container in containers:
            assert not container.attrs["HostConfig"].get("PortBindings"), (
                f"{container.name} publishes host ports"
            )
            ports = container.attrs["NetworkSettings"].get("Ports") or {}
            assert not any(ports.values()), f"{container.name} publishes host ports"
            for mount in container.attrs["Mounts"]:
                assert mount["Type"] != "bind", (
                    f"{container.name} has a writable host bind: {mount}"
                )
    finally:
        client.close()
    print(
        "[通过] website 服务集合、共享 API 镜像、无宿主端口发布、无写宿主 bind。",
        flush=True,
    )


def main():
    print(
        "[测试] Securo 源码构建、种子管理员/双工作区、限流、注册与工作区邀请、"
        "账户/交易/导入/预算/客户、交易与发票附件、发票开具/PDF/公开分享、"
        "Celery 周期任务最终记录、被排除功能前端、Serena 双语言、原生导出与失败保护、"
        "stop/up 保留、website down -v 重置及双实例隔离。",
        flush=True,
    )
    print(
        f"[声明] 镜像构建服务={[service for _, service in BUILD_SERVICES]}；"
        f"依赖镜像={DEPENDENCY_IMAGES}；导出 selector={EXPORT_SELECTOR}；"
        f"数据库={DATABASE}；资源池={RESOURCE_POOL}、宿主端口 {HOST_PORT_RANGE}；"
        "业务能力包含种子管理员+Personal/Business 工作区、开放注册、工作区成员邀请与"
        "owner/editor/viewer 权限、账户/交易/CSV 导入/预算/客户、交易附件、"
        "发票（商业工作区）开具/PDF/公开分享、发票附件与周期任务；"
        "邮件不适用（源码无 SMTP/邮件客户端，不伪造投递闭环）。",
        flush=True,
    )
    setup()
    try:
        exp(
            [
                "copy",
                "in",
                str(EXPERIMENT),
                "ground/ground",
                str(SCENE / "inputs/check.py"),
                "/workspace/check.py",
            ],
            "copy-check",
        )
        exp(
            [
                "copy",
                "in",
                str(EXPERIMENT),
                "ground/ground",
                str(SCENE / "inputs/browser.py"),
                "/workspace/browser.py",
            ],
            "copy-browser",
        )
        exp(
            [
                "copy",
                "in",
                str(EXPERIMENT),
                "ground/ground",
                str(REPO / "docker/websites/securo/serena/probe.json"),
                "/workspace/probe.json",
            ],
            "copy-probe",
        )

        verify_source(SCENE, EXPERIMENT, execute, exp, "analysis/serena")
        receipt_result = execute(
            "analysis/serena", ["cat", "/opt/wcs/serena-probe.json"], "build-probe"
        )
        receipt = json.loads(Path(receipt_result["stdout"]).read_text())
        source = REPO / "docker/websites/securo/src"
        probe = json.loads(
            (REPO / "docker/websites/securo/serena/probe.json").read_text()
        )
        assert receipt["project_root"] == "/source"
        assert receipt["data_folder"] == "/var/lib/wcs/serena"
        assert receipt["symbol"] == probe["symbol"]
        assert receipt["indexed_files"] > 0
        assert any("cache" in item for item in receipt["cache_files"])
        assert receipt["source_sha256"] == hashlib.sha256(
            (source / probe["relative_path"]).read_bytes()
        ).hexdigest()
        print(
            "[通过] Serena 构建回执对应当前 /source，Python 与 TypeScript 预热均已缓存。",
            flush=True,
        )
        execute(
            "website/target",
            [
                "sh",
                "-c",
                "grep -q 'listen 80;' /etc/nginx/conf.d/default.conf "
                "&& grep -q 'client_max_body_size 12m;' /etc/nginx/conf.d/default.conf "
                "&& grep -q 'proxy_pass \\$api_upstream' /etc/nginx/conf.d/default.conf "
                "&& echo 'nginx listens on 80 with 12m body limit and /api proxy'",
            ],
            "nginx-config",
        )

        execute("ground/ground", ["python3", "/workspace/check.py", "network"], "network")
        execute(
            "website/api",
            [
                "python",
                "-c",
                "import os, redis; "
                "assert redis.Redis.from_url(os.environ['REDIS_URL']).ping(); "
                "print('redis ping ok')",
            ],
            "redis-connectivity",
        )
        execute(
            "ground/ground", ["python3", "/workspace/check.py", "business"], "business"
        )

        execute(
            "website/worker",
            [
                "celery",
                "-A",
                "app.worker",
                "call",
                "app.tasks.recurring_tasks.generate_all_recurring",
            ],
            "celery-recurring",
        )
        execute(
            "website/worker",
            [
                "celery",
                "-A",
                "app.worker",
                "call",
                "app.tasks.invoice_schedule_tasks.generate_recurring_invoices",
            ],
            "celery-invoices",
        )
        ping = execute(
            "website/worker",
            ["celery", "-A", "app.worker", "inspect", "ping", "--timeout", "10"],
            "worker-ping",
        )
        assert "pong" in Path(ping["stdout"]).read_text().lower(), "worker did not answer ping"
        schedule = execute(
            "website/scheduler",
            [
                "python",
                "-c",
                "import json; from app.worker import celery_app; "
                "print(json.dumps(sorted(entry['task'] for entry in celery_app.conf.beat_schedule.values())))",
            ],
            "beat-schedule",
        )
        tasks = set(json.loads(Path(schedule["stdout"]).read_text().strip()))
        assert tasks == {
            "app.tasks.sync_tasks.sync_all_connections",
            "app.tasks.recurring_tasks.generate_all_recurring",
            "app.tasks.invoice_schedule_tasks.generate_recurring_invoices",
            "app.tasks.asset_tasks.apply_asset_growth_rules",
            "app.tasks.asset_tasks.refresh_market_prices",
            "app.tasks.fx_rate_tasks.sync_fx_rates",
            "app.tasks.fx_rate_tasks.restamp_recurring_fx",
            "app.tasks.fx_rate_tasks.restamp_fallback_fx",
        }, tasks
        execute("ground/ground", ["python3", "/workspace/check.py", "async"], "async")
        execute("ground/ground", ["python3", "/workspace/check.py", "serena"], "serena")
        execute("ground/ground", ["python3", "/workspace/browser.py"], "browser")

        execute(EXPORT_SELECTOR, ["sh", "/opt/wcs/export.sh"], "export-metadata")
        exp(
            [
                "copy",
                "in",
                str(EXPERIMENT),
                EXPORT_SELECTOR,
                str(SCENE / "inputs/audit.py"),
                "/tmp/audit.py",
            ],
            "copy-audit",
        )
        execute(EXPORT_SELECTOR, ["python3", "/tmp/audit.py"], "export-audit")
        exp(
            [
                "copy",
                "out",
                str(EXPERIMENT),
                EXPORT_SELECTOR,
                "/tmp/wcs-export-audit.json",
                str(OUTPUT / "audit.json"),
            ],
            "copy-audit-result",
        )
        batch = WORK / "exports"
        batch.mkdir()
        exp(
            [
                "copy",
                "out",
                str(EXPERIMENT),
                EXPORT_SELECTOR,
                "/exports/.",
                str(batch),
            ],
            "copy-metadata",
        )
        verified = verify_export(batch)
        audit = json.loads((OUTPUT / "audit.json").read_text())
        assert audit["failed_export_preserved_previous_batch"] is True
        assert audit["retry_success"] is True
        assert audit["initial_files_byte_identical"] is True
        assert audit["rate_limit"]["defaults_unchanged"] is True
        assert audit["rate_limit"]["configured_limits_applied"] is True
        assert audit["rate_limit"]["redis_keys_cleared_and_login_recovered"] is True

        isolation()
        exp(["stop", str(EXPERIMENT)], "stop")
        exp(["up", str(EXPERIMENT)], "resume")
        execute(
            "ground/ground", ["python3", "/workspace/check.py", "persistent"], "persistent"
        )

        recreate()
        execute("ground/ground", ["python3", "/workspace/check.py", "fresh"], "fresh")
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "serena"],
            "serena-after-recreate",
        )
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "network"],
            "network-after-recreate",
        )
        execute(
            "website/api",
            [
                "python",
                "-c",
                "import os, redis; "
                "assert redis.Redis.from_url(os.environ['REDIS_URL']).ping(); "
                "print('redis ping ok after website reset')",
            ],
            "redis-connectivity-after-recreate",
        )
        verify_source(
            SCENE, EXPERIMENT, execute, exp, "analysis/serena", label="recreated-source"
        )
        verify_topology()

        evidence = OUTPUT / "evidence"
        evidence.mkdir()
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
        (OUTPUT / "verification.json").write_text(
            json.dumps(
                {
                    "passed": True,
                    "url": "http://website.test",
                    "export_selector": EXPORT_SELECTOR,
                    "database": DATABASE,
                    "resource_pool": RESOURCE_POOL,
                    "host_port_range": HOST_PORT_RANGE,
                    "endpoints": verified["endpoints"],
                    "tables": verified["tables"],
                    "exclusion_rules": verified["rules"],
                    "host_ports_published": False,
                    "email": "not applicable: no SMTP/mail client in source",
                    "email_reason": "fastapi-users on_after_forgot_password is not overridden; no delivery channel exists",
                },
                indent=2,
            )
        )
        print(
            "[通过] Securo 真实业务、导出、双实例隔离、stop/up 与 down -v 重置已验证。\n"
            "[容器内访问] http://website.test\n"
            "[公开账号] owner@mail.test / example-website-password（首次登录后密码改为 "
            "example-website-password-v2；fresh 重建后恢复初始密码）\n"
            f"[输出] {OUTPUT}\n"
            f"[释放] uv run python {SCENE / 'reset.py'}",
            flush=True,
        )
    finally:
        logs()


if __name__ == "__main__":
    main()
