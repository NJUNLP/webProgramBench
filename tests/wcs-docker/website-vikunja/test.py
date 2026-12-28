"""Build missing images and exercise a real Vikunja experiment.

The scene declares its own build services, dependency images, export selector,
database, resource pool and business capabilities in support.py; it does not
inherit the shared WebsiteScene defaults (Vikunja is not in its SITES tuple, and
the shared helper would silently use the wrong pool instead of failing).
"""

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
    BUSINESS_CAPABILITIES,
    DATABASE,
    DEPENDENCY_IMAGES,
    EXPERIMENT,
    EXPORT_FILES,
    EXPORT_SELECTOR,
    LIVE_EVENT_OBSERVATION,
    OUTPUT,
    RESOURCE_POOL,
    HOST_PORT_RANGE,
    WEBSITE_SERVICES,
    WORK,
    cli,
    execute,
    exp,
    isolation,
    logs,
    recreate,
    setup,
)
from source_support import verify_source  # noqa: E402

REQUIRED_ENDPOINTS = {
    ("/health", "GET"),
    ("/api/v2/health", "GET"),
    ("/api/v2/info", "GET"),
    ("/api/v2/register", "POST"),
    ("/api/v2/login", "POST"),
    ("/api/v2/user/confirm", "POST"),
    ("/api/v2/user/password/token", "POST"),
    ("/api/v2/user/password/reset", "POST"),
    ("/api/v2/user", "GET"),
    ("/api/v2/projects", "GET"),
    ("/api/v2/projects", "POST"),
    ("/api/v2/projects/:id", "GET"),
    ("/api/v2/projects/:project/tasks", "POST"),
    ("/api/v2/tasks/:task", "GET"),
    ("/api/v2/tasks/:task/attachments", "POST"),
    ("/api/v2/projects/:project/users", "GET"),
    ("/api/v2/teams", "POST"),
    ("/api/v2/teams/:team/members", "POST"),
    ("/api/v2/tasks/:task/assignees", "POST"),
    ("/api/v2/tokens", "GET"),
    ("/api/v2/tokens", "POST"),
    ("/api/v2/notifications", "GET"),
    ("/api/v2/mcp", "POST"),
    ("/api/v2/mcp/info", "GET"),
    ("/api/v2/ws", "GET"),
}

REQUIRED_TABLES = {
    "users",
    "projects",
    "tasks",
    "labels",
    "teams",
    "team_members",
    "team_projects",
    "users_projects",
    "task_attachments",
    "files",
    "api_tokens",
    "totp",
    "migration",
    "license_status",
}


def pairs(entries):
    return {
        (entry["path"], method)
        for entry in entries
        for method in entry["methods"]
    }


def apply_rules(raw, rules):
    kept = []
    for entry in raw:
        methods = list(entry["methods"])
        for rule in rules:
            if not fnmatch.fnmatchcase(entry["path"], rule["path"]):
                continue
            removed = {
                method.upper()
                for method in rule.get("methods", entry["methods"])
            }
            methods = [method for method in methods if method not in removed]
        if methods:
            row = dict(entry)
            row["methods"] = methods
            kept.append(row)
    return kept


