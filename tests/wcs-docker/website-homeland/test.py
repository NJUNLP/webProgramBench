"""Build missing images and exercise a real Homeland experiment."""

import hashlib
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
    EXPORT_FILES,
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

REQUIRED_ENDPOINTS = [
    ("GET", "/"),
    ("GET", "/account/sign_in"),
    ("GET", "/admin"),
    ("GET", "/topics"),
    ("POST", "/topics"),
    ("POST", "/comments"),
    ("POST", "/photos"),
    ("GET", "/likes"),
    ("POST", "/likes"),
    ("DELETE", "/likes/:id"),
    ("DELETE", "/devices/:id"),
    ("GET", "/notifications"),
    ("POST", "/notifications/read"),
    ("DELETE", "/notifications/clean"),
    ("GET", "/topics/no_reply"),
    ("GET", "/topics/popular"),
    ("GET", "/oauth/applications"),
    ("DELETE", "/oauth/applications/:id"),
    ("GET", "/oauth/authorize"),
    ("POST", "/oauth/token"),
    ("GET", "/api/v3/topics"),
    ("POST", "/api/v3/topics"),
]


def ruby_fnmatch(pattern, path):
    """Translate the Ruby File.fnmatch patterns used by the exporter.

    Ruby treats a backslash as an escape, so ``/\\*path`` matches the literal
    catch-all route ``/*path`` without swallowing ``/uploads/:path``.  Python's
    fnmatch does not, which is why the shared helper's check cannot be reused
    for Homeland's catch-all rules.
    """
    translated = []
    index = 0
    while index < len(pattern):
        character = pattern[index]
        if character == "\\":
            index += 1
            translated.append(re.escape(pattern[index] if index < len(pattern) else "\\"))
        elif character == "*":
            translated.append(".*")
        elif character == "?":
            translated.append(".")
        elif character == "[":
            end = pattern.find("]", index + 1)
            if end == -1:
                translated.append(re.escape(character))
            else:
                translated.append(pattern[index : end + 1])
                index = end
        else:
            translated.append(re.escape(character))
        index += 1
    return re.fullmatch("".join(translated), path) is not None


def apply_rules(entries, rules):
    filtered = []
    for entry in entries:
        methods = list(entry["methods"])
        for rule in rules:
            if not ruby_fnmatch(rule["path"], entry["path"]):
                continue
            removed = {method.upper() for method in rule.get("methods", methods)}
            methods = [method for method in methods if method not in removed]
        if methods:
            copy = dict(entry)
            copy["methods"] = methods
            filtered.append(copy)
    return filtered


def pairs(entries):
    return {
        (entry["path"], method)
        for entry in entries
        for method in entry["methods"]
    }


