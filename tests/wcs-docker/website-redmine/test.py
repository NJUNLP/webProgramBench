"""Build missing images and exercise a real Redmine 7 experiment.

Declared scope (not inherited from WebsiteScene defaults):

* build services: shared coredns/vnc/Mailu/ground, Redmine ``target`` and
  ``serena``; the website runs only ``target`` and PostgreSQL ``database``;
* dependency image: ``postgres:17-bookworm``;
* export service: ``website/target`` discovered through
  ``io.webclonesuite.export-inputs`` (never passed explicitly);
* resource pool and global ledger: inherited from the repository .env;
* business capabilities: Redmine native project records, self-registration
  with administrator activation, Reporter/Manager permissions, Mailu SMTP and
  the password-reset HTTP link, attachments and native previews.
"""

import fnmatch
import hashlib
import json
import subprocess
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from support import (  # noqa: E402
    BUSINESS_CAPABILITIES,
    DATABASE,
    DEPENDENCY_IMAGES,
    EXPERIMENT,
    EXPORT_SELECTOR,
    LIVE_EVENTS,
    OUTPUT,
    REPO,
    RESOURCE_POOL,
    SCENE,
    SITE,
    WORK,
    cli,
    execute,
    exp,
    logs,
    projects,
    recreate,
    setup,
)
from source_support import verify_source  # noqa: E402

INPUT_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
BUNDLE_FILES = (
    "endpoints.json",
    "endpoints.raw.json",
    "endpoint-filter-report.json",
    "schema.json",
    "native-generation.log",
) + INPUT_FILES


def copy_inputs(experiment, selector):
    fixtures = OUTPUT / "fixtures"
    subprocess.run(
        ["uv", "run", "--script", str(SCENE / "inputs/attachments.py"), str(fixtures)],
        check=True,
    )
    exp(
        ["copy", "in", str(experiment), selector,
         str(SCENE / "inputs/browser_reset.py"), "/workspace/browser_reset.py"],
        "copy-browser-reset",
    )
    exp(
        [
            "copy",
            "in",
            str(experiment),
            selector,
            str(SCENE / "inputs/check.py"),
            "/workspace/check.py",
        ],
        "copy-check",
    )
    exp(
        [
            "copy",
            "in",
            str(experiment),
            selector,
            str(SITE / "input/provided_resource_values.json"),
            "/workspace/values.json",
        ],
        "copy-values",
    )
    exp(
        [
            "copy",
            "in",
            str(experiment),
            selector,
            str(SITE / "serena/probe.json"),
            "/workspace/probe.json",
        ],
        "copy-probe",
    )
    exp(
        [
            "copy",
            "in",
            str(experiment),
            selector,
            str(fixtures),
            "/workspace/fixtures",
        ],
        "copy-fixtures",
    )


def initial_contract(label):
    script = (SCENE / "inputs/check-initial.rb").read_text()
    result = execute(
        "website/target",
        [
            "gosu",
            "redmine",
            "env",
            "WCS_PROVIDED_VALUES=/opt/wcs/input/provided_resource_values.json",
            "bundle",
            "exec",
            "rails",
            "runner",
            script,
        ],
        label,
    )
    document = json.loads(Path(result["stdout"]).read_text().strip().splitlines()[-1])
    values = json.loads(
        (SITE / "input/provided_resource_values.json").read_text()
    )["resources"]["InitialAdministratorAccount"]
    assert document["ok"] and document["database"] == "PostgreSQL"
    assert document["projects"] == 0
    assert document["administrator"] == values["INITIAL_ADMIN_LOGIN"]
    return document


def run_export():
    """Actual shared service-omitted workflow; never downgrade to raw copy."""
    from export_workflow import invoke
    result = invoke(EXPERIMENT, WORK, OUTPUT / "native-export")
    return [{"mode": "native Prefect shared export workflow (service omitted)",
             "data": result["data"]}]


