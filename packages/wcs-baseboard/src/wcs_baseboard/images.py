"""Distribute Docker images without changing the names used by local experiments."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from contextvars import copy_context
import json
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from docker.auth import resolve_repository_name
from docker.errors import DockerException, ImageNotFound
from docker.utils import parse_repository_tag
from dotenv import set_key
from requests import RequestException
from ruamel.yaml import YAML, YAMLError

from wcs_cli import SettingsError, emit, load_settings
from wcs_cli.docker import docker_connection

from . import terminal


def registry_prefix(value):
    prefix = value.rstrip("/").lower() if isinstance(value, str) else ""
    host, _, namespace = prefix.partition("/")
    if (not namespace or "@" in prefix or ":" in namespace or "://" in prefix
            or resolve_repository_name(prefix)[0] != host):
        raise SettingsError("Expected a registry and namespace such as ghcr.io/njunlp")
    return prefix


def tagged(name):
    if not isinstance(name, str) or not name or "@" in name:
        raise SettingsError("Expected a Docker image name with an optional tag")
    repo, tag = parse_repository_tag(name)
    return f"{repo}:{tag or 'latest'}"


def load_manifest(path, create):
    if create and not path.exists():
        return {"registry": "", "images": {}}
    data = YAML().load(path)
    if not isinstance(data, dict) or not isinstance(data.get("images"), dict):
        raise SettingsError(f"{path}: expected an images mapping")
    for local, entry in data["images"].items():
        if not isinstance(entry, dict) or tagged(local) != local:
            raise SettingsError(f"{path}: expected a local name:tag and a mapping for {local}")
        if "digest" in entry and (not isinstance(entry["digest"], str) or not entry["digest"]):
            raise SettingsError(f"{path}: invalid digest for {local}")
    return data


def save_manifest(path, data, *, as_json=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, delete_on_close=False) as tmp:
        if as_json:
            json.dump(data, tmp, indent=2)
            tmp.write("\n")
        else:
            yaml = YAML()
            yaml.width = 256
            yaml.dump(data, tmp)
        tmp.close()
        source = Path(tmp.name)
        if path.exists():
            source.chmod(path.stat().st_mode & 0o777)
        source.replace(path)


def register(entries, local, repository):
    remote = local
    if repository:
        name, tag = parse_repository_tag(local)
        suffix = name.removeprefix(repository + "/").replace("/", "-").replace(":", "-")
        if tag != "latest":
            suffix += "-" + tag
        remote = f"{repository}:{suffix}"
    if local not in entries or entries[local].get("remote", local) != remote:
        entries[local] = {} if local == remote else {"remote": remote}


def destinations(entries):
    owners = {}
    for local, entry in entries.items():
        remote = tagged(entry.get("remote", local))
        if remote in owners:
            raise SettingsError(f"{owners[remote]} and {local} both map to {remote}")
        owners[remote] = local
    return {local: remote for remote, local in owners.items()}


def retag(api, source, target):
    image = api.inspect_image(source)["Id"]
    repository, tag = parse_repository_tag(target)
    api.tag(image, repository, tag=tag)
    if api.inspect_image(target)["Id"] != image:
        raise SettingsError(f"Docker did not apply {target} to {source}")


def transfer(stream, local=None):
    digest = None
    for event in stream:
        error = event.get("error") or (event.get("errorDetail") or {}).get("message")
        if error:
            raise RuntimeError(error)
        terminal.layer(event, local)
        if value := (event.get("aux") or {}).get("Digest"):
            digest = value
    return digest


def push(api, remote):
    repo, tag = parse_repository_tag(remote)
    digest = transfer(api.push(repo, tag=tag, stream=True, decode=True))
    # Engines that omit the final aux event expose the manifest via distribution inspect.
    return digest or api.inspect_distribution(remote)["Descriptor"]["digest"]


def pull(api, remote, local, digest):
    repo, tag = parse_repository_tag(remote)
    transfer(api.pull(repo, tag=digest or tag, stream=True, decode=True), local)
    retag(api, f"{repo}@{digest}" if digest else remote, local)


CATALOG = Path("images")
REGISTRY = "WCS_IMAGE_REGISTRY"


def configured_registry():
    return registry_prefix(load_settings(Path.cwd()).require(REGISTRY))


def read_pins(path):
    pins = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(pins, dict):
        raise SettingsError(f"{path}: expected a JSON object mapping local tags to pinned images")
    for local, ref in pins.items():
        if (tagged(local) != local or not isinstance(ref, str)
                or not re.fullmatch(r"[^@\s]+/[^@\s]+@sha256:[0-9a-f]{64}", ref)):
            raise SettingsError(f"{path}: expected local:tag and registry/repository@sha256:... for {local}")
    return pins


def local_id(api, ref):
    try:
        return api.inspect_image(ref)["Id"]
    except ImageNotFound:
        return None


def publish(args, *, registry=None, expected_ids=None):
    prefix = registry or configured_registry()
    path = args.out
    pins = read_pins(path) if path.exists() else {}
    entries = {}
    for name in args.images:
        register(entries, tagged(name), args.repository)
    targets = destinations(entries)
    result = {"manifest": str(path), "registry": prefix, "images": []}
    with closing(docker_connection().client()) as engine:
        api = engine.api
        for local in terminal.track(targets):
            remote = f"{prefix}/{targets[local]}"
            repo, _ = parse_repository_tag(remote)
            pinned = pins.get(local, "")
            image_id = api.inspect_image(local)["Id"]
            if expected_ids is not None and image_id != expected_ids[local]:
                raise ValueError(f"Image changed since evaluation: {local}")
            if not pinned.startswith(repo + "@") or local_id(api, pinned) != image_id:
                emit("progress", phase="image_publish", local=local, remote=remote)
                retag(api, image_id, remote)
                digest = push(api, remote)
                pins[local] = f"{repo}@{digest}"
                save_manifest(path, pins, as_json=True)
            else:
                terminal.cached()
                digest = pinned.split("@")[1]
            result["images"].append({"local": local, "remote": remote, "digest": digest})
    return result


def catalog_paths(names):
    for name in names:
        base = CATALOG / name
        if not base.resolve().is_relative_to(CATALOG.resolve()):
            raise SettingsError(f"Use -f for files outside {CATALOG}")
        paths = sorted(base.rglob("*.json")) if base.is_dir() else [Path(f"{base}.json")]
        if not paths or not paths[0].is_file():
            raise SettingsError(f"No digest files for {name} in {CATALOG}")
        yield from paths


def pull_many(items, parallel, *, external=None):
    # Process aliases of a single reference in order so they share the download.
    groups = {}
    for item in items:
        groups.setdefault((item["remote"], item["digest"]), []).append(item["local"])
    connection = docker_connection()
    events = Lock()
    terminal.begin_pulls(len(items))

    def restore_one(api, local, ref, remote, digest):
        cached = None
        if external is not None:
            cached = local_id(api, ref)
            current = local_id(api, local)
            if cached and cached == current:
                return True
            if current and local in external:
                raise SettingsError(f"External image would replace existing {local}")
        with events:
            emit("progress", phase="image_pull", local=local, remote=ref)
        if cached:
            retag(api, cached, local)
        else:
            pull(api, remote, local, digest)
        return bool(cached)

    def restore(remote, digest, aliases):
        failures = []
        with closing(connection.client()) as engine:
            ref = f"{remote}@{digest}" if external is not None else remote
            for local in aliases:
                terminal.begin_pull(local)
                try:
                    cached = restore_one(engine.api, local, ref, remote, digest)
                except (DockerException, RequestException, OSError, RuntimeError, SettingsError) as exc:
                    terminal.end_pull(local, failed=True)
                    failures.append(f"{local} ({ref}): {exc}")
                else:
                    terminal.end_pull(local, cached=cached)
        return failures

    failures = []
    pool = ThreadPoolExecutor(max_workers=parallel)
    try:
        futures = [pool.submit(copy_context().run, restore, repo, digest, aliases)
                   for (repo, digest), aliases in groups.items()]
        for future in as_completed(futures):
            failures.extend(future.result())
    finally:
        pool.shutdown(cancel_futures=True)
    if failures:
        raise SettingsError("Image pull failed for " + "\n".join(failures))


def pull_pins(names, manifests=(), *, parallel):
    paths = list(dict.fromkeys([*catalog_paths(names), *manifests]))
    pins = {}
    external = set()
    policy = CATALOG / "external-prefix"
    prefix = policy.read_text().strip() if policy.is_file() else None
    for path in paths:
        outside = not path.resolve().is_relative_to(CATALOG.resolve())
        for local, ref in read_pins(path).items():
            if outside:
                if prefix and not local.startswith(prefix):
                    raise SettingsError(f"{path}: external image {local} must be under {prefix}")
                external.add(local)
            if pins.setdefault(local, ref) != ref:
                raise SettingsError(f"Conflicting digests for {local}")
    if not pins:
        raise SettingsError("No images in the selected digest files")
    result = {"manifest": ", ".join(map(str, paths)), "registry": "", "images": []}
    for local, ref in pins.items():
        repo, digest = ref.split("@")
        result["images"].append({"local": local, "remote": repo, "digest": digest})
    pull_many(result["images"], parallel, external=external)
    return result


def execute(args):
    operation = args.action
    context = getattr(args, "out", None) or getattr(args, "manifest", None) or operation
    try:
        if operation == "publish":
            return publish(args)
        if operation == "set-registry" and not args.manifest:
            prefix = registry_prefix(args.registry)
            set_key(Path(".env").resolve(), REGISTRY, prefix)
            return {"registry": prefix, "manifest": ".env", "images": []}

        path = args.manifest
        if operation == "pull":
            if args.parallel < 1:
                raise SettingsError("--parallel must be positive")
            if path:
                legacy = [p for p in path if p.suffix in (".yaml", ".yml")]
                if not legacy:
                    return pull_pins(args.images, path, parallel=args.parallel)
                if len(path) != 1:
                    raise SettingsError("Use a legacy YAML manifest separately")
                path = path[0]
            elif not args.images or not Path("images.yaml").exists() or any(
                (CATALOG / name).is_dir() or (CATALOG / f"{name}.json").exists() for name in args.images
            ):
                return pull_pins(args.images or ["."], parallel=args.parallel)
        path = path or Path("images.yaml")
        data = load_manifest(path, operation in ("set-registry", "tag"))
        if operation == "tag" and not data.get("registry"):
            data["registry"] = configured_registry()
        prefix = registry_prefix(args.registry if operation == "set-registry" else data.get("registry"))
        result = {"manifest": str(path), "registry": prefix, "images": []}
        if operation == "set-registry":
            data["registry"] = prefix
            save_manifest(path, data)
            return result

        entries = data["images"]
        selected = list(dict.fromkeys(map(tagged, args.images))) or list(entries)
        if not selected:
            raise SettingsError(f"No images in {path}")
        if operation == "tag":
            for local in selected:
                register(entries, local, args.repository)
        targets = destinations(entries)
        for name in selected:
            if name not in entries:
                raise SettingsError(f"{name} is not in {path}")

        if operation == "pull":
            result["images"] = [
                {"local": local, "remote": f"{prefix}/{targets[local]}", "digest": entries[local].get("digest", "")}
                for local in selected
            ]
            pull_many(result["images"], args.parallel)
            return result

        with closing(docker_connection().client()) as engine:
            for local in terminal.track(selected):
                entry = entries[local]
                remote = f"{prefix}/{targets[local]}"
                context = f"{local} ({remote})"
                emit("progress", phase=f"image_{operation}", local=local, remote=remote)
                retag(engine.api, local, remote)
                if operation == "push":
                    entry["digest"] = push(engine.api, remote)
                    # Keep successful publications pinned even if a later upload fails.
                    save_manifest(path, data)
                result["images"].append({"local": local, "remote": remote, "digest": entry.get("digest", "")})
        if operation == "tag":
            save_manifest(path, data)
        return result
    except (DockerException, RequestException, OSError, RuntimeError, YAMLError, json.JSONDecodeError) as exc:
        raise SettingsError(f"Image {operation} failed for {context}: {exc}") from exc
