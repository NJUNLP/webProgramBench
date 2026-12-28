"""Resident Compose fixtures with explicit release guarded by ownership labels."""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import subprocess
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

from wcs_recipe.yaml_io import dump_yaml, load_yaml
from wcs_resource_manager.observed import _client


OWNER = "dev.wcs.test-workspace"
RUN = "dev.wcs.test-run"


def docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120)


def available_subnet():
    result = docker("network", "ls", "-q")
    assert result.returncode == 0, result.stderr
    occupied = []
    if result.stdout.split():
        inspected = docker("network", "inspect", *result.stdout.split())
        assert inspected.returncode == 0, inspected.stderr
        for network in json.loads(inspected.stdout):
            for entry in (network.get("IPAM") or {}).get("Config") or []:
                if entry.get("Subnet"):
                    occupied.append(ipaddress.ip_network(entry["Subnet"], strict=False))
    for candidate in ipaddress.ip_network("172.30.240.0/20").subnets(new_prefix=28):
        if all(existing.version != 4 or not candidate.overlaps(existing) for existing in occupied):
            return candidate
    pytest.skip("No free /28 in the test range")


def cleanup_owned(manifest: Path, scenario: Path):
    if manifest.is_symlink():
        raise RuntimeError("Refusing a symlinked ownership manifest")
    state = json.loads(manifest.read_text())
    if state["owner"] != str(scenario.resolve()):
        raise RuntimeError("Ownership manifest belongs to another workspace")
    client = _client()
    try:
        if client.info()["ID"] != state["daemon_id"]:
            raise RuntimeError("Docker daemon changed; retained manifest for cleanup on the original daemon")
        filters = {"label": [f"{OWNER}={state['owner']}", f"{RUN}={state['run']}", f"com.docker.compose.project={state['project']}"]}
        for container in client.containers.list(all=True, filters=filters):
            container.remove(force=True)
        for network in client.networks.list(filters=filters):
            network.reload()
            if network.attrs.get("Containers"):
                raise RuntimeError(f"Network {network.name} has foreign endpoints; retained it")
            network.remove()
        for volume in client.volumes.list(filters=filters):
            # Engine refuses removal if another container now uses this volume.
            volume.remove(force=False)
    finally:
        client.close()


def reset_docker(scenario: Path):
    output = scenario / "output"
    if output.is_symlink():
        raise RuntimeError("Refusing a symlinked Docker workspace")
    if output.exists():
        for manifest in output.rglob("ownership.json"):
            if any(parent.is_symlink() for parent in manifest.parents if parent != scenario.parent):
                raise RuntimeError("Refusing a symlinked ownership path")
            cleanup_owned(manifest, scenario)


@contextmanager
def live_project(scenario: Path, work: Path, *, retain: bool = False):
    if (work / "ownership.json").exists():
        raise RuntimeError("Live fixture already exists; run this scenario's reset.py before retesting")
    if docker("info", "--format", "{{.ID}}").returncode:
        pytest.skip("Docker Engine unavailable")
    if docker("image", "inspect", "busybox:1.36").returncode:
        pytest.skip("Local busybox:1.36 required; tests never pull images")
    work.mkdir(parents=True, exist_ok=True)
    for name in ("shared", "state"):
        (work / name).mkdir(exist_ok=True)
    token = uuid.uuid4().hex
    project = f"wcs-rm-it-{token[:10]}"
    subnet = available_subnet()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    client = _client()
    try:
        daemon_id = client.info()["ID"]
    finally:
        client.close()
    state = {"owner": str(scenario.resolve()), "run": token, "project": project, "daemon_id": daemon_id}
    manifest = work / "ownership.json"
    manifest.write_text(json.dumps(state, indent=2) + "\n")

    def render(fixture: str, planned_project: str):
        content = (scenario / fixture).read_text()
        original = content.splitlines()[0].removeprefix("name: ")
        content = content.replace(f"name: {original}", f"name: {planned_project}", 1)
        for old, new in {
            "wcs-rm-fixture-running_": f"{project}_",
            "wcs-rm-fixture-state": f"{project}-state",
            "127.0.0.1:49151:": f"127.0.0.1:{port}:",
            "172.30.240.0/28": str(subnet),
            "172.30.240.2": str(subnet.network_address + 2),
        }.items():
            content = content.replace(old, new)
        source = work / f"{fixture}.source.yaml"
        source.write_text(content)
        if planned_project == project:
            model = load_yaml(source)
            for section in ("services", "networks", "volumes"):
                for value in model.get(section, {}).values():
                    value.setdefault("labels", {}).update({OWNER: state["owner"], RUN: token})
            source.write_text(dump_yaml(model))
        result = docker("compose", "--env-file", os.devnull, "-p", planned_project, "-f", str(source), "config", "--format", "yaml")
        assert result.returncode == 0, result.stderr
        destination = work / fixture
        destination.write_text(result.stdout)
        return destination

    try:
        running = render("live-running.compose.yaml", project)
        started = docker("compose", "-f", str(running), "up", "-d", "--wait", "--pull", "never")
        (work / "up.stdout").write_text(started.stdout)
        (work / "up.stderr").write_text(started.stderr)
        assert started.returncode == 0, started.stderr
        # The resident main process is independent of success/failure of business execs.
        container = docker("compose", "-f", str(running), "ps", "-q", "worker")
        assert container.returncode == 0 and container.stdout.strip(), container.stderr
        container_id = container.stdout.strip()
        for expected in (0, 7):
            result = docker("exec", container_id, "sh", "-c", f"printf 'business command exit {expected}\\n'; exit {expected}")
            (work / f"exec-{expected}.stdout").write_text(result.stdout)
            (work / f"exec-{expected}.stderr").write_text(result.stderr)
            assert result.returncode == expected, result.stderr
            alive = docker("inspect", "--format", "{{.State.Running}}", container_id)
            assert alive.returncode == 0 and alive.stdout.strip() == "true", alive.stderr
        if retain:
            print(f"[常驻环境] project={project}；exec 退出码 0 和 7 后容器均仍在运行。", flush=True)
        yield project, render, subnet, port
    finally:
        if retain:
            print(f"[清理入口] uv run {scenario.resolve().relative_to(Path(__file__).resolve().parents[1]) / 'reset.py'}", flush=True)
        else:
            cleanup_owned(manifest, scenario)
