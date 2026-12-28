"""One official Compose JSON adapter for assembly, planning and rendering."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Sequence


class ComposeConfigError(ValueError):
    """Docker Compose could not return a trustworthy model."""


def _config(
    files: Sequence[str | Path],
    *,
    symbolic: bool,
    cwd: Path | None,
    content: bytes | None,
    interpolate: bool = False,
    environment: dict | None = None,
) -> dict[str, Any]:
    command = ["docker", "compose", "--ansi", "never", "--env-file", os.devnull]
    if symbolic:
        # This parser-only name never becomes a project or a resource name.
        command.extend(["--project-name", "wcs-symbolic"])
    for file in files:
        command.extend(["-f", str(file)])
    command.extend(["config", "--format", "json", "--no-env-resolution"])
    if not interpolate:
        command.append("--no-interpolate")
    if symbolic:
        command.extend(["--no-normalize", "--no-consistency", "--no-path-resolution"])
    environment = {
        k: v
        for k, v in (os.environ if environment is None else environment).items()
        if not k.startswith("COMPOSE_")
    }
    environment["COMPOSE_DISABLE_ENV_FILE"] = "1"
    try:
        result = subprocess.run(
            command,
            input=content.decode("utf-8") if content is not None else None,
            cwd=cwd,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except FileNotFoundError as exc:
        raise ComposeConfigError(
            "docker compose CLI is required to parse Compose files"
        ) from exc
    except OSError as exc:
        raise ComposeConfigError(f"cannot run docker compose config: {exc}") from exc
    if result.returncode:
        detail = result.stderr.strip() or f"exit code {result.returncode}"
        raise ComposeConfigError(f"docker compose config failed: {detail}")
    try:
        model = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ComposeConfigError("Docker Compose did not return valid JSON") from exc
    if not isinstance(model, dict):
        raise ComposeConfigError("Docker Compose did not return a JSON object")
    return model


def _literal_dollars(value: Any, *, encode: bool) -> Any:
    """Transport literal strings through Docker's typed config output."""
    if isinstance(value, str):
        return value.replace("$", "$$") if encode else value.replace("$$", "$")
    if isinstance(value, list):
        return [_literal_dollars(item, encode=encode) for item in value]
    if isinstance(value, dict):
        return {
            _literal_dollars(key, encode=encode): _literal_dollars(item, encode=encode)
            for key, item in value.items()
        }
    return value


def _key_value_mappings(model: dict[str, Any], environment=None) -> None:
    # --no-interpolate uses Compose's untyped model, which can retain these
    # standard list forms even after a merge. Ask Docker's typed loader to
    # interpret them; WCS never splits KEY=value or supplies inherited values.
    fields = []
    for section in ("services", "networks", "volumes", "configs", "secrets"):
        for node in (model.get(section) or {}).values():
            if not isinstance(node, dict):
                continue
            for field in (
                ("environment", "labels") if section == "services" else ("labels",)
            ):
                if isinstance(node.get(field), list):
                    if field == "environment" and any(
                        "=" not in item for item in node[field]
                    ):
                        # Keep inherited inputs unresolved. Managed commands
                        # reject them before allocation; read-only parse can
                        # inspect their resources without importing host values.
                        continue
                    fields.append((node, field))
    if not fields:
        return
    services = {
        f"mapping-{index}": {
            "image": "scratch",
            "network_mode": "none",
            field: _literal_dollars(node[field], encode=True),
        }
        for index, (node, field) in enumerate(fields)
    }
    native = _config(
        ["-"],
        symbolic=True,
        cwd=None,
        content=json.dumps({"services": services}).encode(),
        interpolate=True,
        environment=environment,
    )
    for index, (node, field) in enumerate(fields):
        value = native["services"][f"mapping-{index}"].get(field, {})
        node[field] = _literal_dollars(value, encode=False)


def compose_config(
    files: Sequence[str | Path],
    *,
    symbolic: bool = False,
    cwd: Path | None = None,
    content: bytes | None = None,
    environment: dict | None = None,
) -> dict[str, Any]:
    """Parse with Docker; symbolic models retain placeholders and omit defaults.

    Use files=["-"] and content to parse the exact captured input bytes. Full
    models retain Compose's normal defaults, path resolution and consistency
    checks. Both modes isolate env files and host interpolation.
    """
    model = _config(
        files, symbolic=symbolic, cwd=cwd, content=content, environment=environment
    )
    _key_value_mappings(model, environment)
    if symbolic:
        model.pop("name", None)
    return model
