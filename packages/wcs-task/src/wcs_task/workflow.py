"""Validate a Task and delegate to the native WCS workflow channel."""

from wcs_cli import current_settings
from .context import Task


def run(entrypoint, directory, parameters=None, settings=None, *, detach=False):
    from wcs_exp import workflow

    task = Task.open(directory)
    return workflow.run(entrypoint, str(task.directory), {} if parameters is None else parameters,
                        settings or current_settings(), detach=detach)