def verify_bundle():
    bundle = EXPERIMENT / "exports"
    missing = [name for name in BUNDLE_FILES if not (bundle / name).is_file()]
    assert not missing, missing
    for name in INPUT_FILES:
        assert (bundle / name).read_bytes() == (SITE / "input" / name).read_bytes(), name
    raw_document = json.loads((bundle / "endpoints.raw.json").read_text())
    filtered_document = json.loads((bundle / "endpoints.json").read_text())
    report = json.loads((bundle / "endpoint-filter-report.json").read_text())
    schema = json.loads((bundle / "schema.json").read_text())
    assert raw_document["website"] == filtered_document["website"] == "redmine"
    raw = raw_document["endpoints"]
    filtered = filtered_document["endpoints"]
    assert raw and filtered
    rules = json.loads((SITE / "scripts/endpoint-exclusions.json").read_text())

    expected = []
    for row in raw:
        methods = list(row["methods"])
        for rule in rules:
            if fnmatch.fnmatchcase(row["path"], rule["path"]):
                removed = {method.upper() for method in rule.get("methods", methods)}
                methods = [method for method in methods if method.upper() not in removed]
        if methods:
            expected.append((row["path"], tuple(methods)))
    actual = [(row["path"], tuple(row["methods"])) for row in filtered]
    assert sorted(expected) == sorted(actual)

    for index, rule in enumerate(rules):
        matched = [row for row in raw if fnmatch.fnmatchcase(row["path"], rule["path"])]
        assert matched, f"exclusion rule #{index} {rule['path']} matched nothing"
        entry = report["rules"][index]
        assert entry["matched_endpoints"] >= 1
        assert entry["removed_methods"] >= 1

    by_path = {}
    for row in raw:
        by_path.setdefault(row["path"], []).append(row)
    for row in filtered:
        candidates = by_path[row["path"]]
        assert any(
            all(
                row.get(key) == original.get(key)
                for key in ("name", "verb", "path_spec", "defaults", "requirements")
            )
            for original in candidates
        ), row["path"]

    retained = {
        ("/users/:user_id/memberships", "POST"),
        ("/users/:user_id/memberships/:id", "PATCH"),
        ("/users/:user_id/memberships/:id", "PUT"),
        ("/users/:user_id/memberships/:id", "DELETE"),
        ("/groups/:group_id/memberships", "POST"),
        ("/groups/:group_id/memberships/:id", "PATCH"),
        ("/groups/:group_id/memberships/:id", "DELETE"),
        ("/custom_fields/:custom_field_id/enumerations", "PUT"),
        ("/custom_fields/:custom_field_id/enumerations/:id", "DELETE"),
        ("/auth_sources/:id", "PATCH"),
        ("/auth_sources/:id", "PUT"),
        ("/auth_sources/:id", "DELETE"),
    }
    available = {(row["path"], method) for row in filtered for method in row["methods"]}
    assert retained <= available, sorted(retained - available)

    assert schema["database"]["engine"] == "postgresql"
    assert schema["database"]["name"] == "website"
    assert len(schema["tables"]) > 0
    assert {"users", "projects", "issues", "attachments"} <= {
        table["name"] for table in schema["tables"]
    }

    rendered = (EXPERIMENT / "website.compose.yaml").read_text()
    labelled = [
        line
        for line in rendered.splitlines()
        if "io.webclonesuite.export-inputs" in line
    ]
    assert labelled and all("true" in line for line in labelled), labelled
    document = {
        "raw_endpoints": len(raw),
        "filtered_endpoints": len(filtered),
        "exclusion_rules": len(rules),
        "tables": len(schema["tables"]),
        "three_initial_files_byte_identical": True,
        "raw_metadata_retained": True,
        "partial_rule_methods_retained": sorted(f"{m} {p}" for p, m in retained),
        "export_labels": labelled,
    }
    print(
        f"[通过] 原生导出 {len(raw)} 条 raw / {len(filtered)} 条筛除后路由，"
        f"{len(rules)} 条排除规则全部命中，{len(schema['tables'])} 张表，三份初始 JSON 逐字节一致。",
        flush=True,
    )
    return document


def export_hashes(label):
    result = execute(
        "website/target",
        [
            "sh",
            "-c",
            "cd /exports && sha256sum "
            "endpoints.json endpoints.raw.json endpoint-filter-report.json "
            "schema.json initial_rsg.json initial_variables.json "
            "provided_resource_values.json native-generation.log",
        ],
        label,
    )
    return Path(result["stdout"]).read_text()


