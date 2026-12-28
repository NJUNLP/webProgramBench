"""Release the Compose projects and reservations owned by a judge group."""

import json
from pathlib import Path
from uuid import UUID

from wcs_exp import operations
from wcs_resource_manager.ledger import ResourceError


def group_directory(task, plan, role, settings):
    from workflows.judge.parallel import group_role

    name = group_role(plan['run_id'], role)
    expected = settings.cwd / 'workspace' / plan['website'] / f'judge_{task.directory.name}_{plan["run_id"]}_{role}'
    recorded = task.describe()['experiments'].get(name)
    if (recorded and Path(recorded).resolve() != expected) or expected.resolve() != expected:
        raise ValueError('The evaluation experiment directory changed')
    return name, expected


def _destroy(directory, settings):
    try:
        operations.destroy(directory, settings)
    except ResourceError as exc:
        if exc.code != 'reservation_not_found':
            raise


def release(directory, settings):
    restored_directories = []
    for path in (directory / 'workspace/evaluations').glob('*/result.json'):
        record = json.loads(path.read_text())
        if record.get('directory') != str(directory) or record.get('target') == 'golden':
            continue
        restored = directory.with_name('restore_' + str(UUID(path.parent.name)))
        if record.get('rendered') != str(restored) or restored.resolve() != restored:
            raise ValueError('The restored experiment directory changed')
        _destroy(restored, settings)
        restored_directories.append(restored)
    _destroy(directory, settings)
    return restored_directories
