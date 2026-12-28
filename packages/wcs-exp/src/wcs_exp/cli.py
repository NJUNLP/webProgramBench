"""CLI argument/output adapter; business operations remain importable."""

import sys
import json
import codecs
from pathlib import Path

from rich.table import Table
from wcs_cli import Parser, add_output_argument, current_settings, run_cli, emit
from wcs_cli.output import UsageError
from wcs_resource_manager.ledger import ResourceError

from . import __version__, operations, files
from .results import document


def human(result, console):
    console.rule(f"wcs-exp {result['command'] or ''} · {result['status']}")
    data = result.get("data") or {}
    if (result.get('command') or '').startswith('files.'):
        if data:
            console.print(f"{data['service']}:{data['path']}", markup=False)
            if 'entries' in data:
                table = Table('Type', 'Name', 'Bytes', 'Modified')
                for entry in data['entries']:
                    table.add_row(entry['type'], entry['name'], str(entry['size']), entry['modified_at'])
                console.print(table)
            elif data.get('following'):
                console.print(f"Read {data['bytes_read']} bytes; next offset {data['next_offset']}")
            elif data.get('encoding') == 'utf-8':
                console.print(data['content'], markup=False, highlight=False, end='')
            else:
                console.print(f"Binary file: {data['size']} bytes; content encoded as base64 in JSON/event")
        for error in result['errors']:
            console.print(error['message'], markup=False)
        return
    if (result.get("command") or "").startswith("workflow."):
        cleanup = data.get('process_cleanup')
        if cleanup is not None:
            console.print(f"Container process cleanup confirmed: {cleanup['confirmed']}; executions: {len(cleanup['executions'])}")
        for key in (
            "run_id",
            "ui_url",
            "state",
            "directory",
            "event_count",
            "submission_status",
            "cancellation_requested",
            "request_status",
            "observation_error",
            "message",
        ):
            if key in data:
                console.print(f"{key}: {data[key]}", markup=False)
        table = Table("Task", "State", "Attempts")
        for item in data.get("tasks", []):
            table.add_row(item["name"], str(item["state"]), str(item["run_count"]))
        if table.row_count:
            console.print(table)
        executions = data.get("remote_executions", [])
        if executions:
            table = Table("Service", "Execution", "Exit", "Log directory")
            for item in executions:
                table.add_row(
                    item["service"],
                    item["execution_status"],
                    str(item["process_exit_code"]),
                    str(Path(item["stdout"]).parent),
                )
            console.print(table)
        if data.get("artifacts"):
            from collections import Counter

            console.print(
                "Artifacts: "
                + str(dict(Counter(item["type"] for item in data["artifacts"]))),
                markup=False,
            )
        for item in result["warnings"] + result["errors"]:
            console.print(f"{item['code']}: {item['message']}", markup=False)
        return
    if (result.get("command") or "").startswith(("prefect.", "debug.")):
        for key, value in data.items():
            if key not in ("tasks", "events", "table_counts"):
                console.print(f"{key}: {value}", markup=False)
        for item in result["warnings"] + result["errors"]:
            console.print(f"{item['code']}: {item['message']}", markup=False)
        return
    if data.get("directory"):
        console.print(f"实验目录: {data['directory']}")
        console.print(f"资源阶段: {data['reservation_state']}")
    table = Table("Project", "Service", "State", "Health")
    for project in data.get("projects", []):
        if project.get("services"):
            for service in project["services"]:
                table.add_row(
                    project["group"],
                    service["service"],
                    service["state"] or "unknown",
                    service.get("health", "unknown"),
                )
        else:
            table.add_row(
                project["group"],
                "—",
                "done" if project.get("completed") else "pending",
                "—",
            )
    if table.row_count:
        console.print(table)
    for key in (
        "project",
        "reset",
        "service",
        "source",
        "destination",
        "execution_status",
        "process_exit_code",
        "stdout",
        "stderr",
        "image_id",
        "image",
        "record",
        "operation",
    ):
        if key in data:
            console.print(f"{key}: {data[key]}", markup=False)
    for drift in data.get("drift", []):
        console.print(f"drift: {drift['message']}", markup=False)
    if data.get('dependencies'):
        table = Table('Dependency', 'Provider', 'Reservation', 'Available')
        table.columns[1].overflow = 'fold'
        for row in data['dependencies']:
            table.add_row(row['alias'], row['directory'], row['reservation_state'], str(row['available']))
        console.print(table)
    for row in data.get('consumers', []):
        console.print('Consumer: ' + row['workspace'], markup=False)
    for key in ("blockers", "conflicts", "unexpected_objects"):
        for item in data.get(key, []):
            console.print(f"{key}: {item}", markup=False)
    for error in result["warnings"] + result["errors"]:
        console.print(f"{error['code']}: {error['message']}", markup=False)


