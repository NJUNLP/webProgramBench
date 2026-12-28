"""Build missing images and exercise a real Sulu experiment."""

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
    EXPORT_LABEL,
    EXPORT_SELECTOR,
    OUTPUT,
    RESOURCE_POOL,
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
from wcs_recipe.yaml_io import load_yaml  # noqa: E402

REQUIRED_PAIRS = {
    ("POST", "/admin/login"),
    ("GET", "/admin/api/pages.{_format}"),
    ("POST", "/admin/api/pages.{_format}"),
    ("GET", "/admin/api/pages/{id}.{_format}"),
    ("GET", "/admin/api/pages/{id}/versions.{_format}"),
    ("POST", "/admin/api/users.{_format}"),
    ("GET", "/admin/api/users.{_format}"),
    ("POST", "/admin/api/roles.{_format}"),
    ("PUT", "/admin/api/roles/{id}.{_format}"),
    ("POST", "/admin/api/contacts.{_format}"),
    ("POST", "/admin/api/tags.{_format}"),
    ("GET", "/admin/api/tags.{_format}"),
    ("POST", "/admin/api/media.{_format}"),
    ("POST", "/admin/api/collections.{_format}"),
    ("GET", "/admin/api/target-groups.{_format}"),
    ("POST", "/_sulu_target_group_hit"),
    # POST is the only method kept by the /admin/login and /admin/2fa_check rules.
    ("POST", "/admin/2fa_check"),
}
EXCLUDED_OPENID = "/admin/security/openid"
LOGIN_PATH = "/admin/login"
TWO_FACTOR_PATH = "/admin/2fa_check"


def check(mode, label=None):
    execute(
        "ground/ground",
        ["python3", "/workspace/check.py", mode],
        label or mode,
    )


def pairs(entries):
    return {
        (entry["path"], method) for entry in entries for method in entry["methods"]
    }


def apply_rules(entries, rules):
    kept = []
    for entry in entries:
        methods = list(entry["methods"])
        for rule in rules:
            if fnmatch.fnmatchcase(entry["path"], rule["path"]):
                removed = {method.upper() for method in rule.get("methods", methods)}
                methods = [method for method in methods if method.upper() not in removed]
        if methods:
            kept.append(dict(entry, methods=methods))
    return kept