def staging_directories():
    result = execute(
        "website/target",
        [
            "sh",
            "-c",
            "ls -d /exports.staging.* /exports.previous.* 2>/dev/null || echo none",
        ],
        "export-staging",
    )
    return Path(result["stdout"]).read_text().strip()


def atomicity():
    bundle = EXPERIMENT / "exports"
    before = export_hashes("export-hashes-before")
    after_routes = execute(
        "website/target",
        ["sh", "-c", "WCS_EXPORT_FAIL_AFTER_ROUTES=1 sh /opt/wcs/export.sh"],
        "export-fail-after-routes",
        expected=1,
    )
    assert after_routes["process_exit_code"] != 0
    assert export_hashes("export-hashes-after-routes") == before
    assert staging_directories() == "none"
    before_publish = execute(
        "website/target",
        ["sh", "-c", "WCS_EXPORT_FAIL_BEFORE_PUBLISH=1 sh /opt/wcs/export.sh"],
        "export-fail-before-publish",
        expected=1,
    )
    assert before_publish["process_exit_code"] != 0
    assert export_hashes("export-hashes-before-publish") == before
    assert staging_directories() == "none"
    retry = execute(
        "website/target", ["sh", "/opt/wcs/export.sh"], "export-retry"
    )
    summary = json.loads(Path(retry["stdout"]).read_text().strip().splitlines()[-1])
    assert summary["status"] == "published"
    assert summary["publication"] in {
        "renameat2-RENAME_EXCHANGE",
        "rename-degraded",
        "rename-created",
        "rename-empty-bootstrap",
    }
    after = export_hashes("export-hashes-after-retry")
    assert after != before
    for name in BUNDLE_FILES:
        assert (bundle / name).exists()
    for name in INPUT_FILES:
        assert (bundle / name).read_bytes() == (SITE / "input" / name).read_bytes()
    destination = WORK / "exports-retry"
    destination.mkdir(exist_ok=True)
    exp(
        [
            "copy",
            "out",
            str(EXPERIMENT),
            "website/target",
            "/exports/.",
            str(destination),
        ],
        "copy-metadata-retry",
    )
    for name in BUNDLE_FILES:
        assert (destination / name).is_file(), name
    for name in INPUT_FILES:
        assert (destination / name).read_bytes() == (SITE / "input" / name).read_bytes()
    document = {
        "fail_after_routes_kept_previous_bundle": True,
        "fail_before_publish_kept_previous_bundle": True,
        "staging_directories_removed": True,
        "retry_batch_complete": True,
        "publication": summary["publication"],
        "summary": summary,
        "downstream_consumers_started": False,
    }
    print(
        f"[通过] 导出失败保护：两个注入点均保留旧包且无暂存残留；重试发布方式 {summary['publication']}。",
        flush=True,
    )
    return document


def target_runtime():
    expected = hashlib.sha256(
        (SITE / "src/app/models/user.rb").read_bytes()
    ).hexdigest()
    result = execute(
        "website/target",
        ["sha256sum", "/usr/src/redmine/app/models/user.rb"],
        "target-source",
    )
    assert Path(result["stdout"]).read_text().split()[0] == expected
    execute(
        "website/target",
        ["sh", "-c", "test ! -e /opt/serena && test ! -e /opt/ruby-lsp && echo 'no analysis runtime in target'"],
        "target-without-analysis-runtime",
    )
    puma = execute(
        "website/target",
        [
            "sh",
            "-c",
            # Match the rewritten Puma/Rails process title ("puma 8.0.2 ..."),
            # not any process that merely mentions "rails server" in its
            # arguments: the scanning shell itself contains that literal text
            # in its own cmdline and runs as root, which would otherwise make
            # the check select a root process.
            r"""for p in /proc/[0-9]*; do
  [ "$p" = "/proc/$$" ] && continue
  if grep -qaE '^(puma|rails) ' "$p/cmdline" 2>/dev/null; then
    sed -n 's/^Uid:[[:space:]]*\([0-9]*\).*/\1/p' "$p/status"
    break
  fi
done""",
        ],
        "target-process-user",
    )
    puma_uid = Path(puma["stdout"]).read_text().strip()
    redmine_uid = Path(
        execute("website/target", ["gosu", "redmine", "id", "-u"], "redmine-uid")["stdout"]
    ).read_text().strip()
    assert puma_uid and puma_uid == redmine_uid and puma_uid != "0", (
        puma_uid,
        redmine_uid,
    )

    from contextlib import closing

    from wcs_resource_manager.connection import docker_connection

    project = next(p["name"] for p in projects() if p["group"] == "website")
    with closing(docker_connection().client()) as client:
        containers = client.containers.list(
            filters={
                "label": [
                    f"com.docker.compose.project={project}",
                    "com.docker.compose.service=target",
                ]
            }
        )
        assert len(containers) == 1
        target = containers[0]
        assert not target.attrs["HostConfig"].get("PortBindings")
        assert not any(target.attrs["NetworkSettings"]["Ports"].values())
        state = exp(["status", str(EXPERIMENT)], "resident-status")
        website = next(p for p in state["projects"] if p["group"] == "website")
        assert {service["service"] for service in website["services"]} == {
            "database",
            "target",
        }
        analysis = next(p for p in state["projects"] if p["group"] == "analysis")
        assert {service["service"] for service in analysis["services"]} == {"serena"}
        assert all(
            service["state"] == "running"
            for project_state in state["projects"]
            for service in project_state["services"]
        )
    return {
        "source_sha256": expected,
        "puma_user": "redmine",
        "host_ports_published": False,
        "website_services": ["database", "target"],
    }


