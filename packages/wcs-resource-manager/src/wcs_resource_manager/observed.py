"""Read current Docker objects through the Engine API, without exposing secrets."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import docker
from docker.errors import DockerException, NotFound

from .connection import docker_connection


PROJECT_LABEL = "com.docker.compose.project"
SERVICE_LABEL = "com.docker.compose.service"
WORKSPACE_LABEL = "io.webclonesuite.render.workspace"


class DockerObservationError(RuntimeError):
    """The active daemon could not be inspected completely."""


def _client() -> docker.DockerClient:
    try:
        return docker_connection().client()
    except (OSError, RuntimeError, ValueError) as exc:
        raise DockerObservationError("cannot inspect the active Docker context") from exc


def _path(value: str) -> str:
    return str(Path(value).expanduser().resolve(strict=False))


def _network(data: dict[str, Any]) -> dict[str, Any]:
    labels = data.get("Labels") or {}
    ipam = data.get("IPAM") or {}
    subnets = []
    for entry in ipam.get("Config") or []:
        if isinstance(entry, dict) and entry.get("Subnet"):
            subnets.append({
                "subnet": entry["Subnet"],
                "gateway": entry.get("Gateway"),
                "ip_range": entry.get("IPRange"),
            })
    endpoints = []
    for container_id, entry in (data.get("Containers") or {}).items():
        if not isinstance(entry, dict):
            continue
        endpoints.append({
            "container_id": container_id,
            "name": entry.get("Name"),
            "ipv4_address": entry.get("IPv4Address"),
            "ipv6_address": entry.get("IPv6Address"),
        })
    return {
        "id": data["Id"],
        "name": data["Name"],
        "project": labels.get(PROJECT_LABEL),
        "workspace": labels.get(WORKSPACE_LABEL),
        "logical_name": labels.get("com.docker.compose.network"),
        "driver": data.get("Driver"),
        "internal": bool(data.get("Internal")),
        "subnets": subnets,
        "endpoints": sorted(endpoints, key=lambda entry: entry["container_id"]),
    }


def _container(data: dict[str, Any]) -> dict[str, Any]:
    labels = (data.get("Config") or {}).get("Labels") or {}
    settings = data.get("NetworkSettings") or {}
    state = (data.get("State") or {}).get("Status")
    active = state in {"running", "paused", "restarting"}
    networks = []
    for name, entry in (settings.get("Networks") or {}).items():
        if not isinstance(entry, dict):
            continue
        networks.append({
            "name": name,
            "network_id": entry.get("NetworkID"),
            "ipv4_address": entry.get("IPAddress") or None,
            "ipv6_address": entry.get("GlobalIPv6Address") or None,
        })
    ports = []
    for container_port, bindings in ((settings.get("Ports") or {}) if active else {}).items():
        if not bindings:
            continue
        target, _, protocol = container_port.partition("/")
        for binding in bindings:
            if not isinstance(binding, dict) or not binding.get("HostPort"):
                continue
            ports.append({
                "protocol": protocol or "tcp",
                "host_ip": binding.get("HostIp") or "*",
                "host_port": int(binding["HostPort"]),
                "container_port": int(target),
            })
    mounts = []
    image_mounts = {
        item["Target"]: item
        for item in ((data.get("HostConfig") or {}).get("Mounts") or [])
        if item.get("Type") == "image"
    }
    for mount in data.get("Mounts") or []:
        if not isinstance(mount, dict):
            continue
        mount_type = mount.get("Type")
        source = mount.get("Source")
        mounts.append({
            "type": mount_type,
            "source": _path(source) if mount_type == "bind" and source else source,
            "name": mount.get("Name"),
            "target": mount.get("Destination"),
            "read_only": not bool(mount.get("RW", True)),
        })
        if mount_type == "image":
            declared = image_mounts.get(mount.get("Destination"), {})
            mounts[-1]["source"] = declared.get("Source") or mount.get("Name")
            mounts[-1]["subpath"] = (declared.get("ImageOptions") or {}).get("Subpath", "")
    return {
        "id": data["Id"],
        "name": (data.get("Name") or "").lstrip("/"),
        "project": labels.get(PROJECT_LABEL),
        "workspace": labels.get(WORKSPACE_LABEL),
        "service": labels.get(SERVICE_LABEL),
        "state": state,
        "exit_code": (data.get("State") or {}).get("ExitCode") if state == "exited" else None,
        "health": ((data.get("State") or {}).get("Health") or {}).get("Status", "not_configured"),
        "oneoff": str(labels.get("com.docker.compose.oneoff", "false")).lower() == "true",
        "config_hash": labels.get("com.docker.compose.config-hash"),
        "active": active,
        "image_id": data.get("Image"),
        "image_ref": (data.get("Config") or {}).get("Image"),
        "networks": sorted(networks, key=lambda entry: entry["name"]),
        "ports": sorted(ports, key=lambda entry: (entry["protocol"], entry["host_ip"], entry["host_port"])),
        "mounts": sorted(mounts, key=lambda entry: (entry["target"] or "", entry["source"] or "")),
        "tmpfs": (data.get("HostConfig") or {}).get("Tmpfs") or {},
    }


def _volume(data: dict[str, Any]) -> dict[str, Any]:
    labels = data.get("Labels") or {}
    options = data.get("Options") or {}
    mount_options = set(str(options.get("o", "")).split(","))
    bind_device = options.get("device") if "bind" in mount_options else None
    return {
        "name": data["Name"],
        "project": labels.get(PROJECT_LABEL),
        "workspace": labels.get(WORKSPACE_LABEL),
        "logical_name": labels.get("com.docker.compose.volume"),
        "driver": data.get("Driver"),
        "mountpoint": data.get("Mountpoint"),
        "bind_source": _path(bind_device) if isinstance(bind_device, str) else None,
        "bind_read_only": "ro" in mount_options,
    }


@dataclass(frozen=True)
class DockerInventory:
    daemon: dict[str, Any]
    networks: tuple[dict[str, Any], ...]
    containers: tuple[dict[str, Any], ...]
    volumes: tuple[dict[str, Any], ...]
    warnings: tuple[dict[str, str], ...] = ()

    @property
    def projects(self) -> tuple[str, ...]:
        names = {
            item["project"]
            for group in (self.networks, self.containers, self.volumes)
            for item in group
            if item["project"]
        }
        return tuple(sorted(names))

    def as_dict(self, project: str | None = None) -> dict[str, Any]:
        selected = {project} if project is not None else set(self.projects)
        containers = [item for item in self.containers if item["project"] in selected]
        container_ids = {item["id"] for item in containers}
        network_names = {entry["name"] for item in containers for entry in item["networks"]}
        volume_names = {
            mount["name"]
            for item in containers for mount in item["mounts"]
            if mount["type"] == "volume" and mount["name"]
        }
        networks = [
            {
                **item,
                "owned_by_project": item["project"] in selected,
                "total_endpoint_count": len(item["endpoints"]),
                "endpoints": [
                    endpoint for endpoint in item["endpoints"]
                    if endpoint["container_id"] in container_ids
                ],
            }
            for item in self.networks
            if item["project"] in selected or item["name"] in network_names
        ]
        volumes = [
            {**item, "owned_by_project": item["project"] in selected}
            for item in self.volumes
            if item["project"] in selected or item["name"] in volume_names
        ]
        return {
            "daemon": self.daemon,
            "project": project,
            "found": project is None or project in self.projects,
            "projects": sorted(selected & set(self.projects)),
            "networks": networks,
            "containers": containers,
            "volumes": volumes,
        }


def inspect_container(client, name):
    """Look up a reserved physical name without listing the daemon's containers."""
    try:
        return _container(client.api.inspect_container(name))
    except NotFound:
        return None
    except (DockerException, OSError, ValueError) as exc:
        raise DockerObservationError(f"cannot inspect container {name}") from exc