def verify_export(destination):
    destination = Path(destination)
    names = {path.name for path in destination.iterdir() if path.is_file()}
    assert names == set(EXPORT_FILES), (names, set(EXPORT_FILES))
    for name in (
        "initial_rsg.json",
        "initial_variables.json",
        "provided_resource_values.json",
    ):
        assert (destination / name).read_bytes() == (
            REPO / "docker/websites/homeland/input" / name
        ).read_bytes(), name

    raw_document = json.loads((destination / "endpoints.raw.json").read_text())
    filtered_document = json.loads((destination / "endpoints.json").read_text())
    report = json.loads((destination / "endpoint-filter-report.json").read_text())
    schema = json.loads((destination / "schema.json").read_text())
    rules = json.loads(
        (REPO / "docker/websites/homeland/scripts/endpoint-exclusions.json").read_text()
    )
    raw = raw_document["endpoints"]
    filtered = filtered_document["endpoints"]

    assert raw_document["version"] == 1
    assert raw_document["website"] == "homeland"
    assert filtered_document["version"] == 1
    assert filtered_document["website"] == "homeland"

    raw_pairs = [
        (entry["path"], method)
        for entry in raw
        for method in entry["methods"]
    ]
    filtered_pairs = [
        (entry["path"], method)
        for entry in filtered
        for method in entry["methods"]
    ]
    assert len(raw_pairs) == len(set(raw_pairs)), "raw endpoints contain duplicates"
    assert len(filtered_pairs) == len(set(filtered_pairs)), "filtered endpoints contain duplicates"
    for entry in filtered:
        assert entry["path"].startswith("/")
        assert entry["methods"]
        assert not entry["path"].endswith("(.:format)")
        assert "(!" not in entry["path"]
        assert not set(entry["methods"]) & {"HEAD", "OPTIONS"}

    expected = apply_rules(raw, rules)
    assert pairs(expected) == pairs(filtered), "filtered endpoints differ from reapplying the rules"
    by_pair = {}
    for entry in raw:
        for method in entry["methods"]:
            by_pair[(entry["path"], method)] = entry
    for entry in filtered:
        for method in entry["methods"]:
            original = by_pair[(entry["path"], method)]
            for key in ("name", "verb", "path_spec", "defaults", "requirements"):
                assert entry.get(key) == original.get(key), (key, entry["path"])

    assert len(report) == len(rules)
    for index, rule in enumerate(rules):
        matched = [entry for entry in raw if ruby_fnmatch(rule["path"], entry["path"])]
        removed = sum(
            len(set(entry["methods"]) & {m.upper() for m in rule.get("methods", entry["methods"])})
            for entry in matched
        )
        assert report[index]["index"] == index
        assert report[index]["path"] == rule["path"]
        assert report[index]["matched_routes"] == len(matched)
        assert len(matched) > 0, rule
        assert report[index]["removed_methods"] == removed
        assert removed > 0, rule
    for entry in filtered:
        for rule in rules:
            if ruby_fnmatch(rule["path"], entry["path"]):
                assert not set(entry["methods"]) & {
                    method.upper()
                    for method in rule.get("methods", entry["methods"])
                }

    required_pairs = {(path, method) for method, path in REQUIRED_ENDPOINTS}
    assert pairs(filtered) >= required_pairs, required_pairs - pairs(filtered)
    assert len(rules) == 107, len(rules)
    assert len(filtered_pairs) == 224, len(filtered_pairs)

    tables = {table["name"]: table for table in schema["tables"]}
    assert schema["version"] == 1 and schema["website"] == "homeland"
    assert schema["database"] == {"engine": "postgresql", "name": "homeland"}
    assert {
        "users",
        "topics",
        "nodes",
        "settings",
        "search_documents",
        "replies",
        "photos",
        "team_users",
        "notifications",
        "actions",
        "oauth_applications",
    } <= set(tables)
    assert any(
        index["name"] == "index_users_on_email" and index["unique"]
        for index in tables["users"]["indexes"]
    )
    print(
        f"[通过] {len(filtered)} 条原生路由（{len(filtered_pairs)} 个 path+method）、"
        f"{len(tables)} 张表、{len(rules)} 条筛除规则全部命中。",
        flush=True,
    )
    return {
        "raw": raw_document,
        "filtered": filtered_document,
        "report": report,
        "schema": schema,
    }


