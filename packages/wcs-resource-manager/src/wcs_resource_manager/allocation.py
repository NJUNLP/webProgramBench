"""Deterministic allocation of a complete symbolic Compose batch.

No Docker or filesystem mutations occur here. The caller supplies inspected
image metadata and a ledger graph while holding the SQLite writer transaction.
"""

from __future__ import annotations

import copy
import hashlib
import ipaddress
import re
from pathlib import Path

from wcs_recipe.compose import compose_config
from wcs_recipe.templates import (
    expression,
    pointer,
    lookup,
    reference_target,
    resolve_references,
    set_value,
    walk,
    auto_kind,
)
from wcs_recipe.yaml_io import load_yaml_bytes, check_tree

from .compose import plan_from_model
from .conflicts import _host_overlaps
from .ledger import ResourceError
from .ipv4 import IPv4Space
from .observed import WORKSPACE_LABEL
from .resources import (
    Borrowing,
    BorrowUsage,
    ResourceKind,
    ResourceRequest,
    ResourceScope,
)


def fail(group, parts, message, code="uncertain_resource"):
    conflict = code == "resource_conflict"
    data = (
        {
            "conflicts": [
                {"project": group, "pointer": pointer(parts), "message": message}
            ]
        }
        if conflict
        else None
    )
    raise ResourceError(
        code,
        group + "#" + pointer(parts) + ": " + message,
        conflict=conflict,
        data=data,
    )


def read_batch(source: Path, destination: Path):
    if (
        source == destination
        or source in destination.parents
        or destination in source.parents
    ):
        raise ResourceError(
            "assembled_input_invalid",
            "Input and destination directories cannot contain each other",
        )
    try:
        snapshot = (source / "experiment.yaml").read_bytes()
        experiment = load_yaml_bytes(snapshot)
        check_tree(experiment, str(source / "experiment.yaml"))
        groups = experiment["projects"]
        if (
            not isinstance(groups, dict)
            or not groups
            or any(not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]*", g) for g in groups)
        ):
            raise ValueError("Invalid projects mapping")
        expected = {g + ".compose.yaml" for g in groups}
        actual = {
            p.name
            for p in source.iterdir()
            if p.name.endswith((".compose.yaml", ".compose.yml"))
        }
        if expected != actual:
            raise ValueError(
                "Project files must exactly match experiment.yaml projects"
            )
        digest = hashlib.sha256(snapshot)
        models = {}
        for group in groups:
            raw = (source / (group + ".compose.yaml")).read_bytes()
            digest.update(b"\0" + group.encode() + b"\0" + raw)
            source_model = load_yaml_bytes(raw)
            check_tree(source_model, group)
            if not isinstance(source_model, dict) or "name" in source_model:
                raise ValueError(f"{group}: assembled Compose must omit name")
            # Composition and file imports must not be executed before WCS
            # rejects them. Docker supplies all other Compose syntax checks.
            for key in ("include", "extends"):
                if key in source_model:
                    fail(group, (key,), "unsupported composition mechanism")
            services = source_model.get("services")
            if isinstance(services, dict):
                for service, node in services.items():
                    if isinstance(node, dict):
                        for key in ("extends", "profiles", "env_file", "label_file"):
                            if key in node:
                                fail(group, ("services", service, key), "unsupported implicit input")
            models[group] = compose_config(
                ["-"], symbolic=True, cwd=source, content=raw
            )
        return models, digest.hexdigest(), snapshot
    except ResourceError:
        raise
    except Exception as exc:
        raise ResourceError(
            "assembled_input_invalid",
            f"{source}: {exc}; legacy output needs a new assemble",
        ) from exc


def project_name(workspace, group):
    digest = hashlib.sha256(str(workspace).encode()).hexdigest()[:16]
    slug = re.sub("[^a-z0-9_-]", "-", group.lower())[:24]
    return f"wcs-{digest}-{slug}"


def origin(models, group, parts, active=()):
    key = group, parts
    if key in active:
        fail(group, parts, "circular resource reference", "reference_cycle")
    value = lookup(models, group, parts)
    expr = expression(value, group + "#" + pointer(parts))
    if expr and expr.startswith("ref:"):
        g, p = reference_target(expr, group + "#" + pointer(parts))
        return origin(models, g, p, (*active, key))
    return group, parts, value


