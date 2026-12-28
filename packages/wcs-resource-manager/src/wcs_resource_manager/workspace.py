"""Public registered-workspace boundary shared by CLI and experiment management."""

from contextlib import contextmanager
import hashlib
from pathlib import Path

from wcs_recipe.compose import compose_config
from wcs_recipe.yaml_io import load_yaml_bytes, check_tree

from .compose import plan_from_model
from .compose_render import docker_blockers
from .connection import docker_connection
from .conflicts import analyze_conflicts, _path_overlaps
from .ledger import ResourceError, local_identity, open_ledger
from .observed import WORKSPACE_LABEL, batch_inventory_scope, collect_docker_inventory, inspect_container
from . import dependencies


def dependency_order(projects, resources, uses):
    """Stable resource topology; application readiness stays in Compose."""
    names = [p["name"] for p in projects]
    creators = {u["resource_id"]: u["project"] for u in uses if u["usage"] == "create"}
    edges = {name: set() for name in names}
    for use in uses:
        provider = creators.get(use["resource_id"])
        if (
            provider
            and provider != use["project"]
            and provider in edges
            and use["project"] in edges
        ):
            edges[use["project"]].add(provider)
    result = []
    while len(result) < len(names):
        ready = next(
            (n for n in names if n not in result and edges[n].issubset(result)), None
        )
        if ready is None:
            remaining = {
                n: sorted(edges[n] - set(result)) for n in names if n not in result
            }
            raise ResourceError(
                "dependency_cycle",
                "Cyclic project resource dependencies",
                data={"cycle": remaining},
            )
        result.append(ready)
    return result


