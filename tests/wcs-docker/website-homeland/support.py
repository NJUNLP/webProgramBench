"""Homeland scene mechanics; artifacts and resources belong to this workspace.

The shared :class:`tests.website_scene.WebsiteScene` helper does not register
Homeland: its ``SITES`` tuple drives the resource pool, its image list only
knows target/serena, it pulls only PostgreSQL, and it exports from
``website/target``.  Homeland needs an extra ``redis:7-alpine`` dependency, a
Sidekiq ``worker`` service, ``database`` with db/user ``homeland``/``website``,
and the export selector ``website/app`` (Rails is not present in the Nginx
image).  This module declares those choices explicitly instead of inheriting
defaults that would be wrong for this site.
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
    (REPO / "docker/websites/homeland/compose.build.yaml", "target"),
    (REPO / "docker/websites/homeland/compose.build.yaml", "serena"),
]
DEPENDENCY_IMAGES = ["postgres:16-bookworm", "redis:7-alpine"]
EXPORT_SELECTOR = "website/app"
EXPORT_FILES = (
    "endpoints.json",
    "endpoints.raw.json",
    "endpoint-filter-report.json",
    "schema.json",
    "initial_rsg.json",
    "initial_variables.json",
    "provided_resource_values.json",
)
DATABASE = {"image": "postgres:16-bookworm", "name": "homeland", "user": "website"}
RESOURCE_POOL = "10.241.0.0/16"
HOST_PORT_RANGE = "64000-64999"

sys.path.insert(0, str(SCENE.parents[1]))
from image_support import ensure_images
from workspace_support import cli as run_cli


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
    source = REPO / "experiments/testsuite/homeland/adapt.yaml"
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
    private network, database, Redis, uploads and Mailu project.  ``fresh`` is
    executed inside the second ground while the first instance keeps its data.
    """
    print(
        "[测试] 同一 assembled 渲染第二实例：同域名、同初始账号，数据库/上传/Redis 相互隔离。",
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
    """Reset only the website, preserving the Hub, Mailu, Ground and Serena."""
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