def _inspect_objects(kind, listed, names, inspect, normalize, warnings):
    observed = []
    for identity in dict.fromkeys(listed):
        try:
            observed.append(normalize(inspect(identity)))
        except NotFound:
            warnings.append({"code": f"{kind}_disappeared", "message": f"{kind.title()} {identity} disappeared during inspection"})
    for name in sorted(set(names) - {item["name"] for item in observed}):
        try:
            observed.append(normalize(inspect(name)))
        except NotFound:
            # A reserved name may legitimately be absent before up or after down.
            pass
    return tuple(sorted(observed, key=lambda item: item["name"]))


def batch_inventory_scope(batch, resources, uses, *, check=None):
    """Select a batch's physical objects and any relevant Engine consumers."""
    names = {kind: set() for kind in ("container", "network", "volume")}
    for resource in resources:
        if resource["kind"] in names:
            names[resource["kind"]].add(resource["key"])
    projects = sorted({use["project"] for use in uses} | {p["name"] for p in batch.get("projects", [])})
    labels = [f"{WORKSPACE_LABEL}={batch['workspace']}", *(f"{PROJECT_LABEL}={name}" for name in projects)]
    created = {use["resource_id"] for use in uses if use["usage"] == "create"}
    writable = {use["resource_id"] for use in uses if use.get("access") == "write"}
    mounts = set()
    filters = []
    if check in ("start", "cleanup"):
        for resource in resources:
            if resource["kind"] == "bind_path" and resource["id"] in writable:
                path = Path(resource["key"])
                mounts.update(str(candidate) for candidate in (path, *path.parents))
    if check == "start":
        mounts.update(r["key"] for r in resources if r["kind"] == "volume" and r["id"] not in created)
        ports = {
            f"{r['attributes']['published']}/{r['attributes']['protocol']}"
            for r in resources if r["kind"] == "host_port" and r["attributes"].get("published") is not None
        }
        if ports:
            filters.append(("publish", sorted(ports)))
    elif check == "cleanup":
        mounts.update(r["key"] for r in resources if r["kind"] == "volume" and r["id"] in created)
        networks = {r["key"] for r in resources if r["kind"] == "network" and r["id"] in created}
        if networks:
            filters.append(("network", sorted(networks)))
    if mounts:
        filters.append(("volume", sorted(mounts)))
    return {"names": names, "labels": labels, "container_filters": filters}


