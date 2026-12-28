"""CLI adapter for the optional Task package."""

import json
from pathlib import Path

from rich.table import Table
from wcs_cli import Parser, add_output_argument, current_settings, run_cli
from wcs_cli.output import UsageError
from wcs_exp.results import document

from .context import TASK_KINDS, Task


def build_parser():
    parser = Parser(prog="wcs-task", description="Persistent Task contexts over existing WCS experiments")
    commands = parser.add_subparsers(required=True, parser_class=Parser)
    for name in ("init", "show"):
        command = commands.add_parser(name)
        command.set_defaults(command_id=name)
        command.add_argument("directory")
        if name == "init":
            command.add_argument("--kind", choices=TASK_KINDS)
        add_output_argument(command)
    experiments = commands.add_parser("experiment").add_subparsers(required=True, parser_class=Parser)
    for name in ("bind", "prepare"):
        command = experiments.add_parser(name)
        command.set_defaults(command_id="experiment." + name)
        command.add_argument("directory", metavar="TASK")
        command.add_argument("name", metavar="NAME")
        command.add_argument("source", metavar="EXPERIMENT_DIRECTORY" if name == "bind" else "EXPERIMENT_YAML")
        if name == "prepare":
            command.add_argument("--destination", "-dest", type=Path)
        add_output_argument(command)
    workflows = commands.add_parser("workflow").add_subparsers(required=True, parser_class=Parser)
    command = workflows.add_parser("run")
    command.set_defaults(command_id="workflow.run")
    command.add_argument("entrypoint", metavar="FILE:FLOW")
    command.add_argument("directory", metavar="TASK")
    command.add_argument("--params", type=Path)
    command.add_argument("-d", "--detach", action="store_true")
    add_output_argument(command)
    return parser


def human(result, console):
    console.rule(f"wcs-task {result['command'] or ''} · {result['status']}")
    data = result.get("data") or {}
    for key in ("task_directory", "directory", "kind", "name", "configuration", "reused", "run_id", "state", "submission_status", "ui_url"):
        if key in data:
            console.print(f"{key}: {data[key]}", markup=False)
    if "experiments" in data:
        table = Table("Experiment role", "Rendered directory")
        for name, path in data["experiments"].items():
            table.add_row(name, path)
        console.print(table if table.row_count else "No experiments associated yet.")
    for error in result["warnings"] + result["errors"]:
        console.print(f"{error['code']}: {error['message']}", markup=False)


def dispatch(args):
    try:
        code = 0
        if args.command_id == "init":
            data = Task.initialize(args.directory, kind=args.kind).describe()
        elif args.command_id == "show":
            data = Task.open(args.directory).describe()
        elif args.command_id == "experiment.bind":
            data = Task.open(args.directory).bind_experiment(args.name, args.source)
        elif args.command_id == "experiment.prepare":
            data = Task.open(args.directory).prepare_experiment(args.name, args.source, destination=args.destination)
        else:
            from .workflow import run
            try:
                parameters = getattr(args, 'parameters', None)
                if parameters is None:
                    parameters = json.loads(args.params.read_text()) if args.params else {}
            except (OSError, ValueError) as exc:
                raise UsageError("Cannot read --params as a JSON object") from exc
            data, code = run(args.entrypoint, args.directory, parameters, current_settings(), detach=args.detach)
        return document(args.command_id, "ok" if code == 0 else "error", data,
                        errors=[] if code == 0 else [{"code": "interrupted" if code == 130 else "workflow_failed", "message": "See workflow state and observation details"}]), code
    except KeyboardInterrupt:
        return document(args.command_id, "error", errors=[{"code": "interrupted", "message": "Operation interrupted; resources retained"}]), 130
    except Exception as exc:
        code = 2 if isinstance(exc, UsageError) else 3 if getattr(exc, "conflict", False) else 1
        issue = {"code": getattr(exc, "code", "usage_error" if code == 2 else "operation_failed"), "message": str(exc)}
        return document(args.command_id, "conflict" if code == 3 else "error", getattr(exc, "data", None),
                        errors=[] if code == 3 else [issue], warnings=[issue] if code == 3 else []), code


def main(argv=None):
    return run_cli(argv, parser=build_parser(), execute=dispatch, document=document, human=human)