def verify_export(destination):
    destination = Path(destination)
    names = {path.name for path in destination.iterdir() if path.is_file()}
    assert names == set(EXPORT_FILES), (sorted(names), sorted(EXPORT_FILES))
    for name in (
        "initial_rsg.json",
        "initial_variables.json",
        "provided_resource_values.json",
    ):
        assert (destination / name).read_bytes() == (
            REPO / "docker/websites/sulu/input" / name
        ).read_bytes(), name

    raw_document = json.loads((destination / "endpoints.raw.json").read_text())
    filtered_document = json.loads((destination / "endpoints.json").read_text())
    schema = json.loads((destination / "schema.json").read_text())
    rules = json.loads(
        (REPO / "docker/websites/sulu/scripts/endpoint-exclusions.json").read_text()
    )
    admin_native = (destination / "routes.admin.native.json").read_text()
    website_native = (destination / "routes.website.native.json").read_text()
    raw = raw_document["endpoints"]
    filtered = filtered_document["endpoints"]

    assert raw_document["version"] == 1 and raw_document["website"] == "sulu"
    assert filtered_document["version"] == 1 and filtered_document["website"] == "sulu"
    assert raw and filtered
    for entry in raw + filtered:
        assert entry["path"].startswith("/")
        assert entry["methods"] and all(isinstance(m, str) for m in entry["methods"])
        assert "method" not in entry, entry["path"]
    for entry in raw:
        assert isinstance(entry.get("native_route"), dict), entry["path"]

    raw_pairs = [
        (entry["path"], method) for entry in raw for method in entry["methods"]
    ]
    filtered_pairs = [
        (entry["path"], method) for entry in filtered for method in entry["methods"]
    ]
    assert len(raw_pairs) == len(set(raw_pairs)), "raw endpoints contain duplicates"
    assert len(filtered_pairs) == len(set(filtered_pairs))
    assert pairs(apply_rules(raw, rules)) == set(filtered_pairs), (
        "filtered endpoints differ from re-applying the rules"
    )

    for rule in rules:
        matched = [
            entry for entry in raw if fnmatch.fnmatchcase(entry["path"], rule["path"])
        ]
        assert matched, rule
        removed = 0
        for entry in matched:
            removed |= len(
                {m.upper() for m in rule.get("methods", entry["methods"])}
                & {m.upper() for m in entry["methods"]}
            )
        assert removed, rule
    assert not any(entry["path"] == EXCLUDED_OPENID for entry in filtered)
    assert {
        tuple(entry["methods"])
        for entry in filtered
        if entry["path"] == LOGIN_PATH
    } == {("POST",)}
    assert {
        tuple(entry["methods"])
        for entry in filtered
        if entry["path"] == TWO_FACTOR_PATH
    } == {("POST",)}
    # ``pairs`` keys each exported verb as (path, method); REQUIRED_PAIRS is
    # written method-first for readability, so normalise before comparing.
    required_pairs = {(path, method) for method, path in REQUIRED_PAIRS}
    assert required_pairs <= set(filtered_pairs), required_pairs - set(filtered_pairs)

    # Both native context dumps are audit artifacts from debug:router.
    assert "sulu_page.post_page" in admin_native
    assert "sulu_page.post_page" not in website_native
    assert "sulu_audience_targeting.target_group_hit" in website_native
    assert "sulu_audience_targeting.target_group_hit" not in admin_native
    assert "sulu_media.website.media.download" in website_native

    tables = {table["name"]: table for table in schema["tables"]}
    assert schema["version"] == 1 and schema["website"] == "sulu"
    assert schema["database"] == {"engine": "postgresql", "name": "website"}
    assert {
        "se_users",
        "se_roles",
        "se_user_roles",
        "se_permissions",
        "co_contacts",
        "pa_pages",
        "pa_page_dimension_contents",
        "ta_tags",
        "me_media",
        "me_collections",
    } <= set(tables)
    assert all(table["columns"] for table in schema["tables"])
    print(
        f"[通过] {len(filtered)} 条导出路由（{len(filtered_pairs)} 个 path+method）、"
        f"{len(raw)} 条原始路由、{len(tables)} 张表、{len(rules)} 条筛除规则全部命中。",
        flush=True,
    )
    return {
        "raw": raw_document,
        "filtered": filtered_document,
        "schema": schema,
    }


def export_hashes(label):
    data = execute(
        EXPORT_SELECTOR,
        ["sh", "-c", "cd /exports && sha256sum *"],
        label,
    )
    result = {}
    for line in Path(data["stdout"]).read_text().splitlines():
        if line.strip():
            digest, name = line.split()
            result[name] = digest
    return result


