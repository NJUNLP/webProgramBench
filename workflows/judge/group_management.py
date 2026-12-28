"""Remove the resources and records owned by selected parallel judge groups."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
import fcntl
import hashlib
import json
from pathlib import Path
import shutil
from time import monotonic, sleep

from wcs_exp import operations, workflow, workflow_processes
from wcs_exp.prefect_config import client

from workflows.judge import group_resources
from workflows.run_cleanup import remove_records


def document(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


@contextmanager
def locked(folder, name='.result.lock'):
    with (folder / name).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def removals(folder):
    return document(folder / 'removed-groups.json')


def group_lock(folder, role):
    key = hashlib.sha256(role.encode()).hexdigest()
    return locked(folder, f'.group-{key}.lock')


def clean_attempt(folder, role, run):
    with group_lock(folder, role):
        if role in removals(folder):
            return False
        workflow_processes.terminate(run)
        return True


def branches(connection, roots):
    parents = [*roots, *(run.id for run in workflow.child_runs(connection, roots, include_retries=False))]
    return sorted(workflow.child_runs(connection, parents), key=lambda run: (run.created, run.id))


def _cancel(attempts, settings):
    for attempt in attempts:
        if not attempt.state.is_completed():
            workflow.cancel(attempt.id, settings)
    deadline = monotonic() + 30
    with client(settings) as connection:
        while any(not connection.read_flow_run(run.id).state.is_final() for run in attempts):
            if monotonic() >= deadline:
                raise RuntimeError('Waiting for the evaluation worker to finish cancelling this group')
            sleep(0.5)


def _remove_resources(task, plan, role, settings):
    name, expected = group_resources.group_directory(task, plan, role, settings)
    roots = group_resources.release(expected, settings)
    for restored in roots:
        assembled = restored.parent / 'assembled' / restored.name
        for path in (restored, assembled):
            if path.is_dir():
                shutil.rmtree(path)
        for suffix in ('.recipe.yaml', '.inputs.yaml'):
            assembled.with_name(assembled.name + suffix).unlink(missing_ok=True)
    if expected.is_dir():
        shutil.rmtree(expected)
    task.forget_experiment(name, expected)


def _remove_group(task, plan, role, attempts, settings):
    with group_lock(Path(plan['file']).parent, role):
        _cancel(attempts, settings)
        _remove_resources(task, plan, role, settings)
        remove_records(task.directory, attempts, settings)


def remove(directory, root_id, roles, settings, entrypoints):
    from wcs_task import Task
    from workflows.judge.parallel import write_report

    folder = directory / 'output/evaluations' / str(root_id)
    with client(settings) as connection:
        root = connection.read_flow_run(root_id)
        if (root.parameters.get('directory') != str(directory)
                or root.parameters.get('settings_cwd') != str(settings.cwd)
                or root.parameters.get('entrypoint') not in entrypoints):
            raise ValueError('This evaluation does not belong to the Task')
    plan = document(folder / 'plan.json')
    if plan.get('run_id') != str(root_id) or not set(roles) <= {g['role'] for g in plan['groups']}:
        raise ValueError('Select groups from this evaluation')
    if not root.state.is_final() and not plan.get('group_removal'):
        raise ValueError('This evaluation started before group removal was available. Stop it before removing groups.')
    task = Task.open(directory)
    errors = {}
    with locked(folder, '.delete.lock'):
        with locked(folder):
            removed = removals(folder)
            for role in roles:
                removed.setdefault(role, 'deleting')
            operations._evidence(folder / 'removed-groups.json', removed)
            # Exclude selected results before any worker can delete their evidence.
            report = document(folder / 'result.json')
            if report:
                write_report(plan, [row for row in report['groups'] if row['role'] not in removed])
        pending = {role: [] for role in roles if removed[role] != 'deleted'}
        if not pending:
            return {'deleted': roles, 'errors': []}
        with client(settings) as connection:
            for run in branches(connection, [root_id]):
                params = run.parameters.get('parameters', {})
                role = params.get('role')
                if role in pending and params.get('plan', {}).get('run_id') == str(root_id):
                    pending[role].append(run)
        with ThreadPoolExecutor(max_workers=len(pending)) as pool:
            futures = {pool.submit(_remove_group, task, plan, role, attempts, settings): role
                       for role, attempts in pending.items()}
            for future in as_completed(futures):
                role = futures[future]
                try:
                    future.result()
                    with locked(folder):
                        updated = {**removed, role: 'deleted'}
                        operations._evidence(folder / 'removed-groups.json', updated)
                        removed = updated
                except Exception as exc:
                    errors[role] = str(exc)
    return {'deleted': [role for role in roles if removed[role] == 'deleted'],
            'errors': [{'role': role, 'message': errors[role]} for role in roles if role in errors]}