def build_parser():
    parser = Parser(
        prog="wcs-exp", description="Manage a reserved experiment directory"
    )
    parser.add_argument("--version", action="version", version=__version__)
    add_output_argument(parser, global_option=True)
    commands = parser.add_subparsers(required=True, parser_class=Parser)
    file_commands = commands.add_parser('files', help='browse managed container files')
    file_actions = file_commands.add_subparsers(required=True, parser_class=Parser)
    for action in ('list', 'read'):
        command = file_actions.add_parser(action)
        command.set_defaults(command_id='files.' + action)
        command.add_argument('directory')
        command.add_argument('service', metavar='GROUP/SERVICE')
        command.add_argument('container_path', metavar='PATH', **({'nargs': '?', 'default': '/'} if action == 'list' else {}))
        if action == 'read':
            command.add_argument('--offset', type=int, default=0)
            command.add_argument('--size', type=int)
            command.add_argument('--follow', action='store_true')
        add_output_argument(command)
    containers = commands.add_parser('container', help='commit managed container images')
    actions = containers.add_subparsers(required=True, parser_class=Parser)
    command = actions.add_parser('commit')
    command.set_defaults(command_id='container.commit')
    command.add_argument('directory')
    command.add_argument('service', metavar='GROUP/SERVICE')
    command.add_argument('--image', metavar='REPOSITORY[:TAG]', help='name the committed image (default: generated reference)')
    add_output_argument(command)
    workflow = commands.add_parser(
        "workflow", help="submit and observe worker-managed Python flows"
    )
    workflows = workflow.add_subparsers(required=True, parser_class=Parser)
    for name in ("run", "status", "events", "cancel"):
        command = workflows.add_parser(name)
        command.set_defaults(command_id="workflow." + name)
        if name == "run":
            command.add_argument("entrypoint", metavar="FILE:FLOW")
            command.add_argument("directory")
            command.add_argument("--params", type=Path)
            command.add_argument("-d", "--detach", action="store_true")
        else:
            command.add_argument("run_id")
        if name == "events":
            command.add_argument("--follow", action="store_true")
        add_output_argument(command)
    prefect = commands.add_parser(
        "prefect", help="control local Prefect infrastructure"
    )
    infrastructure = prefect.add_subparsers(required=True, parser_class=Parser)
    server = infrastructure.add_parser("server")
    servers = server.add_subparsers(required=True, parser_class=Parser)
    for name in ("start", "stop", "status"):
        command = servers.add_parser(name)
        command.set_defaults(command_id="prefect.server." + name)
        if name == "start":
            command.add_argument("-d", "--detach", action="store_true")
            command.add_argument("--server-only", action="store_true", help="use separately managed workers")
        add_output_argument(command)
    debug = commands.add_parser("debug", help="run infrastructure maintenance commands")
    maintenance = debug.add_subparsers(required=True, parser_class=Parser)
    migrate = maintenance.add_parser(
        "migrate-sqlite-to-postgres", help="migrate local Prefect history to configured PostgreSQL"
    )
    migrate.set_defaults(command_id="debug.migrate-sqlite-to-postgres")
    add_output_argument(migrate)
    for name in ("up", "status", "stop", "destroy", "reset", "restart", "exec"):
        command = commands.add_parser(name)
        command.set_defaults(command_id=name)
        command.add_argument("directory")
        if name == 'restart':
            command.add_argument('services', nargs='+', metavar='GROUP/SERVICE')
        if name == 'reset':
            command.add_argument('project', help='Experiment project group to recreate with empty volumes')
        if name == "exec":
            command.add_argument("service", metavar="GROUP/SERVICE")
        add_output_argument(command)
    copying = commands.add_parser("copy")
    directions = copying.add_subparsers(required=True, parser_class=Parser)
    for direction in ("in", "out"):
        command = directions.add_parser(direction)
        command.set_defaults(command_id="copy." + direction)
        command.add_argument("directory")
        command.add_argument("service", metavar="GROUP/SERVICE")
        command.add_argument("source")
        command.add_argument("destination")
        add_output_argument(command)
    return parser


