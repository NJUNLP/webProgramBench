"""Extract concrete resource requests from one fully rendered Compose file."""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from typing import Any

from wcs_recipe.compose import ComposeConfigError, compose_config
from .resources import (
    Borrowing,
    BorrowUsage,
    ResourceKind,
    ResourcePlan,
    ResourceRequest,
    ResourceScope,
)


class ComposeParseError(ValueError):
    """The input cannot be converted into a trustworthy resource plan."""


def _mapping(value: Any, context: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ComposeParseError(f"{context} must be a mapping with string keys")
    return value


def _list(value: Any, context: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ComposeParseError(f"{context} must be a list")
    return value


def _text(value: Any, context: str) -> str:
    if not isinstance(value, str) or not value:
        raise ComposeParseError(f"{context} must be a nonempty string")
    if re.search(r"\$\{[^}]+\}", value):
        raise ComposeParseError(f"{context} contains an unrendered Compose variable")
    return value


def _positive_int(value: Any, context: str, *, allow_zero: bool = False) -> int:
    if isinstance(value, bool) or not (
        isinstance(value, int) or isinstance(value, str) and value.isdecimal()
    ):
        raise ComposeParseError(f"{context} must be an integer")
    parsed = int(value)
    if parsed < (0 if allow_zero else 1):
        raise ComposeParseError(f"{context} must be {'nonnegative' if allow_zero else 'positive'}")
    return parsed


def _boolean(value: Any, context: str) -> bool:
    if not isinstance(value, bool):
        raise ComposeParseError(f"{context} must be a boolean")
    return value


def _ip(value: Any, context: str) -> str:
    try:
        return str(ipaddress.ip_address(_text(value, context)))
    except ValueError as exc:
        raise ComposeParseError(f"{context} is not a valid IP address: {value!r}") from exc


def _cidr(value: Any, context: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    try:
        return ipaddress.ip_network(_text(value, context), strict=True)
    except ValueError as exc:
        raise ComposeParseError(f"{context} is not a valid network CIDR: {value!r}") from exc


def _host_path(value: Any, base_dir: Path, context: str) -> str:
    supplied = _text(value, context)
    path = Path(supplied).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return str(path.resolve(strict=False))


def _actual_name(project: str, logical: str, config: dict[str, Any], kind: str) -> str:
    explicit = config.get("name")
    if explicit is not None:
        return _text(explicit, f"{kind}.{logical}.name")
    if config.get("external", False):
        return logical
    return f"{project}_{logical}"


class _PlanBuilder:
    def __init__(self, path: Path, document: dict[str, Any], project: str):
        self.path = path
        self.base_dir = path.parent
        self.document = document
        self.project = project
        self.resources: dict[tuple[ResourceKind, ResourceScope, str], ResourceRequest] = {}
        self.borrowings: list[Borrowing] = []
        self.warnings: list[dict[str, str]] = []
        self.networks: dict[str, ResourceRequest] = {}
        self.network_subnets: dict[str, list[ipaddress.IPv4Network | ipaddress.IPv6Network]] = {}
        self.volumes: dict[str, ResourceRequest] = {}
        self.configs: dict[str, ResourceRequest] = {}
        self.secrets: dict[str, ResourceRequest] = {}
        self.containers: dict[str, list[ResourceRequest]] = {}
        self._static_ips: dict[tuple[str, str], str] = {}
        self._host_ports: dict[tuple[str, str, int], str] = {}

    def resource(
        self,
        kind: ResourceKind,
        scope: ResourceScope,
        key: str,
        **attributes: Any,
    ) -> ResourceRequest:
        identity = (kind, scope, key)
        existing = self.resources.get(identity)
        if existing is not None:
            if attributes and existing.attributes != attributes:
                raise ComposeParseError(f"conflicting declarations for {kind.value} {key!r}")
            return existing
        value = ResourceRequest(kind, scope, key, attributes)
        self.resources[identity] = value
        return value

    def borrow(
        self,
        resource: ResourceRequest,
        usage: BorrowUsage,
        *,
        service: str | None = None,
        access: str | None = None,
        target: str | None = None,
        **details: Any,
    ) -> None:
        self.borrowings.append(Borrowing(
            resource_id=resource.id,
            project=self.project,
            service=service,
            usage=usage,
            access=access,
            target=target,
            details=details,
        ))

    def warn(self, code: str, message: str) -> None:
        self.warnings.append({"code": code, "message": message})

    def parse(self) -> ResourcePlan:
        project = self.resource(ResourceKind.PROJECT, ResourceScope.DOCKER_DAEMON, self.project)
        self.borrow(project, BorrowUsage.DECLARE)
        self._containers()
        self._networks()
        self._volumes()
        self._config_secrets()
        self._services()
        resources = tuple(sorted(
            self.resources.values(),
            key=lambda item: (item.kind.value, item.scope.value, item.key),
        ))
        borrowings = tuple(sorted(
            self.borrowings,
            key=lambda item: (item.service or "", item.resource_id, item.usage.value, item.target or ""),
        ))
        return ResourcePlan(
            source=str(self.path),
            base_directory=str(self.base_dir),
            project=self.project,
            resources=resources,
            borrowings=borrowings,
        )

    def _networks(self) -> None:
        configs = _mapping(self.document.get("networks"), "networks")
        for logical, raw in configs.items():
            config = _mapping(raw, f"networks.{logical}")
            external = _boolean(config.get("external", False), f"networks.{logical}.external")
            name = _actual_name(self.project, logical, config, "networks")
            network = self.resource(
                ResourceKind.NETWORK,
                ResourceScope.DOCKER_DAEMON,
                name,
                logical_name=logical,
                external=external,
                driver=config.get("driver"),
                internal=config.get("internal", False),
            )
            self.networks[logical] = network
            self.borrow(network, BorrowUsage.REFERENCE if external else BorrowUsage.CREATE)
            ipam = _mapping(config.get("ipam"), f"networks.{logical}.ipam")
            subnets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
            for index, raw_block in enumerate(_list(ipam.get("config"), f"networks.{logical}.ipam.config")):
                block = _mapping(raw_block, f"networks.{logical}.ipam.config[{index}]")
                if "subnet" not in block:
                    raise ComposeParseError(f"networks.{logical}.ipam.config[{index}] has no subnet")
                subnet = _cidr(block["subnet"], f"networks.{logical}.ipam.config[{index}].subnet")
                gateway = block.get("gateway")
                if gateway is not None:
                    parsed_gateway = ipaddress.ip_address(_ip(gateway, f"networks.{logical}.gateway"))
                    if parsed_gateway not in subnet:
                        raise ComposeParseError(f"networks.{logical}.gateway is outside {subnet}")
                ip_range = block.get("ip_range")
                if ip_range is not None:
                    parsed_range = _cidr(ip_range, f"networks.{logical}.ip_range")
                    if parsed_range.version != subnet.version or not parsed_range.subnet_of(subnet):
                        raise ComposeParseError(f"networks.{logical}.ip_range is outside {subnet}")
                subnets.append(subnet)
                subnet_resource = self.resource(
                    ResourceKind.SUBNET,
                    ResourceScope.ROUTING_DOMAIN,
                    str(subnet),
                    network=name,
                    network_resource_id=network.id,
                    logical_network=logical,
                    gateway=str(gateway) if gateway is not None else None,
                    ip_range=str(ip_range) if ip_range is not None else None,
                )
                self.borrow(subnet_resource, BorrowUsage.ALLOCATE, network=name)
            self.network_subnets[logical] = subnets
            if not external and not subnets:
                requested_subnet = self.resource(
                    ResourceKind.SUBNET,
                    ResourceScope.ROUTING_DOMAIN,
                    f"auto/{name}",
                    network=name,
                    network_resource_id=network.id,
                    logical_network=logical,
                    dynamic=True,
                )
                self.borrow(requested_subnet, BorrowUsage.ALLOCATE, network=name)
                self.warn("dynamic_subnet", f"Network {name} has no explicit IPAM subnet; Docker will allocate one")

    def _volumes(self) -> None:
        for logical, raw in _mapping(self.document.get("volumes"), "volumes").items():
            config = _mapping(raw, f"volumes.{logical}")
            external = _boolean(config.get("external", False), f"volumes.{logical}.external")
            name = _actual_name(self.project, logical, config, "volumes")
            volume = self.resource(
                ResourceKind.VOLUME,
                ResourceScope.DOCKER_DAEMON,
                name,
                logical_name=logical,
                external=external,
                anonymous=False,
                driver=config.get("driver"),
            )
            self.volumes[logical] = volume
            self.borrow(volume, BorrowUsage.REFERENCE if external else BorrowUsage.CREATE)
            options = _mapping(config.get("driver_opts"), f"volumes.{logical}.driver_opts")
            mount_options = str(options.get("o", "")).split(",")
            if "bind" in mount_options and "device" in options:
                source = _host_path(options["device"], self.base_dir, f"volumes.{logical}.driver_opts.device")
                path = self.resource(ResourceKind.BIND_PATH, ResourceScope.HOST, source)
                self.borrow(
                    path,
                    BorrowUsage.MOUNT,
                    access="read" if "ro" in mount_options else "write",
                    target=f"volume:{name}",
                    volume_resource_id=volume.id,
                )

    def _containers(self) -> None:
        names: set[str] = set()
        for service, raw in _mapping(self.document.get("services"), "services").items():
            config = _mapping(raw, f"services.{service}")
            if "extends" in config:
                raise ComposeParseError(f"services.{service}.extends must be resolved before parsing")
            if "profiles" in config:
                self.warn("profile_selection", f"Service {service} has profiles; parser includes it as active")
            deploy = _mapping(config.get("deploy"), f"services.{service}.deploy")
            scale = _positive_int(
                config.get("scale", deploy.get("replicas", 1)),
                f"services.{service}.scale",
                allow_zero=True,
            )
            explicit_name = config.get("container_name")
            if explicit_name is not None and scale > 1:
                raise ComposeParseError(f"services.{service} cannot scale with container_name")
            containers: list[ResourceRequest] = []
            for index in range(1, scale + 1):
                name = (
                    _text(explicit_name, f"services.{service}.container_name")
                    if explicit_name else f"{self.project}-{service}-{index}"
                )
                if name in names:
                    raise ComposeParseError(f"container name {name!r} is used by more than one service")
                names.add(name)
                container = self.resource(
                    ResourceKind.CONTAINER,
                    ResourceScope.DOCKER_DAEMON,
                    name,
                    service=service,
                    replica=index,
                )
                containers.append(container)
                self.borrow(container, BorrowUsage.RUN, service=service, replica=index)
            self.containers[service] = containers

    def _config_secrets(self) -> None:
        for section, kind, registry in (
            ("configs", ResourceKind.CONFIG, self.configs),
            ("secrets", ResourceKind.SECRET, self.secrets),
        ):
            for logical, raw in _mapping(self.document.get(section), section).items():
                config = _mapping(raw, f"{section}.{logical}")
                external = _boolean(config.get("external", False), f"{section}.{logical}.external")
                name = _actual_name(self.project, logical, config, section)
                resource = self.resource(
                    kind, ResourceScope.DOCKER_DAEMON, name,
                    logical_name=logical, external=external,
                )
                registry[logical] = resource
                self.borrow(resource, BorrowUsage.REFERENCE if external else BorrowUsage.CREATE)
                if "file" in config:
                    path = _host_path(config["file"], self.base_dir, f"{section}.{logical}.file")
                    source = self.resource(ResourceKind.BIND_PATH, ResourceScope.HOST, path)
                    self.borrow(
                        source, BorrowUsage.REFERENCE, access="read",
                        target=f"{section}:{name}", parent_resource_id=resource.id,
                    )

    def _services(self) -> None:
        for service, raw in _mapping(self.document.get("services"), "services").items():
            config = _mapping(raw, f"services.{service}")
            if not self.containers[service]:
                self._service_build(service, config)
                continue
            self._service_networks(service, config)
            self._service_mounts(service, config)
            self._service_config_secrets(service, config)
            self._service_ports(service, config)
            self._service_build(service, config)

    def _service_networks(self, service: str, config: dict[str, Any]) -> None:
        network_mode = config.get("network_mode")
        if network_mode is not None:
            mode = _text(network_mode, f"services.{service}.network_mode")
            if config.get("networks"):
                raise ComposeParseError(f"services.{service} cannot set networks and network_mode")
            if mode.startswith("service:"):
                target = mode.removeprefix("service:")
                containers = self.containers.get(target)
                if not containers:
                    raise ComposeParseError(f"services.{service}.network_mode references missing service {target!r}")
                if len(containers) != 1:
                    raise ComposeParseError(f"services.{service}.network_mode needs exactly one {target} container")
                self.borrow(containers[0], BorrowUsage.SHARE_NETWORK_NAMESPACE, service=service, target_service=target)
            elif mode.startswith("container:"):
                name = mode.removeprefix("container:")
                resource = self.resource(ResourceKind.CONTAINER, ResourceScope.DOCKER_DAEMON, name)
                self.borrow(resource, BorrowUsage.SHARE_NETWORK_NAMESPACE, service=service, target_container=name)
            elif mode == "host":
                self.warn(
                    "host_network",
                    f"Service {service} uses host networking; listening ports need explicit claims",
                )
            elif mode != "none":
                raise ComposeParseError(f"unsupported network_mode for services.{service}: {mode}")
            return

        raw_networks = config.get("networks")
        if raw_networks is None or raw_networks == {}:
            attachments: dict[str, Any] = {"default": {}}
        else:
            attachments = _mapping(raw_networks, f"services.{service}.networks")
        for logical, raw_attachment in attachments.items():
            network = self.networks.get(logical)
            if network is None:
                raise ComposeParseError(f"services.{service} references undeclared network {logical!r}")
            attachment = _mapping(raw_attachment, f"services.{service}.networks.{logical}")
            self.borrow(network, BorrowUsage.ATTACH, service=service, logical_network=logical)
            for field in ("ipv4_address", "ipv6_address"):
                if field not in attachment:
                    continue
                if len(self.containers[service]) != 1:
                    raise ComposeParseError(f"services.{service} cannot scale with a fixed IP address")
                address = _ip(attachment[field], f"services.{service}.networks.{logical}.{field}")
                parsed_ip = ipaddress.ip_address(address)
                subnets = self.network_subnets[logical]
                if subnets and not any(parsed_ip in subnet for subnet in subnets):
                    raise ComposeParseError(f"IP {address} for services.{service} is outside network {logical}")
                owner_key = (network.key, address)
                previous = self._static_ips.get(owner_key)
                if previous is not None and previous != service:
                    raise ComposeParseError(
                        f"IP {address} on network {network.key} is used by both {previous} and {service}"
                    )
                self._static_ips[owner_key] = service
                ip_resource = self.resource(
                    ResourceKind.IP_ADDRESS,
                    ResourceScope.DOCKER_NETWORK,
                    f"{network.key}/{address}",
                    network=network.key,
                    network_resource_id=network.id,
                    address=address,
                )
                self.borrow(ip_resource, BorrowUsage.ALLOCATE, service=service, logical_network=logical)

    def _service_mounts(self, service: str, config: dict[str, Any]) -> None:
        for index, raw_mount in enumerate(_list(config.get("volumes"), f"services.{service}.volumes")):
            context = f"services.{service}.volumes[{index}]"
            mount = _mapping(raw_mount, context)
            kind = _text(mount.get("type"), f"{context}.type")
            source = mount.get("source")
            target = mount.get("target")
            read_only = _boolean(mount.get("read_only", False), f"{context}.read_only")
            target = _text(target, f"{context}.target")
            if not target.startswith("/"):
                raise ComposeParseError(f"{context}.target must be an absolute container path")
            if kind == "bind":
                if source is None:
                    raise ComposeParseError(f"{context} bind mount has no source")
                path = _host_path(source, self.base_dir, f"{context}.source")
                resource = self.resource(ResourceKind.BIND_PATH, ResourceScope.HOST, path)
                self.borrow(
                    resource, BorrowUsage.MOUNT, service=service,
                    access="read" if read_only else "write", target=target,
                )
            elif kind == "volume" and source:
                logical = _text(source, f"{context}.source")
                resource = self.volumes.get(logical)
                if resource is None:
                    raise ComposeParseError(f"{context} references undeclared volume {logical!r}")
                self.borrow(
                    resource, BorrowUsage.MOUNT, service=service,
                    access="read" if read_only else "write", target=target,
                )
            elif kind == "volume":
                for container in self.containers[service]:
                    key = f"{container.key}:{target}"
                    volume = self.resource(
                        ResourceKind.VOLUME, ResourceScope.DOCKER_DAEMON, key,
                        anonymous=True, container=container.key,
                    )
                    self.borrow(
                        volume, BorrowUsage.MOUNT, service=service,
                        access="read" if read_only else "write",
                        target=target, container=container.key,
                    )
            elif kind == "tmpfs":
                self._tmpfs(service, target, mount)
            elif kind == "image":
                image = _text(source, f"{context}.source")
                resource = self.resource(ResourceKind.IMAGE_TAG, ResourceScope.DOCKER_DAEMON, image)
                self.borrow(
                    resource, BorrowUsage.MOUNT, service=service,
                    access="read", target=target,
                    subpath=(mount.get("image") or {}).get("subpath", ""),
                )
            else:
                raise ComposeParseError(f"unsupported mount type {kind!r} in {context}")

        raw_tmpfs = config.get("tmpfs")
        if isinstance(raw_tmpfs, str):
            entries = [raw_tmpfs]
        else:
            entries = _list(raw_tmpfs, f"services.{service}.tmpfs")
        for index, entry in enumerate(entries):
            if not isinstance(entry, str):
                raise ComposeParseError(f"services.{service}.tmpfs[{index}] must be a string")
            target = entry.split(":", 1)[0]
            if not target.startswith("/"):
                raise ComposeParseError(f"services.{service}.tmpfs[{index}] needs an absolute path")
            self._tmpfs(service, target, {"options": entry.split(":", 1)[1] if ":" in entry else None})

    def _service_config_secrets(self, service: str, config: dict[str, Any]) -> None:
        for section, registry in (("configs", self.configs), ("secrets", self.secrets)):
            for index, raw in enumerate(_list(config.get(section), f"services.{service}.{section}")):
                if isinstance(raw, str):
                    logical = raw
                    target = f"/run/secrets/{logical}" if section == "secrets" else f"/{logical}"
                else:
                    entry = _mapping(raw, f"services.{service}.{section}[{index}]")
                    logical = _text(entry.get("source"), f"services.{service}.{section}[{index}].source")
                    target = entry.get("target")
                    if target is None:
                        target = f"/run/secrets/{logical}" if section == "secrets" else f"/{logical}"
                resource = registry.get(logical)
                if resource is None:
                    raise ComposeParseError(f"services.{service}.{section}[{index}] references undeclared {logical!r}")
                self.borrow(resource, BorrowUsage.MOUNT, service=service, access="read", target=str(target))

    def _tmpfs(self, service: str, target: str, options: dict[str, Any]) -> None:
        for container in self.containers[service]:
            resource = self.resource(
                ResourceKind.TMPFS,
                ResourceScope.CONTAINER,
                f"{container.key}:{target}",
                container=container.key,
                target=target,
                options=options.get("tmpfs", options.get("options")),
            )
            self.borrow(
                resource, BorrowUsage.MOUNT, service=service,
                access="write", target=target, container=container.key,
            )

    def _service_ports(self, service: str, config: dict[str, Any]) -> None:
        if config.get("ports") and len(self.containers[service]) != 1:
            raise ComposeParseError(f"services.{service} with published ports requires one container in this parser")
        for index, raw_port in enumerate(_list(config.get("ports"), f"services.{service}.ports")):
            context = f"services.{service}.ports[{index}]"
            if isinstance(raw_port, str):
                _text(raw_port, context)
            port = _mapping(raw_port, context)
            target = _positive_int(port.get("target"), f"{context}.target")
            published = port.get("published")
            host_ip = port.get("host_ip")
            protocol = _text(port.get("protocol", "tcp"), f"{context}.protocol").lower()
            targets = [target]
            published_ports = (
                self._port_range(published, f"{context}.published")
                if published is not None and published != "" and published != 0 else []
            )
            if protocol not in {"tcp", "udp", "sctp"}:
                raise ComposeParseError(f"{context}.protocol is unsupported: {protocol}")
            if host_ip is None or host_ip == "":
                host = "*"
            else:
                host = _ip(host_ip, f"{context}.host_ip")
            candidate_range = None
            if len(published_ports) > 1 and len(targets) == 1:
                candidate_range = [published_ports[0], published_ports[-1]]
                published_ports = []
            if published_ports and len(published_ports) != len(targets):
                raise ComposeParseError(f"{context} published and target ranges have different lengths")
            for offset, target_port in enumerate(targets):
                if candidate_range:
                    published_port = None
                    key = f"range/{self.project}/{service}/{index}/{protocol}"
                    dynamic = True
                    self.warn(
                        "host_port_range",
                        f"Service {service} needs one host port in {candidate_range[0]}-{candidate_range[1]}",
                    )
                elif published_ports:
                    published_port = published_ports[offset]
                    key = f"{protocol}/{host}/{published_port}"
                    previous = self._host_ports.get((protocol, host, published_port))
                    if previous is not None and previous != service:
                        raise ComposeParseError(f"host port {key} is published by both {previous} and {service}")
                    self._host_ports[(protocol, host, published_port)] = service
                    dynamic = False
                else:
                    published_port = None
                    key = f"auto/{self.project}/{service}/{index}/{offset}/{protocol}"
                    dynamic = True
                    self.warn(
                        "dynamic_host_port",
                        f"Service {service} publishes container port {target_port} to an unallocated host port",
                    )
                resource = self.resource(
                    ResourceKind.HOST_PORT,
                    ResourceScope.HOST,
                    key,
                    protocol=protocol,
                    host_ip=host,
                    published=published_port,
                    dynamic=dynamic,
                    candidate_range=candidate_range,
                )
                self.borrow(resource, BorrowUsage.PUBLISH, service=service, target=str(target_port))

    @staticmethod
    def _port_range(value: Any, context: str) -> list[int]:
        if isinstance(value, str):
            text = _text(value, context)
        elif isinstance(value, int) and not isinstance(value, bool):
            text = str(value)
        else:
            raise ComposeParseError(f"{context} must be a port or port range")
        pieces = text.split("-", 1)
        start = _positive_int(pieces[0], context)
        end = _positive_int(pieces[1], context) if len(pieces) == 2 else start
        if end < start or end > 65535:
            raise ComposeParseError(f"{context} is not a valid port or range")
        return list(range(start, end + 1))

    def _service_build(self, service: str, config: dict[str, Any]) -> None:
        build = config.get("build")
        if build is None:
            return
        image = _text(config.get("image", f"{self.project}-{service}"), f"services.{service}.image")
        resource = self.resource(ResourceKind.IMAGE_TAG, ResourceScope.DOCKER_DAEMON, image)
        self.borrow(resource, BorrowUsage.BUILD, service=service, access="write", when="build")
        context = _mapping(build, f"services.{service}.build").get("context")
        if isinstance(context, str) and not re.match(r"^[a-z]+://", context) and not context.startswith("git@"):
            path = _host_path(context, self.base_dir, f"services.{service}.build.context")
            source = self.resource(ResourceKind.BIND_PATH, ResourceScope.HOST, path)
            self.borrow(source, BorrowUsage.BUILD, service=service, access="read", target="build.context")


def canonical_compose(path: Path) -> dict:
    """Docker's full validation/normalization with implicit environment disabled."""
    try:
        source = path.expanduser().resolve(strict=True)
        if not source.is_file():
            raise OSError("path is not a regular file")
    except OSError as exc:
        raise ComposeParseError(f"cannot read Compose file {path}: {exc}") from exc

    try:
        return compose_config([source], cwd=source.parent)
    except ComposeConfigError as exc:
        raise ComposeParseError(str(exc)) from exc


def plan_from_model(path: Path, document: dict) -> tuple[ResourcePlan, list[dict[str, str]]]:
    project = _text(document.get("name"), "Compose project name")
    if "services" not in document:
        raise ComposeParseError("Compose document has no services mapping")
    builder = _PlanBuilder(path, document, project)
    plan = builder.parse()
    return plan, builder.warnings


def parse_compose(path: Path) -> tuple[ResourcePlan, list[dict[str, str]]]:
    source = path.expanduser().resolve()
    return plan_from_model(source, canonical_compose(source))