def serena_build_probe():
    expected = hashlib.sha256(
        (SITE / "src/app/models/user.rb").read_bytes()
    ).hexdigest()
    result = execute(
        "analysis/serena", ["cat", "/opt/wcs/serena-probe.json"], "build-probe"
    )
    receipt = json.loads(Path(result["stdout"]).read_text())
    assert receipt["project_root"] == "/source"
    assert receipt["data_folder"] == "/var/lib/wcs/serena"
    assert receipt["symbol"] == "User/salt_password"
    assert receipt["source_sha256"] == expected
    assert receipt["indexed_files"] > 0
    assert any("cache" in item for item in receipt["cache_files"])
    return {"indexed_files": receipt["indexed_files"], "source_sha256": expected}


def isolation():
    print(
        "[测试] 同一 assembled 同时启动第二实例；同域名、同初始账号，业务数据相互隔离。",
        flush=True,
    )
    other = WORK / "second"
    cli(
        "wcs_resource_manager",
        ["compose", "render", str(WORK / "assembled"), "-dest", str(other)],
        "render-second",
    )
    exp(["up", str(other)], "up-second")
    copy_inputs(other, "ground/ground")
    exp(
        [
            "exec",
            str(other),
            "ground/ground",
            "--",
            "python3",
            "/workspace/check.py",
            "fresh",
        ],
        "second-fresh",
    )
    exp(
        [
            "exec",
            str(other),
            "ground/ground",
            "--",
            "python3",
            "/workspace/check.py",
            "isolate",
        ],
        "second-isolate",
    )
    execute("ground/ground", ["python3", "/workspace/check.py", "persistent"], "persistent")
    second_evidence = WORK / "evidence-second"
    second_evidence.mkdir(exist_ok=True)
    exp(
        [
            "copy",
            "out",
            str(other),
            "ground/ground",
            "/workspace/results/.",
            str(second_evidence),
        ],
        "copy-second-evidence",
    )
    print(
        "[通过] 第二实例使用同一 website.test 与初始管理员同时运行，项目/用户互不可见。",
        flush=True,
    )