def main():
    print(
        "[测试] Sulu 源码构建、种子管理员、页面/标签/媒体、联系人与用户权限变化、"
        "密码重置邮件、真实 Chromium 前端范围、Serena 双语言、原生双 context 导出与"
        "失败保护、stop/up 保留及 website down -v 重置。",
        flush=True,
    )
    print(
        f"[声明] 构建服务={[service for _, service in BUILD_SERVICES]}；"
        f"依赖镜像={DEPENDENCY_IMAGES}；导出 selector={EXPORT_SELECTOR}；"
        f"数据库={DATABASE}；资源池={RESOURCE_POOL}；"
        "业务能力包含种子管理员/角色、页面发布、标签、媒体上传、联系人+用户+角色"
        "权限变更、密码重置邮件；无公开注册与前台登录。",
        flush=True,
    )
    setup()
    try:
        for source, label in (
            (REPO / "tests/website_checks.py", "copy-http-helpers"),
            (SCENE / "inputs/check.py", "copy-check"),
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
                label,
            )

        verify_source(SCENE, EXPERIMENT, execute, exp, "analysis/serena")

        check("network")
        check("business")
        check("browser")
        check("serena", "serena-symbol")

        login_js = (
            REPO
            / "docker/websites/sulu/src/src/Sulu/Bundle/AdminBundle/Resources/js"
            / "containers/Login/Login.js"
        )
        expected = hashlib.sha256(login_js.read_bytes()).hexdigest()
        receipt_result = execute(
            "analysis/serena", ["cat", "/opt/wcs/serena-probe.json"], "build-probe"
        )
        receipt = json.loads(Path(receipt_result["stdout"]).read_text())
        assert receipt["project_root"] == "/source"
        assert receipt["data_folder"] == "/var/lib/wcs/serena"
        assert receipt["symbol"] == "Login"
        assert receipt["source_sha256"] == expected
        assert receipt["indexed_files"] > 0
        assert any("cache" in item for item in receipt["cache_files"])
        execute(
            "website/target",
            [
                "sh",
                "-c",
                "test ! -e /opt/serena && test ! -e /var/lib/wcs/serena "
                "&& test ! -e /opt/wcs/serena-probe.json "
                "&& echo 'website image has no analysis runtime'",
            ],
            "website-without-analysis-runtime",
        )

        rendered = load_yaml(EXPERIMENT / "website.compose.yaml")
        labels = rendered["services"]["target"].get("labels") or {}
        if isinstance(labels, list):
            labels = dict(item.split("=", 1) for item in labels if "=" in item)
        assert labels.get(EXPORT_LABEL) == "true", (
            "the export label must be on the website target service"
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
        failed = execute(
            EXPORT_SELECTOR,
            ["sh", "-c", "WCS_EXPORT_FAIL_AFTER_ROUTES=1 sh /opt/wcs/export.sh"],
            "export-failure",
            1,
        )
        assert failed["process_exit_code"] == 1
        failure_stderr = (
            Path(failed["stderr"]).read_text() if failed.get("stderr") else ""
        )
        assert "aborting after route export" in failure_stderr, failure_stderr[-3000:]
        assert export_hashes("export-hashes-after-failure") == hashes
        execute(
            EXPORT_SELECTOR,
            ["sh", "-c", 'test -z "$(ls -d /tmp/wcs-export.* 2>/dev/null)"'],
            "export-staging-clean",
        )
        print(
            "[通过] 注入导出中途失败后旧包各文件哈希不变，未产生半成品目录。",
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
        print("[通过] 重试导出后完整批次与首个成功批次一致。", flush=True)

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
        check("schema")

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

        isolation()
        exp(["stop", str(EXPERIMENT)], "stop")
        exp(["up", str(EXPERIMENT)], "resume")
        check("persistent")

        execute(
            "website/target",
            [
                "sh",
                "-c",
                "touch /exports/wcs-reset-marker /app/public/uploads/wcs-reset-marker "
                "/app/var/wcs-reset-marker",
            ],
            "write-reset-markers",
        )
        recreate()
        check("history")
        check("fresh")
        check("serena", "serena-after-recreate")
        verify_source(
            SCENE, EXPERIMENT, execute, exp, "analysis/serena", label="recreated-source"
        )
        execute(
            "website/target",
            [
                "sh",
                "-c",
                "test ! -e /exports/wcs-reset-marker "
                "&& test ! -e /app/public/uploads/wcs-reset-marker "
                "&& test ! -e /app/var/wcs-reset-marker "
                "&& echo 'container exports and named volumes were reset'",
            ],
            "reset-files",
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
            (target,) = client.containers.list(
                filters={
                    "label": [
                        f"com.docker.compose.project={project}",
                        "com.docker.compose.service=target",
                    ]
                }
            )
            assert not target.attrs["HostConfig"].get("PortBindings"), (
                "网站必须只在实验网络内访问，不得发布宿主端口"
            )
            assert not any(
                (target.attrs["NetworkSettings"].get("Ports") or {}).values()
            )
        finally:
            client.close()

        (OUTPUT / "verification.json").write_text(
            json.dumps(
                {
                    "passed": True,
                    "url": "http://website.test",
                    "portals": ["/en", "/de", "/blog", "/admin/"],
                    "export_selector": EXPORT_SELECTOR,
                    "database": DATABASE,
                    "resource_pool": RESOURCE_POOL,
                    "source_sha256": expected,
                    "host_ports_published": False,
                    "exported_endpoints": sum(
                        len(entry["methods"])
                        for entry in second["filtered"]["endpoints"]
                    ),
                    "tables": len(second["schema"]["tables"]),
                },
                indent=2,
            )
        )
        print(
            "[通过] Sulu 真实功能、双 context 导出、双实例隔离与 website down -v 重置已验证。\n"
            "[容器内访问] http://website.test/en 与 http://website.test/admin/\n"
            f"[输出] {OUTPUT}\n"
            f"[释放] uv run python {SCENE / 'reset.py'}",
            flush=True,
        )
    finally:
        logs()


if __name__ == "__main__":
    main()