def verify_export(destination):
    destination = Path(destination)
    names = {path.name for path in destination.iterdir() if path.is_file()}
    assert names == set(EXPORT_FILES), (names, set(EXPORT_FILES))

    for name in (
        "initial_rsg.json",
        "initial_variables.json",
        "provided_resource_values.json",
    ):
        exported = (destination / name).read_bytes()
        original = (REPO / "docker/websites/vikunja/input" / name).read_bytes()
        assert exported == original, name
        assert exported == b"", f"{name} must stay zero-byte for the zero seed"

    raw_document = json.loads((destination / "endpoints.raw.json").read_text())
    filtered_document = json.loads((destination / "endpoints.json").read_text())
    coverage = json.loads((destination / "native-coverage.json").read_text())
    routes = json.loads((destination / "routes.native.json").read_text())
    openapi = json.loads((destination / "openapi.native.json").read_text())
    swagger = json.loads((destination / "swagger.native.json").read_text())
    schema_document = json.loads((destination / "schema.json").read_text())
    rules = json.loads(
        (
            REPO / "docker/websites/vikunja/scripts/endpoint-exclusions.json"
        ).read_text()
    )

    for label, document in (
        ("endpoints.raw.json", raw_document),
        ("endpoints.json", filtered_document),
    ):
        assert document["version"] == 1
        assert document["website"] == "vikunja"
    raw = raw_document["endpoints"]
    filtered = filtered_document["endpoints"]
    raw_list = [
        (entry["path"], method) for entry in raw for method in entry["methods"]
    ]
    filtered_list = [
        (entry["path"], method)
        for entry in filtered
        for method in entry["methods"]
    ]
    assert len(raw_list) == len(set(raw_list)), "raw endpoints contain duplicates"
    assert len(filtered_list) == len(set(filtered_list)), (
        "filtered endpoints contain duplicates"
    )
    raw_pairs = set(raw_list)
    filtered_pairs = set(filtered_list)
    assert filtered_pairs <= raw_pairs, sorted(filtered_pairs - raw_pairs)[:10]

    expected = pairs(apply_rules(raw, rules))
    assert expected == filtered_pairs, (
        sorted(expected - filtered_pairs)[:10],
        sorted(filtered_pairs - expected)[:10],
    )

    assert len(rules) == 12, len(rules)
    for rule in rules:
        matched = {
            (path, method)
            for path, method in raw_pairs
            if fnmatch.fnmatchcase(path, rule["path"])
        }
        assert matched, rule
        removed_methods = {
            method.upper()
            for method in rule.get("methods", [method for _, method in matched])
        }
        removed = {
            (path, method)
            for path, method in matched
            if method in removed_methods
        }
        assert removed, rule
        assert not (removed & filtered_pairs), rule
        preserved = matched - removed
        for path, method in preserved:
            still_removed = any(
                fnmatch.fnmatchcase(path, other["path"])
                and method
                in {
                    value.upper()
                    for value in other.get("methods", [method])
                }
                for other in rules
                if other is not rule
            )
            assert still_removed or (path, method) in filtered_pairs, (
                rule["path"],
                path,
                method,
            )

    assert REQUIRED_ENDPOINTS <= filtered_pairs, (
        sorted(REQUIRED_ENDPOINTS - filtered_pairs)
    )

    native_pairs = {
        (entry["path"], entry["method"]) for entry in routes["routes"]
    }
    assert native_pairs == raw_pairs, (
        len(native_pairs),
        len(raw_pairs),
        sorted(native_pairs - raw_pairs)[:10],
        sorted(raw_pairs - native_pairs)[:10],
    )
    assert openapi.get("paths"), "runtime OpenAPI document is empty"
    assert swagger.get("paths"), "static Swagger document is empty"

    assert coverage["version"] == 1 and coverage["website"] == "vikunja"
    assert coverage["valid"] is True
    assert coverage["openapi"]["missing_in_registry"] == []
    assert coverage["openapi"]["ambiguous_in_registry"] == []
    counts = coverage["counts"]
    assert counts["registry_operations"] == len(raw_pairs)
    assert counts["openapi_operations"] > 0
    assert counts["openapi_matched_operations"] == counts["openapi_operations"]
    assert counts["swagger_matched_operations"] > 0

    assert schema_document["version"] == 1
    assert schema_document["website"] == "vikunja"
    assert schema_document["database"] == {
        "engine": "postgresql",
        "name": "website",
    }
    tables = {table["name"]: table for table in schema_document["tables"]}
    assert REQUIRED_TABLES <= set(tables), REQUIRED_TABLES - set(tables)
    for table in tables.values():
        assert isinstance(table["columns"], list) and table["columns"]
        assert isinstance(table["primary_key"], list)
        assert isinstance(table["foreign_keys"], list)
        assert isinstance(table["indexes"], list)

    raw_by_path = {entry["path"]: entry for entry in raw}
    for entry in filtered:
        original = raw_by_path[entry["path"]]
        for key in ("documentation_source", "native_operations"):
            if key in original:
                assert entry.get(key) == original[key], (key, entry["path"])

    print(
        f"[通过] 导出包 11 个文件齐全；{len(raw_pairs)} 个原生 path+method、"
        f"{len(filtered_pairs)} 个保留操作、{len(rules)} 条筛除规则全部命中；"
        f"runtime Echo 注册表与 Huma OpenAPI/Swagger 对账一致；"
        f"schema 含 {len(tables)} 张表。",
        flush=True,
    )
    return {
        "raw": raw_document,
        "filtered": filtered_document,
        "coverage": coverage,
        "routes": routes,
        "openapi": openapi,
        "swagger": swagger,
        "schema": schema_document,
        "rules": rules,
    }


