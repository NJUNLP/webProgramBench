"""Shared test mechanics. Fixtures and all generated files belong to the caller."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]


def workspace_settings(repo: Path) -> dict[str, str]:
    """Inherit resource settings without copying model credentials into tests."""
    from wcs_cli import load_settings

    settings = load_settings(Path(repo).resolve())
    values = {
        key: value
        for key, value in settings.values.items()
        if value is not None
        and (key.startswith("WCS_RESOURCE_") or key == "WCS_PROXY_URL")
    }
    if values.get("WCS_RESOURCE_STATE_DIR"):
        values["WCS_RESOURCE_STATE_DIR"] = str(
            settings.path("WCS_RESOURCE_STATE_DIR")
        )
    return values


def write_workspace_settings(
    repo: Path, directory: Path, overrides: dict[str, str] | None = None
):
    """Keep the global ledger while allowing scene-owned Prefect settings."""
    from dotenv import set_key

    values = {**workspace_settings(repo), **(overrides or {})}
    path = Path(directory) / ".env"
    path.touch(exist_ok=True)
    for key, value in values.items():
        set_key(str(path), key, str(value))
    return values


def resource_ledger(directory: Path) -> Path | None:
    """Read the ledger selected by the scene's invocation directory."""
    from wcs_cli import load_settings

    settings = load_settings(Path(directory))
    if not settings.values.get("WCS_RESOURCE_STATE_DIR"):
        return None
    return settings.path("WCS_RESOURCE_STATE_DIR") / "ledger.sqlite3"


def available_local_port() -> int:
    """Let the OS select a loopback port for a scene-owned Prefect server."""
    import socket

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def run(
    scenario: Path,
    command: list[str],
    label: str,
    expected: int = 0,
    *,
    cwd: Path | None = None,
):
    output = scenario / "output"
    output.mkdir(exist_ok=True)
    temporary = output / "tmp"
    temporary.mkdir(exist_ok=True)
    env = dict(os.environ, TMPDIR=str(temporary), PYTHONDONTWRITEBYTECODE="1")
    result = subprocess.run(
        command, cwd=cwd or REPO, env=env, text=True, capture_output=True
    )
    (output / f"{label}.stdout").write_text(result.stdout, encoding="utf-8")
    (output / f"{label}.stderr").write_text(result.stderr, encoding="utf-8")
    if result.returncode != expected:
        raise RuntimeError(
            f"{label}: expected exit {expected}, got {result.returncode}\n{result.stdout}\n{result.stderr}"
        )
    return result


def describe(scenario: Path, description: str):
    print(
        f"\n[测试] {scenario.parent.name} / {scenario.name}\n{description}", flush=True
    )
    print(
        "[断言] 每条场景命令只执行一次，展示人工输出并检查同次 JSON 与 event。",
        flush=True,
    )


def cli(
    scenario: Path,
    module: str,
    arguments: list[str],
    label: str,
    expected: int = 0,
    *,
    cwd: Path | None = None,
):
    command = module.split(".")[0].replace("_", "-")
    output = scenario / "output"
    output.mkdir(exist_ok=True)
    destination = output / f"{label}.json"
    events = output / f"{label}.events.jsonl"
    options = ["-o", "human", "-o", f"json={destination}", "-o", f"event={events}"]
    split = arguments.index("--") if "--" in arguments else len(arguments)
    combined = [*arguments[:split], *options, *arguments[split:]]
    displayed = [command, *combined]
    print(f"\n[人工输出] {shlex.join(displayed)}", flush=True)
    result = run(
        scenario, [sys.executable, "-m", module, *combined], label, expected, cwd=cwd
    )
    print(result.stdout, end="", flush=True)
    if result.stderr:
        print(result.stderr, end="", file=sys.stderr, flush=True)
    document = json.loads(destination.read_text(encoding="utf-8"))
    command_id = (
        ".".join(arguments[:2])
        if module in ("wcs_resource_manager", "wcs_baseboard")
        or module == "wcs_exp"
        and arguments[0] in ("copy", "container", "debug", "files")
        else arguments[0]
    )
    if module == "wcs_exp" and arguments[0] in ("workflow", "prefect"):
        command_id = ".".join(
            arguments[:3] if arguments[0] == "prefect" else arguments[:2]
        )
    if module == "wcs_task" and arguments[0] in ("experiment", "workflow"):
        command_id = ".".join(arguments[:2])
    if (
        not isinstance(document, dict)
        or document.get("schema_version") != 2
        or document.get("command") != command_id
    ):
        raise RuntimeError(f"{label}: invalid JSON result envelope")
    statuses = {
        0: {"ok", "partial"},
        3: {"conflict"},
        1: {"error"},
        2: {"error"},
        130: {"error"},
    }
    if document.get("status") not in statuses[expected]:
        raise RuntimeError(
            f"{label}: unexpected JSON status {document.get('status')!r}"
        )
    if (
        not isinstance(document.get("warnings"), list)
        or not isinstance(document.get("errors"), list)
        or not isinstance(document.get("generated_at"), str)
    ):
        raise RuntimeError(f"{label}: incomplete JSON result envelope")
    if expected in (0, 3) and (
        not isinstance(document.get("data"), dict) or document["errors"]
    ):
        raise RuntimeError(f"{label}: expected result data without errors")
    rows = [
        json.loads(line) for line in events.read_text(encoding="utf-8").splitlines()
    ]
    assert rows[-1]["type"] == "wcs.command.finished"
    assert rows[-1]["data"] == {"exit_code": expected, "result": document}
    print(
        f"[JSON/event 校验] {command_id}: status={document['status']}，退出码={expected}；结果与事件已保存。",
        flush=True,
    )
    return document


def reset(scenario: Path):
    # No wildcard outside this scenario. Never follow a symlink for deletion.
    for name in ("output", "__pycache__", ".pytest_cache"):
        path = scenario / name
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)
    print(f"Reset: {scenario}")
