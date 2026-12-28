"""CLI entry point and the shared output envelope for future commands."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from wcs_cli import Parser, add_output_argument, run_cli, current_settings, emit
from .compose_render import render_compose, release_compose
from .ledger import ResourceError

from . import __version__
from .compose import ComposeParseError, parse_compose
from .conflicts import analyze_conflicts
from .host import collect_host_status
from .observed import DockerObservationError, collect_docker_inventory
from .render import render


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _envelope(
    command: str | None,
    status: str,
    data: dict[str, Any] | None,
    *,
    warnings: list[dict[str, str]] | None = None,
    errors: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 2,
        "command": command,
        "status": status,
        "generated_at": _timestamp(),
        "data": data,
        "warnings": warnings or [],
        "errors": errors or [],
    }


def build_parser() -> Parser:
    parser = Parser(prog="wcs-resource-manager", description="Inspect and compare host and Compose resources")
    parser.add_argument("--version", action="version", version=__version__)
    add_output_argument(parser, global_option=True)
    commands = parser.add_subparsers(dest="command", required=True, parser_class=Parser)
    host = commands.add_parser("host", help="inspect the current host")
    host_commands = host.add_subparsers(dest="host_command", required=True, parser_class=Parser)
    status = host_commands.add_parser("status", help="show CPU, memory, filesystem, and Docker status")
    add_output_argument(status)
    status.set_defaults(command_id="host.status")
    status.add_argument(
        "--path",
        type=Path,
        action="append",
        default=[],
        metavar="PATH",
        help="also inspect the filesystem containing PATH (repeatable)",
    )
    ledger = commands.add_parser("ledger", help="manage the resource ledger")
    migrate = ledger.add_subparsers(required=True).add_parser("migrate-sqlite-to-postgres")
    migrate.set_defaults(command_id="ledger.migrate-sqlite-to-postgres")
    add_output_argument(migrate)
    compose = commands.add_parser("compose", help="inspect a rendered Docker Compose file")
    compose_commands = compose.add_subparsers(dest="compose_command", required=True, parser_class=Parser)
    parse = compose_commands.add_parser("parse", help="list resources and borrowing relationships")
    parse.add_argument("file", type=Path, metavar="COMPOSE_FILE")
    add_output_argument(parse)
    parse.set_defaults(command_id="compose.parse")
    actual = compose_commands.add_parser("actual", help="inspect actual resources of existing Compose projects")
    actual.add_argument("project", nargs="?", help="Compose project name; omit to list all Compose projects")
    add_output_argument(actual)
    actual.set_defaults(command_id="compose.actual")
    conflicts = compose_commands.add_parser("conflicts", help="compare a planned Compose file with Docker Engine occupancy")
    conflicts.add_argument("file", type=Path, metavar="COMPOSE_FILE")
    add_output_argument(conflicts)
    conflicts.set_defaults(command_id="compose.conflicts")
    rendering = compose_commands.add_parser("render", help="allocate and reserve an assembled experiment batch")
    rendering.add_argument("directory", type=Path, metavar="ASSEMBLED_DIRECTORY")
    rendering.add_argument("--destination", "-dest", required=True, type=Path, metavar="DIRECTORY")
    add_output_argument(rendering)
    rendering.set_defaults(command_id="compose.render")
    release = compose_commands.add_parser("release", help="release the loans of a rendered workspace without deleting files or Docker objects")
    release.add_argument("directory", type=Path, metavar="RENDERED_DIRECTORY")
    add_output_argument(release)
    release.set_defaults(command_id="compose.release")
    return parser


def execute(args) -> tuple[dict, int]:
    emit("progress", phase=args.command_id)
    if args.command == "ledger":
        from .postgres_ledger import migrate_sqlite

        try:
            return _envelope(args.command_id, "ok", migrate_sqlite(current_settings())), 0
        except ResourceError as exc:
            return _envelope(args.command_id, "error", None, errors=[{"code": exc.code, "message": str(exc)}]), 1
    if args.command == "host":
        try:
            data, warnings = collect_host_status(args.path)
            document = _envelope("host.status", "partial" if warnings else "ok", data, warnings=warnings)
        except Exception as exc:
            document = _envelope(
                "host.status",
                "error",
                None,
                errors=[{"code": "collection_failed", "message": str(exc)}],
            )
            return document, 1
    elif args.compose_command == "parse":
        try:
            plan, warnings = parse_compose(args.file)
            document = _envelope(
                "compose.parse",
                "partial" if warnings else "ok",
                plan.as_dict(),
                warnings=warnings,
            )
        except ComposeParseError as exc:
            document = _envelope(
                "compose.parse",
                "error",
                None,
                errors=[{"code": "compose_parse_failed", "message": str(exc)}],
            )
            return document, 1
    elif args.compose_command == "actual":
        try:
            inventory = collect_docker_inventory()
            data = inventory.as_dict(args.project)
            warnings = list(inventory.warnings)
            if args.project is not None and not data["found"]:
                warnings.append({
                    "code": "compose_project_not_found",
                    "message": f"No Docker objects were found for Compose project {args.project}",
                })
            document = _envelope("compose.actual", "partial" if warnings else "ok", data, warnings=warnings)
        except DockerObservationError as exc:
            document = _envelope(
                "compose.actual", "error", None,
                errors=[{"code": "docker_observation_failed", "message": str(exc)}],
            )
            return document, 1
    elif args.compose_command in ("render", "release"):
        try:
            if args.compose_command == "render":
                data = render_compose(args.directory, args.destination, current_settings())
            else:
                data = release_compose(args.directory, current_settings())
            return _envelope(args.command_id, "ok", data), 0
        except ResourceError as exc:
            if exc.conflict:
                return _envelope(args.command_id, "conflict", {**(exc.data or {}), "reason": str(exc), "code": exc.code}), 3
            return _envelope(args.command_id, "error", None, errors=[{"code": exc.code, "message": str(exc)}]), 1
        except DockerObservationError as exc:
            return _envelope(args.command_id, "error", None, errors=[{"code": "docker_observation_failed", "message": str(exc)}]), 1
    else:
        try:
            plan, plan_warnings = parse_compose(args.file)
            inventory = collect_docker_inventory()
            if inventory.warnings:
                document = _envelope(
                    "compose.conflicts", "error", None,
                    warnings=list(inventory.warnings),
                    errors=[{
                        "code": "incomplete_docker_observation",
                        "message": "Docker objects changed during inspection; rerun the conflict check",
                    }],
                )
                return document, 1
            data = analyze_conflicts(plan, inventory)
            status = "conflict" if data["conflict_count"] else "partial" if plan_warnings else "ok"
            document = _envelope("compose.conflicts", status, data, warnings=plan_warnings)
        except (ComposeParseError, DockerObservationError) as exc:
            code = "compose_parse_failed" if isinstance(exc, ComposeParseError) else "docker_observation_failed"
            document = _envelope(
                "compose.conflicts", "error", None,
                errors=[{"code": code, "message": str(exc)}],
            )
            return document, 1
        return document, 3 if data["conflict_count"] else 0

    return document, 0


def main(argv: Sequence[str] | None = None) -> int:
    return run_cli(argv, parser=build_parser(), execute=execute, document=_envelope, human=render)

if __name__ == "__main__":
    raise SystemExit(main())
