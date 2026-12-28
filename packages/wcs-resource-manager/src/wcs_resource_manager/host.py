"""Host capacity snapshots. Values describe the machine at collection time."""

from __future__ import annotations

import os
import platform
import socket
from pathlib import Path
from typing import Any, Iterable

import psutil

from .docker import collect_docker_status


def _percent(used: int, total: int) -> float | None:
    return round(100.0 * used / total, 1) if total else None


def _mount_for(path: Path, partitions: list[Any]) -> tuple[str, str, str]:
    resolved = str(path)
    for partition in sorted(partitions, key=lambda item: len(item.mountpoint), reverse=True):
        mountpoint = partition.mountpoint.rstrip("/") or "/"
        if resolved == mountpoint or resolved.startswith(mountpoint.rstrip("/") + "/"):
            return mountpoint, partition.device, partition.fstype
    return "/", "", "unknown"


def _filesystem_status(paths: Iterable[Path]) -> list[dict[str, Any]]:
    partitions = psutil.disk_partitions(all=True)
    grouped: dict[str, dict[str, Any]] = {}
    for supplied_path in paths:
        try:
            path = supplied_path.expanduser().resolve(strict=True)
            stats = os.statvfs(path)
        except OSError as exc:
            raise ValueError(f"Cannot inspect filesystem path {supplied_path}: {exc.strerror or exc}") from exc
        mountpoint, device, fstype = _mount_for(path, partitions)
        if mountpoint in grouped:
            if str(path) not in grouped[mountpoint]["paths"]:
                grouped[mountpoint]["paths"].append(str(path))
            continue

        block_size = stats.f_frsize or stats.f_bsize
        total = stats.f_blocks * block_size
        free = stats.f_bfree * block_size
        available = stats.f_bavail * block_size
        inode_total = stats.f_files
        inode_free = stats.f_ffree
        inode_available = stats.f_favail
        grouped[mountpoint] = {
            "mountpoint": mountpoint,
            "device": device,
            "filesystem_type": fstype,
            "paths": [str(path)],
            "total_bytes": total,
            "used_bytes": total - free,
            "free_bytes": free,
            "available_bytes": available,
            "used_percent": _percent(total - free, total),
            "inodes": {
                "total": inode_total or None,
                "used": inode_total - inode_free if inode_total else None,
                "free": inode_free if inode_total else None,
                "available": inode_available if inode_total else None,
                "used_percent": _percent(inode_total - inode_free, inode_total),
            },
        }
    return [grouped[key] for key in sorted(grouped)]


def _inotify_limits() -> dict[str, int] | None:
    root = Path("/proc/sys/fs/inotify")
    fields = ("max_user_instances", "max_user_watches", "max_queued_events")
    try:
        return {field: int((root / field).read_text(encoding="ascii").strip()) for field in fields}
    except (OSError, ValueError):
        return None


def collect_host_status(extra_paths: Iterable[Path] = ()) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Collect read-only host metrics and optional Docker daemon facts."""
    cpu_busy = round(psutil.cpu_percent(interval=0.2), 1)
    try:
        one, five, fifteen = os.getloadavg()
        load_average: dict[str, float] | None = {
            "1m": round(one, 2),
            "5m": round(five, 2),
            "15m": round(fifteen, 2),
        }
    except OSError:
        load_average = None

    memory = psutil.virtual_memory()
    swap = psutil.swap_memory()
    docker, warnings = collect_docker_status()
    paths = [Path("/"), Path.home(), *extra_paths]
    data_root = docker.get("data_root")
    if docker.get("daemon_local") is True and isinstance(data_root, str) and data_root:
        try:
            os.statvfs(data_root)
            paths.append(Path(data_root))
        except OSError:
            warnings.append({
                "code": "docker_data_root_unavailable",
                "message": "The local Docker data-root filesystem could not be inspected",
            })
    filesystems = _filesystem_status(paths)
    if docker.get("daemon_local") is True and isinstance(data_root, str):
        for filesystem in filesystems:
            if str(Path(data_root).resolve()) in filesystem["paths"]:
                docker["data_root_filesystem"] = filesystem["mountpoint"]
                docker["data_root_available_bytes"] = filesystem["available_bytes"]
                break

    return {
        "host": {
            "hostname": socket.gethostname(),
            "system": platform.system(),
            "release": platform.release(),
            "architecture": platform.machine(),
            "cpu": {
                "logical_cores": psutil.cpu_count(logical=True),
                "physical_cores": psutil.cpu_count(logical=False),
                "busy_percent": cpu_busy,
                "idle_percent": round(100.0 - cpu_busy, 1),
                "load_average": load_average,
            },
            "memory": {
                "total_bytes": memory.total,
                "used_bytes": memory.total - memory.available,
                "available_bytes": memory.available,
                "used_percent": _percent(memory.total - memory.available, memory.total),
            },
            "swap": {
                "total_bytes": swap.total,
                "used_bytes": swap.used,
                "available_bytes": swap.free,
                "used_percent": _percent(swap.used, swap.total),
            },
            "filesystems": filesystems,
            "inotify_limits": _inotify_limits(),
        },
        "docker": docker,
    }, warnings
