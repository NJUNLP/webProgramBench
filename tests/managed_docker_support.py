"""Scoped Docker setup/cleanup for managed render/release scenes."""

import json
import os
import shutil
from pathlib import Path

from wcs_resource_manager.observed import WORKSPACE_LABEL, _client
from wcs_recipe.yaml_io import load_yaml, dump_yaml
from workspace_support import cli, run

OWNER = "io.webclonesuite.test.owner"


def setup(scene, work, *, settings_file=".env"):
    work.mkdir(parents=True, exist_ok=True)
    if (work / "managed-test.json").exists():
        raise RuntimeError("Run this scene reset.py before retesting")
    inputs = work / "inputs"
    inputs.mkdir(exist_ok=True)
    for source in (scene / "inputs").iterdir():
        if source.name == "__pycache__":
            continue
        target = inputs / source.name
        if ".compose." in source.name:
            model = load_yaml(source)
            for section in ("services", "networks", "volumes"):
                for name, node in list(model.get(section, {}).items()):
                    node = node or {}
                    model[section][name] = node
                    if not node.get("external"):
                        node.setdefault("labels", {})[OWNER] = str(scene.resolve())
            target.write_text(dump_yaml(model))
        else:
            shutil.copyfile(source, target)
    (work / ".env").write_text(
        (scene / settings_file).read_text().replace("./output/state", "./state")
    )
    client = _client()
    try:
        daemon = client.info()["ID"]
    finally:
        client.close()
    (work / "managed-test.json").write_text(
        json.dumps(
            {
                "scene": str(scene.resolve()),
                "work": str(work.resolve()),
                "daemon": daemon,
                "destinations": [],
            }
        )
    )
    return inputs / "experiment.yaml"


def remember(work, destination):
    path = work / "managed-test.json"
    state = json.loads(path.read_text())
    state["destinations"].append(str(destination.resolve()))
    path.write_text(json.dumps(state))


def start(scene, work, data, label):
    for i, project in enumerate(data["projects"]):
        run(
            scene,
            [
                "docker",
                "compose",
                "--env-file",
                os.devnull,
                "-f",
                project["file"],
                "up",
                "-d",
                "--wait",
                "--pull",
                "never",
            ],
            f"{label}-up-{i}",
            cwd=work,
        )
        print(f"[常驻环境] {project['name']} 启动完成。", flush=True)
    client = _client()
    try:
        containers = client.containers.list(
            all=True, filters={"label": f"{WORKSPACE_LABEL}={data['destination']}"}
        )
        assert containers
        for container in containers:
            assert container.labels.get(OWNER) == str(scene.resolve())
            assert container.status == "running"
            for expected in (0, 7):
                run(
                    scene,
                    [
                        "docker",
                        "exec",
                        container.id,
                        "sh",
                        "-c",
                        f"echo business-command; exit {expected}",
                    ],
                    f"{label}-{container.name}-exec-{expected}",
                    expected,
                    cwd=work,
                )
                container.reload()
                assert container.status == "running"
        print("[断言] docker exec 成功/失败后所有容器仍在运行。", flush=True)
    finally:
        client.close()


def cleanup(scene, work, *, release_reservations=True):
    manifest = work / "managed-test.json"
    if not manifest.exists():
        return
    if manifest.is_symlink() or work.is_symlink():
        raise RuntimeError("Refusing symlinked ownership evidence")
    state = json.loads(manifest.read_text())
    if (
        state["scene"] != str(scene.resolve())
        or state["work"] != str(work.resolve())
        or not work.resolve().is_relative_to(scene.resolve() / "output")
    ):
        raise RuntimeError("Ownership evidence is outside this scene")
    destinations = set(state["destinations"])
    if any(not Path(d).is_relative_to(work.resolve()) for d in destinations):
        raise RuntimeError("Foreign destination in manifest")
    client = _client()
    try:
        if client.info()["ID"] != state["daemon"]:
            raise RuntimeError("Docker daemon changed")
        filters = {"label": f"{OWNER}={state['scene']}"}
        for container in client.containers.list(all=True, filters=filters):
            if container.labels.get(WORKSPACE_LABEL) in destinations:
                container.remove(force=True)
        for network in client.networks.list(filters=filters):
            network.reload()
            if (network.attrs.get("Labels") or {}).get(WORKSPACE_LABEL) in destinations:
                if network.attrs.get("Containers"):
                    raise RuntimeError("Foreign endpoints remain; network retained")
                network.remove()
        for volume in client.volumes.list(filters=filters):
            if (volume.attrs.get("Labels") or {}).get(WORKSPACE_LABEL) in destinations:
                volume.remove(force=False)
    finally:
        client.close()
    if release_reservations:
        for i, destination in enumerate(reversed(state["destinations"])):
            cli(
                scene,
                "wcs_resource_manager",
                ["compose", "release", destination],
                f"reset-release-{work.name}-{i}",
                cwd=work,
            )
    manifest.unlink()


def reset_managed(scene):
    output = scene / "output"
    if output.is_symlink():
        raise RuntimeError("Refusing symlinked scene output")
    if output.exists():
        for manifest in output.rglob("managed-test.json"):
            cleanup(scene, manifest.parent)
