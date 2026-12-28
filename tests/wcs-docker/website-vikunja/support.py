"""Vikunja scene mechanics; every resource and artefact belongs to this scene.

The shared :class:`tests.website_scene.WebsiteScene` helper is not reused here:
its ``SITES`` tuple drives the resource pool, it always builds ``target`` and
``serena``, it pulls only ``postgres:16-bookworm`` and exports from
``website/target``.  Vikunja happens to match the target/PostgreSQL shape, but
this module declares the choices explicitly so a future helper default change
cannot silently re-point this scene:

* build services: ``docker/websites/vikunja/compose.build.yaml`` -> target, serena
* dependency images: ``postgres:16-bookworm`` (the database image from compose.yaml)
* export selector: ``website/target`` (SPA, API, migrations, export tool are all
  in the single Vikunja process; there is no api/worker service)
* database: PostgreSQL 16, database/user ``website`` reachable as ``database:5432``
* resource pools and shared global ledger: inherited from the repository .env
* business capabilities: public registration with email confirmation, no
  pre-seeded account, no instance admin, no invite links, no time tracking,
  CalDAV disabled, file migrations and MCP available.

This is intentionally a scene-local helper (like Homeland) instead
of an entry in the shared WebsiteScene.
"""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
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

# Explicit site declaration.
BUILD_SERVICES = [
    (REPO / "docker/websites/vikunja/compose.build.yaml", "target"),
    (REPO / "docker/websites/vikunja/compose.build.yaml", "serena"),
]
DEPENDENCY_IMAGES = ["postgres:16-bookworm", "redis:7-alpine"]
EXPORT_SELECTOR = "website/target"
EXPORT_FILES = (
    "endpoints.json",
    "endpoints.raw.json",
    "native-coverage.json",
    "schema.json",
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
    "routes.native.json",
    "openapi.native.json",
    "swagger.native.json",
    "native-generation.log",
)
DATABASE = {
    "image": "postgres:16-bookworm",
    "name": "website",
    "user": "website",
    "host": "database:5432",
}
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import workspace_settings, write_workspace_settings

_SETTINGS = workspace_settings(REPO)
RESOURCE_POOL = _SETTINGS.get("WCS_RESOURCE_IPV4_POOLS", "")
HOST_PORT_RANGE = _SETTINGS.get("WCS_RESOURCE_HOST_PORT_RANGES", "")
WEBSITE_SERVICES = {"target", "database"}
BUSINESS_CAPABILITIES = (
    "zero seed; public registration with email confirmation; project/task/label; "
    "direct and team project sharing with read/write/admin roles; attachment "
    "upload; profile and password changes; password reset mail; TOTP enrollment, "
    "failure lock and reset recovery; WebSocket notifications; MCP tools; "
    "file migrator pages; no instance admin, invite links, time tracking or CalDAV"
)

sys.path.insert(0, str(SCENE.parents[1]))
from image_support import ensure_images  # noqa: E402
from workspace_support import cli as run_cli  # noqa: E402

LIVE_EVENT_OBSERVATION = {}


def cli(module, arguments, label, expected=0):
    return run_cli(SCENE, module, arguments, label, expected, cwd=WORK)["data"]


def _incomplete_observation(label):
    """True when a failed result was the daemon inventory race, not the workload.

    The shared daemon runs unrelated work; a container or volume can vanish
    between the listing and the per-object inspect, which the resource manager
    correctly reports as ``incomplete_docker_observation``.  Retrying an
    idempotent lifecycle/transfer command is safe; business commands are never
    retried.
    """

    path = OUTPUT / f"{label}.json"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return "incomplete_docker_observation" in {
        error.get("code") for error in document.get("errors") or []
    }


IDEMPOTENT_EXP = {"up", "stop", "status", "copy", "destroy"}


