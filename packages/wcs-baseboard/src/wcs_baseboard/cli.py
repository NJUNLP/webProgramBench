"""Command line for shared infrastructure."""

from datetime import datetime, timezone
from pathlib import Path

from docker.errors import DockerException
from wcs_cli import Parser, SettingsError, add_output_argument, load_settings, run_cli

from . import images, submission, terminal
from .database_config import configured_databases
from .postgres import service


def document(command, status, data, *, warnings=None, errors=None):
    return {
        "schema_version": 2, "command": command, "status": status,
        "generated_at": datetime.now(timezone.utc).isoformat(), "data": data,
        "warnings": warnings or [], "errors": errors or [],
    }


def render(result, console):
    for error in result["errors"]:
        console.print(error["message"], markup=False)
    if value := result["data"]:
        if result["command"].startswith("submission."):
            console.print(value["directory"], markup=False)
            if "url" in value:
                console.print(value["url"], markup=False, soft_wrap=True)
            elif "revision" in value:
                console.print(f"{value['repo_id']} @ {value['revision']}", markup=False)
            for site, row in value["websites"].items():
                console.print(f"  {site}  {row['groups']} groups  {row['perfect']}/{row['total']} nodes", markup=False)
            return
        if result["command"].startswith("image."):
            console.print(f"{value['manifest']}  {value['registry']}", markup=False)
            for item in value["images"]:
                console.print(f"{item['local']}  {item['remote']}  {item.get('digest', '')}", markup=False)
            return
        address = value["address"]
        suffix = f" ({address['host']}:{address['port']})" if address else ""
        console.print(f"{value['container']}: {value['state']}{suffix}", markup=False)
        for database in value.get("databases", ()):
            console.print(f"  {database['name']} (owner: {database['user']})", markup=False)


def parser():
    root = Parser(prog="wcs-baseboard")
    add_output_argument(root, global_option=True)
    groups = root.add_subparsers(required=True)
    submission.add_commands(groups)
    image = groups.add_parser("image", help="Publish and pull Docker images by digest")
    actions = image.add_subparsers(dest="action", required=True)
    for action, help_text in (
        ("set-registry", "Set the publishing prefix in .env (or a legacy YAML file)"),
        ("publish", "Push local images and write a shareable digest JSON"),
        ("tag", "Register local images and give them distribution tags"),
        ("push", "Push selected images and save registry digests"),
        ("pull", "Pull selected images and restore their local names"),
    ):
        command = actions.add_parser(action, help=help_text)
        command.set_defaults(command_id=f"image.{action}")
        if action == "publish":
            command.add_argument("--out", type=Path, required=True, help="Output digest JSON, updated after each push")
        elif action == "pull":
            command.add_argument("--parallel", type=int, default=16, metavar="N",
                                 help="Pull up to N images at once (default: %(default)s, 1 for serial)")
            command.add_argument("-f", "--manifest", action="append", type=Path,
                                 help="Digest JSON file (repeatable), or one legacy YAML manifest")
        else:
            command.add_argument("-f", "--manifest", type=Path, help="Legacy YAML manifest (default images.yaml)")
        if action == "set-registry":
            command.add_argument("registry", help="Registry and namespace, e.g. ghcr.io/njunlp")
        else:
            command.add_argument("images", nargs="+" if action in ("tag", "publish") else "*", metavar="IMAGE",
                                 help=("Catalog name or directory under images/. With no selectors or -f, pull all catalogs recursively."
                                       if action == "pull" else "Local name with optional tag"))
            if action in ("tag", "publish"):
                command.add_argument("--repository", help="Group images as tags under this remote repository")
        add_output_argument(command)

    postgres = groups.add_parser("postgres")
    actions = postgres.add_subparsers(dest="action", required=True)
    for action in ("start", "status", "stop"):
        command = actions.add_parser(action)
        command.set_defaults(command_id=f"postgres.{action}")
        command.add_argument("name", nargs="?", help="Docker container name (default wcs-control-postgres)")
        add_output_argument(command)
        if action == "start":
            command.add_argument("--port", type=int, help="host port (from .env, otherwise 55432 for new containers)")
            command.add_argument("--bind", help="Docker host address (from .env, otherwise 127.0.0.1)")
            command.add_argument("--max-connections", type=int)
            command.add_argument("--init-dir", type=lambda p: Path(p).resolve(),
                                 help="official PostgreSQL first-run initialization directory")
    return root


def execute(args):
    if args.command_id.startswith("submission."):
        return document(args.command_id, "ok", submission.execute(args)), 0
    if args.command_id.startswith("image."):
        return document(args.command_id, "ok", images.execute(args)), 0
    name = args.name or "wcs-control-postgres"
    if args.action == "start":
        if args.port is not None and not 1 <= args.port <= 65535:
            raise SettingsError("--port must be in 1..65535")
        if args.max_connections is not None and args.max_connections < 1:
            raise SettingsError("--max-connections must be positive")
        (bind, port), databases, has_postgres = configured_databases(load_settings(Path.cwd()))
        if databases:
            if (args.bind is not None and args.bind != bind) or (args.port is not None and args.port != port):
                raise SettingsError("--bind and --port must match the local PostgreSQL URLs in .env")
            args.bind, args.port = bind, port
        elif args.name is None and args.bind is None and args.port is None and args.init_dir is None:
            if has_postgres:
                raise SettingsError("The PostgreSQL URLs in .env point to external services; use their deployment tools")
            raise SettingsError("Set a local PostgreSQL connection URL in .env")
    try:
        with service(name) as postgres:
            if args.action == "start":
                value = postgres.start(port=args.port, bind=args.bind, max_connections=args.max_connections,
                                       init_dir=args.init_dir, databases=databases)
            elif args.action == "stop":
                value = postgres.stop()
            else:
                value = postgres.status()
    except (DockerException, OSError, RuntimeError) as exc:
        raise SettingsError(f"PostgreSQL Docker operation failed for {name}: {exc}") from exc
    return document(args.command_id, "ok", value), 0


def main(argv=None):
    display = None

    def run(args):
        nonlocal display
        if args.command_id == "submission.publish":
            return execute(args)
        with terminal.interactive(args) as display:
            return execute(args)

    def human(result, console):
        if not display or result["command"].startswith("submission."):
            return render(result, console)
        display.render(result)

    return run_cli(argv, parser=parser(), execute=run, document=document, human=human, read_settings=False)
