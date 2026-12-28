"""Compare one planned Compose project with current Docker Engine objects."""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Any

from .observed import DockerInventory
from .resources import ResourceKind, ResourcePlan, ResourceRequest


def _record(
    code: str,
    planned: ResourceRequest,
    *,
    existing_kind: str,
    existing_key: str,
    project: str | None = None,
    service: str | None = None,
    docker_id: str | None = None,
    message: str,
) -> dict[str, Any]:
    return {
        "code": code,
        "planned": {"resource_id": planned.id, "kind": planned.kind.value, "key": planned.key},
        "existing": {
            "kind": existing_kind,
            "key": existing_key,
            "project": project,
            "service": service,
            "docker_id": docker_id,
        },
        "message": message,
    }


def _path_overlaps(left: str, right: str) -> bool:
    first = Path(left).resolve(strict=False)
    second = Path(right).resolve(strict=False)
    return first == second or first in second.parents or second in first.parents


def _host_overlaps(left: str, right: str) -> bool:
    if left == right or "*" in (left, right):
        return True
    # Docker's wildcard IPv6 binding may also cover IPv4 on some hosts.
    if "::" in (left, right):
        return True
    if left == "0.0.0.0":
        return ":" not in right
    if right == "0.0.0.0":
        return ":" not in left
    return False


def _port_overlaps(planned: ResourceRequest, published: int, host: str, protocol: str) -> bool:
    attrs = planned.attributes
    return (
        attrs.get("protocol") == protocol
        and attrs.get("published") == published
        and _host_overlaps(str(attrs.get("host_ip", "*")), host)
    )


def _requested_access(plan: ResourcePlan) -> dict[str, str]:
    result: dict[str, str] = {}
    for borrowing in plan.borrowings:
        if borrowing.access is None:
            continue
        previous = result.get(borrowing.resource_id)
        result[borrowing.resource_id] = "write" if "write" in (previous, borrowing.access) else "read"
    return result


