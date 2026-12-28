"""Execute once, stream observations, and fan out the same final result."""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from rich.console import Console

from .settings import SettingsError, invocation_settings, load_settings
from .events import event_scope


class UsageError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise UsageError(message)


@dataclass(frozen=True)
class Target:
    format: str
    path: Path | None = None


def _target(value: str) -> Target:
    format, separator, path = value.partition("=")
    if format not in ("human", "json", "event") or separator and not path:
        raise argparse.ArgumentTypeError(
            "output must be human, json or event, optionally followed by =PATH"
        )
    try:
        return Target(format, Path(path).resolve() if separator else None)
    except (OSError, ValueError, RuntimeError) as exc:
        raise argparse.ArgumentTypeError(f"invalid output path: {exc}") from exc


def add_output_argument(
    parser: argparse.ArgumentParser, *, global_option: bool = False
) -> None:
    parser.add_argument(
        "-o",
        "--output",
        type=_target,
        action="append",
        dest="global_outputs" if global_option else "local_outputs",
        metavar="FORMAT[=PATH]",
        help="human, json or realtime event JSONL; optional =PATH, otherwise stdout "
        "(repeatable; default: human; several stdout formats produce mixed output)",
    )


def _requested_targets(arguments: Sequence[str]) -> list[Target]:
    """Recover valid destinations even when argument parsing fails."""
    targets = []
    for index, argument in enumerate(arguments):
        value = None
        if argument in ("-o", "--output") and index + 1 < len(arguments):
            value = arguments[index + 1]
        elif argument.startswith("--output="):
            value = argument.removeprefix("--output=")
        elif argument.startswith("-o") and not argument.startswith("--"):
            value = argument[2:].removeprefix("=")
        if value is not None:
            try:
                targets.append(_target(value))
            except (argparse.ArgumentTypeError, OSError, ValueError):
                pass
    return targets or [Target("human")]


def _validate(targets: list[Target]) -> None:
    paths = [target.path for target in targets if target.path is not None]
    if len(paths) != len(set(paths)):
        raise UsageError("each output file may be specified only once")


class _Outputs:
    def __init__(self, targets: list[Target], human: Callable):
        self.targets = targets
        self.human = human
        self.files = {}
        self.errors = []
        self.failed = set()
        self.lock = threading.RLock()
        self.live_human = False

    def fail(self, target, error):
        if target not in self.failed:
            self.failed.add(target)
            message = f"{target.path or 'stdout'}: {error}"
            self.errors.append(message)
            print(f"output_failed: {message}", file=sys.stderr)

    def prepare(self) -> None:
        for target in self.targets:
            if target.path is None:
                continue
            try:
                if target.path.exists() and not target.path.is_file():
                    raise OSError("output destination is not a regular file")
                if target.path.is_file() and not os.access(target.path, os.W_OK):
                    raise PermissionError("output destination is not writable")
                if target.format == "event":
                    self.files[target.path] = target.path.open("w", encoding="utf-8")
                    continue
                stream = tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=target.path.parent,
                    prefix=f".{target.path.name}.",
                    suffix=".tmp",
                    delete=False,
                )
                self.files[target.path] = stream
            except OSError as exc:
                self.fail(target, exc)

    def event(self, event):
        line = json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n"
        with self.lock:
            for target in self.targets:
                if target in self.failed:
                    continue
                try:
                    if target.format == "event":
                        stream = (
                            sys.stdout
                            if target.path is None
                            else self.files[target.path]
                        )
                        stream.write(line)
                        stream.flush()
                    elif (
                        self.live_human
                        and target.format == "human"
                        and target.path is None
                    ):
                        data = event.get("data") or {}
                        if event["type"].endswith(".log"):
                            sys.stdout.write(data.get("text", ""))
                            sys.stdout.flush()
                        elif event["type"].endswith(
                            (".progress", ".state", ".submitted")
                        ):
                            if event["type"].endswith(".state"):
                                resource = data.get("resource", {})
                                text = (
                                    str(data.get("event", "state"))
                                    + ": "
                                    + str(
                                        resource.get(
                                            "prefect.resource.name",
                                            resource.get("prefect.resource.id", ""),
                                        )
                                    )
                                )
                            elif event["type"].endswith(".submitted"):
                                text = "Submitted: " + str(data.get("run_id", ""))
                            else:
                                text = (
                                    str(data.get("phase", "progress"))
                                    + " "
                                    + str(data.get("service", data.get("project", "")))
                                )
                                if "completed" in data:
                                    text += (
                                        f" {data['completed']}/{data.get('total', '?')}"
                                    )
                            Console(highlight=False).print(text, markup=False)
                except (OSError, ValueError) as exc:
                    self.fail(target, exc)

    def emit(self, document: dict) -> bool:
        payloads = {}
        try:
            for format in {target.format for target in self.targets} - {"event"}:
                if format == "json":
                    payloads[format] = (
                        json.dumps(
                            document,
                            ensure_ascii=False,
                            allow_nan=False,
                            sort_keys=True,
                        )
                        + "\n"
                    )
                else:
                    buffer = io.StringIO()
                    self.human(
                        document,
                        Console(
                            file=buffer,
                            width=Console().width,
                            color_system=None,
                            highlight=False,
                        ),
                    )
                    payloads[format] = buffer.getvalue()
            for target in self.targets:
                if target.format == "event" or target in self.failed:
                    continue
                try:
                    if target.path is None:
                        sys.stdout.write(payloads[target.format])
                    elif target.path in self.files:
                        stream = self.files[target.path]
                        stream.write(payloads[target.format])
                        stream.close()
                        os.replace(stream.name, target.path)
                except (OSError, ValueError) as exc:
                    self.fail(target, exc)
            sys.stdout.flush()
        except (OSError, ValueError) as exc:
            self.errors.append(str(exc))
        for error in self.errors:
            print(f"output_failed: {error}", file=sys.stderr)
        return not self.errors

    def close(self) -> None:
        for path, stream in self.files.items():
            try:
                stream.close()
            except OSError:
                pass
            if any(t.path == path and t.format != "event" for t in self.targets):
                Path(stream.name).unlink(missing_ok=True)