def _retryable(arguments, label):
    """Only commands that provably did not act yet may be retried.

    ``exec`` resolves its container through ``Workspace.locate`` before running
    anything; an inventory failure there leaves no ``exec_id``, so the command
    never started.  A real process failure has an ``exec_id`` and is never
    retried.
    """

    if not _incomplete_observation(label):
        return False
    if arguments[0] in IDEMPOTENT_EXP:
        return True
    if arguments[0] != "exec":
        return False
    try:
        document = json.loads((OUTPUT / f"{label}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return "exec_id" not in (document.get("data") or {})


def exp(arguments, label, expected=0):
    for attempt in range(12):
        error = None
        try:
            result = cli("wcs_exp", arguments, label, expected)
        except RuntimeError as exc:
            error = exc
        # A deliberately failing command also expects CLI exit 1. Inventory
        # failure is not that process failure: retry only if exec never began.
        if not _retryable(arguments, label):
            if error:
                raise error
            return result
        archive = OUTPUT / "manual-inventory-races" / f"{label}-{time.time_ns()}"
        archive.mkdir(parents=True)
        for suffix in (".json", ".events.jsonl", ".stdout", ".stderr"):
            source = OUTPUT / f"{label}{suffix}"
            if source.exists():
                shutil.copy2(source, archive / source.name)
        if attempt == 11:
            if error:
                raise error
            raise RuntimeError(f"{label}: inventory never stabilized; no process started")
        print(f"[inventory retry {attempt + 1}/12] {label}; evidence={archive}", flush=True)
        time.sleep(min(2 + attempt, 8))
    raise AssertionError("unreachable")


def _print_process_files(result_file):
    if not result_file.exists():
        return
    failed = json.loads(result_file.read_text()).get("data") or {}
    for key in ("stdout", "stderr"):
        if failed.get(key) and Path(failed[key]).exists():
            print(Path(failed[key]).read_text(), end="", flush=True)


def execute_in(experiment, service, argv, label, expected=0):
    try:
        data = exp(
            ["exec", str(experiment), service, "--", *argv], label, expected
        )
    except RuntimeError:
        _print_process_files(OUTPUT / f"{label}.json")
        raise
    for key in ("stdout", "stderr"):
        if data.get(key):
            print(Path(data[key]).read_text(), end="", flush=True)
    return data


def execute(service, argv, label, expected=0):
    return execute_in(EXPERIMENT, service, argv, label, expected)


def exp_live(arguments, label):
    """Run one command once and prove progress events were visible first.

    ``workspace_support.cli`` feeds the same invocation's ``-o human -o json
    -o event`` output.  A watcher only records success when a
    ``wcs.command.progress`` line exists while the final JSON result file does
    not yet exist, i.e. the event stream is observable before the business
    command finished.

    An idempotent ``up`` is retried (fresh label, at most twelve attempts) only
    for the daemon inventory race described in :func:`_incomplete_observation`;
    the watcher is restarted for each attempt so the live-event proof stays real.
    """

    for attempt in range(12):
        current = label if attempt == 0 else f"{label}-retry-{attempt}"
        try:
            return _exp_live_once(arguments, current)
        except RuntimeError:
            if attempt == 11 or arguments[0] != "up":
                raise
            if not _incomplete_observation(current):
                raise
            time.sleep(2)
    raise AssertionError("unreachable")


def _exp_live_once(arguments, label):
    # A previous aborted run may have left this label's result behind; the
    # watcher below requires the result file to be absent, and stale progress
    # lines must not satisfy the live-event proof.
    for suffix in (".json", ".events.jsonl"):
        try:
            (OUTPUT / f"{label}{suffix}").unlink()
        except FileNotFoundError:
            pass
    observation = {}
    stopped = threading.Event()

    def watch():
        while not stopped.wait(0.05):
            events = OUTPUT / f"{label}.events.jsonl"
            result = OUTPUT / f"{label}.json"
            if not events.exists() or result.exists():
                continue
            try:
                rows = [
                    json.loads(line)
                    for line in events.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
            except (OSError, ValueError):
                continue
            if any(row.get("type") == "wcs.command.progress" for row in rows):
                observation.update(
                    progress_visible_before_final_json=True,
                    event_count=len(rows),
                    observed_at=time.time(),
                )
                return

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        result = cli("wcs_exp", arguments, label)
    finally:
        stopped.set()
        thread.join()
    assert observation, "no live progress event was observed before the final JSON"
    LIVE_EVENT_OBSERVATION[label] = observation
    (OUTPUT / f"{label}-live-observation.json").write_text(
        json.dumps(observation, indent=2) + "\n"
    )
    return result


def _enter_work():
    if WORK.exists():
        raise RuntimeError(f"请先运行 {SCENE / 'reset.py'}")
    WORK.mkdir(parents=True)
    write_workspace_settings(REPO, WORK)


def _recipe():
    source = REPO / "experiments/testsuite/vikunja/adapt.yaml"
    recipe = load_yaml(source)
    for group, fragments in recipe["projects"].items():
        recipe["projects"][group] = [
            str((source.parent / fragment).resolve()) for fragment in fragments
        ]
    host = WORK / "host.compose.yaml"
    host.write_text(
        dump_yaml(
            {
                "services": {
                    "ground": {
                        "user": f"{os.getuid()}:{os.getgid()}",
                        "environment": {"HOME": "/workspace", "TMPDIR": "/tmp"},
                    }
                }
            }
        )
    )
    recipe["projects"]["ground"].append(str(host))
    prepared = WORK / "experiment.yaml"
    prepared.write_text(dump_yaml(recipe))
    return prepared


def setup():
    """Build missing product images, render the adapt experiment and start it."""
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
    exp_live(["up", str(EXPERIMENT)], "up")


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
    """Render and run a second instance of the same assembled experiment."""
    print(
        "[测试] 同一 assembled 渲染第二实例：同域名 website.test、同公开注册账号，"
        "数据库/文件/邮件相互隔离；第一实例业务数据保持不变。",
        flush=True,
    )
    cli(
        "wcs_resource_manager",
        ["compose", "render", str(WORK / "assembled"), "-dest", str(SECOND)],
        "render-second",
    )
    exp(["up", str(SECOND)], "up-second")
    for source in (REPO / "tests/website_checks.py", SCENE / "inputs/check.py"):
        exp(
            [
                "copy",
                "in",
                str(SECOND),
                "ground/ground",
                str(source),
                "/workspace/" + source.name,
            ],
            "second-copy-" + source.stem,
        )
    for mode in ("fresh", "isolated"):
        execute_in(
            SECOND,
            "ground/ground",
            ["python3", "/workspace/check.py", mode],
            "second-" + mode,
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
    exp(
        ["copy", "in", str(EXPERIMENT), "ground/ground",
         str(destination / "isolated.json"), "/workspace/isolation-peer.json"],
        "copy-isolation-peer",
    )


def recreate():
    """Reset only the website, preserving Hub, Mailu, Ground and Serena."""
    print(
        "[测试] 仅对 website 执行 docker compose down -v；Serena、ground、DNS、"
        "邮件和 Hub 必须保持原实例，Serena 索引缓存继续存在。",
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
    with closing(docker_connection().client()) as client:
        after = retained_state(client)
        assert before == after, "网站重置不得重启或重建其他 project"
        assert client.networks.get(hub).id == hub_id
    (OUTPUT / "partial-reset.json").write_text(
        json.dumps({"before": before, "after": after, "hub_id": hub_id}, indent=2)
    )
    print(
        "[通过] website 容器/数据库/文件卷已重建；Serena、ground、CoreDNS、邮件、"
        "Hub 的实例均未改变，分析缓存保留。",
        flush=True,
    )
