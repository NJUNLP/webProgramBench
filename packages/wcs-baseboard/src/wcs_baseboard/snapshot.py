"""Deduplicated judge trees and content-addressed recovery from local judge images."""

from contextlib import closing, contextmanager
import io
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import tarfile
from tempfile import TemporaryDirectory, TemporaryFile

import zstandard
from wcs_cli.docker import docker_connection

from .evidence import digest, encode, read, score_group, segment

LABEL = "io.webclonesuite.judge-bundle.publications"
CONTEXT_FILES = {"test_steps.json", "context.json", "context_override.json"}


def relative(name):
    path = PurePosixPath(name)
    if not path.parts or path.is_absolute() or ".." in path.parts or str(path) != name:
        raise ValueError(f"Unsafe relative path: {name!r}")
    return path


def publication(root, identity):
    record = read(root / "publication.json")
    if record["identity"] != identity:
        raise ValueError(f"Wrong publication in {root}")
    files = {relative(name): value for name, value in record["files"].items()}
    files[PurePosixPath("publication.json")] = digest(root / "publication.json")
    if PurePosixPath("checklist.json") not in files:
        raise ValueError("Missing published checklist")
    for name, expected in files.items():
        path = root / name
        if path.resolve() != path or digest(path) != expected:
            raise ValueError(f"Published file changed: {name}")
    return files


def bound_context(source):
    # Reproduce prepare_copy's candidate URL binding without running bundle code.
    text = source.read_text(encoding="utf-8")
    base = "http://website.test:18000"
    data = json.loads(text.replace("http://website.test:80/", "http://website.test/")
                          .replace("http://website.test", base))
    if source.name == "context.json":
        data.setdefault("project", {})["base_url"] = base
    return encode(data)


def package_source(path):
    parts = path.parts
    if parts[:2] != ("workspace", "evaluations"):
        return None
    if parts[3:4] == ("package",):
        return PurePosixPath(*parts[4:])
    if parts[3:5] == ("output", "workspace") and parts[5:] != ("config.yaml",):
        return PurePosixPath(*parts[5:])
    return None


def snapshot(experiment, package, identity, extra_logs):
    published = publication(package, identity)
    bundled = set(published.values())
    objects = {}
    tree = {"directories": {}, "files": {}, "logs": {}}
    for parent, dirs, files in experiment.walk():
        here = parent.relative_to(experiment)
        # The runner uses /workspace as HOME. Only evaluations belong to the judge.
        if here.parts == ("workspace",):
            dirs[:] = [d for d in dirs if d == "evaluations"]
            files = []
        dirs[:] = sorted(d for d in dirs if d != "__pycache__" and not (parent / d).is_symlink())
        if here.parts:
            tree["directories"][here.as_posix()] = parent.stat().st_mode & 0o777
        for name in sorted(files):
            source = parent / name
            if source.is_symlink() or not source.is_file():
                continue
            path = here / name
            member = package_source(path)
            if member not in published and (name.endswith((".pyc", ".pyo", ".lock"))
                                            or path.parts[3:4] == ("package",)):
                continue
            sha = digest(source)
            if member in published:
                if sha != published[member] and (
                    path.parts[3] == "package" or name not in CONTEXT_FILES
                    or bound_context(package / member) != source.read_bytes()
                ):
                    raise ValueError(f"Unexpected modification of a published file: {path}")
            elif sha not in bundled:
                objects.setdefault(sha, source)
            tree["files"][path.as_posix()] = [sha, source.stat().st_mode & 0o777]
    for source in extra_logs:
        if source.is_file() and not source.is_symlink():
            sha = digest(source)
            tree["logs"][f"{source.parent.name}/{source.name}"] = sha
            if sha not in bundled:
                objects.setdefault(sha, source)
    return tree, objects


def pack(path, tree, blobs):
    with path.open("wb") as raw, zstandard.ZstdCompressor().stream_writer(raw) as compressed, \
            tarfile.open(mode="w|", fileobj=compressed) as tar:
        content = encode(tree)
        info = tarfile.TarInfo("tree.json")
        info.size = len(content)
        tar.addfile(info, io.BytesIO(content))
        for sha, source in blobs.items():
            info = tarfile.TarInfo("objects/" + sha)
            info.size = source.stat().st_size
            with source.open("rb") as stream:
                tar.addfile(info, stream)
    return {"file": path.name, "bytes": path.stat().st_size, "sha256": digest(path)}


def export_tree(path, root, identity, logs):
    experiment = root.parents[2]
    if path.is_relative_to(experiment):
        raise ValueError("Choose an output directory outside the judge experiment")
    if root != experiment / "workspace/evaluations" / root.name:
        raise ValueError(f"Cannot identify judge experiment for {root}")
    tree, objects = snapshot(experiment, root / "package", identity, logs)
    return pack(path, tree, objects)