def expand_collection_refs(models):
    # Validate cycles with the same recipe resolver first. Represent every leaf
    # of a deferred collection as a reference to its one source.
    resolve_references(models)

    def expand(group, parts, active=()):
        g, p, value = origin(models, group, parts, active)
        if isinstance(value, dict):
            return {
                key: expand(g, (*p, key), (*active, (group, parts))) for key in value
            }
        if isinstance(value, list):
            return [
                expand(g, (*p, str(i)), (*active, (group, parts)))
                for i in range(len(value))
            ]
        if (g, p) != (group, parts) and expression(value, g + "#" + pointer(p)):
            return "{{ ref:" + g + "#" + pointer(p) + " }}"
        return copy.deepcopy(value)

    return {g: expand(g, ()) for g in models}


def _labels(node, workspace, group, parts):
    labels = node.setdefault("labels", {})
    if (
        not isinstance(labels, dict)
        or WORKSPACE_LABEL in labels
        and labels[WORKSPACE_LABEL] != str(workspace)
    ):
        fail(
            group,
            parts,
            "reserved ownership label disagrees with this workspace",
            "ownership_mismatch",
        )
    labels[WORKSPACE_LABEL] = str(workspace)


def strict(models, workspace, images):
    for group, model in models.items():
        if not isinstance(model.get("services"), dict) or not model["services"]:
            fail(group, ("services",), "expected at least one service")
        for key in ("include", "extends"):
            if key in model:
                fail(group, (key,), "unsupported composition mechanism")
        for section in ("networks", "volumes"):
            for logical, raw in list(model.get(section, {}).items()):
                node = raw or {}
                model[section][logical] = node
                parts = section, logical
                if node.get("external"):
                    if set(node) - {"external", "name"}:
                        fail(
                            group,
                            parts,
                            "external resources may only declare external/name",
                        )
                    if not node.get("name"):
                        node["name"] = logical
                    continue
                supported = {"name", "labels", "external", "driver"} | (
                    {"internal", "attachable", "enable_ipv4", "enable_ipv6", "ipam"}
                    if section == "networks"
                    else set()
                )
                if set(node) - supported or node.get(
                    "driver", "bridge" if section == "networks" else "local"
                ) not in ({"bridge"} if section == "networks" else {"local"}):
                    fail(group, parts, "unsupported driver or resource option")
                _labels(node, workspace, group, parts)
                if section == "networks":
                    if node.get("enable_ipv6") or node.get("enable_ipv4") is False:
                        fail(group, parts, "only IPv4 bridge networking is supported")
                    ipam = node.get("ipam") or {}
                    if (
                        set(ipam) - {"config", "driver"}
                        or ipam.get("driver", "default") != "default"
                    ):
                        fail(
                            group,
                            (*parts, "ipam"),
                            "only default IPAM without options is supported",
                        )
                    blocks = ipam.get("config", [])
                    if not isinstance(blocks, list) or len(blocks) != 1:
                        fail(
                            group,
                            (*parts, "ipam"),
                            "declare exactly one subnet and gateway",
                        )
                    if (
                        not isinstance(blocks[0], dict)
                        or not blocks[0].get("subnet")
                        or not blocks[0].get("gateway")
                    ):
                        fail(
                            group,
                            (*parts, "ipam", "config", "0"),
                            "subnet and gateway must be explicit or auto/ref",
                        )
                    if set(blocks[0]) - {
                        "subnet",
                        "gateway",
                        "ip_range",
                        "aux_addresses",
                    }:
                        fail(
                            group,
                            (*parts, "ipam", "config", "0"),
                            "unsupported IPAM field",
                        )
        for section in ("configs", "secrets"):
            for logical, item in model.get(section, {}).items():
                if (
                    not isinstance(item, dict)
                    or not item.get("file")
                    or set(item) - {"file", "name"}
                ):
                    fail(
                        group,
                        (section, logical),
                        "only explicit local file resources are supported",
                    )
                if (
                    not Path(item["file"]).is_absolute()
                    or not Path(item["file"]).is_file()
                ):
                    fail(
                        group, (section, logical, "file"), "source file does not exist"
                    )
        for name, service in model["services"].items():
            parts = "services", name
            for key in (
                "build",
                "profiles",
                "extends",
                "volumes_from",
                "develop",
                "provider",
                "use_api_socket",
                "gpus",
                "devices",
                "device_cgroup_rules",
                "env_file",
                "label_file",
            ):
                if key in service:
                    fail(
                        group,
                        (*parts, key),
                        "unsupported runtime resource or implicit input",
                    )
            deploy = service.get("deploy") or {}
            if (
                service.get("scale", 1) != 1
                or deploy.get("replicas", 1) != 1
                or deploy.get("mode", "replicated") != "replicated"
                or deploy.get("resources", {}).get("reservations", {}).get("devices")
            ):
                fail(
                    group,
                    parts,
                    "one container per service is required; device allocation is unsupported",
                )
            _labels(service, workspace, group, parts)
            environment = service.get("environment")
            if isinstance(environment, dict) and any(
                value is None for value in environment.values()
            ):
                fail(
                    group,
                    (*parts, "environment"),
                    "implicit host environment values are unsupported",
                )
            if isinstance(environment, list) and any("=" not in entry for entry in environment):
                fail(
                    group, (*parts, "environment"),
                    "implicit host environment values are unsupported",
                )
            image = service.get("image")
            if not isinstance(image, str) or expression(
                image, group + "#" + pointer((*parts, "image"))
            ):
                fail(group, (*parts, "image"), "an existing literal image is required")
            if service.get("pull_policy", "never") != "never":
                fail(
                    group,
                    (*parts, "pull_policy"),
                    "render only uses inspected existing images with pull_policy: never",
                )
            metadata = images[group][name]
            service["image"], service["pull_policy"] = metadata["reference"], "never"
            covered = {
                mount.get("target")
                for mount in service.get("volumes", [])
                if isinstance(mount, dict)
            }
            tmpfs = service.get("tmpfs", [])
            if isinstance(tmpfs, str):
                tmpfs = [tmpfs]
            covered.update(item.split(":", 1)[0] for item in tmpfs)
            for target in metadata["volumes"]:
                if target not in covered:
                    fail(
                        group,
                        (*parts, "volumes"),
                        "image VOLUME target must have an explicit mount: " + target,
                    )
            for i, mount in enumerate(service.get("volumes", [])):
                mp = (*parts, "volumes", str(i))
                if (
                    mount.get("type") not in ("bind", "volume", "tmpfs", "image")
                    or not isinstance(mount.get("target"), str)
                    or not mount["target"].startswith("/")
                ):
                    fail(group, mp, "unsupported mount or nonabsolute target")
                if mount["type"] == "image":
                    mount["source"] = metadata["mounts"][mount["target"]]
                if mount["type"] == "volume" and (
                    not mount.get("source")
                    or mount["source"] not in model.get("volumes", {})
                ):
                    fail(group, mp, "anonymous or undeclared volumes are unsupported")
                if mount["type"] == "bind" and not mount.get("source"):
                    fail(group, mp, "bind source must be explicit or auto")
                if set(mount.get("volume") or {}) - {"nocopy"}:
                    fail(group, mp, "volume subpath or unsupported options")
                if (mount.get("bind") or {}).get(
                    "propagation", "rprivate"
                ) != "rprivate":
                    fail(group, mp, "bind propagation is unsupported")
            mode = service.get("network_mode")
            if mode is not None:
                if mode != "none" and not str(mode).startswith("service:"):
                    fail(
                        group,
                        (*parts, "network_mode"),
                        "only none or service:NAME is supported",
                    )
                if service.get("networks"):
                    fail(group, parts, "network_mode cannot also have networks")
                continue
            attachments = service.get("networks")
            if not isinstance(attachments, dict) or not attachments:
                fail(
                    group,
                    (*parts, "networks"),
                    "every independent endpoint requires an explicit network and IPv4 address",
                )
            for net, attachment in attachments.items():
                if (
                    net not in model.get("networks", {})
                    or not isinstance(attachment, dict)
                    or not attachment.get("ipv4_address")
                    or attachment.get("ipv6_address")
                    or attachment.get("link_local_ips")
                ):
                    fail(
                        group,
                        (*parts, "networks", net),
                        "declare a supported network with an explicit IPv4 address",
                    )
        for parts, value in walk(model):
            expr = expression(value, group + "#" + pointer(parts))
            if expr and expr.startswith("var:"):
                fail(group, parts, "assemble must resolve variables first")
            if expr and expr.startswith("auto"):
                auto_kind(model, parts, expr, group + "#" + pointer(parts))