def collect_docker_inventory(client=None, *, names=None, labels=(), container_filters=()) -> DockerInventory:
    """Observe the selected resources, or the entire daemon for conflict checks."""
    try:
        own_client = client is None
        client = client or _client()
        try:
            api = client.api
            info = api.info()
            warnings: list[dict[str, str]] = []
            queries = ([{}] if names is None and not labels and not container_filters else
                       [{"filters": {"label": label}} for label in dict.fromkeys(labels)])
            container_queries = [*queries, *({"filters": {key: values}} for key, values in container_filters)]

            def listed_volumes():
                for query in queries:
                    listing = api.volumes(**query)
                    for _ in listing.get("Warnings") or []:
                        warnings.append({"code": "docker_volume_list_warning",
                                         "message": "Docker reported an incomplete volume listing"})
                    yield from (item["Name"] for item in listing.get("Volumes") or [])

            names = names or {}
            networks = _inspect_objects(
                "network", (row["Id"] for query in queries for row in api.networks(**query)),
                names.get("network", ()), api.inspect_network, _network, warnings,
            )
            containers = _inspect_objects(
                "container", (row["Id"] for query in container_queries for row in api.containers(all=True, **query)),
                names.get("container", ()), api.inspect_container, _container, warnings,
            )
            volumes = _inspect_objects(
                "volume", listed_volumes(), names.get("volume", ()), api.inspect_volume, _volume, warnings,
            )
            return DockerInventory(
                daemon={
                    "id": info.get("ID"),
                    "name": info.get("Name"),
                    "server_version": info.get("ServerVersion"),
                },
                networks=networks,
                containers=containers,
                volumes=volumes,
                warnings=tuple(warnings),
            )
        finally:
            if own_client:
                client.close()
    except DockerObservationError:
        raise
    except (DockerException, OSError, ValueError) as exc:
        raise DockerObservationError(f"cannot inspect Docker Engine: {exc}") from exc
