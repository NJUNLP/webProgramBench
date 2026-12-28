"""InvoiceShelf scene mechanics; artifacts and resources belong to this workspace.

The shared :class:`tests.website_scene.WebsiteScene` helper does not register
InvoiceShelf.  Its ``SITES`` tuple drives the resource pool, its image list
knows only target/serena *and* assumes a single PostgreSQL version, it exports
from ``website/target`` only for the sites it knows, and its seed assumptions
(zero-byte initial files) do not hold here.  InvoiceShelf needs:

* build services ``target`` and ``serena`` from
  ``docker/websites/invoiceshelf/compose.build.yaml``;
* the pulled dependency ``postgres:16-bookworm`` (the only database this
  adaptation supports);
* the export selector ``website/target`` (nginx and PHP live in the same
  container; there is no separate ``api`` service);
* database ``website`` / user ``website`` on PostgreSQL 16;
* a non-zero initial state: one super administrator who is also the owner of
  the first company (see ``docker/websites/invoiceshelf/input``).

The resource pool and port range are read from the repository ``.env`` (the
same values the preflight validated) instead of inventing another range.  The
scene still keeps its own SQLite ledger under ``output/run/state`` so that
``reset.py`` can release exactly this scene's resources and cannot disturb a
user experiment.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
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

# Explicit site declaration used by test.py.
BUILD_SERVICES = [
    (REPO / "docker/websites/invoiceshelf/compose.build.yaml", "target"),
    (REPO / "docker/websites/invoiceshelf/compose.build.yaml", "serena"),
]
DEPENDENCY_IMAGES = ["postgres:16-bookworm"]
EXPORT_SELECTOR = "website/target"
EXPORT_FILES = (
    "endpoints.json",
    "endpoints.raw.json",
    "schema.json",
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
EXPORT_AUDIT_FILES = (
    "routes.native.json",
    "routes.crosscheck.json",
    "native-generation.log",
)
DATABASE = {
    "image": "postgres:16-bookworm",
    "engine": "postgresql",
    "name": "website",
    "user": "website",
}
DEFAULT_RESOURCE_POOL = "10.243.0.0/16"
DEFAULT_PORT_RANGE = "54000-54999"
DEFAULT_SUBNET_PREFIX = "28"

sys.path.insert(0, str(SCENE.parents[1]))
from image_support import ensure_images  # noqa: E402
from workspace_support import cli as run_cli  # noqa: E402


def resource_settings():
    """Return the repository's configured pool, or the validated defaults."""
    env = dotenv_values(REPO / ".env")
    return (
        env.get("WCS_RESOURCE_IPV4_POOLS") or DEFAULT_RESOURCE_POOL,
        env.get("WCS_RESOURCE_HOST_PORT_RANGES") or DEFAULT_PORT_RANGE,
        env.get("WCS_RESOURCE_DEFAULT_SUBNET_PREFIX") or DEFAULT_SUBNET_PREFIX,
    )


def cli(module, arguments, label, expected=0):
    # The shared Docker inventory rejects a batch when another experiment
    # creates or removes an object between its list and inspect calls. That
    # is a transient observation race, not a business result: retry the same
    # command (it has not run yet) a few times before failing the scene.
    for attempt in range(4):
        try:
            return run_cli(SCENE, module, arguments, label, expected, cwd=WORK)["data"]
        except RuntimeError as error:
            if "incomplete_docker_observation" not in str(error) or attempt == 3:
                raise
            print(
                f"[重试] Docker inventory 瞬态竞态（{label}），第 {attempt + 1}/3 次",
                flush=True,
            )
            time.sleep(5)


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
    pool, ports, prefix = resource_settings()
    (WORK / ".env").write_text(
        "WCS_RESOURCE_STATE_DIR=./state\n"
        f"WCS_RESOURCE_IPV4_POOLS={pool}\n"
        f"WCS_RESOURCE_HOST_PORT_RANGES={ports}\n"
        f"WCS_RESOURCE_DEFAULT_SUBNET_PREFIX={prefix}\n"
    )
    proxy = dotenv_values(REPO / ".env").get("WCS_PROXY_URL")
    if proxy:
        with (WORK / ".env").open("a") as stream:
            stream.write(f"WCS_PROXY_URL={proxy}\n")


def _recipe():
    source = REPO / "experiments/testsuite/invoiceshelf/adapt.yaml"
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


