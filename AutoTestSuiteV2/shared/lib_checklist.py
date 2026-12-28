#!/usr/bin/env python3
"""Validate golden checklists and their three-layer scoring eligibility."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from .lib_score import STAGES, node_perfect


def checklist_node_should_score(node: dict) -> bool:
    return node_perfect({
        "status": node.get("source_status", "missing"),
        "rewards": node.get("rewards", {}),
    })


def validate_checklist(data: Any, expected_nodes: Iterable[str] | None = None) -> dict:
    if not isinstance(data, dict) or data.get("schema_version") != 2:
        raise ValueError("checklist.json must have schema_version 2; recompile the golden run")
    nodes = data.get("nodes")
    if not isinstance(nodes, dict):
        raise ValueError("checklist.json nodes must be an object")
    if expected_nodes is not None:
        expected = set(expected_nodes)
        actual = set(nodes)
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        if missing or extra:
            raise ValueError(
                f"checklist node mismatch: missing={missing}, extra={extra}"
            )

    for node_id, node in nodes.items():
        if not isinstance(node_id, str) or not isinstance(node, dict):
            raise ValueError("checklist nodes must map string IDs to objects")
        role = node.get("role")
        if role not in {"setup", "test"}:
            raise ValueError(f"{node_id}: checklist role must be setup or test")
        source_status = node.get("source_status")
        if source_status is not None and (
            not isinstance(source_status, str) or not source_status
        ):
            raise ValueError(f"{node_id}: checklist source_status must be a non-empty string")
        rewards = node.get("rewards")
        if not isinstance(rewards, dict) or any(
            not isinstance(rewards.get(stage), dict) for stage in STAGES
        ):
            raise ValueError(f"{node_id}: checklist requires UI/Network/Database stage rewards")
        ui = node.get("ui")
        if not isinstance(ui, list):
            raise ValueError(f"{node_id}: checklist ui must be an array")
        indices = []
        for item in ui:
            if not isinstance(item, dict):
                raise ValueError(f"{node_id}: checklist ui entries must be objects")
            index = item.get("index")
            status = item.get("status")
            if not isinstance(index, int) or index < 0 or not isinstance(status, str):
                raise ValueError(f"{node_id}: invalid checklist ui entry {item!r}")
            indices.append(index)
        if indices != list(range(len(indices))):
            raise ValueError(f"{node_id}: checklist ui indices must be contiguous from zero")

        for stage in ("network", "database"):
            checks = node.get(stage)
            if not isinstance(checks, list):
                raise ValueError(f"{node_id}: checklist {stage} must be an array")
            seen = set()
            for item in checks:
                if not isinstance(item, dict):
                    raise ValueError(f"{node_id}: checklist {stage} entries must be objects")
                category = item.get("category")
                name = item.get("name")
                status = item.get("status")
                if not all(isinstance(value, str) and value for value in (category, name, status)):
                    raise ValueError(f"{node_id}: invalid checklist {stage} entry {item!r}")
                key = (category, name)
                if key in seen:
                    raise ValueError(f"{node_id}: duplicate checklist {stage} check {key}")
                seen.add(key)
    return data


def load_checklist(path: Path, expected_nodes: Iterable[str] | None = None) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read checklist {path}: {exc}") from exc
    return validate_checklist(data, expected_nodes)
