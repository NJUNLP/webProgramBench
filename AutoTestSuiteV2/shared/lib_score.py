"""Golden-site perfect-node score over the complete planned EFG, including missing."""

from pathlib import Path
from .lib_io import load_json, write_json

STAGES = ("ui", "network", "database")
MAX_REFINE_ROUNDS = 6


def ui_step_statuses(ui_result, expected_steps):
    """Match reported outcomes to planned step IDs exactly once."""
    statuses = {}
    reported = ui_result.get("steps") if isinstance(ui_result, dict) else None
    for item in reported if isinstance(reported, list) else ():
        if not isinstance(item, dict) or type(item.get("step")) is not int:
            continue
        number = item["step"]
        status = item.get("status")
        if not isinstance(status, str) or not status:
            status = "missing"
        statuses[number] = (
            "duplicate" if number in statuses else status
        )
    return [statuses.get(number, "missing") for number in expected_steps]


def ui_stage_reward(ui_result, expected_steps):
    statuses = ui_step_statuses(ui_result, expected_steps)
    total = len(statuses)
    passed = statuses.count("passed")
    status = ui_result.get("status") if isinstance(ui_result, dict) else None
    status = status or "not_run"
    if status == "passed" and passed != total:
        status = "failed"
    return {
        "passed": passed,
        "total": total,
        "reward": passed / total if total else (1.0 if status == "passed" else None),
        "status": status,
    }


def stage_perfect(item):
    if not isinstance(item, dict) or item.get("status") != "passed":
        return False
    value = item.get("reward")
    return (
        not isinstance(value, bool) and isinstance(value, (int, float)) and value == 1
    ) or item.get("total") == 0


def node_perfect(item):
    """The shared three-layer criterion; authentication is reported separately."""
    if not item:
        return False
    status = item.get("status", "")
    if status.startswith(("skipped", "dry_run")) or status == "error":
        return False
    rewards = item.get("rewards", {})
    applicable = any(
        isinstance(rewards.get(stage), dict) and rewards[stage].get("total", 0) > 0
        for stage in STAGES
    )
    return applicable and all(stage_perfect(rewards.get(stage)) for stage in STAGES)


def statistics(run):
    run = Path(run)
    summary = load_json(run / "summary.json")
    plan = load_json(run / "execution_plan.json")
    executions = {item["efg_node"]: item for item in summary["executions"]}
    if len(executions) != len(summary["executions"]):
        raise ValueError("Execution summary contains duplicate EFG nodes")
    nodes = []
    for node in plan:
        item = executions.get(node["efg_node"])
        rewards = item.get("rewards", {}) if item else {}
        perfect = node_perfect(item)
        auth = rewards.get("authentication", {})
        nodes.append(
            {
                "efg_node": node["efg_node"],
                "role": node["role"],
                "status": item.get("status", "unknown") if item else "missing",
                "perfect": perfect,
                "all_required_perfect": perfect
                and (auth.get("status") == "not_required" or stage_perfect(auth)),
            }
        )
    total, passed = len(plan), sum(item["perfect"] for item in nodes)
    complete = bool(
        total
        and summary.get("finished")
        and summary.get("execution_count") == total
        and len(executions) == total
        and set(executions) == {node["efg_node"] for node in plan}
    )
    result = {
        "run": str(run),
        "planned": total,
        "recorded": len(executions),
        "complete": complete,
        "perfect": passed,
        "score": passed / total if total else None,
        "all_required_perfect": sum(item["all_required_perfect"] for item in nodes),
        "nodes": nodes,
    }
    write_json(run / "statistics.json", result)
    return result


def stop_reason(score, completed_refine_rounds):
    if score is None:
        return None
    if score == 1:
        return "perfect"
    if completed_refine_rounds >= 3 and score >= 0.70:
        return "target_reached"
    if completed_refine_rounds >= MAX_REFINE_ROUNDS:
        return "max_rounds"
    return None