def main():
    print(
        "[测试] Redmine 7：源码构建、PostgreSQL 17、DNS、管理员登录、项目/issue/wiki/news/document/forum/time entry/附件、"
        "公开注册→管理员激活→Reporter/Manager 权限、Mailu 邮件与密码重置 HTTP 链接、被排除功能、JSON 边界、"
        "原生导出与失败保护、Serena、stop/up 保留、website down -v 重置及双实例隔离。",
        flush=True,
    )
    print(
        f"[声明] 数据库 {DATABASE['image']}（{DATABASE['engine']}，{DATABASE['name']}）；"
        f"导出 selector {EXPORT_SELECTOR}；依赖镜像 {', '.join(DEPENDENCY_IMAGES)}；"
        f"资源池 {RESOURCE_POOL['ipv4']} 端口 {RESOURCE_POOL['host_ports']}；"
        f"业务能力：{'; '.join(BUSINESS_CAPABILITIES)}。",
        flush=True,
    )
    setup()
    assert LIVE_EVENTS.get("up"), "up 事件必须在业务命令结束前可见"
    try:
        copy_inputs(EXPERIMENT, "ground/ground")
        print("[测试] 构建期 Serena 在线/断网真实符号 probe 与完整源码挂载。", flush=True)
        probe = serena_build_probe()
        verify_source(SCENE, EXPERIMENT, execute, exp, "analysis/serena")
        initial = initial_contract("initial-contract")
        execute("ground/ground", ["python3", "/workspace/check.py", "network"], "network")
        execute("ground/ground", ["python3", "/workspace/check.py", "business"], "business")
        assert LIVE_EVENTS.get("business"), "业务命令的事件必须在命令结束前可见"
        execute("ground/ground", ["python3", "/workspace/check.py", "excluded"], "excluded")
        execute("ground/ground", ["python3", "/workspace/check.py", "api"], "api-boundary")
        execute("ground/ground", ["python3", "/workspace/check.py", "serena"], "serena")

        print(
            "[测试] 默认导出入口不传 service，应由 Compose 标签发现 website/target。",
            flush=True,
        )
        workflows = run_export()
        bundle = verify_bundle()
        exp(
            [
                "copy",
                "in",
                str(EXPERIMENT),
                "ground/ground",
                str(EXPERIMENT / "exports"),
                "/workspace/exports",
            ],
            "copy-exports",
        )
        execute("ground/ground", ["python3", "/workspace/check.py", "schema"], "schema")
        atomic = atomicity()
        runtime = target_runtime()

        exp(["stop", str(EXPERIMENT)], "stop")
        exp(["up", str(EXPERIMENT)], "resume")
        execute(
            "ground/ground", ["python3", "/workspace/check.py", "persistent"], "persistent-step"
        )
        isolation()

        print(
            "[测试] 单独重建 website（down -v）；其他 project、Hub 和 Serena 索引必须保留。",
            flush=True,
        )
        recreate()
        initial_after = initial_contract("initial-contract-after-recreate")
        execute("ground/ground", ["python3", "/workspace/check.py", "fresh"], "fresh")
        execute("ground/ground", ["python3", "/workspace/check.py", "network"], "network-after-recreate")
        execute("ground/ground", ["python3", "/workspace/check.py", "serena"], "serena-after-recreate")
        verify_source(
            SCENE, EXPERIMENT, execute, exp, "analysis/serena", label="recreated-source"
        )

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
        verification = {
            "passed": True,
            "url": "http://website.test",
            "declarations": {
                "database": DATABASE,
                "dependency_images": list(DEPENDENCY_IMAGES),
                "export_selector": EXPORT_SELECTOR,
                "resource_pool": RESOURCE_POOL,
                "business_capabilities": list(BUSINESS_CAPABILITIES),
            },
            "images": {
                "target": "wcs/website-redmine:0.1.0",
                "serena": "wcs/website-redmine-serena:0.1.0",
                "database": DATABASE["image"],
            },
            "export": {"workflows": workflows, "bundle": bundle, **atomic},
            "serena": probe,
            "runtime": runtime,
            "initial_state": initial,
            "initial_state_after_recreate": initial_after,
            "host_ports_published": False,
            "business_evidence": str(evidence),
        }
        (OUTPUT / "verification.json").write_text(
            json.dumps(verification, ensure_ascii=False, indent=2)
        )
        print(
            f"[通过] Redmine 真实功能、导出、Serena、重置和双实例隔离已验证。\n"
            f"[容器内访问] http://website.test（账号 {json.loads((SITE / 'input/provided_resource_values.json').read_text())['resources']['InitialAdministratorAccount']['INITIAL_ADMIN_LOGIN']}）\n"
            f"[输出] {OUTPUT}\n"
            f"[容器保留] 请执行 uv run python {SCENE / 'reset.py'} 释放本场景环境。",
            flush=True,
        )
    finally:
        logs()


if __name__ == "__main__":
    main()