def allocate(models, workspace, settings, existing, existing_uses, images, *, runtime_user=None):
    models = expand_collection_refs(copy.deepcopy(models))
    strict(models, workspace, images)
    assignments = {}
    names = set()
    for group, model in models.items():
        model["name"] = project_name(workspace, group)
        if model["name"] in names:
            fail(
                group,
                ("name",),
                "generated project name collision",
                "resource_conflict",
            )
        names.add(model["name"])
        for section in ("networks", "volumes"):
            for logical, node in model.get(section, {}).items():
                expr = expression(
                    node.get("name"), group + "#/" + section + "/" + logical
                )
                if not node.get("external") and (
                    not node.get("name") or expr and expr.startswith("auto")
                ):
                    node["name"] = model["name"] + "_" + logical
                    assignments[group + "#" + pointer((section, logical, "name"))] = (
                        node["name"]
                    )
    models = resolve_references(models)

    # Canonical origins prevent refs from becoming new auto requests.
    def read(g, p):
        return origin(models, g, p)[2]

    def assign(g, p, v):
        og, op, _ = origin(models, g, p)
        set_value(models, og, op, v)
        assignments[og + "#" + pointer(op)] = v

    # An execution identity is derived host configuration, not an exclusive
    # resource: several experiments may use the same UID/GID without borrowing.
    # Only an explicit user auto opts in; omitted or literal users are preserved.
    for group, model in models.items():
        for service, node in model["services"].items():
            parts = ("services", service, "user")
            if "user" in node and expression(read(group, parts), group) == "auto":
                if runtime_user is None:
                    fail(group, parts, "render requires the invoking user's UID/GID")
                assign(group, parts, runtime_user)

    networks = {}
    owners = []
    for group, model in models.items():
        for logical, node in model.get("networks", {}).items():
            name = read(group, ("networks", logical, "name"))
            if not isinstance(name, str) or expression(name, group):
                fail(
                    group,
                    ("networks", logical, "name"),
                    "network name remains unresolved",
                )
            if not node.get("external"):
                if name in networks:
                    fail(
                        group,
                        ("networks", logical),
                        "multiple projects create the same network",
                        "resource_conflict",
                    )
                item = {
                    "group": group,
                    "logical": logical,
                    "name": name,
                    "block": node["ipam"]["config"][0],
                    "endpoints": [],
                }
                networks[name] = item
                owners.append(item)
    for resource in existing:
        if resource["kind"] == "network" and resource["key"] not in networks:
            attrs = resource["attributes"]
            if not attrs.get("subnet") or not attrs.get("gateway"):
                continue
            networks[resource["key"]] = {
                "name": resource["key"],
                "block": {
                    k: attrs[k]
                    for k in ("subnet", "gateway", "ip_range", "aux_addresses")
                    if attrs.get(k) is not None
                },
                "endpoints": [],
                "existing": True,
            }
    for group, model in models.items():
        for logical, node in model.get("networks", {}).items():
            name = read(group, ("networks", logical, "name"))
            if name not in networks:
                fail(
                    group,
                    ("networks", logical),
                    "external network is not registered",
                    "external_resource_unmanaged",
                )
        for service, config in model["services"].items():
            for logical in config.get("networks", {}):
                name = read(group, ("networks", logical, "name"))
                networks[name]["endpoints"].append(
                    (group, ("services", service, "networks", logical, "ipv4_address"))
                )
    occupied_subnets = [
        ipaddress.IPv4Network(r["key"]) for r in existing if r["kind"] == "subnet"
    ]
    # Protect this batch's fixed subnet declarations before any auto selection.
    fixed = []
    for item in owners:
        group, logical = item["group"], item["logical"]
        p = ("networks", logical, "ipam", "config", "0", "subnet")
        val = read(group, p)
        expr = expression(val, group)
        if not expr:
            net = ipaddress.IPv4Network(val, strict=True)
            if not 1 <= net.prefixlen <= 30 or not settings.contains_subnet(net):
                fail(
                    group,
                    p,
                    "fixed subnet is outside the allocation universe",
                    "resource_outside_pool",
                )
            if any(net.overlaps(other) for other in occupied_subnets + fixed):
                fail(
                    group,
                    p,
                    "fixed subnet overlaps another reservation",
                    "resource_conflict",
                )
            item["subnet"] = net
            fixed.append(net)
    occupied_subnets += fixed
    subnet_space = IPv4Space(settings.pools, occupied_subnets)
    for item in owners:
        group, logical = item["group"], item["logical"]
        block = item["block"]
        subnet_p = ("networks", logical, "ipam", "config", "0", "subnet")
        endpoint_values = [read(g, p) for g, p in item["endpoints"]]
        offsets = [
            int(expression(v, group).split(":")[1])
            for v in endpoint_values
            if expression(v, group) and expression(v, group).startswith("auto:")
        ]
        fixed_addresses = [
            ipaddress.IPv4Address(v)
            for v in endpoint_values
            if not expression(v, group)
        ]
        gateway = read(group, ("networks", logical, "ipam", "config", "0", "gateway"))
        if not expression(gateway, group):
            fixed_addresses.append(ipaddress.IPv4Address(gateway))
        aux = block.get("aux_addresses") or {}
        fixed_addresses.extend(ipaddress.IPv4Address(v) for v in aux.values())
        ip_range = (
            ipaddress.IPv4Network(block["ip_range"], strict=True)
            if block.get("ip_range")
            else None
        )
        if "subnet" not in item:
            expr = expression(read(group, subnet_p), group)
            if expr is None:
                fail(
                    group,
                    subnet_p,
                    "another created network already claims this referenced subnet",
                    "resource_conflict",
                )
            prefix = int(expr.split(":")[1]) if ":" in expr else settings.default_prefix
            if not 1 <= prefix <= 30:
                fail(group, subnet_p, "ordinary bridge subnet prefix must be /1../30")
            size = 2 ** (32 - prefix)
            if (
                max(offsets, default=1) >= size - 1
                or len(item["endpoints"]) + 1 + len(aux) > size - 2
            ):
                fail(
                    group,
                    subnet_p,
                    "requested offsets or endpoint count do not fit prefix",
                    "subnet_capacity_exceeded",
                )
            required = None
            if fixed_addresses or ip_range:
                anchor = (
                    fixed_addresses[0] if fixed_addresses else ip_range.network_address
                )
                required = ipaddress.IPv4Network((int(anchor), prefix), strict=False)
                if any(ip not in required for ip in fixed_addresses) or (
                    ip_range and not ip_range.subnet_of(required)
                ):
                    fail(
                        group,
                        subnet_p,
                        "fixed addresses or ip_range do not fit the requested prefix",
                        "resource_pool_exhausted",
                    )
            candidate = subnet_space.take(prefix, required=required)
            if candidate is None:
                fail(
                    group,
                    subnet_p,
                    "no compatible subnet in configured pools",
                    "resource_pool_exhausted",
                )
            item["subnet"] = candidate
            assign(group, subnet_p, str(candidate))
    for item in networks.values():
        if not item["endpoints"] and item.get("existing"):
            continue
        net = item.get("subnet") or ipaddress.IPv4Network(
            item["block"]["subnet"], strict=True
        )
        used = {net.network_address, net.broadcast_address}

        def occupy(value, g, p):
            ip = ipaddress.IPv4Address(value)
            if ip not in net or ip in {net.network_address, net.broadcast_address}:
                fail(
                    g,
                    p,
                    "address is outside subnet, reserved or duplicated",
                    "subnet_capacity_exceeded",
                )
            if ip in used:
                fail(
                    g,
                    p,
                    "fixed address overlaps another endpoint, gateway or reserved address",
                    "resource_conflict",
                )
            used.add(ip)
            return str(ip)

        if item.get("existing"):
            used.update(
                ipaddress.IPv4Address(r["attributes"]["address"])
                for r in existing
                if r["kind"] == "ip_address"
                and r["attributes"]["network"] == item["name"]
            )
        for key, value in (item["block"].get("aux_addresses") or {}).items():
            occupy(
                value,
                item.get("group", "external"),
                ("networks", item.get("logical", item["name"]), "aux_addresses", key),
            )
        auto = []
        # Fixed addresses and offsets first, including refs to pending offsets.
        for g, p in item["endpoints"]:
            value = read(g, p)
            expr = expression(value, g)
            if expr and expr == "auto":
                auto.append((g, p))
                continue
            if expr and expr.startswith("auto:"):
                value = str(net.network_address + int(expr.split(":")[1]))
                assign(g, p, value)
            occupy(value, g, p)
        if item.get("existing"):
            occupy(item["block"]["gateway"], "external", ("gateway",))
        else:
            g = item["group"]
            p = ("networks", item["logical"], "ipam", "config", "0", "gateway")
            value = read(g, p)
            if not expression(value, g):
                occupy(value, g, p)
        address_space = IPv4Space(
            [net], [ipaddress.IPv4Network((int(ip), 32)) for ip in used]
        )
        if not item.get("existing") and expression(value, g):
            selected = address_space.take(32)
            if selected is None:
                fail(g, p, "no available gateway", "subnet_capacity_exceeded")
            value = str(selected.network_address)
            assign(g, p, value)
            occupy(value, g, p)
        for g, p in auto:
            current = read(g, p)
            if not expression(current, g):
                occupy(current, g, p)
                address_space.take(
                    32,
                    required=ipaddress.IPv4Network(
                        (int(ipaddress.IPv4Address(current)), 32)
                    ),
                )
                continue
            selected = address_space.take(32)
            if selected is None:
                fail(g, p, "no remaining endpoint address", "subnet_capacity_exceeded")
            value = str(selected.network_address)
            assign(g, p, occupy(value, g, p))
    ports = [r["attributes"] for r in existing if r["kind"] == "host_port"]
    automatic = []
    for group, model in models.items():
        for service, config in model["services"].items():
            for i, port in enumerate(config.get("ports", [])):
                p = ("services", service, "ports", str(i), "published")
                value = read(group, p) if "published" in port else None
                proto = port.get("protocol", "tcp")
                host = port.get("host_ip") or "*"
                if proto not in ("tcp", "udp", "sctp"):
                    fail(group, p, "unsupported protocol")
                if host != "*":
                    try:
                        ipaddress.ip_address(host)
                    except ValueError:
                        fail(group, p, "host_ip must be a literal address")
                if (
                    not str(port.get("target", "")).isdecimal()
                    or not 1 <= int(port["target"]) <= 65535
                ):
                    fail(group, p, "one fixed target port is required")
                attrs = {"protocol": proto, "host_ip": host}
                if value is not None and expression(value, group):
                    automatic.append((group, p, attrs))
                    continue
                if (
                    value is None
                    or not str(value).isdecimal()
                    or not 1 <= int(value) <= 65535
                ):
                    fail(group, p, "published must be a single fixed port or auto")
                attrs["published"] = int(value)
                if not settings.contains_port(int(value)):
                    fail(
                        group,
                        p,
                        "fixed port outside allocation universe",
                        "resource_outside_pool",
                    )
                if any(
                    x["published"] == int(value)
                    and x["protocol"] == proto
                    and _host_overlaps(x["host_ip"], host)
                    for x in ports
                ):
                    fail(
                        group,
                        p,
                        "fixed port overlaps another reservation",
                        "resource_conflict",
                    )
                ports.append(attrs)
    for group, p, attrs in automatic:
        value = read(group, p)
        if not expression(value, group):
            fail(
                group,
                p,
                "independent endpoints cannot share a published port",
                "resource_conflict",
            )
        chosen = None
        for start, end in settings.port_ranges:
            for n in range(start, end + 1):
                if not any(
                    x["published"] == n
                    and x["protocol"] == attrs["protocol"]
                    and _host_overlaps(x["host_ip"], attrs["host_ip"])
                    for x in ports
                ):
                    chosen = n
                    break
            if chosen is not None:
                break
        if chosen is None:
            fail(group, p, "no compatible host port remains", "resource_pool_exhausted")
        assign(group, p, str(chosen))
        ports.append({**attrs, "published": chosen})
    data_dirs = []
    for group, model in models.items():
        for service, config in model["services"].items():
            for i, mount in enumerate(config.get("volumes", [])):
                if mount["type"] != "bind":
                    continue
                p = ("services", service, "volumes", str(i), "source")
                value = read(group, p)
                expr = expression(value, group)
                if expr:
                    source_group, source_parts, _ = origin(models, group, p)
                    if (
                        auto_kind(
                            models[source_group],
                            source_parts,
                            expr,
                            source_group + "#" + pointer(source_parts),
                        )
                        != "bind_path"
                    ):
                        fail(group, p, "bind source must refer to a path resource")
                    source_mount = lookup(models, source_group, source_parts[:-1])
                    if ":" in expr:
                        value = str(workspace / expr.split(":", 1)[1])
                    else:
                        key = hashlib.sha256(source_mount["target"].encode()).hexdigest()[:16]
                        value = str(workspace / "data" / source_group / source_parts[1] / key)
                    assign(group, p, value)
                    data_dirs.append(value)
                else:
                    path = Path(value)
                    if (
                        not path.is_absolute()
                        or not path.exists()
                        and value not in data_dirs
                    ):
                        fail(
                            group,
                            p,
                            "literal bind source must be an existing absolute path",
                        )
                    if str(path.resolve()) != value:
                        assign(group, p, str(path.resolve()))
    models = resolve_references(models)
    for item in owners:
        item["block"] = models[item["group"]]["networks"][item["logical"]]["ipam"][
            "config"
        ][0]
    for group, model in models.items():
        for parts, value in walk(model):
            if expression(value, group + "#" + pointer(parts)):
                fail(group, parts, "resource expression remains unresolved")
    resources, uses = plans(models, workspace, networks)
    # Validate external volumes from the table or this batch's creator.
    created = {
        r["key"]
        for r in resources
        if r["kind"] == "volume" and not r["attributes"].get("external")
    }
    registered = {r["key"] for r in existing if r["kind"] == "volume"}
    for r in resources:
        if (
            r["kind"] == "volume"
            and r["attributes"].get("external")
            and r["key"] not in created | registered
        ):
            raise ResourceError(
                "external_resource_unmanaged",
                "External volume is not registered: " + r["key"],
            )
    return models, assignments, resources, uses, data_dirs


