"""Build missing images and exercise a real ODD Platform adapt experiment."""

import fnmatch
import hashlib
import json
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import (
    ATTACHMENT_CONTENT,
    DATABASE,
    DEPENDENCY_IMAGES,
    EXPORT_FILES,
    EXPORT_SELECTOR,
    EXPERIMENT,
    OUTPUT,
    REPO,
    SCENE,
    WORK,
    cli,
    execute,
    exp,
    isolation,
    logs,
    recreate,
    setup,
)
from source_support import verify_source

SITE = REPO / "docker/websites/odd-platform"
INITIAL_FILES = (
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
REQUIRED_ENDPOINTS = [
    ("GET", "/api/identity/whoami"),
    ("GET", "/api/features/active"),
    ("GET", "/api/directory"),
    ("GET", "/api/datasources"),
    ("POST", "/api/datasources"),
    ("GET", "/api/terms"),
    ("POST", "/api/terms"),
    ("POST", "/api/search"),
    ("GET", "/api/dataentities/{data_entity_id}"),
    ("POST", "/api/dataentities/{data_entity_id}/terms"),
    ("GET", "/api/dataentities/{data_entity_id}/alerts"),
    ("GET", "/api/dataentities/{data_entity_id}/attachments"),
    ("GET", "/api/dataentities/{data_entity_id}/lineage/upstream"),
    ("GET", "/api/dataentities/{data_entity_id}/lineage/downstream"),
    ("GET", "/api/dataentities/{data_entity_id}/files/uploads"),
    ("POST", "/api/dataentities/{data_entity_id}/files/uploads"),
    ("PUT", "/api/dataentities/{data_entity_id}/files/uploads/{upload_id}"),
    ("POST", "/api/dataentities/{data_entity_id}/files/uploads/{upload_id}/chunks"),
    ("GET", "/api/dataentities/{data_entity_id}/files/{file_id}"),
    ("POST", "/ingestion/entities"),
    ("POST", "/ingestion/datasources"),
    ("POST", "/ingestion/alert/alertmanager"),
]
REQUIRED_TABLES = (
    "data_entity",
    "data_entity_to_term",
    "lineage",
    "file",
    "term",
    "alert",
    "data_source",
    "namespace",
    "dataset_field",
    "role",
    "policy",
    "search_entrypoint",
)


def copy_inputs():
    for source, name in (
        (REPO / "tests/website_checks.py", "website_checks.py"),
        (SCENE / "inputs/check.py", "check.py"),
        (SITE / "serena/probe.json", "probe.json"),
    ):
        exp(
            ["copy", "in", str(EXPERIMENT), "ground/ground", str(source), f"/workspace/{name}"],
            "copy-" + Path(name).stem,
        )


def check(mode, label=None):
    execute("ground/ground", ["python3", "/workspace/check.py", mode], label or mode)


def probe_receipts():
    receipts = {}
    for language, relative_path in (
        ("java", "odd-platform-api/src/main/java/org/opendatadiscovery/oddplatform/service/AlertServiceImpl.java"),
        ("typescript", "odd-platform-ui/src/lib/hooks/useAppDateTime.ts"),
    ):
        result = execute(
            "analysis/serena",
            ["cat", f"/opt/wcs/serena-probe-{('ts' if language == 'typescript' else 'java')}.json"],
            f"build-probe-{language}",
        )
        receipt = json.loads(Path(result["stdout"]).read_text())
        assert receipt["project_root"] == "/source", receipt
        assert receipt["data_folder"] == "/var/lib/wcs/serena", receipt
        assert receipt["indexed_files"] > 0, receipt
        assert any("cache" in item for item in receipt["cache_files"]), receipt
        expected = hashlib.sha256((SITE / "src" / relative_path).read_bytes()).hexdigest()
        assert receipt["source_sha256"] == expected, language
        receipts[language] = {
            "indexed_files": receipt["indexed_files"],
            "cache_files": len(receipt["cache_files"]),
        }
    return receipts


def canonical(path):
    return re.sub(r"\{[^/{}]+\}|:[A-Za-z_][A-Za-z_0-9]*", "{}", path)


def static_operations():
    document = yaml.safe_load(
        (SITE / "src/odd-platform-specification/openapi.yaml").read_text()
    )
    operations = []
    for path, item in document["paths"].items():
        for method, operation in item.items():
            if method.upper() in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
                operations.append(
                    {
                        "path": path,
                        "method": method.upper(),
                        "operation_id": operation.get("operationId"),
                    }
                )
    assert len(operations) == 198, len(operations)
    return operations


def filter_rules():
    rules = json.loads((SITE / "scripts/endpoint-exclusions.json").read_text())
    assert rules, "the site must declare its exclusion rules"
    return rules


def validate_bundle(destination):
    missing = [name for name in EXPORT_FILES if not (destination / name).is_file()]
    assert not missing, f"export bundle is missing {missing}"
    for name in INITIAL_FILES:
        assert (destination / name).read_bytes() == (SITE / "input" / name).read_bytes(), (
            name,
            "is not byte-identical with the adapter input",
        )
    endpoints = json.loads((destination / "endpoints.json").read_text())["endpoints"]
    raw = json.loads((destination / "endpoints.raw.json").read_text())["endpoints"]
    assert endpoints and raw
    seen = set()
    for row in endpoints:
        assert row["path"].startswith("/"), row["path"]
        assert row["methods"], row
        assert set(row["methods"]) == set(row["operations"]), row["path"]
        for method in row["methods"]:
            assert method in ("GET", "POST", "PUT", "DELETE", "PATCH"), method
            key = (row["path"], method)
            assert key not in seen, key
            seen.add(key)

    rules = filter_rules()
    absent_rules = [rule for rule in rules if rule.get("static_absent")]

    def feature_gated(operation):
        return any(
            fnmatch.fnmatchcase(operation["path"], rule["path"])
            and operation["method"] in {method.upper() for method in rule.get("methods", [])}
            for rule in absent_rules
        )

    report = json.loads((destination / "endpoint-filter-report.json").read_text())
    assert [item["path"] for item in report] == [rule["path"] for rule in rules]
    for rule, effect in zip(rules, report):
        if effect["matched_routes"] < 1 or effect["removed_methods"] < 1:
            # A static_absent rule documents a feature-gated route that is absent from the
            # live document; there is nothing for the shared filter to remove.
            assert rule.get("static_absent"), (rule["path"], effect)
            continue
        for row in raw:
            if not fnmatch.fnmatchcase(row["path"], rule["path"]):
                continue
            kept = next(
                (item for item in endpoints if item["path"] == row["path"]), None
            )
            remaining = set(row["methods"]) - set(rule["methods"])
            if remaining:
                assert kept and remaining <= set(kept["methods"]), row["path"]
            else:
                assert kept is None or not kept["methods"], row["path"]
    kept = {(row["path"], method) for row in endpoints for method in row["methods"]}
    for method, path in REQUIRED_ENDPOINTS:
        assert (path, method) in kept, f"required endpoint {method} {path} is missing"

    coverage = json.loads((destination / "native-coverage.json").read_text())
    assert coverage["missing_from_live"] == [], coverage["missing_from_live"]
    declared_absent = {
        f"{operation['method']} {operation['path']}"
        for operation in static_operations()
        if feature_gated(operation)
    }
    assert set(coverage.get("expected_absent_by_feature") or []) == declared_absent, (
        coverage.get("expected_absent_by_feature"),
        declared_absent,
    )
    raw_identities = {
        operation.get("operation_id")
        for row in raw
        for operation in row["operations"].values()
        if operation.get("operation_id")
    }
    raw_pairs = {(canonical(row["path"]), method) for row in raw for method in row["methods"]}
    absent = [
        operation
        for operation in static_operations()
        if not feature_gated(operation)
        and operation["operation_id"] not in raw_identities
        and (canonical(operation["path"]), operation["method"]) not in raw_pairs
    ]
    assert not absent, f"static contract operations missing from the live inventory: {absent[:5]}"

    schema = json.loads((destination / "schema.json").read_text())
    assert schema["website"] == "odd-platform"
    assert schema["database"]["engine"] == "postgresql"
    tables = {table["name"]: table for table in schema["tables"]}
    assert len(tables) >= 60, len(tables)
    for name in REQUIRED_TABLES:
        assert name in tables, f"schema is missing {name}"
    for name, columns, primary in (
        ("data_entity", {"id", "oddrn", "external_name", "data_source_id"}, ["id"]),
        (
            "lineage",
            {"parent_oddrn", "child_oddrn", "establisher_oddrn"},
            ["parent_oddrn", "child_oddrn", "establisher_oddrn"],
        ),
        ("file", {"id", "name", "path", "data_entity_id"}, ["id"]),
        (
            "data_entity_to_term",
            {"data_entity_id", "term_id", "is_description_link"},
            ["data_entity_id", "term_id", "is_description_link"],
        ),
    ):
        documented = {column["name"] for column in tables[name]["columns"]}
        assert columns <= documented, (name, sorted(columns - documented))
        assert tables[name]["primary_key"] == primary, (name, tables[name]["primary_key"])
    return {
        "routes": len(endpoints),
        "raw_routes": len(raw),
        "tables": len(tables),
        "static_operations": len(static_operations()),
        "initial_files": list(INITIAL_FILES),
    }


def export_and_validate():
    print(
        "[测试] 导出原生输入包：springdoc 分组文档 + PostgreSQL 目录 + 三份初始 JSON，并做独立对照与失败保护。",
        flush=True,
    )
    execute(EXPORT_SELECTOR, ["sh", "/opt/wcs/export.sh"], "export-metadata")
    destination = WORK / "exports"
    destination.mkdir(exist_ok=True)
    exp(
        ["copy", "out", str(EXPERIMENT), EXPORT_SELECTOR, "/exports/.", str(destination)],
        "copy-metadata",
    )
    summary = validate_bundle(destination)
    print(
        f"[通过] {summary['routes']} 条筛除后路由（原始 {summary['raw_routes']}），{summary['tables']} 张表，静态契约 {summary['static_operations']} 个 operation 全部出现在运行时清单。",
        flush=True,
    )

    # The schema document is compared with the live catalogs in the ground container.
    exp(
        [
            "copy",
            "in",
            str(EXPERIMENT),
            "ground/ground",
            str(destination / "schema.json"),
            "/workspace/schema.json",
        ],
        "copy-schema",
    )
    check("schema")

    # Failure protection: an injected mid-export failure must leave the bundle untouched.
    execute(
        EXPORT_SELECTOR,
        ["sh", "-c", "cd /exports && sha256sum * > /tmp/wcs-export-hashes.before"],
        "export-hash-baseline",
    )
    batches_before = execute(
        EXPORT_SELECTOR,
        ["sh", "-c", "ls -d /var/lib/wcs-exports/batch.* 2>/dev/null | wc -l"],
        "batch-count-baseline",
    )
    batch_count = Path(batches_before["stdout"]).read_text().strip()
    failed = execute(
        EXPORT_SELECTOR,
        ["sh", "-c", "WCS_EXPORT_FAIL_AFTER_ROUTES=1 sh /opt/wcs/export.sh"],
        "export-failure-injection",
        expected=1,
    )
    assert failed["process_exit_code"] == 1, failed
    execute(
        EXPORT_SELECTOR,
        ["sh", "-c", "cd /exports && sha256sum -c /tmp/wcs-export-hashes.before"],
        "export-unchanged-after-failure",
    )
    batches_after = execute(
        EXPORT_SELECTOR,
        ["sh", "-c", "ls -d /var/lib/wcs-exports/batch.* 2>/dev/null | wc -l"],
        "batch-count-after-failure",
    )
    assert Path(batches_after["stdout"]).read_text().strip() == batch_count, (
        "a failed export must not leave a staging batch behind"
    )

    # A failed copy-out must not touch the host bundle either.
    before = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in destination.iterdir()
    }
    exp(
        [
            "copy",
            "out",
            str(EXPERIMENT),
            EXPORT_SELECTOR,
            "/nonexistent-wcs-export/.",
            str(WORK / "failed-copy"),
        ],
        "copy-failure",
        expected=1,
    )
    assert {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in destination.iterdir()
    } == before

    execute(EXPORT_SELECTOR, ["sh", "/opt/wcs/export.sh"], "export-retry")
    retry = WORK / "exports-retry"
    retry.mkdir(exist_ok=True)
    exp(
        ["copy", "out", str(EXPERIMENT), EXPORT_SELECTOR, "/exports/.", str(retry)],
        "copy-metadata-retry",
    )
    try:
        validate_bundle(retry)
        retried = True
    except AssertionError as error:
        (OUTPUT / "retry-validation-error.txt").write_text(str(error))
        retried = False
    assert retried, "the retried bundle did not validate; see retry-validation-error.txt"
    first_endpoints = json.loads((destination / "endpoints.json").read_text())["endpoints"]
    retry_endpoints = json.loads((retry / "endpoints.json").read_text())["endpoints"]
    assert [(row["path"], row["methods"]) for row in first_endpoints] == [
        (row["path"], row["methods"]) for row in retry_endpoints
    ]
    first_tables = {
        table["name"]
        for table in json.loads((destination / "schema.json").read_text())["tables"]
    }
    retry_tables = {
        table["name"]
        for table in json.loads((retry / "schema.json").read_text())["tables"]
    }
    assert first_tables == retry_tables
    print(
        "[通过] 注入失败与 copy out 失败都保留上一有效输入包；重试后的路由、schema 与初始 JSON 同一批次一致。",
        flush=True,
    )
    return summary


