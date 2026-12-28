"""Human and JSON interfaces for inspecting and exporting experiment recipes."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from rich.console import Console
from rich.table import Table

from wcs_cli import Parser, add_output_argument, run_cli, emit

from . import __version__
from .assembly import RecipeError, assemble_experiment, export_assembly


def build_parser() -> Parser:
    parser = Parser(prog="wcs-recipe", description="Assemble experiment Compose fragments and resolve known references")
    parser.add_argument("--version", action="version", version=__version__)
    add_output_argument(parser, global_option=True)
    commands = parser.add_subparsers(dest="command", required=True, parser_class=Parser)
    for name, description in (
        ("inspect", "assemble in memory and show known values and deferred resource references"),
        ("assemble", "export one assembled Compose file per project to a new directory"),
    ):
        command = commands.add_parser(name, help=description)
        command.add_argument("experiment", type=Path, metavar="EXPERIMENT_YAML")
        add_output_argument(command)
        command.set_defaults(command_id=name)
        if name == "assemble":
            command.add_argument("--destination", "-dest", required=True, type=Path, metavar="DIRECTORY")
    return parser


def _document(command, status, data=None, *, warnings=None, errors=None) -> dict:
    return {
        "schema_version": 2,
        "command": command,
        "status": status,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "data": data,
        "warnings": warnings or [],
        "errors": errors or [],
    }


def _render(document: dict, console: Console) -> None:
    console.print("[bold]Experiment Compose assembly[/bold]")
    for error in document["errors"]:
        console.print(f"Error [{error['code']}]: {error['message']}", style="red", markup=False)
    data = document["data"]
    if not data:
        return
    console.print(data["experiment"], markup=False)
    if data.get("experiment_snapshot"):
        console.print("Experiment snapshot: " + data["experiment_snapshot"], markup=False)
    table = Table("Project group", "Fragments", "Services", "Output")
    for group, project in data["projects"].items():
        table.add_row(group, str(len(project["fragments"])), ", ".join(project["compose"].get("services", {})), project.get("file", "in memory"))
    console.print(table)
    if data["variables"]:
        console.print("Variables: " + ", ".join(data["variables"]), markup=False)
    if data.get("dependencies"):
        table = Table("Experiment dependency", "Rendered directory")
        table.columns[1].overflow = "fold"
        for alias, directory in data["dependencies"].items():
            table.add_row(alias, directory)
        console.print(table)
    if data["automatic_resources"]:
        table = Table("Automatic resource", "Compose field", "Constraint")
        table.columns[1].overflow = "fold"
        for item in data["automatic_resources"]:
            table.add_row(item["kind"], item["project"] + "#" + item["pointer"], str(item.get("constraint", "default")))
        console.print(table)
    if data["references"]:
        table = Table("Source field", "References", "Result")
        table.columns[0].overflow = "fold"
        sources = {}
        for item in data["references"]:
            key = item["target_project"], item["target_pointer"], item["deferred"]
            sources[key] = sources.get(key, 0) + 1
        for (group, pointer, deferred), count in sources.items():
            table.add_row(
                group + "#" + pointer, str(count), "pending allocation" if deferred else "resolved",
            )
        console.print(table)
    for warning in document["warnings"]:
        console.print(warning["message"], style="yellow", markup=False)


def execute(args) -> tuple[dict, int]:
    try:
        emit("progress", phase="assemble", source=str(args.experiment))
        assembly = assemble_experiment(args.experiment)
        emit("progress", phase="assembled", completed=len(assembly.projects), total=len(assembly.projects))
        if args.command == "assemble":
            emit("progress", phase="export", destination=str(args.destination))
            export_assembly(assembly, args.destination)
        # Actual project names are assigned by the future allocator, even for a recipe with no auto fields.
        warnings = [{
            "code": "allocation_pending",
            "message": "Assembly complete. Project names and automatic resources await allocation; these files are not ready to start.",
        }]
        document = _document(args.command, "partial", assembly.as_dict(), warnings=warnings)
    except (RecipeError, OSError) as exc:
        code = exc.code if isinstance(exc, RecipeError) else "io_failed"
        return _document(args.command, "error", errors=[{"code": code, "message": str(exc)}]), 1
    return document, 0


def main(argv: Sequence[str] | None = None) -> int:
    return run_cli(argv, parser=build_parser(), execute=execute, document=_document, human=_render)

if __name__ == "__main__":
    raise SystemExit(main())
