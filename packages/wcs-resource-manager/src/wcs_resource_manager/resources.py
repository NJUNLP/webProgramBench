"""Concrete resource requests and their borrowers, independent of Docker I/O."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class ResourceKind(StrEnum):
    PROJECT = "project"
    NETWORK = "network"
    SUBNET = "subnet"
    IP_ADDRESS = "ip_address"
    CONTAINER = "container"
    VOLUME = "volume"
    BIND_PATH = "bind_path"
    HOST_PORT = "host_port"
    IMAGE_TAG = "image_tag"
    TMPFS = "tmpfs"
    CONFIG = "config"
    SECRET = "secret"


class ResourceScope(StrEnum):
    """Symbolic scopes; the lending table will bind them to real host/daemon IDs."""

    DOCKER_DAEMON = "docker_daemon"
    HOST = "host"
    ROUTING_DOMAIN = "routing_domain"
    DOCKER_NETWORK = "docker_network"
    CONTAINER = "container"


class BorrowUsage(StrEnum):
    DECLARE = "declare"
    CREATE = "create"
    REFERENCE = "reference"
    RUN = "run"
    ATTACH = "attach"
    ALLOCATE = "allocate"
    MOUNT = "mount"
    PUBLISH = "publish"
    BUILD = "build"
    SHARE_NETWORK_NAMESPACE = "share_network_namespace"


@dataclass(frozen=True)
class ResourceRequest:
    kind: ResourceKind
    scope: ResourceScope
    key: str
    attributes: dict[str, Any] = field(default_factory=dict)

    @property
    def id(self) -> str:
        value = f"{self.kind.value}\0{self.scope.value}\0{self.key}".encode("utf-8")
        return f"{self.kind.value}:{hashlib.sha256(value).hexdigest()[:32]}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind.value,
            "scope": self.scope.value,
            "key": self.key,
            "attributes": self.attributes,
        }


@dataclass(frozen=True)
class Borrowing:
    resource_id: str
    project: str
    service: str | None
    usage: BorrowUsage
    access: str | None = None
    target: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "resource_id": self.resource_id,
            "project": self.project,
            "service": self.service,
            "usage": self.usage.value,
            "access": self.access,
            "target": self.target,
            "details": self.details,
        }


@dataclass(frozen=True)
class ResourcePlan:
    source: str
    base_directory: str
    project: str
    resources: tuple[ResourceRequest, ...]
    borrowings: tuple[Borrowing, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "base_directory": self.base_directory,
            "project": self.project,
            "resources": [resource.as_dict() for resource in self.resources],
            "borrowings": [borrowing.as_dict() for borrowing in self.borrowings],
        }