def restart_website_app():
    """Restart only the app container so the entrypoint/initializer runs again.

    The preceding ``wcs-exp stop/up`` already restarts the container process;
    this extra native restart consequently proves that a repeat start over the
    same named volumes leaves the administrator password, state and profile
    untouched.
    """
    rendered = json.loads((OUTPUT / "render.json").read_text())["data"]
    project = next(
        item["name"] for item in rendered["projects"] if item["group"] == "website"
    )
    from wcs_resource_manager.connection import docker_connection

    client = docker_connection().client()
    try:
        (app,) = client.containers.list(
            filters={
                "label": [
                    f"com.docker.compose.project={project}",
                    "com.docker.compose.service=app",
                ]
            }
        )
        print(f"[Docker] restart {app.name}（重新执行迁移与幂等初始化）", flush=True)
        app.restart(timeout=120)
    finally:
        client.close()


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
        "[测试] Homeland 源码构建、初始管理员/节点、HTTP 登录与 CSRF、发帖/回帖/点赞/关注、"
        "团队邀请与权限变化、图片上传与 Nginx 缩略图、通知、找回密码邮件、API v3、"
        "被排除功能前端、Serena、原生导出与失败保护、stop/up 保留及 down -v 重置。",
        flush=True,
    )
    print(
        f"[声明] 构建服务={[service for _, service in BUILD_SERVICES]}；依赖镜像={DEPENDENCY_IMAGES}；"
        f"导出 selector={EXPORT_SELECTOR}；数据库={DATABASE}；资源池={RESOURCE_POOL}；"
        "业务能力包含管理员种子、公开注册、主题/回复/点赞/关注、团队邀请与接受、"
        "图片上传、通知、OAuth 应用与邮件找回密码。",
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
                str(REPO / "docker/websites/homeland/serena/probe.json"),
                "/workspace/probe.json",
            ],
            "copy-probe",
        )
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "network"],
            "dns-database",
        )
        execute(
            EXPORT_SELECTOR,
            [
                "bundle",
                "exec",
                "rails",
                "runner",
                (SCENE / "inputs/check-initial.rb").read_text(),
            ],
            "initial-contract",
        )
        execute(
            EXPORT_SELECTOR,
            [
                "bundle",
                "exec",
                "rails",
                "runner",
                "Setting.require_restart = true; Setting.clear_cache; "
                "raise 'require_restart not set' unless Setting.require_restart == true; "
                "puts 'require_restart=true'",
            ],
            "require-restart-flag",
        )

        expected = hashlib.sha256(
            (
                REPO / "docker/websites/homeland/src/app/models/user.rb"
            ).read_bytes()
        ).hexdigest()
        actual = execute(
            EXPORT_SELECTOR,
            ["sha256sum", "/home/app/homeland/app/models/user.rb"],
            "source-content",
        )
        assert Path(actual["stdout"]).read_text().split()[0] == expected
        receipt_result = execute(
            "analysis/serena", ["cat", "/opt/wcs/serena-probe.json"], "build-probe"
        )
        receipt = json.loads(Path(receipt_result["stdout"]).read_text())
        assert receipt["project_root"] == "/source"
        assert receipt["data_folder"] == "/var/lib/wcs/serena"
        assert receipt["source_sha256"] == expected and receipt["indexed_files"] > 0
        assert receipt["symbol"] == "User/fullname"
        assert any("cache" in item for item in receipt["cache_files"])
        verify_source(SCENE, EXPERIMENT, execute, exp, "analysis/serena")
        execute(
            "website/app",
            [
                "sh",
                "-c",
                "test ! -e /opt/serena && test ! -e /opt/ruby-lsp && test ! -e /opt/wcs/serena-start",
            ],
            "website-without-analysis-runtime",
        )
        execute(
            "website/target",
            [
                "sh",
                "-c",
                "grep -q 'proxy_set_header Origin $http_origin' /etc/nginx/homeland.conf "
                "&& grep -q 'proxy_set_header X-Forwarded-Proto $scheme' /etc/nginx/homeland.conf "
                "&& echo 'nginx forwards Origin and X-Forwarded-Proto'",
            ],
            "nginx-origin-headers",
        )
        execute(
            EXPORT_SELECTOR,
            [
                "bundle",
                "exec",
                "rails",
                "runner",
                "require 'sidekiq/cron'\n"
                "expected = %w[doorkeeper_cleanup notification_cleanup online_users_cleanup "
                "spam_cleanup update_user_stats]\n"
                "deadline = Time.now + 120\n"
                "loop do\n"
                "  names = Sidekiq::Cron::Job.all.map(&:name).sort\n"
                "  if (expected - names).empty?\n"
                "    puts names.join(',')\n"
                "    exit 0\n"
                "  end\n"
                "  abort \"cron jobs missing: #{(expected - names).inspect}\" if Time.now > deadline\n"
                "  sleep 2\n"
                "end\n",
            ],
            "sidekiq-cron-schedule",
        )

        state = exp(["status", str(EXPERIMENT)], "resident-status")
        website = next(p for p in state["projects"] if p["group"] == "website")
        assert {service["service"] for service in website["services"]} == {
            "target",
            "app",
            "worker",
            "database",
            "redis",
        }
        analysis = next(p for p in state["projects"] if p["group"] == "analysis")
        assert {service["service"] for service in analysis["services"]} == {"serena"}
        assert all(
            service["state"] == "running"
            for project in state["projects"]
            for service in project["services"]
        )

        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "business"],
            "http-business-mail-browser",
        )
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "browser"],
            "real-browser-roles",
        )
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "serena"],
            "serena-symbol",
        )

        execute(EXPORT_SELECTOR, ["sh", "/opt/wcs/export.sh"], "export-metadata")
        native_routes = execute(
            EXPORT_SELECTOR, ["bundle", "exec", "rails", "routes"], "native-routes"
        )
        native_text = Path(native_routes["stdout"]).read_text()
        (OUTPUT / "routes.native.txt").write_text(native_text)
        for fragment in (
            "/uploads/:path",
            "/sidekiq",
            "/pghero",
            "/exception-track",
            "/rucaptcha",
            "/notifications",
            "/api/v3/topics",
        ):
            assert fragment in native_text, fragment
        print(
            "[通过] 第二原生命令 rails routes 同时覆盖应用路由与四个挂载引擎。",
            flush=True,
        )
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
        assert "injected failure after route generation" in failure_stderr, (
            failure_stderr[-3000:]
        )
        assert export_hashes("export-hashes-after-failure") == hashes
        execute(
            EXPORT_SELECTOR,
            ["sh", "-c", "test -z \"$(ls -d /exports.staging.* 2>/dev/null)\""],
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
        assert first["report"] == second["report"]
        assert first["schema"]["tables"] == second["schema"]["tables"]
        for name in (
            "initial_rsg.json",
            "initial_variables.json",
            "provided_resource_values.json",
        ):
            assert (baseline / name).read_bytes() == (retry / name).read_bytes()
        print("[通过] 重试导出后五件套来自同一完整批次。", flush=True)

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
        exp(["stop", str(EXPERIMENT)], "stop")
        exp(["up", str(EXPERIMENT)], "resume")
        restart_website_app()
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
            "website/app",
            [
                "sh",
                "-c",
                "touch /exports/wcs-reset-marker "
                "/home/app/homeland/public/uploads/wcs-reset-marker",
            ],
            "write-reset-markers",
        )
        recreate()
        execute(
            EXPORT_SELECTOR,
            [
                "bundle",
                "exec",
                "rails",
                "runner",
                (SCENE / "inputs/check-initial.rb").read_text(),
            ],
            "initial-contract-after-recreate",
        )
        verify_source(
            SCENE, EXPERIMENT, execute, exp, "analysis/serena", label="recreated-source"
        )
        execute(
            "ground/ground",
            ["python3", "/workspace/check.py", "network"],
            "dns-after-recreate",
        )
        execute(
            "website/app",
            [
                "sh",
                "-c",
                "test ! -e /exports/wcs-reset-marker "
                "&& test ! -e /home/app/homeland/public/uploads/wcs-reset-marker "
                "&& echo 'container exports and uploads volume were reset'",
            ],
            "reset-files",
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
            by_service = {
                container.labels["com.docker.compose.service"]: container
                for container in containers
            }
            assert len(
                {
                    by_service[service].attrs["Image"]
                    for service in ("target", "app", "worker")
                }
            ) == 1, "target/app/worker 必须使用同一应用镜像"
            (target,) = [
                container
                for container in containers
                if container.labels["com.docker.compose.service"] == "target"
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
                    "endpoints": sum(
                        len(entry["methods"])
                        for entry in second["filtered"]["endpoints"]
                    ),
                    "exclusion_rules": len(second["report"]),
                },
                indent=2,
            )
        )
        print(
            "[通过] Homeland 真实功能、导出、双实例隔离与 down -v 重置已验证。\n"
            "[容器内访问] http://website.test\n"
            f"[输出] {OUTPUT}\n"
            f"[释放] uv run python {SCENE / 'reset.py'}",
            flush=True,
        )
    finally:
        logs()


if __name__ == "__main__":
    main()
