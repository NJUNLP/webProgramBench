"""Use the real CLI parsers, dispatchers and renderers without a subprocess."""

from dataclasses import dataclass
from functools import partial
from io import StringIO
from pathlib import Path

from rich.console import Console
from wcs_cli import load_settings
from wcs_cli.invocation import invoke
from wcs_cli.output import UsageError
from wcs_exp import cli as exp
from wcs_recipe import cli as recipe
from wcs_resource_manager import cli as resource


MODULES = {'wcs-exp': exp, 'wcs-recipe': recipe, 'wcs-resource-manager': resource}


def task_module():
    # Optional consumer integration; the base dashboard never imports wcs-task.
    try:
        from wcs_task import cli
    except ModuleNotFoundError as exc:
        if exc.name != 'wcs_task':
            raise
        raise UsageError('Install the task extra: uv sync --extra task') from exc
    return cli


def human(package, result):
    stream = StringIO()
    renderer = task_module().human if package == 'wcs-task' else {
        'wcs-exp': exp.human, 'wcs-recipe': recipe._render,
        'wcs-resource-manager': resource.render}[package]
    renderer(result, Console(file=stream, width=120, color_system=None))
    return stream.getvalue()


@dataclass
class Command:
    package: str
    argv: list[str]
    args: object
    execute: object
    document: object
    settings: object

    @property
    def source(self):
        return f'urn:wcs:{self.package}:{self.args.command_id}'

    def run(self, observer=None, started=None):
        result, code = invoke(self.args, execute=self.execute, document=self.document,
            settings=self.settings, source=self.source, observer=observer, started=started)
        return {'exit_code': code, 'result': result}


def prepare(package, argv, cwd, *, settings=None):
    module = task_module() if package == 'wcs-task' else MODULES[package]
    arguments, business = exp.split_arguments(argv) if module is exp else (argv, [])
    args = module.build_parser().parse_args(arguments)
    settings = settings or load_settings(Path(cwd).resolve())
    # The library call must not depend on the server process's ambient cwd.
    fields = ['experiment', 'file', 'directory', 'params']
    if package == 'wcs-task':
        fields.append('source')
    if module is not exp or not args.command_id.startswith('copy.'):
        fields.append('destination')
    for key in fields:
        value = getattr(args, key, None)
        if value is not None:
            setattr(args, key, settings.cwd / value)
    if hasattr(args, 'path'):
        args.path = [settings.cwd / value for value in args.path]
    dispatch = (partial(exp.dispatch, business=business) if module is exp else
                module.dispatch if package == 'wcs-task' else module.execute)
    document = exp.document if module is exp or package == 'wcs-task' else recipe._document if module is recipe else resource._envelope
    return Command(package, argv, args, dispatch, document, settings)