def analyze_conflicts(
    plan: ResourcePlan,
    observed: DockerInventory,
) -> dict[str, Any]:
    """Return concrete collisions; dynamic Docker allocations remain warnings."""

    networks = {item["name"]: item for item in observed.networks}
    volumes = {item["name"]: item for item in observed.volumes}
    containers = {item["name"]: item for item in observed.containers}
    containers_by_id = {item["id"]: item for item in observed.containers}
    planned_networks = {
        item.key: item for item in plan.resources if item.kind == ResourceKind.NETWORK
    }
    active_volume_names = {
        mount["name"]
        for container in observed.containers if container.get("active")
        for mount in container["mounts"]
        if mount["type"] == "volume" and mount.get("name")
    }
    access = _requested_access(plan)
    results: list[dict[str, Any]] = []

    for resource in plan.resources:
        if resource.kind == ResourceKind.PROJECT and resource.key in observed.projects:
            results.append(_record(
                "project_in_use", resource,
                existing_kind="project", existing_key=resource.key, project=resource.key,
                message=f"Compose project {resource.key} already has Docker objects",
            ))

        elif resource.kind == ResourceKind.CONTAINER and resource.key in containers:
            current = containers[resource.key]
            results.append(_record(
                "container_name_in_use", resource,
                existing_kind="container", existing_key=current["name"],
                project=current["project"], service=current["service"], docker_id=current["id"],
                message=f"Container name {resource.key} already exists",
            ))

        elif resource.kind == ResourceKind.NETWORK:
            current = networks.get(resource.key)
            if resource.attributes.get("external"):
                if current is None:
                    results.append(_record(
                        "external_network_missing", resource,
                        existing_kind="network", existing_key=resource.key,
                        message=f"External network {resource.key} does not exist",
                    ))
            elif current is not None:
                results.append(_record(
                    "network_name_in_use", resource,
                    existing_kind="network", existing_key=current["name"],
                    project=current["project"], docker_id=current["id"],
                    message=f"Network name {resource.key} already exists",
                ))

        elif resource.kind == ResourceKind.SUBNET and not resource.attributes.get("dynamic"):
            requested = ipaddress.ip_network(resource.key, strict=True)
            network_name = resource.attributes.get("network")
            network_request = planned_networks.get(network_name)
            for current in observed.networks:
                if current["name"] == network_name and network_request and network_request.attributes.get("external"):
                    continue
                for block in current["subnets"]:
                    allocated = ipaddress.ip_network(block["subnet"], strict=False)
                    if requested.version != allocated.version or not requested.overlaps(allocated):
                        continue
                    results.append(_record(
                        "subnet_overlap", resource,
                        existing_kind="subnet", existing_key=str(allocated),
                        project=current["project"], docker_id=current["id"],
                        message=f"Subnet {requested} overlaps {allocated} on network {current['name']}",
                    ))

        elif resource.kind == ResourceKind.IP_ADDRESS:
            network = networks.get(resource.attributes.get("network"))
            if network is None:
                continue
            address = resource.attributes.get("address")
            for endpoint in network["endpoints"]:
                for field in ("ipv4_address", "ipv6_address"):
                    actual = endpoint.get(field)
                    if not actual or str(ipaddress.ip_interface(actual).ip) != address:
                        continue
                    owner = containers_by_id.get(endpoint["container_id"], {})
                    results.append(_record(
                        "ip_address_in_use", resource,
                        existing_kind="ip_address", existing_key=f"{network['name']}/{address}",
                        project=owner.get("project"), service=owner.get("service"),
                        docker_id=endpoint["container_id"],
                        message=f"IP {address} is already attached to network {network['name']}",
                    ))

        elif resource.kind == ResourceKind.VOLUME:
            current = volumes.get(resource.key)
            if resource.attributes.get("external"):
                if current is None:
                    results.append(_record(
                        "external_volume_missing", resource,
                        existing_kind="volume", existing_key=resource.key,
                        message=f"External volume {resource.key} does not exist",
                    ))
                else:
                    wanted_access = access.get(resource.id)
                    if wanted_access is None:
                        continue
                    for container in observed.containers:
                        if not container.get("active"):
                            continue
                        for mount in container["mounts"]:
                            if mount["type"] != "volume" or mount["name"] != resource.key:
                                continue
                            if wanted_access == "read" and mount["read_only"]:
                                continue
                            results.append(_record(
                                "volume_access_overlap", resource,
                                existing_kind="volume", existing_key=resource.key,
                                project=container["project"], service=container["service"],
                                docker_id=container["id"],
                                message=f"Volume {resource.key} is already mounted with incompatible access",
                            ))
            elif current is not None:
                results.append(_record(
                    "volume_name_in_use", resource,
                    existing_kind="volume", existing_key=current["name"],
                    project=current["project"],
                    message=f"Volume name {resource.key} already exists",
                ))

        elif resource.kind == ResourceKind.BIND_PATH:
            wanted_access = access.get(resource.id, "read")
            for container in observed.containers:
                if not container.get("active"):
                    continue
                for mount in container["mounts"]:
                    if mount["type"] != "bind" or not mount["source"]:
                        continue
                    if not _path_overlaps(resource.key, mount["source"]):
                        continue
                    if wanted_access == "read" and mount["read_only"]:
                        continue
                    results.append(_record(
                        "bind_path_overlap", resource,
                        existing_kind="bind_path", existing_key=mount["source"],
                        project=container["project"], service=container["service"],
                        docker_id=container["id"],
                        message=f"Host path {resource.key} has incompatible access with a mount on {container['name']}",
                    ))
            for volume in observed.volumes:
                source = volume.get("bind_source")
                if (
                    not source or volume["name"] not in active_volume_names
                    or not _path_overlaps(resource.key, source)
                ):
                    continue
                if wanted_access == "read" and volume["bind_read_only"]:
                    continue
                results.append(_record(
                    "bind_path_overlap", resource,
                    existing_kind="bind_path", existing_key=source,
                    project=volume["project"],
                    message=f"Host path {resource.key} overlaps bind-backed volume {volume['name']}",
                ))

        elif resource.kind == ResourceKind.HOST_PORT:
            attrs = resource.attributes
            if attrs.get("published") is not None:
                for container in observed.containers:
                    if not container.get("active"):
                        continue
                    for port in container["ports"]:
                        if not _port_overlaps(resource, port["host_port"], port["host_ip"], port["protocol"]):
                            continue
                        key = f"{port['protocol']}/{port['host_ip']}/{port['host_port']}"
                        results.append(_record(
                            "host_port_in_use", resource,
                            existing_kind="host_port", existing_key=key,
                            project=container["project"], service=container["service"],
                            docker_id=container["id"],
                            message=f"Host port {key} is already published by {container['name']}",
                        ))
            elif attrs.get("candidate_range"):
                start, end = attrs["candidate_range"]
                actual_ports = [
                    port for container in observed.containers if container.get("active")
                    for port in container["ports"]
                ]
                if all(any(
                    port["protocol"] == attrs["protocol"]
                    and port["host_port"] == number
                    and _host_overlaps(str(attrs.get("host_ip", "*")), port["host_ip"])
                    for port in actual_ports
                ) for number in range(start, end + 1)):
                    results.append(_record(
                        "host_port_range_exhausted", resource,
                        existing_kind="host_port", existing_key=f"{attrs['protocol']}/{start}-{end}",
                        message=f"No host port is free in {start}-{end}/{attrs['protocol']}",
                    ))

        elif resource.kind == ResourceKind.IMAGE_TAG and access.get(resource.id) == "write":
            for container in observed.containers:
                if not container.get("active") or container["image_ref"] != resource.key:
                    continue
                results.append(_record(
                    "image_tag_in_use", resource,
                    existing_kind="image_tag", existing_key=resource.key,
                    project=container["project"], service=container["service"],
                    docker_id=container["id"],
                    message=f"Image tag {resource.key} is referenced by {container['name']}",
                ))

    unique = {(row["code"], row["planned"]["resource_id"], row["existing"]["key"], row["existing"]["docker_id"]): row for row in results}
    conflicts = sorted(unique.values(), key=lambda row: (
        row["code"], row["planned"]["key"], row["existing"]["key"], row["existing"]["docker_id"] or ""
    ))
    return {
        "planned": {
            "source": plan.source,
            "project": plan.project,
            "resource_count": len(plan.resources),
        },
        "daemon": observed.daemon,
        "observed": {
            "project_count": len(observed.projects),
            "network_count": len(observed.networks),
            "container_count": len(observed.containers),
            "volume_count": len(observed.volumes),
        },
        "conflict_count": len(conflicts),
        "conflicts": conflicts,
    }
