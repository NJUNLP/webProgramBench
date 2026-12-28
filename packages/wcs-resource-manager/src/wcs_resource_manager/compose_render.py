"""Reserve, validate, publish and recover rendered Compose workspaces."""

from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from pathlib import Path

from docker.errors import DockerException, ImageNotFound
from wcs_recipe.assembly import RecipeError
from wcs_recipe.yaml_io import dump_yaml

from .allocation import allocate, plans, read_batch
from wcs_cli import emit
from .compose import ComposeParseError, canonical_compose
from .conflicts import _path_overlaps
from .ledger import ResourceError, encoded, local_identity, open_ledger
from .observed import _client, batch_inventory_scope, collect_docker_inventory
from .runtime_proxy import RuntimeProxy
from .settings import resource_settings
from . import dependencies


def inspect_images(models, client):
    images = {}
    for group, model in models.items():
        images[group] = {}
        for service, config in model.get("services", {}).items():
            reference = config.get("image")
            if not isinstance(reference, str) or not reference:
                raise ResourceError(
                    "uncertain_resource",
                    f"{group}#/services/{service}/image: explicit existing image required",
                )
            try:
                attrs = client.images.get(reference).attrs
                image_id = attrs["Id"]
                if not image_id.startswith("sha256:"):
                    raise ValueError()
                digests = attrs.get("RepoDigests") or []
                frozen = sorted(digests)[0] if digests else image_id
                volumes = (attrs.get("Config") or {}).get("Volumes") or {}
                images[group][service] = {
                    "reference": frozen,
                    "id": image_id,
                    "volumes": list(volumes),
                    "mounts": {},
                }
            except Exception as exc:
                raise ResourceError(
                    "image_unavailable",
                    f"{group}#/services/{service}/image: cannot inspect existing image {reference}",
                    data={"missing_image": reference, "platform": config.get("platform")}
                    if isinstance(exc, ImageNotFound) else None,
                ) from exc
            for mount in config.get("volumes", []):
                if mount.get("type") != "image":
                    continue
                source = mount.get("source")
                try:
                    attrs = client.images.get(source).attrs
                    digests = attrs.get("RepoDigests") or []
                    images[group][service]["mounts"][mount["target"]] = (
                        sorted(digests)[0] if digests else attrs["Id"]
                    )
                except Exception as exc:
                    raise ResourceError(
                        "image_unavailable",
                        f"{group}#/services/{service}/volumes: cannot inspect image mount {source}",
                        data={"missing_image": source} if isinstance(exc, ImageNotFound) else None,
                    ) from exc
    return images


def docker_blockers(batch, resources, uses, *, identity, client=None, observed=None):
    if observed is None:
        observed = collect_docker_inventory(
            client, **batch_inventory_scope(batch, resources, uses, check="cleanup")
        )
    if observed.warnings or observed.daemon["id"] != identity["daemon"]:
        raise ResourceError(
            "incomplete_docker_observation",
            "Docker inventory is incomplete or daemon identity changed",
        )
    projects = {u["project"] for u in uses}
    created = {u["resource_id"] for u in uses if u["usage"] == "create"}
    names = {
        kind: {
            r["key"]
            for r in resources
            if r["kind"] == kind and (kind == "container" or r["id"] in created)
        }
        for kind in ("container", "network", "volume")
    }
    blockers = []
    for kind, objects in [
        ("container", observed.containers),
        ("network", observed.networks),
        ("volume", observed.volumes),
    ]:
        for obj in objects:
            if (
                obj["name"] in names[kind]
                or obj.get("workspace") == batch["workspace"]
                or obj.get("project") in projects
            ):
                blockers.append(
                    {
                        "kind": kind,
                        "name": obj["name"],
                        "project": obj.get("project"),
                        "state": obj.get("state"),
                        "reason": "object remains"
                        if obj.get("workspace") == batch["workspace"]
                        else "object remains or ownership differs",
                    }
                )
    # A related container can retain claims even if it has already stopped.
    volume_names = names["volume"]
    writable = {u["resource_id"] for u in uses if u.get("access") == "write"}
    paths = [
        r["key"] for r in resources if r["kind"] == "bind_path" and r["id"] in writable
    ]
    for container in observed.containers:
        if container.get("project") in projects:
            continue
        for mount in container["mounts"]:
            if (
                mount["type"] == "volume"
                and mount.get("name") in volume_names
                or mount["type"] == "bind"
                and mount.get("source")
                and any(_path_overlaps(p, mount["source"]) for p in paths)
            ):
                blockers.append(
                    {
                        "kind": "mount",
                        "name": container["name"],
                        "reason": "related mount still exists",
                    }
                )
        for attachment in container["networks"]:
            if attachment["name"] in names["network"]:
                blockers.append(
                    {
                        "kind": "endpoint",
                        "name": container["name"],
                        "reason": "related network endpoint still exists",
                    }
                )
    return blockers


