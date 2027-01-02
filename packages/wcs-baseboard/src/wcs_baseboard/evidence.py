"""Portable evidence from completed multi-judge runs. Never run submitted code."""

from collections import defaultdict
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from wcs_cli import emit
from wcs_judge_scoring.lib_checklist import validate_checklist
from wcs_judge_scoring.lib_evaluation import aggregate_node_entries, evaluate_run

from . import terminal


def read(path):
    return json.loads(path.read_bytes())


def encode(data):
    return (json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@contextmanager
def destination(out):
    out = out.absolute()
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"Choose a new or empty output directory: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as stage:
        yield Path(stage)
        Path(stage).rename(out)


def fields(row, *keys):
    return {key: row[key] for key in keys if key in row}


def segment(name):
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", name):
        raise ValueError(f"Invalid path component: {name!r}")
    return name


def resolve_run(value):
    path = Path(value)
    if path.is_file() and path.name == "result.json":
        path = path.parent
    if path.is_dir():
        return path.resolve()
    matches = list(Path("workspace/tasks").glob(f"*/output/evaluations/{segment(value)}/plan.json"))
    if len(matches) != 1:
        raise ValueError(f"Cannot locate a unique run for {value}. Pass the evaluation directory.")
    return matches[0].resolve().parent


def command_logs(task):
    logs = defaultdict(list)
    for record in sorted((task / "logs/exec").glob("*/attempt.json")):
        if record.is_symlink() or record.parent.is_symlink():
            continue
        try:
            branch = (read(record).get("workflow") or {}).get("flow_run_id")
        except (FileNotFoundError, json.JSONDecodeError):
            # Other evaluations can still be writing their command records.
            continue
        if branch:
            for name in ("stdout.log", "stderr.log"):
                logs[branch].append(record.parent / name)
    return logs


def score_group(checklist, output, recorded):
    for node in validate_checklist(checklist)["nodes"]:
        segment(node)
    score = evaluate_run(checklist, output)
    for key in ("per_node", "task_score", "scores", "nodes"):
        if score[key] != recorded[key]:
            raise ValueError(f"Recorded {key} does not match the node evidence")
    return [node for node in score["per_node"].values() if node["included"]]


def group_root(folder, row):
    result = Path(row["result"])
    if result.name != "result.json":
        raise ValueError(f"Expected a group result.json, got {result}")
    # Prefer the adjacent experiment when a whole workspace has moved.
    if len(folder.parents) >= 5 and folder.parents[1].name == "output" and row.get("directory"):
        experiment = Path(row["directory"])
        relative = result.relative_to(experiment)
        adjacent = folder.parents[4] / experiment.parent.name / experiment.name / relative
        if adjacent.is_file():
            return adjacent.parent
    return result.parent


def export_site(folder, out, log_index):
    from .snapshot import export_tree

    plan, report = read(folder / "plan.json"), read(folder / "result.json")
    if report["target"] != "infer" or report["state"] != "completed" or report["score_scope"] != "all_nodes":
        raise ValueError(f"{folder}: expected a completed candidate evaluation with all_nodes scoring")
    if any(report[key] != plan[key] for key in ("run_id", "website", "target", "image")):
        raise ValueError(f"{folder}: evaluation plan and report disagree")
    site = segment(report["website"])
    planned = {g["role"]: g for g in plan["groups"]}
    outcomes = {g["role"]: g for g in report["groups"]}
    removed = folder / "removed-groups.json"
    if (not planned or planned.keys() != outcomes.keys() or len(planned) != len(plan["groups"])
            or len(outcomes) != len(report["groups"]) or (removed.exists() and read(removed))):
        raise ValueError(f"{site}: missing, duplicate or removed groups")
    if (out / site).exists():
        raise ValueError(f"Select only one evaluation for {site}")
    (out / site).mkdir()
    image = fields(report["image"], "value", "image_id", "model", "harness")
    groups, entries = [], []
    roots = {role: group_root(folder, row) for role, row in outcomes.items()}
    records = {role: read(root / "result.json") for role, root in roots.items()}
    branches = {role: data.get("flow_run_id") or outcomes[role].get("branch_run_id")
                for role, data in records.items()}
    logs = {}
    if len(folder.parents) >= 3 and folder.parents[1].name == "output":
        logs = log_index(folder.parents[2])
    for role in terminal.track(list(outcomes)):
        emit("progress", phase="export", website=site, group=role)
        row, root, result = outcomes[role], roots[role], records[role]
        spec = planned[role]
        if (row["state"] != "completed" or result["state"] != "completed"
                or result["publication"] != spec["identity"] or result["image_id"] != image["image_id"]):
            raise ValueError(f"{site}/{role}: incomplete group or wrong candidate/publication")
        checklist = read(root / "package/checklist.json")
        entries.extend(score_group(checklist, root / "output", result["score"]))
        metadata = {**fields(spec, "role", "experiment", "identity", "published_at"),
                    "attempt": root.name, "branch_run_id": branches[role], "judge_model": result["model"]}
        metadata["directory"] = segment(root.parents[2].name)
        archive = export_tree(out / site / f"{segment(role)}.tar.zst", root, spec["identity"],
                              logs.get(branches[role], ()))
        groups.append({**metadata, "archive": archive})
    if aggregate_node_entries(entries) != report["score"]:
        raise ValueError(f"{site}: aggregate score mismatch")
    return site, {**fields(report, "run_id", "target", "score_scope", "score"), "image": image,
                  "runner": fields(plan.get("runner") or {}, "value", "image_id", "repository_digests"),
                  "groups": groups}
