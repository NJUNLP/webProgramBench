"""One scene's CLI mechanics; no business deadlines or duplicated executions."""

import json
import os
import pwd
from pathlib import Path
import sys

import docker
from wcs_recipe.yaml_io import load_yaml, dump_yaml

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
OUTPUT = SCENE / "output"
WORK = OUTPUT / "run"
EXPERIMENT = WORK / "experiment"
sys.path.insert(0, str(SCENE.parents[1]))
from image_support import ensure_images
from workspace_support import cli as run_cli


def cli(module, args, label, expected=0):
    return run_cli(SCENE, module, args, label, expected, cwd=WORK)["data"]


def exp(args, label, expected=0):
    return cli("wcs_exp", args, label, expected)


def execute(argv, label, expected=0):
    data = exp(["exec", str(EXPERIMENT), "ground/ground", "--", *argv], label, expected)
    for stream in ("stdout", "stderr"):
        if data.get(stream):
            print(Path(data[stream]).read_text(), end="", flush=True)
    return data


def snapshot(*, exclude_projects=()):
    client = docker.from_env(timeout=None)
    try:
        def foreign(obj):
            labels = obj.attrs.get('Labels') or obj.attrs.get('Config', {}).get('Labels') or {}
            return labels.get('com.docker.compose.project') not in exclude_projects
        return {
            "containers": sorted(c.id for c in client.containers.list(all=True) if foreign(c)),
            "networks": sorted(n.id for n in client.networks.list() if foreign(n)),
            "volumes": sorted(v.name for v in client.volumes.list() if foreign(v)),
        }
    finally:
        client.close()


def assert_no_project_objects(projects):
    client = docker.from_env(timeout=None)
    try:
        for project in projects:
            filters = {"label": f"com.docker.compose.project={project}"}
            assert not client.containers.list(all=True, filters=filters)
            assert not client.networks.list(filters=filters)
            assert not client.volumes.list(filters=filters)
    finally:
        client.close()


def setup():
    if WORK.exists():
        raise RuntimeError(f"请先运行 {SCENE / 'reset.py'}")
    ensure_images(
        SCENE,
        [
            (REPO / "docker/ground/compose.build.yaml", "ground"),
            (SCENE / "inputs/compose.build.yaml", "site"),
        ],
        pulls=["postgres:18-bookworm"],
    )
    WORK.mkdir(parents=True)
    try:
        (WORK / ".env").write_text(
            "WCS_RESOURCE_STATE_DIR=./state\n"
            "WCS_RESOURCE_IPV4_POOLS=10.236.0.0/16\n"
            "WCS_RESOURCE_HOST_PORT_RANGES=58000-58999\n"
            "WCS_RESOURCE_DEFAULT_SUBNET_PREFIX=28\n"
        )
        # Native user/passwd/HOME keep bind outputs owned by the caller.
        account = pwd.getpwuid(os.getuid())
        passwd_file = WORK / "passwd"
        passwd_file.write_text(
            ("" if account.pw_uid == 0 else "root:x:0:0:root:/root:/bin/bash\n")
            + f"{account.pw_name}:x:{account.pw_uid}:{account.pw_gid}:Ground test:/workspace/home:/bin/bash\n"
        )
        host = {
            "services": {
                "ground": {
                    "user": f"{os.getuid()}:{os.getgid()}",
                    "environment": {
                        "HOME": "/workspace/home",
                        "TMPDIR": "/tmp",
                    },
                    "volumes": [
                        {
                            "type": "bind",
                            "source": str(passwd_file),
                            "target": "/etc/passwd",
                            "read_only": True,
                        }
                    ],
                }
            }
        }
        host_file = WORK / "host.compose.yaml"
        host_file.write_text(dump_yaml(host))
        source = SCENE / "inputs/experiment.yaml"
        recipe = load_yaml(source)
        for group, fragments in recipe["projects"].items():
            recipe["projects"][group] = [
                str((source.parent / f).resolve()) for f in fragments
            ]
        recipe["projects"]["ground"].append(str(host_file))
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
        exp(["up", str(EXPERIMENT)], "up")
    except BaseException:
        # Only a setup that created this workspace owns its failure cleanup.
        from reset import reset

        reset(keep_output=True)
        raise
