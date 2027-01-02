"""Discover completed workbench evaluations using their recorded provenance."""

from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path

from wcs_cli.docker import docker_connection

from .evidence import group_root, read
from .snapshot import LABEL


def inputs(image):
    """Use the snapshots that the inference prompt actually consumed."""
    if not image.get("directory"):
        return None
    source = Path(image["directory"])
    local = Path("workspace") / source.parent.name / source.name
    root = (local if local.is_dir() else source) / "artifacts/inference"
    files = root / "task-inputs"
    record = root / "result.json"
    live = read(record).get("include_live_reference") if record.is_file() else None
    if not files.is_dir():
        return (None, None, live) if live is not None else None
    return ((files / "endpoints.json").is_file(), (files / "database_schema.json").is_file(), live)


def describe(flags):
    if flags is None:
        return "Inputs unknown"
    names = ("Endpoints", "Database", "Live reference")
    return " + ".join(n if enabled else f"{n} unknown" for n, enabled in zip(names, flags)
                      if enabled is not False) or "No optional inputs"


def local_images():
    with closing(docker_connection().client()) as engine:
        candidates = engine.api.images(filters={"reference": "wcs/infer-result/*/*:*"})
        runners = engine.api.images(filters={"reference": "wcs/judge-bundle/*/*:*"})
    tags = {tag: image["Id"] for image in candidates for tag in image.get("RepoTags") or ()}
    bundles = defaultdict(list)
    for image in runners:
        label = (image.get("Labels") or {}).get(LABEL)
        if label:
            identities = {item["identity"]: item["package"].split("/")[0] for item in json.loads(label)}
            for tag in image.get("RepoTags") or ():
                if tag.startswith("wcs/judge-bundle/"):
                    bundles[tag.split("/")[2]].append((image["Id"], identities))
    return tags, bundles


def candidate(folder, report, tags, bundles):
    site, image = report["website"], report["image"]
    if tags.get(image["value"]) != image["image_id"]:
        return "missing or replaced candidate image"
    plan = read(folder / "plan.json")
    if any(plan[k] != report[k] for k in ("image", "website", "target", "run_id")):
        return "plan mismatch"
    groups = report["groups"]
    roles = {g["role"]: g["identity"] for g in plan["groups"]}
    removed = folder / "removed-groups.json"
    if (not groups or len(groups) != len(roles) or len(roles) != len(plan["groups"])
            or {g["role"] for g in groups} != roles.keys()
            or (removed.exists() and read(removed))):
        return "incomplete groups"
    pinned = (plan.get("runner") or {}).get("image_id")
    available = [ids for value, ids in bundles[site] if not pinned or pinned == value]
    matching = [ids for ids in available if set(roles.values()) <= ids.keys()]
    if not matching:
        return "missing matching judge-bundle"
    # A bundle may carry multiple releases of a single experiment.
    if not any({ids[key] for key in roles.values()} == set(ids.values()) for ids in matching):
        return "partial bundle"
    judges = set()
    for group in groups:
        result = read(group_root(folder, group) / "result.json")
        if (group["state"] != "completed" or result["state"] != "completed"
                or result["image_id"] != image["image_id"] or result["publication"] != roles[group["role"]]):
            return "inconsistent group result"
        judges.add(result["model"])
    if len(judges) != 1:
        return "mixed judge models"
    score = report["score"]["task_score"]
    total, perfect = score["total"], score["perfect"]
    modified = (folder / "result.json").stat().st_mtime_ns
    return dict(site=site, folder=str(folder.resolve()), run=report["run_id"],
                tag=image["value"], image_id=image["image_id"], groups=len(groups),
                model=image.get("model"), harness=image.get("harness"), judge=judges.pop(),
                inputs=inputs(image), modified=modified,
                date=datetime.fromtimestamp(modified / 1e9).strftime("%Y-%m-%d %H:%M:%S"),
                score=f"{perfect}/{total} ({perfect / total:.1%})" if total else "n/a")


def discover():
    tags, bundles = local_images()
    catalog = {p.stem for p in Path("images/judge").glob("*.json")}
    rows, skipped = [], Counter()
    for path in Path("workspace/tasks").glob("*/output/evaluations/*/result.json"):
        try:
            report = read(path)
            if report.get("target") != "infer" or report.get("state") != "completed":
                continue
            if report.get("score_scope") != "all_nodes":
                skipped["legacy scoring"] += 1
                continue
            row = candidate(path.parent, report, tags, bundles)
            if isinstance(row, str):
                skipped[row] += 1
            else:
                rows.append(row)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            skipped["missing or unreadable records"] += 1
    rows.sort(key=lambda r: (r["site"], -r["modified"], r["run"]))
    return rows, catalog, skipped