def projects():
    return {
        project["group"]: project["name"]
        for project in json.loads((OUTPUT / "render.json").read_text())["data"][
            "projects"
        ]
    }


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
    """Run a second instance from the same assembled directory.

    Both instances use the same domain and the same seeded credentials, while
    their private networks, databases, storage volumes and Mailu projects are
    separate.  ``fresh`` runs inside the second ground container, and the
    first instance is checked afterwards to prove the second run changed
    nothing there.
    """
    print(
        "[测试] 同一 assembled 渲染第二实例：同域名、同初始账号，数据库/附件相互隔离。",
        flush=True,
    )
    cli(
        "wcs_resource_manager",
        ["compose", "render", str(WORK / "assembled"), "-dest", str(SECOND)],
        "render-second",
    )
    exp(["up", str(SECOND)], "up-second")
    for source in (
        REPO / "tests/website_checks.py",
        SCENE / "inputs/check.py",
    ):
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
    # The first instance must still hold the business data created before the
    # second instance started.
    exp(
        [
            "exec",
            str(EXPERIMENT),
            "ground/ground",
            "--",
            "python3",
            "/workspace/check.py",
            "persistent",
        ],
        "first-after-second",
    )


def recreate():
    """Reset only the website, preserving Hub, Mailu, Ground and Serena."""
    print(
        "[测试] 仅对 website 执行 docker compose down -v；Serena、ground、DNS、邮件和 Hub 必须保持原实例。",
        flush=True,
    )
    data = json.loads((OUTPUT / "render.json").read_text())["data"]
    retained_projects = [
        project for project in data["projects"] if project["group"] != "website"
    ]
    with closing(docker_connection().client()) as client:
        before = {}
        for project in retained_projects:
            for container in client.containers.list(
                filters={"label": f"com.docker.compose.project={project['name']}"}
            ):
                before[container.name] = (
                    container.id,
                    container.attrs["State"]["StartedAt"],
                )
        hub = load_yaml(EXPERIMENT / "infra.compose.yaml")["networks"]["hub"]["name"]
        hub_id = client.networks.get(hub).id
    for project in data["projects"]:
        if project["group"] != "website":
            continue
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
            command,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        (OUTPUT / "down-website.log").write_text(result.stdout)
        print(result.stdout, end="", flush=True)
        result.check_returncode()
        with closing(docker_connection().client()) as client:
            assert not client.volumes.list(
                filters={"label": f"com.docker.compose.project={project['name']}"}
            )
    exp(["up", str(EXPERIMENT)], "recreate-up")
    with closing(docker_connection().client()) as client:
        after = {}
        for project in retained_projects:
            for container in client.containers.list(
                filters={"label": f"com.docker.compose.project={project['name']}"}
            ):
                after[container.name] = (
                    container.id,
                    container.attrs["State"]["StartedAt"],
                )
        assert before == after, "网站重置不得重启或重建其他 project"
        assert client.networks.get(hub).id == hub_id
    (OUTPUT / "partial-reset.json").write_text(
        json.dumps({"before": before, "after": after, "hub_id": hub_id}, indent=2)
    )
    print(
        "[通过] website 的容器与卷已重建；Hub、Mailu、Ground、display 与 Serena 实例均未改变。",
        flush=True,
    )


def reset(*, keep_output=False, remove_images=False):
    projects_to_check = []
    for name in ("render-second.json", "render.json"):
        path = OUTPUT / name
        if path.exists():
            projects_to_check.extend(
                json.loads(path.read_text())["data"]["projects"]
            )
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
            for project in projects_to_check:
                filters = {"label": f"com.docker.compose.project={project['name']}"}
                assert not client.containers.list(all=True, filters=filters)
                assert not client.networks.list(filters=filters)
                assert not client.volumes.list(filters=filters)
        ledger_path = WORK / "state/ledger.sqlite3"
        if ledger_path.exists():
            import sqlite3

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
            "[镜像保留] InvoiceShelf target/Serena 是产品镜像，CoreDNS/VNC/Ground/Mailu 是执行环境，"
            "PostgreSQL 16 是拉取依赖；本场景没有测试专用构建镜像。",
            flush=True,
        )
    if not keep_output and OUTPUT.exists():
        import shutil

        shutil.rmtree(OUTPUT)
    print(f"[复位完成] {SCENE}", flush=True)
