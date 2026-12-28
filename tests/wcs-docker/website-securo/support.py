"""Securo scene mechanics; artifacts and resources belong to this workspace.

The shared :class:`tests.website_scene.WebsiteScene` helper cannot be reused
as-is for Securo:

* its ``SITES`` tuple drives the resource pool and has no ``securo`` entry;
* it only builds ``target``/``serena`` (Securo also needs the ``api`` image,
  which target's health check waits on);
* it pulls ``postgres:16-bookworm`` (Securo migrations require pgvector and
  pgcrypto, so the image must be ``pgvector/pgvector:pg16``);
* it does not declare the Redis dependency or the Celery worker/scheduler;
* it exports from ``website/target`` (Securo exports from ``website/api``,
  where Python and psql live).

This module declares those choices explicitly. It mirrors the standalone
scene organisation used by Homeland: the experiment is assembled and
rendered from ``experiments/testsuite/securo/adapt.yaml`` into this scene's
own ``output/run`` directory with its own resource ledger and an independent
IPv4 pool.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values
from wcs_recipe.yaml_io import dump_yaml, load_yaml
from wcs_resource_manager.connection import docker_connection

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
OUTPUT = SCENE / "output"
WORK = OUTPUT / "run"
EXPERIMENT = WORK / "experiment"
SECOND = WORK / "second"

# Explicit site declaration used by test.py.
BUILD_SERVICES = [
    (REPO / "docker/websites/securo/compose.build.yaml", "target"),
    (REPO / "docker/websites/securo/compose.build.yaml", "api"),
    (REPO / "docker/websites/securo/compose.build.yaml", "serena"),
]
DEPENDENCY_IMAGES = ["pgvector/pgvector:pg16", "redis:8-alpine"]
EXPORT_SELECTOR = "website/api"
EXPORT_FILES = (
    "endpoints.json",
    "endpoints.raw.json",
    "endpoints.registry.json",
    "native-coverage.json",
    "openapi.native.json",
    "native-generation.log",
    "endpoints.registry.log",
    "schema.json",
    "schema-crosscheck.json",
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
DATABASE = {"image": "pgvector/pgvector:pg16", "name": "website", "user": "website"}
RESOURCE_POOL = "10.243.0.0/16"
HOST_PORT_RANGE = "63000-63999"
WEBSITE_SERVICES = {"target", "api", "worker", "scheduler", "database", "redis"}
INVENTORY_RACE_CODES = {"incomplete_docker_observation"}
INVENTORY_ATTEMPTS = 4
INVENTORY_RETRY_DELAY = 3.0

sys.path.insert(0, str(SCENE.parents[1]))
from image_support import ensure_images  # noqa: E402
from workspace_support import cli as run_cli  # noqa: E402


def cli(module, arguments, label, expected=0):
    """Run one WCS command, retrying only the daemon-inventory race.

    The shared daemon is used by other experiments on the same host. When a
    container they own disappears between ``docker ps`` and ``docker inspect``,
    the resource manager reports ``incomplete_docker_observation`` and fails
    closed. That is not a workspace defect, so the scene retries the same
    command (read-only or idempotent here) a bounded number of times.
    """
    import time

    for attempt in range(1, INVENTORY_ATTEMPTS + 1):
        try:
            return _cli_once(module, arguments, label, expected)
        except RuntimeError:
            if attempt == INVENTORY_ATTEMPTS or not _inventory_race(label):
                raise
            print(
                f"[重试] {label}: Docker 清单在并发容器变更中不完整，"
                f"第 {attempt} 次重试。",
                flush=True,
            )
            for suffix in ("json", "events.jsonl"):
                (OUTPUT / f"{label}.{suffix}").unlink(missing_ok=True)
            time.sleep(INVENTORY_RETRY_DELAY)
    raise AssertionError("unreachable")


def _inventory_race(label):
    path = OUTPUT / f"{label}.json"
    try:
        document = json.loads(path.read_text())
    except (OSError, ValueError):
        return False
    return any(
        isinstance(error, dict)
        and error.get("code") in INVENTORY_RACE_CODES
        for error in document.get("errors") or []
    )


def _cli_once(module, arguments, label, expected):
    if label not in ("up", "up-second"):
        return run_cli(SCENE, module, arguments, label, expected, cwd=WORK)["data"]
    import threading
    import time

    observed = {}
    stopped = threading.Event()

    def watch():
        while not stopped.wait(0.1):
            events = OUTPUT / (label + ".events.jsonl")
            result = OUTPUT / (label + ".json")
            if events.exists() and not result.exists():
                try:
                    rows = [
                        json.loads(line)
                        for line in events.read_text().splitlines()
                    ]
                    if any(row["type"] == "wcs.command.progress" for row in rows):
                        observed.update(
                            progress_visible_before_result_file=True,
                            event_count=len(rows),
                        )
                        return
                except (ValueError, OSError):
                    pass

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        data = run_cli(SCENE, module, arguments, label, expected, cwd=WORK)["data"]
    finally:
        stopped.set()
        thread.join()
    assert observed, "No live progress event was observed before the final JSON result"
    (OUTPUT / (label + "-live-observation.json")).write_text(
        json.dumps(observed, indent=2) + "\n"
    )
    return data


def exp(arguments, label, expected=0):
    return cli("wcs_exp", arguments, label, expected)


def execute(service, argv, label, expected=0):
    try:
        data = exp(["exec", str(EXPERIMENT), service, "--", *argv], label, expected)
    except RuntimeError:
        result_file = OUTPUT / f"{label}.json"
        if result_file.exists():
            failed = json.loads(result_file.read_text()).get("data") or {}
            for key in ("stdout", "stderr"):
                if failed.get(key) and Path(failed[key]).exists():
                    print(Path(failed[key]).read_text(), end="", flush=True)
        raise
    for key in ("stdout", "stderr"):
        if data.get(key):
            print(Path(data[key]).read_text(), end="", flush=True)
    return data


def _enter_work():
    if WORK.exists():
        raise RuntimeError(f"请先运行 {SCENE / 'reset.py'}")
    WORK.mkdir(parents=True)
    (WORK / ".env").write_text(
        "WCS_RESOURCE_STATE_DIR=./state\n"
        f"WCS_RESOURCE_IPV4_POOLS={RESOURCE_POOL}\n"
        f"WCS_RESOURCE_HOST_PORT_RANGES={HOST_PORT_RANGE}\n"
        "WCS_RESOURCE_DEFAULT_SUBNET_PREFIX=28\n"
    )
    proxy = dotenv_values(REPO / ".env").get("WCS_PROXY_URL")
    if proxy:
        with (WORK / ".env").open("a") as stream:
            stream.write(f"WCS_PROXY_URL={proxy}\n")


def _recipe():
    source = REPO / "experiments/testsuite/securo/adapt.yaml"
    recipe = load_yaml(source)
    for group, fragments in recipe["projects"].items():
        recipe["projects"][group] = [
            str((source.parent / fragment).resolve()) for fragment in fragments
        ]
    recipe.pop("providers", None)
    prepared = WORK / "experiment.yaml"
    prepared.write_text(dump_yaml(recipe))
    return prepared


def setup():
    """Build missing product images, render and start the adapt experiment."""
    if WORK.exists():
        raise RuntimeError(f"请先运行 {SCENE / 'reset.py'}")
    builds = [
        (REPO / "docker/shared/compose.build.yaml", "coredns"),
        (REPO / "docker/shared/compose.build.yaml", "vnc"),
        *(
            (REPO / "docker/shared/mailu/compose.build.yaml", service)
            for service in ("mail", "resolver", "admin", "imap", "smtp")
        ),
        (REPO / "docker/ground/compose.build.yaml", "ground"),
        *BUILD_SERVICES,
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
    with patch.dict(os.environ, native_proxy):
        ensure_images(SCENE, builds, pulls=DEPENDENCY_IMAGES)
    _enter_work()
    prepared = _recipe()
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
    exp(["up", str(EXPERIMENT)], "up")


def logs():
    for render_name in ("render.json", "render-second.json"):
        path = OUTPUT / render_name
        if not path.exists():
            continue
        data = json.loads(path.read_text()).get("data")
        if not data:
            continue
        folder = OUTPUT / "containers"
        folder.mkdir(exist_ok=True)
        with closing(docker_connection().client()) as client:
            for project in data["projects"]:
                for container in client.containers.list(
                    all=True,
                    filters={"label": f"com.docker.compose.project={project['name']}"},
                ):
                    (folder / f"{container.name}.log").write_bytes(
                        container.logs(timestamps=True)
                    )


def isolation():
    """Render and start a second instance from the same assembled directory.

    Both instances use the same domain and seed credentials but have their own
    private network, database, Redis and attachment volume. ``fresh`` runs in
    the second ground while the first instance keeps its business marker.
    """
    print(
        "[测试] 同一 assembled 渲染第二实例：同域名、同初始账号，数据库/Redis/附件相互隔离。",
        flush=True,
    )
    cli(
        "wcs_resource_manager",
        ["compose", "render", str(WORK / "assembled"), "-dest", str(SECOND)],
        "render-second",
    )
    exp(["up", str(SECOND)], "up-second")
    exp(
        [
            "copy",
            "in",
            str(SECOND),
            "ground/ground",
            str(SCENE / "inputs/check.py"),
            "/workspace/check.py",
        ],
        "second-copy-check",
    )
    exp(
        [
            "exec",
            str(SECOND),
            "ground/ground",
            "--",
            "python3",
            "/workspace/check.py",
            "fresh",
        ],
        "second-fresh",
    )
    destination = OUTPUT / "second-evidence"
    destination.mkdir(exist_ok=True)
    exp(
        [
            "copy",
            "out",
            str(SECOND),
            "ground/ground",
            "/workspace/results/.",
            str(destination),
        ],
        "second-copy-evidence",
    )


def recreate():
    """Reset only the website project, preserving Serena, Ground, Hub and Mailu."""
    print(
        "[测试] 仅对 website 执行 docker compose down -v；Serena、Ground、DNS、邮件和 Hub 必须保留。",
        flush=True,
    )
    execute(
        "analysis/serena",
        [
            "/opt/serena/bin/python",
            "-c",
            "from pathlib import Path; Path('/var/lib/wcs/serena/wcs-reset-marker').write_text('retained')",
        ],
        "analysis-write-reset-marker",
    )
    execute(
        "website/api",
        [
            "sh",
            "-c",
            "touch /exports/wcs-reset-marker /app/data/attachments/wcs-reset-marker",
        ],
        "write-reset-markers",
    )
    projects = json.loads((OUTPUT / "render.json").read_text())["data"]["projects"]
    logs()
    retained = [project for project in projects if project["group"] != "website"]

    def retained_state(client):
        state = {}
        for project in retained:
            for container in client.containers.list(
                filters={"label": f"com.docker.compose.project={project['name']}"}
            ):
                state[container.name] = {
                    "id": container.id,
                    "started_at": container.attrs["State"]["StartedAt"],
                    "restarts": container.attrs["RestartCount"],
                }
        return state

    with closing(docker_connection().client()) as client:
        before = retained_state(client)
        hub = load_yaml(EXPERIMENT / "infra.compose.yaml")["networks"]["hub"]["name"]
        hub_id = client.networks.get(hub).id
    for project in [item for item in projects if item["group"] == "website"]:
        command = [
            "docker",
            "compose",
            "-f",
            str(EXPERIMENT / f"{project['group']}.compose.yaml"),
            "down",
            "-v",
        ]
        print("[Docker] " + " ".join(command), flush=True)
        result = subprocess.run(
            command,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        (OUTPUT / f"down-volumes-{project['group']}.log").write_text(result.stdout)
        print(result.stdout, end="", flush=True)
        result.check_returncode()
        with closing(docker_connection().client()) as client:
            assert not client.volumes.list(
                filters={"label": f"com.docker.compose.project={project['name']}"}
            )
    execute(
        "ground/ground",
        ["python3", "/workspace/check.py", "serena"],
        "serena-while-website-down",
    )
    exp(["up", str(EXPERIMENT)], "recreate-up")
    execute(
        "analysis/serena",
        [
            "/opt/serena/bin/python",
            "-c",
            "from pathlib import Path; assert Path('/var/lib/wcs/serena/wcs-reset-marker').read_text() == 'retained'; print('Serena state retained through website reset')",
        ],
        "analysis-cache-retained",
    )
    execute(
        "website/api",
        [
            "sh",
            "-c",
            "test ! -e /exports/wcs-reset-marker "
            "&& test ! -e /app/data/attachments/wcs-reset-marker "
            "&& echo 'container exports and attachments volume were reset'",
        ],
        "reset-files",
    )
    with closing(docker_connection().client()) as client:
        after = retained_state(client)
        assert before == after, "网站重置不得重启或重建其他 project"
        assert client.networks.get(hub).id == hub_id
    (OUTPUT / "partial-reset.json").write_text(
        json.dumps({"before": before, "after": after, "hub_id": hub_id}, indent=2)
    )
    print(
        "[通过] website 数据已重置；Serena、Ground、CoreDNS、邮件及 Hub 的实例均未改变，分析缓存保留。",
        flush=True,
    )


def reset(*, keep_output=False, remove_images=False):
    projects = []
    for name in ("render-second.json", "render.json"):
        path = OUTPUT / name
        if path.exists():
            data = json.loads(path.read_text()).get("data") or {}
            projects.extend(data.get("projects", []))
    destroyed = False
    if (SECOND / "experiment.yaml").exists():
        logs()
        result = exp(["destroy", str(SECOND)], "reset-second")
        assert result["reservation_state"] == "released"
        destroyed = True
    if (EXPERIMENT / "experiment.yaml").exists():
        logs()
        result = exp(["destroy", str(EXPERIMENT)], "reset-destroy")
        assert result["reservation_state"] == "released"
        destroyed = True
    if destroyed:
        with closing(docker_connection().client()) as client:
            for project in projects:
                filters = {"label": f"com.docker.compose.project={project['name']}"}
                assert not client.containers.list(all=True, filters=filters)
                assert not client.networks.list(filters=filters)
                assert not client.volumes.list(filters=filters)
        ledger_path = WORK / "state/ledger.sqlite3"
        if ledger_path.exists():
            with closing(
                sqlite3.connect(f"file:{ledger_path}?mode=ro", uri=True)
            ) as ledger:
                assert ledger.execute("SELECT count(*) FROM resources").fetchone() == (0,)
                assert ledger.execute("SELECT count(*) FROM borrowings").fetchone() == (0,)
        print(
            "[释放] 本场景主实例与第二实例的容器、网络、卷及借贷均已释放。",
            flush=True,
        )
    if remove_images:
        print(
            "[镜像保留] Securo 网站与配套 Serena 是产品镜像，CoreDNS/VNC/Ground/Mailu 是执行环境，"
            "pgvector/pgvector:pg16 与 redis:8-alpine 是拉取依赖；本场景没有测试专用构建镜像。",
            flush=True,
        )
    if not keep_output and OUTPUT.exists():
        shutil.rmtree(OUTPUT)
    print(f"[复位完成] {SCENE}", flush=True)