def split_arguments(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    business = []
    # Only exec owns a business argv; other commands retain argparse's --.
    routing = Parser(add_help=False)
    routing.add_argument("-o", "--output", action="append")
    routing.add_argument("command_name", nargs="?")
    prefix = arguments[: arguments.index("--")] if "--" in arguments else arguments
    try:
        route, _ = routing.parse_known_args(prefix)
        command_name = route.command_name
    except UsageError:
        command_name = None
    if command_name == "exec" and "--" in arguments:
        split = arguments.index("--")
        arguments, business = arguments[:split], arguments[split + 1 :]

    return arguments, business


def dispatch(args, business=()):
    try:
        code = 0
        settings = current_settings()
        if args.command_id.startswith('files.'):
            if args.command_id == 'files.list':
                data = files.list_files(args.directory, args.service, args.container_path, settings)
            elif not args.follow:
                data = files.read_file(args.directory, args.service, args.container_path, settings, offset=args.offset, size=args.size)
            else:
                data = {'directory': str(args.directory), 'service': args.service, 'path': args.container_path,
                        'following': True, 'bytes_read': 0, 'next_offset': args.offset}
                decoder = codecs.getincrementaldecoder('utf-8')()
                try:
                    for chunk in files.follow_file(args.directory, args.service, args.container_path, settings, offset=args.offset, size=args.size):
                        data.update({key: value for key, value in chunk.items() if key not in ('content', 'encoding')})
                        raw = files.content_bytes(chunk)
                        data['bytes_read'] += len(raw)
                        emit('progress', phase='file_read', **chunk)
                        if chunk['reset']:
                            decoder.reset()
                        try:
                            if b'\0' in raw:
                                raise UnicodeDecodeError('utf-8', raw, 0, 1, 'binary content')
                            text = decoder.decode(raw)
                        except UnicodeDecodeError:
                            decoder.reset()
                            text = f'[binary chunk: {len(raw)} bytes]\n'
                        emit('log', stream='stdout', text=text)
                except KeyboardInterrupt:
                    data['interrupted'] = True
            return document(args.command_id, 'ok', data), 0
        if args.command_id.startswith("workflow."):
            from . import workflow

            name = args.command_id.rsplit(".", 1)[1]
            if name == "run":
                try:
                    parameters = getattr(args, 'parameters', None)
                    if parameters is None:
                        parameters = json.loads(args.params.read_text()) if args.params else {}
                except (OSError, ValueError) as exc:
                    raise UsageError(
                        "Cannot read --params as a JSON object"
                    ) from exc
                data, code = workflow.run(
                    args.entrypoint,
                    args.directory,
                    parameters,
                    settings,
                    detach=args.detach,
                )
            elif name == "events":
                data = workflow.events(args.run_id, settings, follow=args.follow)
            else:
                data = getattr(workflow, name)(args.run_id, settings)
            return document(
                args.command_id,
                "ok" if code == 0 else "error",
                data,
                errors=[]
                if code == 0
                else [
                    {
                        "code": "workflow_failed" if code != 130 else "interrupted",
                        "message": "See workflow state and observation details",
                    }
                ],
            ), code
        if args.command_id == "debug.migrate-sqlite-to-postgres":
            from .prefect_migration import migrate_sqlite_to_postgres

            return document(args.command_id, "ok", migrate_sqlite_to_postgres(settings)), 0
        if args.command_id.startswith("prefect.server."):
            from . import prefect_server

            name = args.command_id.rsplit(".", 1)[1]
            data, code = getattr(prefect_server, name)(
                settings, **({"detach": args.detach, "server_only": args.server_only} if name == "start" else {})
            )
            return document(
                args.command_id,
                "ok" if code == 0 else "error",
                data,
                errors=[]
                if code == 0
                else [
                    {
                        "code": "server_operation_failed",
                        "message": "See server state and log",
                    }
                ],
            ), code
        if args.command_id == "exec":
            if not business:
                return document(
                    "exec",
                    "error",
                    None,
                    errors=[
                        {
                            "code": "usage_error",
                            "message": "Use -- COMMAND [ARGS...]",
                        }
                    ],
                ), 2
            data, code = operations.execute(
                args.directory, args.service, business, settings
            )
        elif args.command_id == 'container.commit':
            data = operations.commit(args.directory, args.service, settings, image=args.image)
        elif args.command_id == 'restart':
            data = operations.restart(args.directory, args.services, settings)
        elif args.command_id == 'reset':
            data = operations.reset_project(args.directory, args.project, settings)
        elif args.command_id.startswith("copy."):
            data = operations.copy(
                args.command_id.split(".")[1],
                args.directory,
                args.service,
                args.source,
                args.destination,
                settings,
            )
        else:
            data = getattr(operations, args.command_id)(args.directory, settings)
        errors = (
            []
            if code == 0
            else [
                {
                    "code": "execution_unknown"
                    if data["execution_status"] == "unknown"
                    else "process_failed",
                    "message": "See process exit code and log files",
                }
            ]
        )
        return document(
            args.command_id, "ok" if code == 0 else "error", data, errors=errors
        ), code
    except UsageError as exc:
        return document(
            args.command_id,
            "error",
            None,
            errors=[{"code": "usage_error", "message": str(exc)}],
        ), 2
    except ResourceError as exc:
        code = 3 if exc.conflict else 1
        # Confirmed conflicts use structured data, like Resource Manager.
        return document(
            args.command_id,
            "conflict" if exc.conflict else "error",
            exc.data
            or (
                {"reason": exc.code, "message": str(exc)} if exc.conflict else None
            ),
            errors=[]
            if exc.conflict
            else [{"code": exc.code, "message": str(exc)}],
            warnings=[{"code": exc.code, "message": str(exc)}]
            if exc.conflict
            else [],
        ), code
    except KeyboardInterrupt:
        data = None
        if args.command_id.startswith("workflow.") and hasattr(args, "run_id"):
            data = {
                "run_id": args.run_id,
                "interrupted": True,
                "message": "Observer disconnected; run was not cancelled",
            }
        return document(
            args.command_id,
            "error",
            data,
            errors=[
                {
                    "code": "interrupted",
                    "message": (
                        "Migration interrupted; check the target before retrying"
                        if args.command_id == "debug.migrate-sqlite-to-postgres"
                        else "Operation interrupted; inspect Docker before retrying"
                    ),
                }
            ],
        ), 130
    except Exception as exc:
        return document(
            args.command_id,
            "error",
            None,
            errors=[{"code": "operation_failed", "message": str(exc)}],
        ), 1


def main(argv=None):
    arguments, business = split_arguments(argv)

    return run_cli(
        arguments,
        parser=build_parser(),
        execute=lambda args: dispatch(args, business),
        document=document,
        human=human,
    )
