"""CLI/output and ownership mechanics for this display scenario only."""

from contextlib import closing
import json
import os
from pathlib import Path
import sys

import docker
from wcs_recipe.yaml_io import load_yaml, dump_yaml

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
OUTPUT = SCENE / "output"
WORK = OUTPUT / "run"
sys.path.insert(0, str(SCENE.parents[1]))
from image_support import ensure_images
from workspace_support import cli as run_cli


def save(name, data):
    path = OUTPUT / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2))


def cli(module, args, label, expected=0):
    return run_cli(SCENE, module, args, label, expected, cwd=WORK)["data"]


def exp(args, label, expected=0):
    return cli("wcs_exp", args, label, expected)


def execute(directory, service, argv, label):
    result = exp(["exec", str(directory), service, "--", *argv], label)
    for key in ("stdout", "stderr"):
        if result.get(key):
            print(Path(result[key]).read_text(), end="", flush=True)
    return result


def snapshot():
    with closing(docker.from_env(timeout=None)) as client:
        return {
            "containers": sorted(c.id for c in client.containers.list(all=True)),
            "networks": sorted(n.id for n in client.networks.list()),
            "volumes": sorted(v.name for v in client.volumes.list()),
        }


def setup():
    if WORK.exists():
        raise RuntimeError(f"请先执行 {SCENE / 'reset.py'}")
    ensure_images(
        SCENE,
        [
            (REPO / "docker/ground/compose.build.yaml", "ground"),
            (REPO / "docker/shared/compose.build.yaml", "vnc"),
        ],
    )
    WORK.mkdir(parents=True)
    (WORK / ".env").write_text(
        "WCS_RESOURCE_STATE_DIR=./state\n"
        "WCS_RESOURCE_IPV4_POOLS=10.237.0.0/16\n"
        "WCS_RESOURCE_HOST_PORT_RANGES=59000-59999\n"
        "WCS_RESOURCE_DEFAULT_SUBNET_PREFIX=28\n"
    )
    save("baseline.json", snapshot())


def prepare(name, source="experiment.yaml"):
    recipe_file = SCENE / "inputs" / source
    recipe = load_yaml(recipe_file)
    for group, fragments in recipe["projects"].items():
        recipe["projects"][group] = [
            str((recipe_file.parent / f).resolve()) for f in fragments
        ]
    # Native uid/gid keeps all test bind outputs owned by the invoking user.
    service_group = "client" if source == "headless.yaml" else "clients"
    services = ["ground"] if service_group == "client" else ["ground", "peer"]
    host = WORK / f"{name}-host.compose.yaml"
    host.write_text(
        dump_yaml(
            {
                "services": {
                    s: {
                        "user": f"{os.getuid()}:{os.getgid()}",
                        "environment": {"HOME": "/workspace", "TMPDIR": "/tmp"},
                    }
                    for s in services
                }
            }
        )
    )
    recipe["projects"][service_group].append(str(host))
    prepared = WORK / f"{name}.yaml"
    prepared.write_text(dump_yaml(recipe))
    assembled = WORK / f"{name}-assembled"
    directory = WORK / name
    cli(
        "wcs_recipe.cli",
        ["assemble", str(prepared), "-dest", str(assembled)],
        f"{name}-assemble",
    )
    rendered = cli(
        "wcs_resource_manager",
        ["compose", "render", str(assembled), "-dest", str(directory)],
        f"{name}-render",
    )
    # Persist the successfully reserved workspace before any startup operation.
    registry = OUTPUT / "workspaces.json"
    workspaces = json.loads(registry.read_text()) if registry.exists() else []
    workspaces.append({"directory": str(directory), "projects": rendered["projects"]})
    save("workspaces.json", workspaces)
    exp(["up", str(directory)], f"{name}-up")
    return directory, rendered


def container(client, rendered, group, service):
    project = next(p["name"] for p in rendered["projects"] if p["group"] == group)
    values = client.containers.list(
        all=True,
        filters={
            "label": [
                f"com.docker.compose.project={project}",
                f"com.docker.compose.service={service}",
            ]
        },
    )
    assert len(values) == 1
    return values[0]


def logs():
    registry = OUTPUT / "workspaces.json"
    if not registry.exists():
        return
    with closing(docker.from_env(timeout=None)) as client:
        for workspace in json.loads(registry.read_text()):
            for project in workspace["projects"]:
                for c in client.containers.list(
                    all=True,
                    filters={"label": f"com.docker.compose.project={project['name']}"},
                ):
                    destination = OUTPUT / "containers" / f"{c.name}.log"
                    destination.parent.mkdir(exist_ok=True)
                    destination.write_bytes(c.logs(timestamps=True))
