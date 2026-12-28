"""Remove a cancelled inference trial and the uncommitted environments it owns."""

from contextlib import suppress
import os
from pathlib import Path
import shutil
from uuid import UUID

from wcs_exp import operations
from wcs_recipe.yaml_io import load_yaml
from wcs_resource_manager.connection import docker_connection
from wcs_resource_manager.ledger import ResourceError

from workflows.run_cleanup import remove_records


def remove_private_logs(directory):
    logs = directory / 'logs/hivekit'
    if not logs.is_dir() or logs.resolve() != logs or os.access(logs, os.R_OK | os.W_OK | os.X_OK):
        return
    # HiveKit owns this bind directory. Clean it after releasing the trial, even
    # if its Agent container was already stopped, without exposing its raw logs.
    image = load_yaml(directory / 'sandbox.compose.yaml')['services']['agent']['image']
    result = docker_connection().run([
        'run', '--rm', '--network', 'none', '--pull', 'never', '--read-only',
        '--user', '0:0', '--entrypoint', '/bin/sh',
        '--mount', f'type=bind,source={logs},target=/private-logs',
        image, '-ec', 'find /private-logs -mindepth 1 -delete && chown "$1" /private-logs',
        'wcs-remove-logs', f'{os.getuid()}:{os.getgid()}',
    ])
    operations._checked(result, 'remove private HiveKit logs')


def remove_trial(task, settings, plan, trial, history, folder, records):
    deletion = plan['trials'][trial]['deletion']
    prefix = f"inference/{plan['id']}/{trial}/"
    associations = task.describe()['experiments']
    owned = {role: Path(path) for role, path in associations.items() if role.startswith(prefix)}
    targets = set(owned.values())
    # Preparation records the destination before rendering and binding it.
    targets.update(Path(record['directory']) for record in records if record.get('directory'))
    site = settings.cwd / 'workspace' / plan['site']
    if site.parent != settings.cwd / 'workspace':
        raise ValueError('Invalid inference workspace')
    shared = {Path(path).resolve() for role, path in associations.items() if role not in owned}
    for directory in targets:
        if directory.parent != site or directory.resolve() != directory or directory in shared:
            raise ValueError('The inference experiment directory changed or is shared')

    removed = set()
    for directory in sorted(targets):
        # Judge resolves existing images through their committed source experiment.
        if (directory / 'artifacts/containers/sandbox/agent/commit.json').is_file():
            continue
        try:
            operations.destroy(directory, settings)
        except ResourceError as exc:
            if exc.code != 'reservation_not_found':
                raise
        remove_private_logs(directory)
        with suppress(FileNotFoundError):
            shutil.rmtree(directory)
        removed.add(directory)
    for role, directory in owned.items():
        if directory in removed:
            task.forget_experiment(role, directory)

    remove_records(task.directory, history, settings,
                   run_ids=deletion['runs'], slots=map(UUID, deletion['slots']))
    for identity in deletion['runs']:
        with suppress(FileNotFoundError):
            shutil.rmtree(folder / 'assembled' / identity)
        (folder / 'attempts' / f'{identity}.json').unlink(missing_ok=True)