def unpack(path, objects):
    tree = None
    with path.open("rb") as raw, zstandard.ZstdDecompressor().stream_reader(raw) as stream, \
            tarfile.open(mode="r|", fileobj=stream) as tar:
        for item in tar:
            if not item.isfile():
                raise ValueError(f"Unexpected archive member: {item.name}")
            if item.name == "tree.json" and tree is None:
                tree = json.load(tar.extractfile(item))
            elif re.fullmatch(r"objects/[0-9a-f]{64}", item.name):
                target = objects / item.name.split("/")[1]
                with target.open("xb") as output:
                    shutil.copyfileobj(tar.extractfile(item), output)
                if digest(target) != target.name:
                    raise ValueError(f"Object checksum mismatch: {item.name}")
            else:
                raise ValueError(f"Unexpected archive member: {item.name}")
    if not tree:
        raise ValueError("Missing tree.json")
    return tree


def bundle_index(engine, site, row):
    wanted = {group["identity"] for group in row["groups"]}
    pinned = row["runner"].get("image_id")
    for image in engine.api.images(filters={"reference": f"wcs/judge-bundle/{segment(site)}/*:*"}):
        if pinned and image["Id"] != pinned:
            continue
        items = json.loads((image.get("Labels") or {}).get(LABEL, "[]"))
        selected = {item["identity"]: relative(item["package"]) for item in items if item["identity"] in wanted}
        if wanted == selected.keys() and all(len(path.parts) == 2 for path in selected.values()):
            return image["Id"], selected
    raise ValueError(f"{site}: load the matching local judge-bundle ({pinned or 'exact publication IDs'})")


@contextmanager
def bundle(site, row):
    # Only read files from a stopped container. Never execute its entrypoint.
    with TemporaryDirectory() as work, closing(docker_connection().client()) as engine:
        image_id, paths = bundle_index(engine, site, row)
        selected = set(paths.values())
        container = engine.containers.create(image_id, command=["true"], network_disabled=True)
        try:
            with TemporaryFile() as buf:
                chunks, _ = container.get_archive("/opt/wcs/judge-bundle")
                for chunk in chunks:
                    buf.write(chunk)
                buf.seek(0)
                with tarfile.open(fileobj=buf) as tar:
                    for item in tar:
                        if item.isdir():
                            continue
                        name = relative(item.name).relative_to("judge-bundle")
                        if PurePosixPath(*name.parts[:2]) not in selected:
                            continue
                        if not item.isfile():
                            raise ValueError(f"Unexpected bundle member: {name}")
                        target = Path(work) / name
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with target.open("xb") as output:
                            shutil.copyfileobj(tar.extractfile(item), output)
        finally:
            container.remove(v=True)
        yield {key: Path(work) / path for key, path in paths.items()}


def materialize(tree, target, objects, package, published):
    for name in tree["directories"]:
        (target / relative(name)).mkdir(parents=True, exist_ok=True)
    sources = {sha: package / member for member, sha in published.items()}
    for name, (sha, mode) in tree["files"].items():
        path = relative(name)
        member = package_source(path)
        dest = target / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError(f"Invalid digest for {name}")
        if member in published:
            if dest.exists():
                raise ValueError(f"Duplicate file: {name}")
            if sha == published[member]:
                shutil.copyfile(package / member, dest)
            elif path.parts[3] == "output" and member.name in CONTEXT_FILES:
                dest.write_bytes(bound_context(package / member))
            else:
                raise ValueError(f"Bundle mismatch for {path}")
        else:
            if path.parts[3:4] == ("package",):
                raise ValueError(f"Unknown package member: {name}")
            with dest.open("xb") as output, sources.get(sha, objects / sha).open("rb") as source:
                shutil.copyfileobj(source, output)
        if digest(dest) != sha:
            raise ValueError(f"Restored file mismatch: {name}")
        dest.chmod(mode & 0o777)


def restore_group(path, group, image_id, package, target):
    archive = group["archive"]
    if path.stat().st_size != archive["bytes"] or digest(path) != archive["sha256"]:
        raise ValueError(f"{archive['file']}: size or SHA-256 mismatch")
    published = publication(package, group["identity"])
    with TemporaryDirectory() as work:
        objects = Path(work)
        tree = unpack(path, objects)
        materialize(tree, target, objects, package, published)
        # Command logs belong to the task, outside of the rendered experiment.
        for name, sha in tree["logs"].items():
            log = relative(name)
            if len(log.parts) != 2 or log.name not in ("stdout.log", "stderr.log"):
                raise ValueError(f"Unexpected command log: {name}")
            if not re.fullmatch(r"[0-9a-f]{64}", sha):
                raise ValueError(f"Invalid digest for {name}")
            dest = target.parents[1] / "task-logs" / target.parent.name / target.name / log
            dest.parent.mkdir(parents=True, exist_ok=True)
            source = next((package / p for p, key in published.items() if key == sha), objects / sha)
            shutil.copyfile(source, dest)
        for name, mode in sorted(tree["directories"].items(), reverse=True):
            (target / relative(name)).chmod(mode & 0o777)
    root = target / "workspace/evaluations" / segment(group["attempt"])
    publication(root / "package", group["identity"])
    result = read(root / "result.json")
    if (result["image_id"] != image_id or result["publication"] != group["identity"]
            or (result.get("flow_run_id") and result["flow_run_id"] != group["branch_run_id"])
            or result["state"] != "completed" or result["model"] != group["judge_model"]):
        raise ValueError(f"{archive['file']}: group metadata mismatch")
    return score_group(read(package / "checklist.json"), root / "output", result["score"])
