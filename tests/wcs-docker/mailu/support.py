"""Two experiment workspaces, one ledger, no access to the shared V2 Mailu."""

import json
import os
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from wcs_recipe.yaml_io import dump_yaml, load_yaml
from wcs_resource_manager.connection import docker_connection

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
OUTPUT = SCENE / "output"
WORK = OUTPUT / "run"
sys.path.insert(0, str(SCENE.parents[1]))
from image_support import ensure_images
from workspace_support import cli as run_cli

MAILU_BUILD = REPO / "docker/shared/mailu/compose.build.yaml"
MAILU_SERVICES = ("mail", "resolver", "admin", "imap", "smtp")


def cli(module, arguments, label, expected=0):
    return run_cli(SCENE, module, arguments, label, expected, cwd=WORK)["data"]


def exp(name, arguments, label, expected=0):
    return cli(
        "wcs_exp", [arguments[0], str(WORK / name), *arguments[1:]], label, expected
    )


def execute(name, service, command, label):
    try:
        result = exp(name, ["exec", service, "--", *command], label)
    except RuntimeError:
        document = OUTPUT / f"{label}.json"
        if document.exists():
            result = json.loads(document.read_text()).get("data") or {}
            for stream in ("stdout", "stderr"):
                if result.get(stream):
                    print(Path(result[stream]).read_text(), end="", flush=True)
        raise
    for stream in ("stdout", "stderr"):
        if result.get(stream):
            print(Path(result[stream]).read_text(), end="", flush=True)
    return result


def prepare():
    if WORK.exists():
        raise RuntimeError(f"请先执行 {SCENE / 'reset.py'}")
    ensure_images(
        SCENE,
        [
            (REPO / "docker/shared/compose.build.yaml", "coredns"),
            (REPO / "docker/ground/compose.build.yaml", "ground"),
            *((MAILU_BUILD, service) for service in MAILU_SERVICES),
        ],
        pulls=["redis:7-alpine"],
    )
    WORK.mkdir(parents=True)
    (WORK / ".env").write_text(
        "WCS_RESOURCE_STATE_DIR=./state\n"
        "WCS_RESOURCE_IPV4_POOLS=10.237.0.0/16\n"
        "WCS_RESOURCE_HOST_PORT_RANGES=62000-62999\n"
        "WCS_RESOURCE_DEFAULT_SUBNET_PREFIX=28\n"
    )
    source = SCENE / "inputs/experiment.yaml"
    recipe = load_yaml(source)
    for group, fragments in recipe["projects"].items():
        recipe["projects"][group] = [
            str((source.parent / f).resolve()) for f in fragments
        ]
    host = WORK / "host.compose.yaml"
    host.write_text(
        dump_yaml(
            {
                "services": {
                    "ground": {
                        "user": f"{os.getuid()}:{os.getgid()}",
                        "environment": {
                            "HOME": "/workspace",
                            "TMPDIR": "/workspace/tmp",
                        },
                    }
                }
            }
        )
    )
    recipe["projects"]["client"].append(str(host))
    prepared = WORK / "experiment.yaml"
    prepared.write_text(dump_yaml(recipe))
    cli(
        "wcs_recipe.cli",
        ["assemble", str(prepared), "-dest", str(WORK / "assembled")],
        "assemble",
    )
    for name in ("alpha", "beta"):
        cli(
            "wcs_resource_manager",
            [
                "compose",
                "render",
                str(WORK / "assembled"),
                "-dest",
                str(WORK / name),
            ],
            f"render-{name}",
        )
        exp(name, ["up"], f"up-{name}")
        cli(
            "wcs_exp",
            [
                "copy",
                "in",
                str(WORK / name),
                "client/ground",
                str(SCENE / "inputs/check.py"),
                "/workspace/check.py",
            ],
            f"copy-{name}",
        )


def logs():
    if not WORK.exists():
        return
    folder = OUTPUT / "containers"
    folder.mkdir(exist_ok=True)
    with closing(docker_connection().client()) as client:
        for name in ("alpha", "beta"):
            document = OUTPUT / f"render-{name}.json"
            if not document.exists():
                continue
            for project in json.loads(document.read_text())["data"]["projects"]:
                for container in client.containers.list(
                    all=True,
                    filters={
                        "label": f"com.docker.compose.project={project['name']}",
                    },
                ):
                    (folder / f"{container.name}.log").write_bytes(
                        container.logs(timestamps=True)
                    )


def recreate_mail():
    print(
        "[测试] 仅重置 alpha 的 mail project；beta 和 alpha 的 DNS/client 保持运行。",
        flush=True,
    )
    with closing(docker_connection().client()) as client:
        mail = load_yaml(WORK / "alpha/mail.compose.yaml")["name"]
        owned = str(WORK / "alpha")
        before = {
            c.id: c.attrs["State"]["StartedAt"]
            for c in client.containers.list()
            if c.labels.get("io.webclonesuite.render.workspace")
            in {owned, str(WORK / "beta")}
            and c.labels.get("com.docker.compose.project") != mail
        }
    command = [
        "docker",
        "compose",
        "-f",
        str(WORK / "alpha/mail.compose.yaml"),
        "down",
        "-v",
    ]
    print("[Docker] " + " ".join(command), flush=True)
    result = subprocess.run(
        command,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    (OUTPUT / "reset-mail.log").write_text(result.stdout)
    print(result.stdout, end="", flush=True)
    result.check_returncode()
    exp("alpha", ["up"], "recreate-alpha")
    with closing(docker_connection().client()) as client:
        for identifier, started in before.items():
            container = client.containers.get(identifier)
            assert (
                container.status == "running"
                and container.attrs["State"]["StartedAt"] == started
            )
    (OUTPUT / "retained.json").write_text(json.dumps(before, indent=2))
