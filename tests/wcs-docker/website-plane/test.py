"""Build Plane's images and exercise one real, resettable adaptation scene.

The site is a multi-service Django/React/Celery/PostgreSQL application.  This
script inherits the repository .env resource pools and shared global ledger.

It keeps the environment alive until reset.py is executed, prints every WCS
command's human output, and validates the JSON/event representations produced by
the same single invocation.  Business evidence is produced by inputs/check.py
inside the ground container.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from ipaddress import ip_network
from pathlib import Path

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
SITE = REPO / "docker/websites/plane"
OUTPUT = SCENE / "output"
WORK = OUTPUT / "run"
EXPERIMENT = WORK / "experiment"
SECOND = WORK / "second"

sys.path.insert(0, str(SCENE.parents[1]))
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(SCENE / "inputs"))

from docker.errors import DockerException  # noqa: E402
from dotenv import dotenv_values  # noqa: E402
from export_publication_check import run_export  # noqa: E402
from wcs_recipe.yaml_io import dump_yaml, load_yaml  # noqa: E402
from wcs_resource_manager.connection import docker_connection  # noqa: E402

from image_support import ensure_images  # noqa: E402
from source_support import verify_source  # noqa: E402
from workspace_support import cli as run_cli  # noqa: E402
from workspace_support import describe, workspace_settings, write_workspace_settings, resource_ledger  # noqa: E402

SITE_ID = "plane"
BUILD_SERVICES = ("target", "api", "web", "admin", "space", "live", "serena")
# The export label lives on the Django service, not on the entry proxy.  The
# workflow must discover it from the label, and schema assertions use PostgreSQL.
EXPORT_SELECTOR = "website/api"
# The compiled Live entry writes its native router manifest into this private
# volume; the API service mounts the same volume read-only for the exporter.
LIVE_MANIFEST_PATH = "/var/lib/wcs/live-routes/live-routes.json"
DATABASE_IMAGE = "postgres:15.7-alpine"
_SETTINGS = workspace_settings(REPO)
SCENE_POOL = _SETTINGS.get("WCS_RESOURCE_IPV4_POOLS", "")
SCENE_PORTS = _SETTINGS.get("WCS_RESOURCE_HOST_PORT_RANGES", "")
PULL_IMAGES = (
    DATABASE_IMAGE,
    "valkey/valkey:7.2.11-alpine",
    "rabbitmq:3.13.6-management-alpine",
    "rustfs/rustfs@sha256:9ca9559533b537d10482fe923288b676ad08f92a7069d9a17327fbae3cab688b",
)
WEBSITE_SERVICES = {
    "target",
    "api",
    "worker",
    "beat",
    "migrator",
    "web",
    "admin",
    "space",
    "live",
    "database",
    "valkey",
    "rabbitmq",
    "minio",
}

SECOND_SOURCE = r'''
import json
import os
import re
import sys

sys.path.insert(0, "/code")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "plane.settings.production")
import django
django.setup()

from django.urls import URLPattern, URLResolver, get_resolver

_CONVERTER = re.compile(r"<(?:(?P<converter>[a-z_]+):)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)>")
_DRF_FORMAT_SUFFIX = re.compile(r"/?<drf_format_suffix:format>")
_REGEX_FORMAT_SUFFIX = re.compile(r"\\?\.\(\?P<format>\[a-z0-9\]\+\)/\?")
_REGEX_NAMED_GROUP = re.compile(r"\(\?P<(?P<name>[A-Za-z_][A-Za-z0-9_]*)>\[\^?/\.\]\+\)")


def normalize(route):
    path = route.replace("\\/", "/")
    path = path.replace("^", "").replace("$", "")
    path = _DRF_FORMAT_SUFFIX.sub("", path)
    path = _REGEX_FORMAT_SUFFIX.sub("/", path)
    path = _REGEX_NAMED_GROUP.sub(r":\1", path)
    path = _CONVERTER.sub(lambda match: ":" + match.group("name"), path)
    path = re.sub(r"/{2,}", "/", path)
    return "/" + path.lstrip("/")


def walk(patterns, prefix=""):
    for pattern in patterns:
        route = prefix + str(pattern.pattern)
        if isinstance(pattern, URLResolver):
            yield from walk(pattern.url_patterns, route)
        elif isinstance(pattern, URLPattern):
            yield pattern, route


leaves = list(walk(get_resolver().url_patterns))
print(json.dumps({
    "leaves": len(leaves),
    "paths": sorted({normalize(route) for _, route in leaves}),
    "names": sorted({pattern.name for pattern, _ in leaves if pattern.name}),
}))
'''

# The native attachment in inputs/check.py uses this stable filename.  The
# bucket listing runs inside each experiment's own api container, so the two
# same-domain instances are compared against their own RustFS service.
SITE_FILE_MARKER = "wcs-plane-file-marker"
BUCKET_LIST = r'''
import json
import os

import boto3

client = boto3.client(
    "s3",
    aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
    aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
    region_name=os.environ.get("AWS_REGION", "us-east-1"),
    endpoint_url=os.environ["AWS_S3_ENDPOINT_URL"],
    config=boto3.session.Config(signature_version="s3v4"),
)
response = client.list_objects_v2(Bucket=os.environ["AWS_S3_BUCKET_NAME"])
print(json.dumps([item["Key"] for item in response.get("Contents", [])]))
'''


# ---------------------------------------------------------------------------
# command plumbing
# ---------------------------------------------------------------------------


# The shared Docker inventory observer occasionally loses a container or
# network snapshot while eight adaptations render/start at the same time.  The
# resource manager raises `incomplete_docker_observation` from `observe()`
# *before* it executes the requested operation, so re-running the same CLI call
# has no business side effect.  Any other failure is re-raised immediately.
TRANSIENT_DOCKER_CODES = {"incomplete_docker_observation"}
# With eight adaptations rendering at once the daemon may report a container
# that another experiment removed between `list` and `inspect`.  That single
# inventory attempt then fails; the condition usually clears within seconds.
TRANSIENT_ATTEMPTS = 12


def transient_failure(label):
    path = OUTPUT / (label + ".json")
    if not path.exists():
        return False
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return any(
        (error or {}).get("code") in TRANSIENT_DOCKER_CODES
        for error in document.get("errors") or []
    )


def cli(module, arguments, label, expected=0):
    for attempt in range(1, TRANSIENT_ATTEMPTS + 1):
        try:
            data = run_cli(
                SCENE,
                module,
                [str(argument) for argument in arguments],
                label,
                expected,
                cwd=WORK,
            )["data"]
        except RuntimeError:
            if attempt == TRANSIENT_ATTEMPTS or not transient_failure(label):
                raise
            data = None
        else:
            if not transient_failure(label):
                return data
            if attempt == TRANSIENT_ATTEMPTS:
                raise RuntimeError(
                    label + ": Docker 观察竞态在重试后仍然失败"
                )
        # The expected-exit branch above (e.g. an injected export failure uses
        # expected=1) also lands here: only the observation code is retried,
        # and it fails before the command executes.
        print(
            "[重试] %s: 共享 Docker 观察竞态（incomplete_docker_observation），"
            "命令在观察阶段即失败、未执行业务；第 %d/%d 次。"
            % (label, attempt + 1, TRANSIENT_ATTEMPTS),
            flush=True,
        )
        time.sleep(min(6, 1 + attempt))


def exp(arguments, label, expected=0):
    return cli("wcs_exp", arguments, label, expected)


def docker_containers(client, **filters):
    """List containers without failing when another experiment removes one.

    The SDK's model layer inspects every listed id, so a container deleted
    between `list` and `inspect` raises NotFound.  Retry the whole listing.
    """
    for attempt in range(1, TRANSIENT_ATTEMPTS + 1):
        try:
            return client.containers.list(**filters)
        except DockerException:
            if attempt == TRANSIENT_ATTEMPTS:
                raise
            print(
                "[重试] Docker 容器列表在并发销毁期间出现异常，第 %d/%d 次。"
                % (attempt + 1, TRANSIENT_ATTEMPTS),
                flush=True,
            )
            time.sleep(min(6, 1 + attempt))


def execute_at(directory, service, argv, label, expected=0):
    try:
        data = exp(
            ["exec", str(directory), service, "--", *[str(argument) for argument in argv]],
            label,
            expected,
        )
    except RuntimeError:
        result_file = OUTPUT / (label + ".json")
        if result_file.exists():
            failed = json.loads(result_file.read_text()).get("data") or {}
            for key in ("stdout", "stderr"):
                if failed.get(key) and Path(failed[key]).exists():
                    print(Path(failed[key]).read_text(), end="", flush=True)
        raise
    for key in ("stdout", "stderr"):
        if data and data.get(key):
            print(Path(data[key]).read_text(), end="", flush=True)
    return data


def execute(service, argv, label, expected=0):
    return execute_at(EXPERIMENT, service, argv, label, expected)


def output_text(result, key="stdout"):
    path = result.get(key)
    return Path(path).read_text() if path and Path(path).exists() else ""


def check(mode):
    return execute("ground/ground", ["python3", "/workspace/check.py", mode], mode)


def bucket_keys(directory, label):
    """List the instance-owned object bucket from inside its own api service."""
    result = execute_at(
        directory, "website/api", ["python3", "-c", BUCKET_LIST], label
    )
    return json.loads(output_text(result).strip())


# ---------------------------------------------------------------------------
# preconditions
# ---------------------------------------------------------------------------




def inspect_pools():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    settings = workspace_settings(REPO)
    (OUTPUT / "pools.json").write_text(json.dumps(
        {key: value for key, value in settings.items() if key.startswith("WCS_RESOURCE_")},
        indent=2,
    ) + "\n")
    print(f"[资源池] 使用工作区 {SCENE_POOL} 与 {SCENE_PORTS}；由 render 分配可用资源。", flush=True)


# ---------------------------------------------------------------------------
# docker inspection
# ---------------------------------------------------------------------------


def render_projects():
    return {
        project["group"]: project["name"]
        for project in json.loads((OUTPUT / "render.json").read_text())["data"]["projects"]
    }


def project_containers(client, project):
    return docker_containers(
        client, all=True, filters={"label": "com.docker.compose.project=" + project}
    )


def container_snapshot(client, groups=None):
    state = {}
    for group, project in render_projects().items():
        if groups is not None and group not in groups:
            continue
        for container in project_containers(client, project):
            state[container.name] = {
                "id": container.id,
                "started_at": container.attrs["State"].get("StartedAt"),
                "restarts": container.attrs.get("RestartCount"),
            }
    return state


def inspect_runtime():
    projects = render_projects()
    evidence = {"projects": projects, "services": {}, "api_key_rate_limit": None}
    sources = set()
    with closing(docker_connection().client()) as client:
        website = {}
        for container in project_containers(client, projects["website"]):
            service = container.labels.get("com.docker.compose.service")
            website[service] = container.status
            if service not in ("migrator",):
                assert container.status == "running", (service, container.status)
            if service == "target":
                assert not container.attrs["HostConfig"].get("PortBindings"), (
                    "网站入口不得发布宿主端口"
                )
                assert not any(
                    (container.attrs["NetworkSettings"].get("Ports") or {}).values()
                ), "网站入口不得发布宿主端口"
            if service == "api":
                environment = dict(
                    item.split("=", 1)
                    for item in container.attrs["Config"]["Env"]
                    if "=" in item
                )
                evidence["api_key_rate_limit"] = environment.get("API_KEY_RATE_LIMIT")
            if service == "migrator":
                assert container.attrs["State"]["Status"] == "exited"
                assert container.attrs["State"]["ExitCode"] == 0, container.attrs["State"]
        assert set(website) == WEBSITE_SERVICES, sorted(set(website) ^ WEBSITE_SERVICES)
        evidence["services"]["website"] = website
        for group in ("analysis", "ground"):
            states = {}
            for container in project_containers(client, projects[group]):
                service = container.labels.get("com.docker.compose.service")
                states[service] = container.status
                if service == "serena" or (group == "ground" and service == "ground"):
                    mounts = [
                        mount
                        for mount in container.attrs["Mounts"]
                        if mount.get("Destination") == "/source"
                    ]
                    assert mounts, (group, service)
                    for mount in mounts:
                        assert mount.get("RW") is False, mount
                        sources.add(mount.get("Source"))
            evidence["services"][group] = states
    assert len(sources) == 1, sources
    evidence["source_mount"] = sources.pop()
    assert evidence["api_key_rate_limit"] == "600/minute", evidence["api_key_rate_limit"]
    (OUTPUT / "runtime-inspection.json").write_text(
        json.dumps(evidence, indent=2) + "\n"
    )


# ---------------------------------------------------------------------------
# setup and teardown
# ---------------------------------------------------------------------------


def setup():
    if WORK.exists():
        raise RuntimeError("请先执行 uv run python " + str(SCENE / "reset.py"))
    inspect_pools()
    builds = [
        (REPO / "docker/shared/compose.build.yaml", "coredns"),
        (REPO / "docker/shared/compose.build.yaml", "vnc"),
        *(
            (REPO / "docker/shared/mailu/compose.build.yaml", service)
            for service in ("mail", "resolver", "admin", "imap", "smtp")
        ),
        (REPO / "docker/ground/compose.build.yaml", "ground"),
        *((SITE / "compose.build.yaml", service) for service in BUILD_SERVICES),
    ]
    proxy = dotenv_values(REPO / ".env").get("WCS_PROXY_URL")
    native_proxy = (
        {
            key: proxy
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
        }
        if proxy
        else {}
    )
    previous = {key: os.environ.get(key) for key in native_proxy}
    os.environ.update(native_proxy)
    try:
        ensure_images(SCENE, builds, pulls=list(PULL_IMAGES))
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    WORK.mkdir(parents=True)
    write_workspace_settings(REPO, WORK)
    source = REPO / "experiments/testsuite/plane/adapt.yaml"
    recipe = load_yaml(source)
    for group, fragments in recipe["projects"].items():
        recipe["projects"][group] = [
            str((source.parent / fragment).resolve()) for fragment in fragments
        ]
    prepared = WORK / "experiment.yaml"
    prepared.write_text(dump_yaml(recipe))
    cli(
        "wcs_recipe.cli",
        ["assemble", str(prepared), "-dest", str(WORK / "assembled")],
        "assemble",
    )
    cli(
        "wcs_resource_manager",
        ["compose", "render", str(WORK / "assembled"), "-dest", str(EXPERIMENT)],
        "render",
    )
    live_up()


def live_up():
    """Run `wcs-exp up` once and prove an event is visible before it exits."""
    destination = OUTPUT / "up.json"
    events = OUTPUT / "up.events.jsonl"
    temporary = OUTPUT / "tmp"
    temporary.mkdir(exist_ok=True)
    command = [
        sys.executable,
        "-m",
        "wcs_exp",
        "up",
        str(EXPERIMENT),
        "-o",
        "human",
        "-o",
        "json=" + str(destination),
        "-o",
        "event=" + str(events),
    ]
    print("\n[人工输出] " + " ".join(command), flush=True)
    environment = dict(
        os.environ, TMPDIR=str(temporary), PYTHONDONTWRITEBYTECODE="1"
    )
    for attempt in range(1, TRANSIENT_ATTEMPTS + 1):
        if events.exists():
            events.unlink()
        with (OUTPUT / "up.stdout").open("w") as stdout, (
            OUTPUT / "up.stderr"
        ).open("w") as stderr:
            process = subprocess.Popen(
                command, cwd=WORK, env=environment, text=True, stdout=stdout, stderr=stderr
            )
            observed = None
            while process.poll() is None:
                if events.exists():
                    for line in events.read_text(encoding="utf-8").splitlines():
                        if not line.strip():
                            continue
                        try:
                            event = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if event.get("type") != "wcs.command.finished":
                            observed = event.get("type")
                            break
                    if observed:
                        break
                time.sleep(0.05)
            process.wait()
        print((OUTPUT / "up.stdout").read_text(), end="", flush=True)
        if (OUTPUT / "up.stderr").read_text():
            print((OUTPUT / "up.stderr").read_text(), end="", file=sys.stderr, flush=True)
        if process.returncode != 0 and attempt < TRANSIENT_ATTEMPTS and transient_failure("up"):
            print(
                "[重试] up: 共享 Docker 观察竞态（incomplete_docker_observation），"
                "第 %d/%d 次。" % (attempt + 1, TRANSIENT_ATTEMPTS),
                flush=True,
            )
            time.sleep(min(6, 1 + attempt))
            continue
        break
    assert process.returncode == 0, process.returncode
    assert observed, "没有在 wcs-exp up 结束前观察到实时事件"
    document = json.loads(destination.read_text(encoding="utf-8"))
    assert document.get("schema_version") == 2 and document.get("command") == "up"
    assert document.get("status") in ("ok", "partial") and not document.get("errors")
    rows = [
        json.loads(line)
        for line in events.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert rows[-1]["type"] == "wcs.command.finished"
    assert rows[-1]["data"] == {"exit_code": 0, "result": document}
    (OUTPUT / "live-events.json").write_text(
        json.dumps(
            {"observed_event_before_exit": observed, "finished_after_business": True},
            indent=2,
        )
        + "\n"
    )
    print(
        "[实时事件] up 结束前已观察到事件 " + observed + "，终态与 JSON 一致。",
        flush=True,
    )


def collect_evidence():
    if not (EXPERIMENT / "experiment.yaml").exists():
        return
    destination = OUTPUT / "evidence"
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


def logs():
    try:
        _collect_logs()
    except Exception as error:  # diagnostics must not mask the test result
        print("[日志] 收集容器日志失败：" + str(error), file=sys.stderr, flush=True)


def _collect_logs():
    path = OUTPUT / "render.json"
    if not path.exists():
        return
    data = json.loads(path.read_text()).get("data") or {}
    folder = OUTPUT / "containers"
    folder.mkdir(exist_ok=True, parents=True)
    with closing(docker_connection().client()) as client:
        for project in data.get("projects", []):
            for container in docker_containers(
                client,
                all=True,
                filters={"label": "com.docker.compose.project=" + project["name"]},
            ):
                try:
                    (folder / (container.name + ".log")).write_bytes(
                        container.logs(timestamps=True)
                    )
                except Exception as error:  # the container may be removed meanwhile
                    print(
                        "[日志] 跳过 " + container.name + "：" + str(error),
                        file=sys.stderr,
                        flush=True,
                    )


# ---------------------------------------------------------------------------
# inputs copied into ground
# ---------------------------------------------------------------------------


def copy_inputs(directory, suffix=""):
    pairs = [
        (REPO / "tests/website_checks.py", "/workspace/website_checks.py"),
        (SCENE / "inputs/check.py", "/workspace/check.py"),
        (SITE / "serena/probe.json", "/workspace/probe.json"),
    ]
    for index, (source, destination) in enumerate(pairs):
        exp(
            ["copy", "in", str(directory), "ground/ground", str(source), destination],
            "copy-%d%s" % (index, suffix),
        )


def copy_schema(directory, suffix=""):
    exp(
        [
            "copy",
            "in",
            str(directory),
            "ground/ground",
            str(EXPERIMENT / "exports/schema.json"),
            "/workspace/schema.json",
        ],
        "copy-schema" + suffix,
    )


# ---------------------------------------------------------------------------
# export bundle
# ---------------------------------------------------------------------------


def export_state(label):
    return output_text(
        execute(
            "website/api",
            [
                "sh",
                "-c",
                "if [ -e /exports ]; then readlink -f /exports; "
                "sha256sum /exports/endpoints.json /exports/schema.json "
                "/exports/initial_rsg.json /exports/initial_variables.json "
                "/exports/provided_resource_values.json; else echo ABSENT; fi",
            ],
            label,
        )
    )


def fail_export(variable, label, expected_code):
    result = execute(
        "website/api",
        ["sh", "-c", variable + "=1 sh /opt/wcs/export.sh"],
        label,
        1,
    )
    assert result, (label, "执行结果缺少 data")
    assert result.get("process_exit_code") == expected_code, (
        result.get("process_exit_code"),
        result,
    )


def run_default_export(label):
    for attempt in range(1, TRANSIENT_ATTEMPTS + 1):
        try:
            return _run_default_export(label)
        except Exception as error:
            # Prefect wraps the ResourceError in a FlowRunFailed whose text is
            # the human message, so match both the code and the message.
            text = str(error)
            transient = (
                "incomplete_docker_observation" in text
                or "complete inventory from the pinned daemon" in text
            )
            if attempt == TRANSIENT_ATTEMPTS or not transient:
                raise
            print(
                "[重试] %s: 导出 workflow 的 Docker 观察竞态，第 %d/%d 次；"
                "容器先写临时批次；宿主默认复制失败不保证回滚。"
                % (label, attempt + 1, TRANSIENT_ATTEMPTS),
                flush=True,
            )
            time.sleep(min(6, 1 + attempt))


def _run_default_export(label):
    document = run_export(
        EXPERIMENT,
        WORK,
        REPO,
        label,
        OUTPUT,
    )
    assert document["status"] == "ok", document
    result = document["result"]
    assert result["export"]["service"] == EXPORT_SELECTOR
    assert result["copy"]["service"] == EXPORT_SELECTOR
    print(
        "[导出发现] 默认 workflow 从 io.webclonesuite.export-inputs 标签选择 website/api。",
        flush=True,
    )
    return result


def validate_bundle(destination):
    import fnmatch

    destination = Path(destination)
    for name in (
        "initial_rsg.json",
        "initial_variables.json",
        "provided_resource_values.json",
    ):
        assert (destination / name).read_bytes() == (SITE / "input" / name).read_bytes(), name
    document = json.loads((destination / "endpoints.json").read_text())
    raw_document = json.loads((destination / "endpoints.raw.json").read_text())
    schema = json.loads((destination / "schema.json").read_text())
    assert document["website"] == "plane" and document["version"] == 1
    assert raw_document["website"] == "plane" and raw_document["version"] == 1
    raw_rows = raw_document["endpoints"]
    filtered = document["endpoints"]
    assert filtered and raw_rows
    rules = json.loads((SITE / "scripts/endpoint-exclusions.json").read_text())
    for rule in rules:
        assert any(
            fnmatch.fnmatchcase(row["path"], rule["path"]) for row in raw_rows
        ), "exclusion rule matched no native route: " + rule["path"]
    expected = {}
    for row in raw_rows:
        methods = list(row["methods"])
        for rule in rules:
            if fnmatch.fnmatchcase(row["path"], rule["path"]):
                removed = {method.upper() for method in rule.get("methods", methods)}
                methods = [method for method in methods if method.upper() not in removed]
        if methods:
            expected[row["path"]] = sorted(methods)
    actual = {row["path"]: sorted(row["methods"]) for row in filtered}
    assert actual == expected, sorted(set(actual) ^ set(expected))[:20]

    # Cross-service completeness: the separate Live Express service publishes
    # its native compiled-router manifest into the same batch.  The filtered
    # /live pairs must equal that manifest exactly, and the three public HTTP
    # operations must be present (the collaboration WebSocket is not HTTP).
    live_manifest = json.loads((destination / "live-routes.manifest.json").read_text())
    assert live_manifest.get("version") == 1, live_manifest.get("version")
    assert live_manifest.get("service") == "live", live_manifest.get("service")
    manifest_pairs = {
        (row["path"], method.upper())
        for row in live_manifest["endpoints"]
        for method in row["methods"]
    }
    filtered_live_pairs = {
        (row["path"], method.upper())
        for row in filtered
        if row.get("service") == "live"
        for method in row["methods"]
    }
    assert filtered_live_pairs == manifest_pairs, sorted(
        filtered_live_pairs ^ manifest_pairs
    )[:20]
    for required in (
        ("/live/health/", "GET"),
        ("/live/convert-document/", "POST"),
        ("/live/pdf-export/", "POST"),
    ):
        assert required in filtered_live_pairs, required
    assert not any(
        path.startswith("/live/collaboration") for path, _ in filtered_live_pairs
    ), "the collaboration WebSocket must not appear as an HTTP route"
    assert raw_document.get("services") == ["api", "live"], raw_document.get(
        "services"
    )
    assert document.get("services") == ["api", "live"], document.get("services")

    # Exclude only the invitation POST. Keep collection GET and detail GET/DELETE.
    invitation_collection = next(
        (
            row
            for row in filtered
            if row["path"]
            == "/api/workspaces/:slug/projects/:project_id/invitations/"
        ),
        None,
    )
    assert invitation_collection, "project invitation collection disappeared"
    assert "GET" in invitation_collection["methods"], invitation_collection
    assert "POST" not in invitation_collection["methods"], invitation_collection
    invitation_detail = next(
        (
            row
            for row in filtered
            if row["path"]
            == "/api/workspaces/:slug/projects/:project_id/invitations/:pk/"
        ),
        None,
    )
    assert invitation_detail, "project invitation detail disappeared"
    assert set(invitation_detail["methods"]) == {"GET", "DELETE"}, invitation_detail

    raw_by_path = {row["path"]: row for row in raw_rows}
    for row in filtered:
        original = raw_by_path[row["path"]]
        for key, value in row.items():
            if key not in ("methods", "path"):
                assert value == original.get(key), (row["path"], key)
    assert schema["version"] == 1 and schema["website"] == "plane"
    assert schema["database"]["engine"] == "postgresql"
    assert schema["database"]["name"] == "website"
    assert schema["tables"]
    for table in schema["tables"]:
        assert table.get("columns"), table.get("name")
    native_log = destination / "endpoints.native-generation.log"
    assert native_log.exists(), "native generation stderr audit file missing"
    print(
        "[导出包] %d 条原生路径经 %d 条规则筛除为 %d 条（API %d + Live %d）；"
        "Live path/method 与原生清单完全相等；schema 含 %d 张表；"
        "三份初始文件逐字节一致；原生 stderr 审计文件 %d 字节。"
        % (
            len(raw_rows),
            len(rules),
            len(filtered),
            len({row["path"] for row in filtered if row.get("service") == "api"}),
            len({row["path"] for row in filtered if row.get("service") == "live"}),
            len(schema["tables"]),
            native_log.stat().st_size,
        ),
        flush=True,
    )


def second_source_check(raw_rows, live_manifest):
    result = execute(
        "website/api", ["python3", "-c", SECOND_SOURCE], "endpoint-second-source"
    )
    document = json.loads(output_text(result))
    resolver_paths = set(document["paths"])
    exported_api_paths = {
        row["path"] for row in raw_rows if row.get("service") == "api"
    }
    assert exported_api_paths == resolver_paths, sorted(
        exported_api_paths ^ resolver_paths
    )[:20]
    resolver_names = set(document["names"])
    exported_names = {
        row["name"]
        for row in raw_rows
        if row.get("service") == "api" and row.get("name")
    }
    assert exported_names <= resolver_names, sorted(exported_names - resolver_names)[:20]

    manifest_pairs = {
        (row["path"], method.upper())
        for row in live_manifest["endpoints"]
        for method in row["methods"]
    }
    exported_live_pairs = {
        (row["path"], method.upper())
        for row in raw_rows
        if row.get("service") == "live"
        for method in row["methods"]
    }
    assert exported_live_pairs == manifest_pairs, sorted(
        exported_live_pairs ^ manifest_pairs
    )[:20]
    for required in (
        ("/live/health/", "GET"),
        ("/live/convert-document/", "POST"),
        ("/live/pdf-export/", "POST"),
    ):
        assert required in exported_live_pairs, required
    assert not any(
        path.startswith("/live/collaboration") for path, _ in exported_live_pairs
    ), "the collaboration WebSocket must not appear as an HTTP route"
    assert live_manifest.get("service") == "live"
    assert live_manifest.get("endpoints"), live_manifest

    (OUTPUT / "endpoint-second-source.json").write_text(
        json.dumps(
            {
                "django_resolver_leaf_patterns": document["leaves"],
                "django_resolver_paths": len(resolver_paths),
                "exported_api_paths": len(exported_api_paths),
                "django_path_sets_equal": True,
                "resolver_names": len(resolver_names),
                "exported_names": len(exported_names),
                "exported_names_missing_from_resolver": [],
                "live_manifest_endpoints": len(live_manifest["endpoints"]),
                "live_manifest_pairs": len(manifest_pairs),
                "exported_live_pairs": len(exported_live_pairs),
                "live_sets_equal": True,
                "live_base_path": live_manifest.get("base_path"),
                "live_required_operations": [
                    {"path": path, "method": method}
                    for path, method in (
                        ("/live/health/", "GET"),
                        ("/live/convert-document/", "POST"),
                        ("/live/pdf-export/", "POST"),
                    )
                ],
            },
            indent=2,
        )
        + "\n"
    )
    print(
        "[第二来源] Django resolver 叶子 %d 个、规范化路径 %d 条与导出 API 路径完全相等；"
        "Live 原生清单 %d 条端点、%d 个 path/method 与导出的 /live 完全相等。"
        % (
            document["leaves"],
            len(resolver_paths),
            len(live_manifest["endpoints"]),
            len(manifest_pairs),
        ),
        flush=True,
    )


def export_checks(initial=False):
    if initial:
        print(
            "[测试] 首次导出失败注入：生成后失败，交付目录必须完全不存在。",
            flush=True,
        )
        fail_export("WCS_EXPORT_FAIL_AFTER_ROUTES", "export-first-fail-after-routes", 23)
        assert export_state("export-first-state").strip() == "ABSENT"

    result = run_default_export("export-workflow")
    destination = Path(result["copy"]["destination"])
    if not destination.is_absolute():
        destination = WORK / destination
    if not destination.exists():
        destination = EXPERIMENT / "exports"
    validate_bundle(destination)
    bundle_manifest = json.loads(
        (destination / "live-routes.manifest.json").read_text()
    )
    live_manifest = json.loads(
        output_text(
            execute(
                "website/api",
                ["cat", LIVE_MANIFEST_PATH],
                "live-manifest",
            )
        )
    )
    assert live_manifest.get("service") == "live", live_manifest.get("service")
    assert live_manifest.get("base_path") == bundle_manifest.get("base_path"), (
        live_manifest.get("base_path"),
        bundle_manifest.get("base_path"),
    )
    assert live_manifest.get("endpoints") == bundle_manifest.get("endpoints"), (
        "the published Live manifest differs from the running Live service manifest"
    )
    raw_rows = json.loads((destination / "endpoints.raw.json").read_text())["endpoints"]
    second_source_check(raw_rows, live_manifest)

    before = export_state("export-state-before-failures")
    assert before.strip() != "ABSENT"
    fail_export("WCS_EXPORT_FAIL_AFTER_ROUTES", "export-fail-after-routes", 23)
    assert export_state("export-state-after-routes-failure") == before
    fail_export("WCS_EXPORT_FAIL_BEFORE_PUBLISH", "export-fail-before-publish", 24)
    assert export_state("export-state-before-publish-failure") == before

    # Failure injected immediately after the symlink rename must leave the new
    # complete batch readable; export_state hashes every contract file, so a
    # dangling /exports or a partially removed stage fails the command.
    fail_export("WCS_EXPORT_FAIL_AFTER_PUBLISH", "export-fail-after-publish", 25)
    after_publish_failure = export_state("export-state-after-publish-failure")
    assert after_publish_failure.strip() != "ABSENT"
    after_publish_batch = after_publish_failure.splitlines()[0]
    assert after_publish_batch != before.splitlines()[0]

    # Container failure checks above are still meaningful. The unchanged host
    # collector is a direct, nontransactional copy: do not inject a destructive
    # host-copy fault into this retained export or claim rollback protection.
    retried = run_default_export("export-workflow-retry")
    retried_destination = Path(retried["copy"]["destination"])
    if not retried_destination.is_absolute():
        retried_destination = WORK / retried_destination
    if not retried_destination.exists():
        retried_destination = EXPERIMENT / "exports"
    validate_bundle(retried_destination)
    same_batch = output_text(
        execute(
            "website/api",
            [
                "sh",
                "-c",
                "for name in endpoints.json endpoints.raw.json "
                "live-routes.manifest.json schema.json "
                "initial_rsg.json initial_variables.json "
                "provided_resource_values.json; do "
                "dirname $(readlink -f /exports/$name); done | sort -u",
            ],
            "export-last-batch",
        )
    ).strip().splitlines()
    assert len(same_batch) == 1, same_batch

    copy_schema(EXPERIMENT)
    check("schema")
    (OUTPUT / "export-evidence.json").write_text(
        json.dumps(
            {
                "batch": same_batch[0],
                "fail_after_routes_exit": 23,
                "fail_before_publish_exit": 24,
                "fail_after_publish_exit": 25,
                "old_batch_unchanged": True,
                "after_publish_failure_left_complete_batch": True,
                "host_copy_transactional": False,
                "native_generation_log_retained": True,
                "services": ["api", "live"],
                "live_manifest_endpoints": len(live_manifest["endpoints"]),
                "live_manifest_pairs": sum(
                    len(row["methods"]) for row in live_manifest["endpoints"]
                ),
                "live_manifest_matches_running_service": True,
                "project_invitation_collection_get_retained": True,
                "project_invitation_collection_post_excluded": True,
                "project_invitation_detail_get_delete_retained": True,
                "first_failure_had_no_package": initial,
            },
            indent=2,
        )
        + "\n"
    )


# ---------------------------------------------------------------------------
# isolation, persistence and partial reset
# ---------------------------------------------------------------------------


def mail_counts(directory, label):
    result = execute_at(
        directory,
        "ground/ground",
        ["python3", "/workspace/check.py", "mail"],
        label,
    )
    return json.loads(output_text(result).strip())


def ledger_borrowings(directories):
    path = resource_ledger(WORK)
    if path is None or not path.exists():
        return None
    with sqlite3.connect("file:%s?mode=ro" % path, uri=True) as ledger:
        placeholders = ",".join("?" for _ in directories)
        return ledger.execute(
            "SELECT count(*) FROM borrowings WHERE workspace IN (%s)" % placeholders,
            tuple(str(directory.resolve()) for directory in directories),
        ).fetchone()[0]


def isolation():
    print(
        "[测试] 同一 assembled 渲染第二实例；同域名、同初始账号同时运行，业务数据相互隔离。",
        flush=True,
    )
    cli(
        "wcs_resource_manager",
        ["compose", "render", str(WORK / "assembled"), "-dest", str(SECOND)],
        "render-second",
    )
    with closing(docker_connection().client()) as client:
        before = container_snapshot(client, groups=None)
    exp(["up", str(SECOND)], "up-second")
    with closing(docker_connection().client()) as client:
        while_running = container_snapshot(client, groups=None)
    assert while_running == before, "启动第二实例改变了第一实例的容器"
    copy_inputs(SECOND, "-second")
    execute_at(
        SECOND,
        "ground/ground",
        ["python3", "/workspace/check.py", "fresh"],
        "second-fresh",
    )
    execute_at(
        SECOND,
        "ground/ground",
        ["python3", "/workspace/check.py", "file_absent"],
        "second-file-absent",
    )
    first_files = bucket_keys(EXPERIMENT, "bucket-first")
    second_files = bucket_keys(SECOND, "bucket-second")
    assert any(SITE_FILE_MARKER in key for key in first_files), first_files
    assert not second_files, second_files
    first = mail_counts(EXPERIMENT, "mail-first")
    second = mail_counts(SECOND, "mail-second")
    assert first["admin"] > 0, first
    assert second["admin"] == 0 and second["member"] == 0 and second["invitee"] == 0, second
    check("persistent")
    result = exp(["destroy", str(SECOND)], "reset-second")
    assert result["reservation_state"] == "released"
    with closing(docker_connection().client()) as client:
        for project in json.loads((OUTPUT / "render-second.json").read_text())["data"][
            "projects"
        ]:
            filters = {"label": "com.docker.compose.project=" + project["name"]}
            assert not docker_containers(client, all=True, filters=filters)
            assert not client.networks.list(filters=filters)
            assert not client.volumes.list(filters=filters)
    with closing(docker_connection().client()) as client:
        after = container_snapshot(client, groups=None)
    assert after == before, "第二实例销毁后第一实例容器发生变化"
    assert ledger_borrowings([SECOND]) == 0
    (OUTPUT / "isolation.json").write_text(
        json.dumps(
            {
                "both_instances_running": True,
                "same_domain_and_accounts": True,
                "first_mailbox": first,
                "second_mailbox": second,
                "first_file_objects": len(first_files),
                "second_file_objects": len(second_files),
                "native_file_isolated": True,
                "first_containers_unchanged": True,
                "second_borrowings_released": True,
            },
            indent=2,
        )
        + "\n"
    )
    print(
        "[通过] 第二实例 fresh 初始化成功且邮箱为空；第一实例业务与会话保留，容器未变。",
        flush=True,
    )


def persistent_phase():
    exp(["stop", str(EXPERIMENT)], "stop")
    exp(["up", str(EXPERIMENT)], "resume")
    check("persistent")
    check("file_present")
    keys = bucket_keys(EXPERIMENT, "bucket-after-stop-up")
    assert any(SITE_FILE_MARKER in key for key in keys), keys
    print(
        "[通过] stop/up 后修改的密码、资料、标记、成员、token 与原生附件均保留。",
        flush=True,
    )


def recreate():
    print(
        "[测试] 仅对 website 执行 docker compose down -v；其他 project、Hub 与 Serena 缓存必须保留。",
        flush=True,
    )
    execute(
        "analysis/serena",
        [
            "/opt/serena/bin/python",
            "-c",
            "from pathlib import Path; "
            "Path('/var/lib/wcs/serena/wcs-reset-marker').write_text('retained')",
        ],
        "analysis-write-reset-marker",
    )
    retained_groups = {
        group for group in render_projects() if group != "website"
    }
    with closing(docker_connection().client()) as client:
        before = container_snapshot(client, groups=retained_groups)
        hub_name = load_yaml(EXPERIMENT / "infra.compose.yaml")["networks"]["hub"][
            "name"
        ]
        hub_id = client.networks.get(hub_name).id
    logs()
    command = [
        "docker",
        "compose",
        "-f",
        str(EXPERIMENT / "website.compose.yaml"),
        "down",
        "-v",
    ]
    print("[Docker] " + " ".join(command), flush=True)
    result = subprocess.run(
        command, check=False, text=True, capture_output=True
    )
    (OUTPUT / "down-website.log").write_text(result.stdout + result.stderr)
    print(result.stdout, result.stderr, end="", flush=True)
    result.check_returncode()
    with closing(docker_connection().client()) as client:
        website_project = render_projects()["website"]
        assert not client.volumes.list(
            filters={"label": "com.docker.compose.project=" + website_project}
        )
    exp(["up", str(EXPERIMENT)], "recreate-up")
    execute(
        "analysis/serena",
        [
            "/opt/serena/bin/python",
            "-c",
            "from pathlib import Path; "
            "assert Path('/var/lib/wcs/serena/wcs-reset-marker').read_text() == 'retained'; "
            "print('Serena cache retained')",
        ],
        "analysis-cache-retained",
    )
    with closing(docker_connection().client()) as client:
        after = container_snapshot(client, groups=retained_groups)
        assert after == before, "网站重置不得重启或重建其他 project"
        assert client.networks.get(hub_name).id == hub_id
    check("fresh")
    check("file_absent")
    after_reset_files = bucket_keys(EXPERIMENT, "bucket-after-reset")
    assert not after_reset_files, after_reset_files
    check("serena")
    verify_source(SCENE, EXPERIMENT, execute, exp, "analysis/serena", label="recreated-source")
    mail = mail_counts(EXPERIMENT, "mail-after-reset")
    assert mail["admin"] > 0 and mail["invitee"] > 0, mail
    assert output_text(
        execute(
            "website/api",
            ["sh", "-c", "test ! -e /exports && echo absent"],
            "exports-absent-after-reset",
        )
    ).strip() == "absent"
    export_checks(initial=True)
    (OUTPUT / "partial-reset.json").write_text(
        json.dumps(
            {
                "website_volumes_removed": True,
                "other_projects_unchanged": True,
                "hub_unchanged": True,
                "serena_cache_retained": True,
                "mail_retained": mail,
                "native_file_absent_after_reset": True,
                "object_bucket_empty_after_reset": True,
            },
            indent=2,
        )
        + "\n"
    )
    print(
        "[通过] website 数据已重置；其他 project、Hub、邮件与 Serena 缓存保留，导入包重新生成。",
        flush=True,
    )


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def main():
    describe(
        SCENE,
        "Plane 多服务源码构建、DNS/PostgreSQL、预置账号与工作区 seed、issue/cycle、"
        "注册/邀请/密码重置真实邮件与浏览器链接、API v1 token、真实浏览器排除项、"
        "Python+TypeScript Serena、默认标签导出与失败保护、stop/up、第二实例隔离及 down -v 重置。",
    )
    print(
        f"[资源] 工作区全局借贷表、{SCENE_POOL}、端口 {SCENE_PORTS}；"
        "仅释放本场景实验，不发布网站宿主端口。",
        flush=True,
    )
    setup()
    try:
        copy_inputs(EXPERIMENT)
        verify_source(SCENE, EXPERIMENT, execute, exp, "analysis/serena")
        check("network")
        inspect_runtime()
        check("live")
        check("business")
        check("browser")
        check("project_members_browser")
        check("serena")
        export_checks(initial=True)
        isolation()
        persistent_phase()
        recreate()
        collect_evidence()
        print(
            "[通过] Plane 全部验收。\n"
            "[容器内访问] http://website.test（仅在实验网络，不发布宿主端口）\n"
            "[证据] " + str(OUTPUT) + "\n"
            "[释放] uv run python " + str(SCENE / "reset.py"),
            flush=True,
        )
    finally:
        try:
            collect_evidence()
        except Exception as error:  # keep the diagnostic logs even when a check failed
            print("[证据] 复制 ground 证据失败：" + str(error), file=sys.stderr, flush=True)
        logs()


if __name__ == "__main__":
    main()
