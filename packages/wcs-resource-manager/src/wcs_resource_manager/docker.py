"""Read a small, stable summary from the active Docker daemon."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from typing import Any


def _run_docker(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *arguments],
        capture_output=True,
        text=True,
        check=False,
    )


def _count(value: Any) -> int | None:
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
        else None
    )


def _daemon_is_local() -> bool | None:
    if os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT"):
        return os.environ["DOCKER_HOST"].startswith("unix://")
    try:
        result = _run_docker(
            "context", "inspect", "--format", "{{json .Endpoints.docker.Host}}"
        )
        endpoint = json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, json.JSONDecodeError):
        return None
    return endpoint.startswith("unix://") if isinstance(endpoint, str) else None


def collect_docker_status() -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Return daemon facts; Docker failures do not hide usable host metrics."""
    if shutil.which("docker") is None:
        return {"available": False, "reason": "docker_cli_missing"}, [
            {"code": "docker_cli_missing", "message": "Docker CLI is not installed"}
        ]

    try:
        result = _run_docker("info", "--format", "{{json .}}")
    except OSError:
        return {"available": False, "reason": "docker_unavailable"}, [
            {"code": "docker_unavailable", "message": "Docker CLI could not be started"}
        ]

    if result.returncode != 0:
        return {"available": False, "reason": "docker_unavailable"}, [
            {
                "code": "docker_unavailable",
                "message": "Docker daemon is unreachable or access is denied",
            }
        ]
    try:
        info = json.loads(result.stdout)
    except json.JSONDecodeError:
        info = None
    if not isinstance(info, dict):
        return {"available": False, "reason": "docker_invalid_output"}, [
            {
                "code": "docker_invalid_output",
                "message": "Docker info did not return a JSON object",
            }
        ]

    status: dict[str, Any] = {
        "available": True,
        "daemon_name": info.get("Name"),
        "server_version": info.get("ServerVersion"),
        "data_root": info.get("DockerRootDir"),
        "daemon_local": _daemon_is_local(),
        "data_root_filesystem": None,
        "data_root_available_bytes": None,
        "storage_driver": info.get("Driver"),
        "containers": {
            "total": _count(info.get("Containers")),
            "running": _count(info.get("ContainersRunning")),
            "paused": _count(info.get("ContainersPaused")),
            "stopped": _count(info.get("ContainersStopped")),
        },
        "images": {"total": _count(info.get("Images"))},
        "networks": {"total": None, "bridge": None},
        "volumes": {"total": None},
    }
    warnings: list[dict[str, str]] = []

    try:
        networks = _run_docker("network", "ls", "--format", "{{json .}}")
        if networks.returncode != 0:
            raise ValueError("Docker network list failed")
        entries = [
            json.loads(line) for line in networks.stdout.splitlines() if line.strip()
        ]
        if not all(isinstance(entry, dict) for entry in entries):
            raise ValueError("Docker network list contained a non-object")
        status["networks"] = {
            "total": len(entries),
            "bridge": sum(entry.get("Driver") == "bridge" for entry in entries),
        }
    except (OSError, ValueError, json.JSONDecodeError):
        warnings.append(
            {
                "code": "docker_networks_unavailable",
                "message": "Docker network counts could not be read",
            }
        )

    try:
        volumes = _run_docker("volume", "ls", "-q")
        if volumes.returncode != 0:
            raise ValueError("Docker volume list failed")
        status["volumes"] = {
            "total": len([line for line in volumes.stdout.splitlines() if line.strip()])
        }
    except (OSError, ValueError):
        warnings.append(
            {
                "code": "docker_volumes_unavailable",
                "message": "Docker volume count could not be read",
            }
        )

    return status, warnings