def export_hashes(label):
    data = execute(
        EXPORT_SELECTOR,
        ["sh", "-c", "cd /exports && sha256sum *"],
        label,
    )
    hashes = {}
    for line in Path(data["stdout"]).read_text().splitlines():
        if not line.strip():
            continue
        digest, name = line.split()
        hashes[name] = digest
    return hashes


def main():
    print(
        "[测试] Vikunja 源码快照构建与真实实验：零 seed 公开注册、邮件确认、"
        "普通账号的项目/任务/标签、直接共享与团队共享的 Read/Write/Admin 差异、"
        "附件上传、资料与密码修改、密码重置、TOTP 锁定与恢复、WebSocket 通知、"
        "MCP 工具、真实浏览器的被排除/保留前端、Go+TypeScript Serena、"
        "原生导出与失败保护、stop/up 保留、双实例隔离及 website down -v 重置。",
        flush=True,
    )
    print(
        f"[声明] 构建服务={[service for _, service in BUILD_SERVICES]}；"
        f"依赖镜像={DEPENDENCY_IMAGES}；导出 selector={EXPORT_SELECTOR}；"
        f"数据库={DATABASE}；资源池={RESOURCE_POOL} 宿主端口 {HOST_PORT_RANGE}；"
        f"website 服务={sorted(WEBSITE_SERVICES)}。",
        flush=True,
    )
    print(f"[声明] 业务能力={BUSINESS_CAPABILITIES}。", flush=True)
    setup()
    try:
        for name, source in (
            ("check.py", SCENE / "inputs/check.py"),
            (
                "endpoint-exclusions.json",
                REPO / "docker/websites/vikunja/scripts/endpoint-exclusions.json",
            ),
            (
                "website_checks.py",
                REPO / "tests/website_checks.py",
            ),
            (
                "probe.json",
                REPO / "docker/websites/vikunja/serena/probe.json",
            ),
        ):
            exp(
                [
                    "copy",
                    "in",
                    str(EXPERIMENT),
                    "ground/ground",
                    str(source),
                    "/workspace/" + name,
                ],
                "copy-" + Path(name).stem,
            )

        expected = hashlib.sha256(
            (
                REPO
                / "docker/websites/vikunja/src/pkg/routes/routes.go"
            ).read_bytes()
        ).hexdigest()
        verify_source(SCENE, EXPERIMENT, execute, exp, "analysis/serena")

        execute("ground/ground", ["python3", "/workspace/check.py", "network"], "network")
        execute("ground/ground", ["python3", "/workspace/check.py", "business"], "business")
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "protocols"],
            "protocols",
        )
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "browser"],
            "browser",
        )
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "serena"],
            "serena",
        )

        state = exp(["status", str(EXPERIMENT)], "resident-status")
        website = next(p for p in state["projects"] if p["group"] == "website")
        assert {service["service"] for service in website["services"]} == (
            WEBSITE_SERVICES
        )
        analysis = next(p for p in state["projects"] if p["group"] == "analysis")
        assert {service["service"] for service in analysis["services"]} == {
            "serena"
        }
        assert all(
            service["state"] == "running"
            for project in state["projects"]
            for service in project["services"]
        )

        execute(
            "website/target",
            [
                "sh",
                "-c",
                "test -x /app/vikunja/vikunja "
                "&& test -x /usr/local/bin/vikunja-routes-export "
                "&& test -f /etc/vikunja/config.yml "
                "&& test ! -e /opt/serena "
                "&& test ! -e /opt/wcs/probe-serena.py "
                "&& echo 'target runtime and export tool present; analysis runtime absent'",
            ],
            "target-contract",
        )

        execute(EXPORT_SELECTOR, ["sh", "/opt/wcs/export.sh"], "export-metadata")
        baseline = WORK / "exports"
        baseline.mkdir()
        exp(
            [
                "copy",
                "out",
                str(EXPERIMENT),
                EXPORT_SELECTOR,
                "/exports/.",
                str(baseline),
            ],
            "copy-metadata",
        )
        first = verify_export(baseline)

        hashes = export_hashes("export-hashes-before-failure")
        assert set(hashes) == set(EXPORT_FILES), hashes
        for point in ("AFTER_ROUTES", "DURING_STAGING", "BEFORE_COMMIT"):
            label = "export-failure-" + point.lower()
            failed = execute(
                EXPORT_SELECTOR,
                ["sh", "-c", f"WCS_EXPORT_FAIL_{point}=1 sh /opt/wcs/export.sh"],
                label,
                1,
            )
            assert failed["process_exit_code"] == 1
            assert Path(failed["stdout"]).read_bytes() == b""
            failure_stderr = Path(failed["stderr"]).read_text()
            assert "injected failure" in failure_stderr, failure_stderr[-3000:]
            assert export_hashes(label + "-hashes") == hashes
            # Exercise the actual consumer operand, not merely reading inside
            # the container. A failed publication must leave a flat old bundle.
            preserved = WORK / label
            exp(
                ["copy", "out", str(EXPERIMENT), EXPORT_SELECTOR,
                 "/exports/.", str(preserved)],
                label + "-copy",
            )
            assert all(path.is_file() and not path.is_symlink() for path in preserved.iterdir())
            assert {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                    for path in preserved.iterdir()} == hashes
        print(
            "[通过] 路由生成、交付暂存中途、原子提交前失败：旧包及实际 copy out 的 11 个文件哈希不变。",
            flush=True,
        )

        execute(EXPORT_SELECTOR, ["sh", "/opt/wcs/export.sh"], "export-retry")
        retry = WORK / "exports-retry"
        retry.mkdir()
        exp(
            [
                "copy",
                "out",
                str(EXPERIMENT),
                EXPORT_SELECTOR,
                "/exports/.",
                str(retry),
            ],
            "copy-metadata-retry",
        )
        second = verify_export(retry)
        summary_data = json.loads((OUTPUT / "export-retry.json").read_text())["data"]
        summary = json.loads(Path(summary_data["stdout"]).read_text())
        assert summary["publication"]["atomic"] is True
        assert set(summary["files"]) == set(EXPORT_FILES)
        for name, metadata in summary["files"].items():
            content = (retry / name).read_bytes()
            assert hashlib.sha256(content).hexdigest() == metadata["sha256"]
            assert len(content) == metadata["bytes"]
        assert pairs(first["filtered"]["endpoints"]) == pairs(
            second["filtered"]["endpoints"]
        )
        assert first["schema"]["tables"] == second["schema"]["tables"]
        for name in (
            "initial_rsg.json",
            "initial_variables.json",
            "provided_resource_values.json",
        ):
            assert (baseline / name).read_bytes() == (retry / name).read_bytes()
        print("[通过] 重试后导出包来自同一完整批次。", flush=True)

        # Exercise the upstream workflow contract without a service override:
        # discovery, execution and collection must select the labelled backend.
        from workflow_check import verify_default_export_workflow

        workflow_evidence = verify_default_export_workflow()
        assert workflow_evidence["passed"]
        verify_export(EXPERIMENT / "exports")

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
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "schema"],
            "schema-live-catalog",
        )

        isolation()
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "pre_restart"],
            "prepare-restart-session",
        )
        exp(["stop", str(EXPERIMENT)], "stop")
        exp(["up", str(EXPERIMENT)], "resume")
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "persistent"],
            "persistent",
        )
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "serena"],
            "serena-after-restart",
        )

        execute(
            EXPORT_SELECTOR,
            [
                "sh",
                "-c",
                "touch /exports/wcs-reset-marker /app/vikunja/files/wcs-reset-marker",
            ],
            "write-reset-markers",
        )
        recreate()
        execute(
            "website/target",
            [
                "sh",
                "-c",
                "test ! -e /exports/wcs-reset-marker "
                "&& test ! -e /app/vikunja/files/wcs-reset-marker "
                "&& echo 'container exports and storage volume were reset'",
            ],
            "reset-files",
        )
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "network"],
            "dns-after-recreate",
        )
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "fresh"],
            "reset-website",
        )
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "serena"],
            "serena-after-recreate",
        )
        verify_source(
            SCENE,
            EXPERIMENT,
            execute,
            exp,
            "analysis/serena",
            label="recreated-source",
        )

        evidence = WORK / "evidence"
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

        rendered = json.loads((OUTPUT / "render.json").read_text())["data"]
        project = next(
            item["name"] for item in rendered["projects"] if item["group"] == "website"
        )
        observed = cli(
            "wcs_resource_manager", ["compose", "actual", project], "actual"
        )
        assert all(
            mount["type"] != "bind" or mount["read_only"]
            for container in observed["containers"]
            for mount in container["mounts"]
        ), "网站不应使用可写宿主机挂载"
        from wcs_resource_manager.connection import docker_connection

        client = docker_connection().client()
        try:
            containers = client.containers.list(
                filters={"label": f"com.docker.compose.project={project}"}
            )
            assert len(containers) == 2, [container.name for container in containers]
            (target,) = [
                container
                for container in containers
                if container.labels.get("com.docker.compose.service") == "target"
            ]
            assert not target.attrs["HostConfig"].get("PortBindings"), (
                "网站必须只在实验网络内访问，不得发布宿主端口"
            )
            ports = target.attrs["NetworkSettings"].get("Ports") or {}
            assert not any(ports.values())
        finally:
            client.close()

        (OUTPUT / "verification.json").write_text(
            json.dumps(
                {
                    "passed": True,
                    "url": "http://website.test",
                    "export_selector": EXPORT_SELECTOR,
                    "database": DATABASE,
                    "resource_pool": RESOURCE_POOL,
                    "source_sha256": expected,
                    "host_ports_published": False,
                    "endpoints": len(pairs(second["filtered"]["endpoints"])),
                    "raw_operations": len(pairs(second["raw"]["endpoints"])),
                    "exclusion_rules": len(second["rules"]),
                    "schema_tables": len(second["schema"]["tables"]),
                    "events": LIVE_EVENT_OBSERVATION,
                    "default_export_workflow": {
                        "passed": workflow_evidence["passed"],
                        "flow_run_id": workflow_evidence["flow_run_id"],
                        "evidence": str(OUTPUT / "manual-workflow-repair/runtime/workflow-check.json"),
                    },
                },
                indent=2,
            )
        )
        print(
            "[通过] Vikunja 真实功能、邮件闭环、浏览器范围、Serena、导出与失败保护、"
            "双实例隔离及 down -v 重置全部验证。\n"
            "[容器内访问] http://website.test\n"
            f"[输出] {OUTPUT}\n"
            f"[释放] uv run python {SCENE / 'reset.py'}",
            flush=True,
        )
    finally:
        logs()


if __name__ == "__main__":
    main()
