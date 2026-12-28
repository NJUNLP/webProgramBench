"""Sulu scene mechanics; artifacts and resources belong to this workspace.

The shared :class:`tests.website_scene.WebsiteScene` helper does not register
Sulu: its ``SITES`` tuple drives the resource pool, its image list only knows
target/serena, it pulls only PostgreSQL, and it assumes a root URL at ``/``.
Sulu's test application serves ``/en``, ``/de`` and ``/blog`` (there is no
``/`` portal), exports from ``website/target``, and only needs one dependency
image (PostgreSQL 16).  This module declares those choices explicitly instead
of inheriting defaults that would be wrong for this site.
"""

import json
import os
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
    (REPO / "docker/websites/sulu/compose.build.yaml", "target"),
    (REPO / "docker/websites/sulu/compose.build.yaml", "serena"),
]
DEPENDENCY_IMAGES = ["postgres:16-bookworm"]
EXPORT_SELECTOR = "website/target"
EXPORT_LABEL = "io.webclonesuite.export-inputs"
EXPORT_FILES = (
    "endpoints.json",
    "endpoints.raw.json",
    "routes.admin.native.json",
    "routes.website.native.json",
    "schema.json",
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
DATABASE = {"image": "postgres:16-bookworm", "name": "website", "user": "website"}

sys.path.insert(0, str(SCENE.parents[1]))
from image_support import ensure_images
from workspace_support import workspace_settings, write_workspace_settings
from workspace_support import cli as run_cli

RESOURCE_POOL = workspace_settings(REPO).get("WCS_RESOURCE_IPV4_POOLS")


def cli(module, arguments, label, expected=0):
    return run_cli(SCENE, module, arguments, label, expected, cwd=WORK)["data"]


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
    write_workspace_settings(REPO, WORK)


def _recipe():
    source = REPO / "experiments/testsuite/sulu/adapt.yaml"
    recipe = load_yaml(source)
    for group, fragments in recipe["projects"].items():
        recipe["projects"][group] = [
            str((source.parent / fragment).resolve()) for fragment in fragments
        ]
    recipe.pop("models", None)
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


def _copy_to_ground(experiment, source, label):
    exp(
        [
            "copy",
            "in",
            str(experiment),
            "ground/ground",
            str(source),
            "/workspace/" + Path(source).name,
        ],
        label,
    )


def isolation():
    """Render and start a second instance from the same assembled directory.

    Both instances use the same domain, database credentials and seed account
    but have their own private network, database, runtime/media volumes and
    Mailu project.  ``fresh`` runs inside the second ground while the first
    instance keeps its business data, which the persistent check re-asserts.
    """
    print(
        "[测试] 同一 assembled 渲染第二实例：同域名、同初始账号，数据库/媒体/邮件相互隔离。",
        flush=True,
    )
    cli(
        "wcs_resource_manager",
        ["compose", "render", str(WORK / "assembled"), "-dest", str(SECOND)],
        "render-second",
    )
    exp(["up", str(SECOND)], "up-second")
    _copy_to_ground(SECOND, REPO / "tests/website_checks.py", "second-copy-helpers")
    _copy_to_ground(SECOND, SCENE / "inputs/check.py", "second-copy-check")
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
    print(
        "[通过] 第二实例使用种子账号登录且不含第一实例的业务记录；第一实例数据仍在。",
        flush=True,
    )


def recreate():
    """Reset only the website, preserving Hub, Mailu, Ground and Serena."""
    print(
        "[测试] 仅对 website 执行 docker compose down -v；Serena、ground、DNS、邮件和 Hub 必须保持原实例。",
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
            env=docker_connection().environment,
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
        "[通过] website 数据已重置；Serena、ground、CoreDNS、邮件及 Hub 的实例均未改变，分析缓存保留。",
        flush=True,
    )