def _observer(identity, client):
    return lambda batch, resources, uses: docker_blockers(
        batch, resources, uses, identity=identity, client=client
    )


def _fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write(path, content):
    with path.open("wb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def _inode(path):
    stat = path.stat(follow_symlinks=False)
    return [stat.st_dev, stat.st_ino]


def _stage_owned(payload):
    path = Path(payload["stage"])
    return (
        path.is_dir()
        and not path.is_symlink()
        and payload.get("stage_inode") == _inode(path)
    )


def _matches(path, digests, experiment_digest=None, dependencies_digest=None):
    try:
        if not path.is_dir() or path.is_symlink():
            return False
        actual = {
            p.name
            for p in path.iterdir()
            if p.name.endswith((".compose.yaml", ".compose.yml"))
        }
        expected = dict(digests)
        if experiment_digest is not None:
            expected["experiment.yaml"] = experiment_digest
        if dependencies_digest is not None:
            expected["dependencies.json"] = dependencies_digest
        return actual == set(digests) and all(
            not (path / name).is_symlink()
            and hashlib.sha256((path / name).read_bytes()).hexdigest() == digest
            for name, digest in expected.items()
        )
    except OSError:
        return False


def _payload(batch):
    return {k: v for k, v in batch.items() if k not in ("workspace", "phase")}


def _publish(destination, payload):
    stage = Path(payload["stage"])
    if destination.exists() or destination.is_symlink():
        if (
            destination.is_symlink()
            or not destination.is_dir()
            or payload.get("empty_destination_inode") != _inode(destination)
            or any(destination.iterdir())
        ):
            raise ResourceError(
                "render_recovery_required",
                "Destination is not the recorded empty publication directory",
            )
    else:
        destination.mkdir()
        payload["empty_destination_inode"] = _inode(destination)
    os.replace(stage, destination)
    _fsync_directory(destination.parent)


def _result(ledger, source, destination, payload, reused):
    resources, uses = ledger.graph(destination)
    return {
        "assembled_directory": str(source),
        "destination": str(destination),
        "experiment_snapshot": str(destination / "experiment.yaml") if payload.get("experiment_digest") else None,
        "reservation_state": "reserved",
        "reused": reused,
        "projects": payload["projects"],
        "assignments": payload["assignments"],
        "resources": resources,
        "borrowings": [{k: v for k, v in u.items() if k != "workspace"} for u in uses],
        **({"dependencies": payload["dependencies"]} if payload.get("dependencies") else {}),
    }


def _recover(ledger, batch, source, destination, fingerprint, settings, observer):
    if batch["phase"] == "closing":
        raise ResourceError("workspace_closing", "Workspace is closing; finish destroy or release")
    payload = _payload(batch)
    if payload.get("fingerprint") != fingerprint:
        raise ResourceError(
            "render_input_mismatch", "Assembled input or runtime proxy settings differ from the frozen batch"
        )
    if payload.get("policy") != settings.fingerprint:
        raise ResourceError(
            "ledger_configuration_mismatch", "Frozen allocation policy differs"
        )
    if batch["phase"] == "reserved":
        if not _matches(destination, payload["digests"], payload.get("experiment_digest"), payload.get("dependencies_digest")):
            raise ResourceError(
                "render_output_mismatch",
                "Frozen experiment files are missing or modified; reservations remain active",
            )
        return _result(ledger, source, destination, payload, True)
    if batch["phase"] == "prepared":
        if _matches(destination, payload["digests"], payload.get("experiment_digest"), payload.get("dependencies_digest")):
            ledger.confirm(destination, "reserved", payload)
            return _result(ledger, source, destination, payload, True)
        if _stage_owned(payload) and _matches(
            Path(payload["stage"]), payload["digests"], payload.get("experiment_digest"), payload.get("dependencies_digest")
        ):
            if observer(batch, *ledger.graph(destination)):
                raise ResourceError(
                    "render_recovery_required",
                    "Docker objects exist before publication",
                )
            _publish(destination, payload)
            ledger.confirm(destination, "reserved", payload)
            return _result(ledger, source, destination, payload, True)
        raise ResourceError(
            "render_recovery_required",
            "Prepared output does not match recorded integrity evidence; claims retained",
        )
    if batch["phase"] == "preparing":
        if destination.exists() or destination.is_symlink():
            raise ResourceError(
                "render_recovery_required",
                "Unexpected destination during preparing; claims retained",
            )
        stage = Path(payload["stage"])
        if stage.exists() and not _stage_owned(payload):
            raise ResourceError(
                "render_recovery_required",
                "Staging ownership is unknown; claims retained",
            )
        ledger.release(destination, observer, cancel=True)
        if stage.exists():
            shutil.rmtree(stage)
        return None
    raise ResourceError("render_recovery_required", "Unknown reservation phase")


def render_compose(
    source, destination, settings, *, client=None, checkpoint=lambda phase: None
):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    emit("progress", phase="read_batch", directory=str(source))
    config = resource_settings(settings)
    models, fingerprint, experiment_bytes = read_batch(source, destination)
    bindings = dependencies.read_bindings(source, experiment_bytes)
    proxy = RuntimeProxy.from_settings(settings)
    fingerprint = proxy.input_fingerprint(fingerprint)
    own_client = client is None
    client = client or _client()
    ledger = None
    try:
        identity = local_identity(client)
        ledger = open_ledger(settings, identity, policy=config.policy, create=True)
        observer = _observer(identity, client)
        with dependencies.allocation_locks(ledger, destination, bindings):
            models, providers = dependencies.capture(models, bindings, settings, client)
            fingerprint = dependencies.fingerprint(fingerprint, bindings, providers)
            batch = ledger.batch(destination)
            if batch and batch["phase"] != "released":
                recovered = _recover(
                    ledger, batch, source, destination, fingerprint, config, observer
                )
                if recovered is not None:
                    return recovered
            if destination.exists() or destination.is_symlink():
                raise ResourceError(
                    "destination_in_use",
                    f"{destination}: choose a new directory or explicitly clean a released result",
                )
            images = inspect_images(models, client)
            destination.parent.mkdir(parents=True, exist_ok=True)
            stage = destination.parent / (
                ".wcs-render-"
                + hashlib.sha256(str(destination).encode()).hexdigest()[:16]
                + "-"
                + uuid.uuid4().hex
            )
            payload = {
                "source": str(source),
                "fingerprint": fingerprint,
                "experiment_digest": hashlib.sha256(experiment_bytes).hexdigest(),
                "policy": config.fingerprint,
                "stage": str(stage),
                "images": images,
            }
            if bindings:
                payload['dependencies'] = providers
                dependency_bytes = (encoded({'bindings': bindings, 'providers': providers}) + '\n').encode()
                payload['dependencies_digest'] = hashlib.sha256(dependency_bytes).hexdigest()
            with ledger.transaction():
                dependencies.validate_providers(ledger, providers)
                resources, uses = ledger.graph()
                emit("progress", phase="allocate", total=len(models), directory=str(destination))
                concrete, assignments, resources, uses, data_dirs = allocate(
                    models, destination, config, resources, uses, images,
                    runtime_user=f"{os.getuid()}:{os.getgid()}",
                )
                proxy.inject(concrete)
                payload.update(
                    assignments=assignments,
                    projects=[
                        {
                            "group": g,
                            "name": m["name"],
                            "file": str(destination / (g + ".compose.yaml")),
                        }
                        for g, m in concrete.items()
                    ],
                )
                ledger.reserve(destination, payload, resources, uses)
            emit("progress", phase="reserved", directory=str(destination))
            checkpoint("preparing")
            published = False
            try:
                stage.mkdir()
                payload["stage_inode"] = _inode(stage)
                ledger.confirm(destination, "preparing", payload)
                _write(stage / "experiment.yaml", experiment_bytes)
                if bindings:
                    _write(stage / 'dependencies.json', dependency_bytes)
                for data_dir in data_dirs:
                    (stage / Path(data_dir).relative_to(destination)).mkdir(
                        parents=True, exist_ok=True
                    )
                digests = {}
                network_metadata = {}
                for model in concrete.values():
                    for node in model.get("networks", {}).values():
                        if not node.get("external"):
                            network_metadata[node["name"]] = {
                                "block": node["ipam"]["config"][0]
                            }
                for group, model in concrete.items():
                    emit("progress", phase="render_project", project=group, completed=len(digests), total=len(concrete))
                    path = stage / (group + ".compose.yaml")
                    content = dump_yaml(model).encode()
                    _write(path, content)
                    canonical = canonical_compose(path)
                    # Use the canonical model to verify every concrete resource,
                    # but publish the escaped source, preserving $$ shell syntax.
                    expected_resources, expected_uses = plans(
                        {group: model}, destination, network_metadata
                    )
                    actual_resources, actual_uses = plans(
                        {group: canonical}, destination, network_metadata
                    )
                    if {encoded(r) for r in expected_resources} != {
                        encoded(r) for r in actual_resources
                    } or {encoded(u) for u in expected_uses} != {
                        encoded(u) for u in actual_uses
                    }:
                        raise ResourceError(
                            "resource_plan_mismatch",
                            f"{group}: native Compose normalization changed the reserved resource graph",
                        )
                    digests[path.name] = hashlib.sha256(content).hexdigest()
                for root, dirs, files in os.walk(stage, topdown=False):
                    _fsync_directory(Path(root))
                checkpoint("staged")
                _fsync_directory(stage.parent)
                payload["digests"] = digests
                ledger.confirm(destination, "prepared", payload)
                checkpoint("prepared")
                # Record ownership of the exclusive empty publication slot before
                # replacement. A crash before that record is conservative recovery.
                destination.mkdir()
                payload["empty_destination_inode"] = _inode(destination)
                ledger.confirm(destination, "prepared", payload)
                _publish(destination, payload)
                published = True
                checkpoint("published")
                ledger.confirm(destination, "reserved", payload)
                checkpoint("reserved")
                return _result(ledger, source, destination, payload, False)
            except Exception:
                if (
                    published
                    or _matches(destination, payload.get("digests", {}), payload.get("experiment_digest"), payload.get("dependencies_digest"))
                    and payload.get("digests")
                ):
                    raise ResourceError(
                        "render_recovery_required",
                        "Output may be published; retry this target to verify and confirm",
                    )
                if destination.exists():
                    if (
                        not destination.is_symlink()
                        and destination.is_dir()
                        and payload.get("empty_destination_inode")
                        == _inode(destination)
                        and not any(destination.iterdir())
                    ):
                        destination.rmdir()
                    else:
                        raise ResourceError(
                            "render_recovery_required",
                            "Unknown destination retained with its claims",
                        )
                if _stage_owned(payload):
                    shutil.rmtree(stage)
                ledger.release(destination, observer, cancel=True)
                raise
    except ResourceError:
        raise
    except (
        RecipeError,
        ComposeParseError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OSError,
        DockerException,
    ) as exc:
        raise ResourceError(getattr(exc, "code", "render_failed"), str(exc)) from exc
    finally:
        if ledger:
            ledger.close()
        if own_client:
            client.close()


def release_compose(directory, settings, *, client=None):
    directory = Path(directory).resolve()
    own_client = client is None
    client = client or _client()
    ledger = None
    try:
        identity = local_identity(client)
        ledger = open_ledger(settings, identity)
        with ledger.target_lock(directory):
            return ledger.release(directory, _observer(identity, client))
    except ResourceError:
        raise
    except (OSError, DockerException) as exc:
        raise ResourceError(
            "docker_observation_failed", "Cannot safely inspect or release reservation"
        ) from exc
    finally:
        if ledger:
            ledger.close()
        if own_client:
            client.close()