def image_initial_inputs():
    """The image ships byte-identical copies of the three adapter inputs."""
    result = execute(
        EXPORT_SELECTOR,
        ["sh", "-c", "sha256sum /opt/wcs/input/*.json"],
        "image-initial-inputs",
    )
    shipped = {}
    for line in Path(result["stdout"]).read_text().splitlines():
        digest, _, path = line.partition("  ")
        if path.strip():
            shipped[Path(path.strip()).name] = digest.strip()
    for name in INITIAL_FILES:
        expected = hashlib.sha256((SITE / "input" / name).read_bytes()).hexdigest()
        assert shipped.get(name) == expected, (name, shipped.get(name), expected)
    print(
        "[通过] 镜像内 /opt/wcs/input 的三份初始 JSON 与适配目录逐字节一致。",
        flush=True,
    )


def resident_topology():
    state = exp(["status", str(EXPERIMENT)], "resident-status")
    website = next(project for project in state["projects"] if project["group"] == "website")
    analysis = next(
        project for project in state["projects"] if project["group"] == "analysis"
    )
    assert {service["service"] for service in website["services"]} == {
        "database",
        "target",
    }, website
    assert {service["service"] for service in analysis["services"]} == {"serena"}, analysis
    assert all(
        service["state"] == "running"
        for project in state["projects"]
        for service in project["services"]
    ), state
    project = website["name"]
    observed = cli(
        "wcs_resource_manager", ["compose", "actual", project], "actual-topology"
    )
    assert all(
        mount["type"] != "bind" or mount["read_only"]
        for container in observed["containers"]
        for mount in container["mounts"]
    ), "网站不应使用可写宿主机挂载"

    from contextlib import closing

    from wcs_resource_manager.connection import docker_connection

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
        assert not target.attrs["HostConfig"].get("PortBindings"), (
            "网站必须只在实验网络内访问，不得发布宿主端口"
        )
        assert not any(target.attrs["NetworkSettings"]["Ports"].values())
    print(
        "[通过] website 仅含 target/database，analysis 单独运行 serena；未发布宿主端口，无写宿主 bind。",
        flush=True,
    )