class Workspace:
    """A directory identity, one ledger and one pinned Docker connection."""

    def __init__(
        self, directory, settings, *, readonly=False, connection=None, client=None
    ):
        self.directory = Path(directory).resolve()
        self.connection = connection or docker_connection()
        self.client = client or self.connection.client()
        self.own_client = client is None
        try:
            self.identity = local_identity(self.client)
            self.ledger = open_ledger(
                settings,
                self.identity,
                readonly=readonly,
            )
            self.refresh()
        except BaseException:
            if hasattr(self, "ledger"):
                self.ledger.close()
            if self.own_client:
                self.client.close()
            raise

    def close(self):
        self.ledger.close()
        if self.own_client:
            self.client.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def refresh(self):
        self.batch = self.ledger.batch(self.directory)
        if self.batch is None:
            raise ResourceError(
                "reservation_not_found", f"No reservation for {self.directory}"
            )
        self.resources, self.uses = self.ledger.graph(self.directory)
        self.projects = self.batch.get("projects", [])
        return self.batch

    @contextmanager
    def operation(self, *, shared=False, phases=("reserved",)):
        with self.ledger.target_lock(self.directory, shared=shared):
            self.refresh()
            if self.batch["phase"] not in phases:
                raise ResourceError(
                    "invalid_reservation_state", f"Workspace is {self.batch['phase']}"
                )
            yield self

    def observe(self, *, names=None, labels=(), container_filters=()):
        if names is None:
            names = self.expected_objects()
        disappeared = {"network_disappeared", "container_disappeared", "volume_disappeared"}
        while True:
            inventory = collect_docker_inventory(
                self.client, names=names, labels=labels, container_filters=container_filters
            )
            warnings = {warning["code"] for warning in inventory.warnings}
            if inventory.daemon["id"] != self.identity["daemon"] or not warnings or warnings - disappeared:
                break
        if inventory.warnings or inventory.daemon["id"] != self.identity["daemon"]:
            raise ResourceError(
                "incomplete_docker_observation",
                "Cannot obtain a complete inventory from the pinned daemon",
            )
        return inventory

    def observe_workspace(self, *, include_dependencies=False, check=None):
        scope = batch_inventory_scope(self.batch, self.resources, self.uses, check=check)
        if include_dependencies:
            scope["labels"].extend(f"{WORKSPACE_LABEL}={provider['directory']}"
                                   for provider in self.batch.get("dependencies", {}).values())
        return self.observe(**scope)

    def capture(self):
        dependencies.verify_file(self.directory, self.batch)
        if self.batch.get("experiment_digest"):
            self.read_experiment()
        expected = self.batch.get("digests", {})
        actual = {p.name for p in self.directory.glob("*.compose.y*ml")}
        if not expected or actual != set(expected):
            raise ResourceError(
                "workspace_drift",
                "Frozen Compose files are missing or additional files exist",
            )
        captured = {}
        for name, digest in expected.items():
            path = self.directory / name
            try:
                content = path.read_bytes()
            except OSError as exc:
                raise ResourceError(
                    "workspace_drift", f"Cannot read frozen Compose: {name}"
                ) from exc
            if path.is_symlink() or hashlib.sha256(content).hexdigest() != digest:
                raise ResourceError(
                    "workspace_drift", f"Frozen Compose changed: {name}"
                )
            captured[name] = content
        self.contents = {
            p["group"]: captured[Path(p["file"]).name] for p in self.projects
        }
        self.models = {
            p["group"]: compose_config(
                ["-"],
                content=self.contents[p["group"]],
                cwd=self.directory,
                environment=self.connection.environment,
            )
            for p in self.projects
        }
        return self.models

    def read_experiment(self):
        """Read this batch's frozen definition without consulting its sources."""
        digest = self.batch.get("experiment_digest")
        if not digest:
            raise ResourceError(
                "experiment_snapshot_missing",
                "This legacy workspace has no frozen experiment definition; assemble and render again",
            )
        path = self.directory / "experiment.yaml"
        try:
            content = path.read_bytes()
            if path.is_symlink() or hashlib.sha256(content).hexdigest() != digest:
                raise ValueError("frozen experiment.yaml changed")
            value = load_yaml_bytes(content)
            check_tree(value, str(path))
            return value
        except (OSError, ValueError) as exc:
            raise ResourceError("workspace_drift", "Frozen experiment.yaml is missing or modified") from exc

    def compose(self, project, arguments):
        return self.connection.run(
            [
                "compose",
                "--ansi",
                "never",
                "--env-file",
                "/dev/null",
                "--project-directory",
                str(self.directory),
                "-f",
                "-",
                *arguments,
            ],
            input=self.contents[project["group"]],
        )

    def start_order(self):
        return dependency_order(self.projects, self.resources, self.uses)

    def expected_objects(self):
        result = {kind: {} for kind in ("container", "network", "volume")}
        for resource in self.resources:
            kind = resource["kind"]
            if kind not in result:
                continue
            uses = [
                u
                for u in self.uses
                if u["resource_id"] == resource["id"]
                and u["usage"] in ("create", "run")
            ]
            if uses:
                result[kind][resource["key"]] = uses[0]
        return result

    def owned(self, inventory):
        expected = self.expected_objects()
        project_names = {p["name"] for p in self.projects}
        owned = {kind: [] for kind in expected}
        for kind, objects in (
            ("container", inventory.containers),
            ("network", inventory.networks),
            ("volume", inventory.volumes),
        ):
            for obj in objects:
                use = expected[kind].get(obj["name"])
                relevant = (
                    use
                    or obj.get("workspace") == str(self.directory)
                    or obj.get("project") in project_names
                )
                if not relevant:
                    continue
                if (
                    not use
                    or obj.get("workspace") != str(self.directory)
                    or obj.get("project") != use["project"]
                    or kind == "container"
                    and (obj.get("oneoff") or obj.get("service") != use["service"])
                ):
                    raise ResourceError(
                        "ownership_mismatch",
                        f"Unexpected {kind} ownership: {obj['name']}",
                        conflict=True,
                    )
                owned[kind].append(obj)
        return owned

    def locate(self, selector, inventory=None, *, running=False):
        group, separator, service = selector.partition("/")
        project = next((p for p in self.projects if p["group"] == group), None)
        if (
            not separator
            or not project
            or service not in self.batch.get("images", {}).get(group, {})
        ):
            raise ResourceError("unknown_service", f"Unknown service: {selector}")
        expected = {name for name, use in self.expected_objects()["container"].items()
                    if use["project"] == project["name"] and use["service"] == service}
        if inventory is None:
            containers = [obj for name in sorted(expected)
                          if (obj := inspect_container(self.client, name)) is not None]
        else:
            containers = inventory.containers
        candidates = [
            c
            for c in containers
            if c.get("project") == project["name"]
            and c.get("service") == service
            and not c.get("oneoff")
        ]
        if not candidates and any(c["name"] in expected for c in containers):
            raise ResourceError(
                "ownership_mismatch",
                f"{selector}: expected name has different ownership",
                conflict=True,
            )
        if len(candidates) != 1:
            raise ResourceError(
                "service_container_not_unique",
                f"{selector}: expected exactly one service container",
            )
        obj = candidates[0]
        if obj.get("workspace") != str(self.directory) or obj["name"] not in expected:
            raise ResourceError(
                "ownership_mismatch",
                f"{selector}: container ownership differs",
                conflict=True,
            )
        if running and obj["state"] != "running":
            raise ResourceError(
                "container_not_running", f"{selector}: container is {obj['state']}"
            )
        return obj

    def preflight(self, inventory):
        self.capture()
        dependencies.validate_providers(self.ledger, self.batch.get('dependencies', {}))
        unavailable = [row for row in dependencies.describe(self.ledger, self.batch.get('dependencies', {}), inventory) if not row['available']]
        if unavailable:
            raise ResourceError('provider_unavailable', 'Experiment dependencies are not running', data={'dependencies': unavailable}, conflict=True)
        owned = self.owned(inventory)
        project_by_name = {p["name"]: p for p in self.projects}
        for project in self.projects:
            group = project["group"]
            for service, image in self.batch["images"][group].items():
                if self.client.images.get(image["reference"]).id != image["id"]:
                    raise ResourceError(
                        "image_drift", f"{group}/{service}: frozen image differs"
                    )
            for config in self.models[group].get("services", {}).values():
                for mount in config.get("volumes", []):
                    if (
                        mount.get("type") == "bind"
                        and not Path(mount["source"]).exists()
                    ):
                        raise ResourceError(
                            "mount_missing",
                            f"Bind source is missing: {mount['source']}",
                        )
        # Hash verification is delegated to the same Compose implementation as up.
        for project_name in {c["project"] for c in owned["container"]}:
            project = project_by_name[project_name]
            result = self.compose(project, ["config", "--hash", "*"])
            if result.returncode:
                raise ResourceError(
                    "config_drift", "Compose cannot verify service configuration hashes"
                )
            hashes = dict(
                line.split()
                for line in result.stdout.decode().splitlines()
                if line.strip()
            )
            for obj in owned["container"]:
                if obj["project"] != project_name:
                    continue
                frozen = self.batch["images"][project["group"]][obj["service"]]
                if (
                    obj["config_hash"] != hashes.get(obj["service"])
                    or obj["image_id"] != frozen["id"]
                ):
                    raise ResourceError(
                        "config_drift",
                        f"Container configuration differs: {obj['name']}",
                        conflict=True,
                    )
        # Reuse the single-file predicates, exempting only verified matching objects.
        owned_ids = {
            o.get("id") for objects in owned.values() for o in objects if o.get("id")
        }
        owned_names = {
            (kind, o["name"]) for kind, objects in owned.items() for o in objects
        }
        created = {
            r["id"]: r
            for r in self.resources
            if any(
                u["resource_id"] == r["id"] and u["usage"] == "create"
                for u in self.uses
            )
        }
        all_resources, all_uses = self.ledger.graph()
        registered_resources = {r["id"]: r for r in all_resources}
        internal = {(r["kind"], r["key"]) for r in created.values()}
        for obj in owned["network"]:
            model = self.models[project_by_name[obj["project"]]["group"]]
            node = next(
                n
                for n in model.get("networks", {}).values()
                if n.get("name") == obj["name"]
            )
            expected_blocks = node.get("ipam", {}).get("config", [])
            fields = ("subnet", "gateway", "ip_range")
            if (
                obj["driver"] != node.get("driver", "bridge")
                or obj["internal"] != node.get("internal", False)
                or [tuple(b.get(k) for k in fields) for b in obj["subnets"]]
                != [tuple(b.get(k) for k in fields) for b in expected_blocks]
            ):
                raise ResourceError(
                    "config_drift",
                    f"Network configuration differs: {obj['name']}",
                    conflict=True,
                )
        for obj in owned["volume"]:
            if obj["driver"] != "local":
                raise ResourceError(
                    "config_drift",
                    f"Volume configuration differs: {obj['name']}",
                    conflict=True,
                )
        for resource in self.resources:
            if (
                resource["kind"] not in ("network", "volume")
                or resource["id"] in created
            ):
                continue
            for owner in all_uses:
                if owner["resource_id"] != resource["id"] or owner["usage"] != "create":
                    continue
                batch = self.ledger.batch(owner["workspace"])
                objects = (
                    inventory.networks
                    if resource["kind"] == "network"
                    else inventory.volumes
                )
                found = next((o for o in objects if o["name"] == resource["key"]), None)
                attributes = registered_resources[resource["id"]]["attributes"]
                matches = bool(found)
                if found and resource["kind"] == "network":
                    matches = (
                        found["driver"] == (attributes.get("driver") or "bridge")
                        and found["internal"] == attributes.get("internal", False)
                        and len(found["subnets"]) == 1
                        and all(
                            found["subnets"][0].get(k) == attributes.get(k)
                            for k in ("subnet", "gateway", "ip_range")
                        )
                    )
                elif found:
                    matches = found["driver"] == (attributes.get("driver") or "local")
                if (
                    batch["phase"] != "reserved"
                    or not matches
                    or found.get("workspace") != owner["workspace"]
                    or found.get("project") != owner["project"]
                ):
                    raise ResourceError(
                        "provider_unavailable",
                        f"External provider unavailable: {resource['key']}",
                        conflict=True,
                    )
        conflicts = []
        for project in self.projects:
            model = self.models[project["group"]]
            plan, _ = plan_from_model(Path(project["file"]), model)
            for row in analyze_conflicts(plan, inventory)["conflicts"]:
                existing = row["existing"]
                code = row["code"]
                same = existing.get("docker_id") in owned_ids
                if code == "project_in_use" and existing["key"] in project_by_name:
                    continue
                if (
                    code
                    in (
                        "container_name_in_use",
                        "network_name_in_use",
                        "subnet_overlap",
                        "host_port_in_use",
                        "ip_address_in_use",
                        "volume_access_overlap",
                        "bind_path_overlap",
                        "image_tag_in_use",
                    )
                    and same
                ):
                    continue
                if (
                    code == "volume_name_in_use"
                    and ("volume", existing["key"]) in owned_names
                ):
                    continue
                kind = (
                    "network"
                    if code == "external_network_missing"
                    else "volume"
                    if code == "external_volume_missing"
                    else None
                )
                if kind and (kind, existing["key"]) in internal:
                    continue
                conflicts.append(row)
        if conflicts:
            raise ResourceError(
                "resource_conflict",
                "Batch conflicts with Docker resources",
                data={"conflicts": conflicts},
                conflict=True,
            )
        return self.start_order()

    def cleanup_blockers(self, inventory):
        owned = self.owned(inventory)
        ids = {c["id"] for c in owned["container"]}
        networks = {o["name"] for o in owned["network"]}
        volumes = {o["name"] for o in owned["volume"]}
        writable = {u["resource_id"] for u in self.uses if u.get("access") == "write"}
        paths = [
            r["key"]
            for r in self.resources
            if r["kind"] == "bind_path" and r["id"] in writable
        ]
        blockers = []
        for container in inventory.containers:
            if container["id"] in ids:
                continue
            if any(n["name"] in networks for n in container["networks"]) or any(
                m["type"] == "volume"
                and m.get("name") in volumes
                or m["type"] == "bind"
                and m.get("source")
                and any(_path_overlaps(p, m["source"]) for p in paths)
                for m in container["mounts"]
            ):
                blockers.append(
                    {
                        "container": container["name"],
                        "reason": "external endpoint or mount",
                    }
                )
        for network in owned["network"]:
            for endpoint in network["endpoints"]:
                if endpoint["container_id"] not in ids:
                    blockers.append(
                        {"network": network["name"], "reason": "external endpoint"}
                    )
        if blockers:
            raise ResourceError(
                "cleanup_blocked",
                "External consumers remain",
                data={"blockers": blockers},
                conflict=True,
            )
        return owned

    def begin_closing(self):
        self.ledger.begin_closing(self.directory)
        self.refresh()

    def release(self):
        receipt = self.ledger.release(
            self.directory,
            lambda batch, resources, uses: docker_blockers(
                batch, resources, uses, identity=self.identity,
                observed=self.observe_workspace(check="cleanup"),
            ),
        )
        self.refresh()
        return receipt