def run_cli(
    argv, *, parser: Parser, execute: Callable, document: Callable, human: Callable,
    read_settings: bool = True,
) -> int:
    cwd = Path.cwd().resolve()
    arguments = list(sys.argv[1:] if argv is None else argv)
    usage = None
    try:
        args = parser.parse_args(arguments)
        targets = (getattr(args, "global_outputs", None) or []) + (
            getattr(args, "local_outputs", None) or []
        ) or [Target("human")]
        _validate(targets)
    except UsageError as exc:
        usage = str(exc)
        targets = _requested_targets(arguments)
        # Ambiguous file destinations are never overwritten while reporting usage errors.
        paths = [target.path for target in targets if target.path is not None]
        duplicates = {path for path in paths if paths.count(path) > 1}
        targets = [target for target in targets if target.path not in duplicates] or [
            Target("human")
        ]

    outputs = _Outputs(targets, human)
    source = "urn:wcs:" + parser.prog
    with event_scope(source, outputs.event) as publisher:
        try:
            outputs.prepare()
            if outputs.errors:
                result = document(
                    None if usage else args.command_id,
                    "error",
                    None,
                    errors=[
                        {"code": "output_failed", "message": "; ".join(outputs.errors)}
                    ],
                )
                code = 1
            elif usage:
                result = document(
                    None,
                    "error",
                    None,
                    errors=[{"code": "usage_error", "message": usage}],
                )
                code = 2
            else:
                token = None
                try:
                    publisher.source += ":" + args.command_id
                    outputs.live_human = (args.command_id == 'files.read' and getattr(args, 'follow', False)) or args.command_id == 'serve' or args.command_id.startswith(
                        ("workflow.", "prefect.server.")
                    )
                    publisher.emit("wcs.command.started", {"command": args.command_id})
                    if read_settings:
                        token = invocation_settings.set(load_settings(cwd))
                    result, code = execute(args)
                except SettingsError as exc:
                    result = document(
                        args.command_id,
                        "error",
                        None,
                        errors=[{"code": exc.code, "message": str(exc)}],
                    )
                    code = 1
                except KeyboardInterrupt:
                    result = document(
                        args.command_id,
                        "error",
                        None,
                        errors=[
                            {"code": "interrupted", "message": "Command interrupted"}
                        ],
                    )
                    code = 130
                finally:
                    if token is not None:
                        invocation_settings.reset(token)
            written = outputs.emit(result)
            publisher.emit(
                "wcs.command.finished", {"exit_code": code, "result": result}
            )
            return code if written and not outputs.errors else 1
        finally:
            outputs.close()