def main():
    print(
        "[测试] ODD Platform 源码构建、LOGIN_FORM 登录、目录/实体/术语/血缘/附件、告警邮件、"
        "浏览器前端、Java+TypeScript Serena、原生导出、持久化与独立重置。",
        flush=True,
    )
    print(
        f"[范围] target + database（PostgreSQL 16，库/用户 {DATABASE['name']}/{DATABASE['user']}），"
        f"导出 selector {EXPORT_SELECTOR}，依赖镜像 {DEPENDENCY_IMAGES}；"
        "资源池与借贷表沿用仓库 .env 配置。",
        flush=True,
    )
    setup()
    try:
        copy_inputs()
        verify_source(SCENE, EXPERIMENT, execute, exp, "analysis/serena")
        receipts = probe_receipts()
        print(
            f"[通过] 构建回执：Java/TypeScript 均有索引与缓存（{receipts}）。",
            flush=True,
        )
        check("network")
        check("business")
        check("frontend")
        check("serena")

        execute(
            EXPORT_SELECTOR,
            [
                "sh",
                "-c",
                f"test -n \"$(find /data/attachments -type f 2>/dev/null)\" "
                f"&& grep -rlq '{ATTACHMENT_CONTENT}' /data/attachments",
            ],
            "attachment-on-disk",
        )
        execute(
            EXPORT_SELECTOR,
            ["sh", "-c", "test ! -e /opt/serena && test ! -e /opt/wcs/serena-start"],
            "website-without-analysis-runtime",
        )
        export_and_validate()
        resident_topology()
        image_initial_inputs()

        execute(
            EXPORT_SELECTOR,
            ["sh", "-c", "touch /exports/wcs-reset-marker /data/attachments/wcs-reset-marker"],
            "write-reset-markers",
        )
        exp(["stop", str(EXPERIMENT)], "stop")
        exp(["up", str(EXPERIMENT)], "resume")
        check("persistent")
        check("serena", "serena-after-restart")
        execute(
            EXPORT_SELECTOR,
            ["sh", "-c", "test -f /exports/endpoints.json"],
            "export-survives-stop-up",
        )

        isolation()
        check("persistent", "first-instance-persistent-after-second-fresh")

        recreate()
        execute(
            EXPORT_SELECTOR,
            [
                "sh",
                "-c",
                "test ! -e /exports/wcs-reset-marker "
                "&& test ! -e /data/attachments/wcs-reset-marker "
                "&& echo 'container exports and attachment volume were reset'",
            ],
            "reset-markers-gone",
        )
        check("fresh")
        check("serena", "serena-after-recreate")

        destination = OUTPUT / "run/evidence"
        destination.mkdir(parents=True, exist_ok=True)
        exp(
            [
                "copy",
                "out",
                str(EXPERIMENT),
                "ground/ground",
                "/workspace/results/.",
                str(destination),
            ],
            "copy-evidence",
        )
        (OUTPUT / "verification.json").write_text(
            json.dumps(
                {
                    "passed": True,
                    "site": "odd-platform",
                    "login": "native LOGIN_FORM wcs_owner",
                    "seed": "administrator account only; no business seed imported",
                    "export": EXPORT_SELECTOR,
                    "container_url": "http://website.test",
                    "host_ports_published": False,
                    "source_verified": True,
                    "build_receipts": receipts,
                    "evidence": str(destination),
                },
                indent=2,
            )
        )
        print(
            "[通过] ODD Platform 全部验收通过。\n"
            "[容器内访问] http://website.test（从 ground 或 VNC 桌面浏览器打开）\n"
            f"[输出] {OUTPUT}\n"
            f"[释放] uv run python {SCENE / 'reset.py'}",
            flush=True,
        )
    finally:
        logs()


if __name__ == "__main__":
    main()