def plans(models, workspace, networks):
    resources = []
    uses = []
    for group, model in models.items():
        plan, warnings = plan_from_model(workspace / (group + ".compose.yaml"), model)
        if warnings:
            raise ResourceError(
                "uncertain_resource", "Concrete plan remains dynamic: " + str(warnings)
            )
        for r in plan.resources:
            value = r.as_dict()
            if r.kind == ResourceKind.NETWORK and not value["attributes"].get(
                "external"
            ):
                item = networks[r.key]
                block = item["block"]
                # authoritative IPAM metadata stays in the ledger, never external Compose.
                if not value["attributes"].get("external"):
                    value["attributes"].update(
                        {
                            k: block.get(k)
                            for k in ("subnet", "gateway", "ip_range", "aux_addresses")
                        }
                    )
            resources.append(value)
        uses.extend(b.as_dict() for b in plan.borrowings)
        for service, config in model["services"].items():
            image = ResourceRequest(
                ResourceKind.IMAGE_TAG, ResourceScope.DOCKER_DAEMON, config["image"]
            )
            resources.append(image.as_dict())
            uses.append(
                Borrowing(
                    image.id,
                    model["name"],
                    service,
                    BorrowUsage.REFERENCE,
                    access="read",
                ).as_dict()
            )
    return resources, uses
