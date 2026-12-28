#!/usr/bin/env python3
"""Score a redistributable run against the original-site checklist."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from .lib_io import load_json, write_json
from .lib_checklist import checklist_node_should_score, load_checklist
from .lib_score import ui_step_statuses


STAGES = ("ui", "network", "database")


def score_entry(
    passed: int,
    total: int,
) -> dict[str, int | float | None]:
    return {
        "passed": passed,
        "total": total,
        "reward": passed / total if total else None,
    }


def task_score_entry(reward_sum: float, total: int, perfect: int) -> dict:
    return {
        "reward_sum": reward_sum,
        "perfect": perfect,
        "total": total,
        "reward": reward_sum / total if total else None,
        "score": perfect / total if total else None,
    }


def assertion_actual_status(result: dict, stage: str, category: str, name: str) -> str:
    stage_result = result.get(stage) if isinstance(result, dict) else None
    checks = stage_result.get("checks") if isinstance(stage_result, dict) else None
    if not isinstance(checks, list):
        return "missing"
    matches = [
        item for item in checks
        if isinstance(item, dict)
        and item.get("category") == category
        and item.get("name") == name
    ]
    if not matches:
        return "missing"
    if len(matches) != 1:
        return "duplicate"
    return str(matches[0].get("status") or "missing")


def evaluate_run(checklist: dict, run_dir: Path) -> dict:
    stage_totals = {stage: {"passed": 0, "total": 0} for stage in STAGES}
    per_node = {}
    included_nodes = 0
    excluded_nodes = 0
    missing_results = 0
    node_reward_sum = 0.0
    perfect_nodes = 0

    for node_id, reference in checklist["nodes"].items():
        if not checklist_node_should_score(reference):
            excluded_nodes += 1
            per_node[node_id] = {
                "included": False,
                "role": reference["role"],
                "reason": "checklist_three_layers_not_perfect",
            }
            continue

        included_nodes += 1
        result_file = run_dir / "nodes" / node_id / "testsuite_result.json"
        if result_file.is_file():
            result = load_json(result_file)
            result_status = str(result.get("status") or "missing")
            if result_status == "error":
                result = {}
        else:
            result = {}
            result_status = "missing"
            missing_results += 1

        node_scores = {}
        failures = []
        ui_references = [item for item in reference["ui"] if item["status"] == "passed"]
        ui_passed = 0
        statuses = ui_step_statuses(result.get("ui"), (item["index"] + 1 for item in ui_references))
        for item, actual in zip(ui_references, statuses, strict=True):
            if actual == "passed":
                ui_passed += 1
            else:
                failures.append({
                    "stage": "ui",
                    "index": item["index"],
                    "actual_status": actual,
                })
        node_scores["ui"] = score_entry(
            ui_passed,
            len(ui_references),
        )

        for stage in ("network", "database"):
            references = [item for item in reference[stage] if item["status"] == "passed"]
            passed = 0
            for item in references:
                actual = assertion_actual_status(
                    result,
                    stage,
                    item["category"],
                    item["name"],
                )
                if actual == "passed":
                    passed += 1
                else:
                    failures.append({
                        "stage": stage,
                        "category": item["category"],
                        "name": item["name"],
                        "actual_status": actual,
                    })
            node_scores[stage] = score_entry(
                passed,
                len(references),
            )

        for stage in STAGES:
            stage_totals[stage]["passed"] += int(node_scores[stage]["passed"])
            stage_totals[stage]["total"] += int(node_scores[stage]["total"])
        applicable_rewards = [
            float(node_scores[stage]["reward"])
            for stage in STAGES
            if node_scores[stage]["reward"] is not None
        ]
        if not applicable_rewards:
            raise ValueError(f"{node_id}: scored node has no required assertions")
        node_reward = sum(applicable_rewards) / len(applicable_rewards)
        node_reward_sum += node_reward
        if all(reward == 1.0 for reward in applicable_rewards):
            perfect_nodes += 1
        per_node[node_id] = {
            "included": True,
            "role": reference["role"],
            "result_status": result_status,
            "scores": node_scores,
            "reward": node_reward,
            "failures": failures,
        }

    scores = {
        stage: score_entry(values["passed"], values["total"])
        for stage, values in stage_totals.items()
    }
    overall_passed = sum(int(item["passed"]) for item in scores.values())
    overall_total = sum(int(item["total"]) for item in scores.values())
    scores["overall"] = score_entry(overall_passed, overall_total)
    included_entries = [
        entry for entry in per_node.values()
        if entry.get("included")
    ]
    executed_entries = [
        entry for entry in included_entries
        if entry.get("result_status") != "missing"
    ]
    test_entries = [
        entry for entry in included_entries
        if entry.get("role") == "test"
    ]
    executed_test_entries = [
        entry for entry in test_entries
        if entry.get("result_status") != "missing"
    ]
    return {
        "schema_version": 1,
        "run": str(run_dir),
        "checklist_source_run": checklist.get("source_run"),
        "nodes": {
            "total": len(checklist["nodes"]),
            "included": included_nodes,
            "excluded_by_checklist": excluded_nodes,
            "missing_results": missing_results,
        },
        "scores": scores,
        "task_score": task_score_entry(node_reward_sum, included_nodes, perfect_nodes),
        "aggregates": {
            "all_nodes": aggregate_node_entries(included_entries),
            "executed_nodes": aggregate_node_entries(executed_entries),
            "all_test_nodes": aggregate_node_entries(test_entries),
            "executed_test_nodes": aggregate_node_entries(executed_test_entries),
        },
        "per_node": per_node,
    }


def format_reward(value: Any) -> str:
    return "n/a" if value is None else f"{float(value):.6f}"


def aggregate_node_entries(entries: list[dict]) -> dict:
    stage_totals = {stage: {"passed": 0, "total": 0} for stage in STAGES}
    reward_sum = 0.0
    perfect = 0
    for entry in entries:
        for stage in STAGES:
            score = entry["scores"][stage]
            stage_totals[stage]["passed"] += int(score["passed"])
            stage_totals[stage]["total"] += int(score["total"])
        reward_sum += float(entry["reward"])
        applicable_rewards = [
            score["reward"]
            for score in entry["scores"].values()
            if score["reward"] is not None
        ]
        if applicable_rewards and all(reward == 1.0 for reward in applicable_rewards):
            perfect += 1
    return {
        "nodes": len(entries),
        "scores": {
            stage: score_entry(values["passed"], values["total"])
            for stage, values in stage_totals.items()
        },
        "task_score": task_score_entry(reward_sum, len(entries), perfect),
    }
