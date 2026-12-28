"""Dashboard access to the existing Task evaluation workflows and reports."""

from collections import defaultdict
from functools import lru_cache
import json
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException
from prefect.exceptions import ObjectNotFound
from prefect.utilities.importtools import load_script_as_module
from pydantic import BaseModel, Field
from wcs_cli import load_settings
from wcs_cli.output import UsageError
from wcs_exp import workflow
from wcs_exp.models import available
from wcs_exp.prefect_config import client

from . import queries, task_views
from .commands import prepare


ENTRYPOINTS = {
    'infer': 'workflows/tasks/multi-judge.py:run',
    'golden': 'workflows/tasks/multi-judge.py:reference',
}
ACTIVE = {'SCHEDULED', 'PENDING', 'RUNNING', 'CANCELLING', 'PAUSED'}
FAILED = {'FAILED', 'CRASHED', 'CANCELLED'}


class Publication(BaseModel):
    package: str
    identity: str


class Submission(BaseModel):
    directory: str
    runner_image: str
    runner_image_id: str
    publications: list[Publication] = Field(min_length=1)
    image: str | None = None
    model: str | None = None


class SettingsChange(BaseModel):
    directory: str
    limit: Annotated[int, Field(ge=1)]


class GroupRemoval(BaseModel):
    directory: str
    roles: list[str] = Field(min_length=1)


@lru_cache(maxsize=8)
def load_workflow_module(source, modified):
    return load_script_as_module(str(source))


def report_document(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def group_attempts(connection, roots):
    """Batch-fetch the direct pipeline children and their latest group attempts."""
    parents = list(roots)
    parents.extend(run.id for run in workflow.child_runs(connection, roots, include_retries=False))
    attempts = defaultdict(dict)
    branches = sorted(workflow.child_runs(connection, parents), key=lambda run: (run.created, run.id))
    for branch in branches:
        parameters = branch.parameters.get('parameters', {})
        root = parameters.get('plan', {}).get('run_id')
        role = parameters.get('role')
        if root and role and branch.state_type:
            attempts[root][role] = branch
    return attempts


def group_evidence(directory, attempt, outcome):
    if directory is None:
        return {}
    if outcome.get('result'):
        path = Path(outcome['result'])
        if path.is_relative_to(directory / 'workspace/evaluations'):
            return report_document(path)
    records = [record for path in (directory / 'workspace/evaluations').glob('*/result.json')
               if (record := report_document(path)).get('flow_run_id') == str(attempt)]
    return max(records, key=lambda row: row['run_directory'], default={})


def execution_progress(evidence):
    if not evidence:
        return None, None, False
    root = Path(evidence['run_directory'])
    output = root / 'output'
    summary = report_document(output / 'summary.json')
    executions = summary.get('executions', [])
    progress = {'completed': len(executions), 'total': summary['execution_count']} if summary else None
    score = evidence.get('score')
    if score is not None:
        return progress, score['task_score'], False
    if not executions:
        return progress, None, False
    finished = frozenset(row['efg_node'] for row in executions)
    return progress, interim_score(root, finished), True


@lru_cache(maxsize=128)
def interim_score(root, finished):
    from AutoTestSuiteV2.shared.lib_evaluation import evaluate_run

    checklist = report_document(root / 'package/checklist.json')
    if not checklist.get('nodes'):
        return None
    # The finished node IDs invalidate the cache as new evidence is written.
    return evaluate_run(checklist, root / 'output')['task_score']


@lru_cache(maxsize=512)
def legacy_task_score(path, _modified):
    from workflows.judge.parallel import totals

    return totals(report_document(path)['groups'])['task_score']


def report_task_score(report, path):
    score = report.get('score')
    if score is None:
        return None
    if report.get('score_scope') == 'all_nodes':
        return score['task_score']
    try:
        return legacy_task_score(path, path.stat().st_mtime_ns)
    except FileNotFoundError:
        return None


def group_details(directory, root_id, settings):
    folder = directory / 'output/evaluations' / str(root_id)
    with client(settings) as connection:
        root = connection.read_flow_run(root_id)
        if (root.parameters.get('directory') != str(directory)
                or root.parameters.get('settings_cwd') != str(settings.cwd)
                or root.parameters.get('entrypoint') not in {str(settings.cwd / item) for item in ENTRYPOINTS.values()}):
            raise ValueError('This evaluation does not belong to the Task')
        attempts = group_attempts(connection, [root_id]).get(str(root_id), {})
    plan = report_document(folder / 'plan.json')
    removed = report_document(folder / 'removed-groups.json')
    report = {group['role']: group for group in report_document(folder / 'result.json').get('groups', [])}
    associations = task_views.presentation(settings.cwd, str(directory))['experiments']
    rows = []
    for group in plan.get('groups', []):
        role = group['role']
        if removed.get(role) == 'deleted':
            continue
        attempt = attempts.get(role)
        outcome = report.get(role, {})
        associated = associations.get(f'{root_id}/{role}')
        evidence = group_evidence(Path(associated) if associated else None, attempt.id if attempt else None, outcome)
        progress, score, provisional = execution_progress(evidence)
        state = attempt.state_type.value if attempt else outcome.get('state', 'pending').upper()
        rows.append({'role': role, 'publication': group.get('experiment'),
                     'state': state, 'removing': removed.get(role) == 'deleting',
                     'progress': progress, 'score': score, 'provisional': provisional})
    return {'groups': rows, 'can_delete': bool(plan and (root.state.is_final() or plan.get('group_removal')))}


def snapshot(directory, settings):
    targets = {str(settings.cwd / source): target for target, source in ENTRYPOINTS.items()}
    runs = workflow.list_runs(settings, directory=str(directory), limit=None)['runs']
    rows = []
    pending = []
    for run in runs:
        if (target := targets.get(run['entrypoint'])) is None:
            continue
        identity = run['run_id']
        folder = directory / 'output/evaluations' / identity
        plan = report_document(folder / 'plan.json')
        report_path = folder / 'result.json'
        report = report_document(report_path)
        parameters = run['parameters']
        generation = Path(plan.get('generation_task') or parameters.get('generation_task') or '')
        runner = plan.get('runner') or {}
        image = plan.get('image') or {}
        score = report_task_score(report, report_path)
        removed = report_document(folder / 'removed-groups.json')
        roles = [group['role'] for group in plan.get('groups', []) if removed.get(group['role']) != 'deleted']
        if roles and score is None and not (report and run['state_type'] == 'COMPLETED'):
            pending.append(UUID(identity))
        rows.append({
            'id': identity, 'target': target, 'created': run['created'],
            'native_state': run['state_type'], 'generation': generation.name,
            'website': plan.get('website') or parameters.get('website'),
            'runner_image': runner.get('value') or parameters.get('runner_image'),
            'image': image.get('value') or parameters.get('image'),
            'image_label': image.get('label'), 'source_model': image.get('model'), 'harness': image.get('harness'),
            'model': (parameters.get('options') or {}).get('execution', {}).get('model'),
            'score': score, 'report': str(folder / 'result.json') if report else None,
            'roles': roles,
            'group_count': len(roles) if plan else len(parameters.get('publications') or []),
            'states': {group['role']: group['state'].upper() for group in report.get('groups', [])},
        })
    latest = {}
    if pending:
        with client(settings) as connection:
            latest = group_attempts(connection, pending)
    for row in rows:
        roles = row.pop('roles')
        states = {**row.pop('states'), **{role: branch.state_type.value
                  for role, branch in latest.get(row['id'], {}).items()}}
        row['groups'] = {
            'total': row.pop('group_count'),
            'completed': sum(states.get(role) == 'COMPLETED' for role in roles),
            'failed': sum(states.get(role) in FAILED for role in roles),
        }
        row['state'] = ('COMPLETED' if row['score'] is not None else 'RUNNING'
                        if any(states.get(role) in ACTIVE for role in roles) and row['native_state'] in FAILED
                        else 'SCHEDULED' if roles and not states and row['native_state'] == 'RUNNING'
                        else row['native_state'])
    return rows


def router(cwd, operations):
    api = APIRouter(prefix='/api/tasks/judging')

    def context(directory):
        try:
            task = task_views.presentation(cwd, directory)
        except (UsageError, ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc
        if task['kind'] != 'judge':
            raise HTTPException(400, {'message_key': 'judging.wrongTask'})
        return Path(task['directory'])

    def sources(name='inputs'):
        source = cwd / f'workflows/judge/{name}.py'
        if not source.is_file():
            raise HTTPException(404, {'message_key': 'judging.unavailable'})
        return load_workflow_module(source, source.stat().st_mtime_ns)

    @api.get('')
    def runs(directory: str):
        target = context(directory)
        module = sources('capacity')

        def observe():
            settings = load_settings(cwd)
            return {'task': target.name, 'runs': snapshot(target, settings), **module.capacity(target, settings)}

        return queries.read(observe, 'task.judging.runs')

    @api.put('/capacity')
    def capacity(body: SettingsChange):
        target = context(body.directory)
        return sources('capacity').capacity(target, load_settings(cwd), limit=body.limit)

    @api.get('/options')
    def options(directory: str):
        context(directory)
        module = sources()

        def observe():
            settings = load_settings(cwd)
            return {'runners': module.runner_choices(settings), 'images': module.image_choices(settings),
                    'models': available(settings)}

        return queries.read(observe, 'task.judging.options')

    @api.get('/publications')
    def publications(directory: str, runner_image: str, runner_image_id: str):
        context(directory)
        module = sources()

        def observe():
            _, rows = module.runner_bundle(load_settings(cwd), runner_image, runner_image_id)
            return module.publication_choices(rows)

        return queries.read(observe, 'task.judging.publications')

    @api.get('/{run_id}/groups')
    def groups(run_id: UUID, directory: str):
        target = context(directory)
        return queries.read(lambda: group_details(target, run_id, load_settings(cwd)), 'task.judging.groups')

    @api.delete('/{run_id}/groups')
    def remove_groups(run_id: UUID, body: GroupRemoval):
        target = context(body.directory)
        sources()  # Load the workspace workflow modules through the same entry point as submission inputs.
        from workflows.judge.group_management import remove

        try:
            return remove(target, run_id, list(dict.fromkeys(body.roles)), load_settings(cwd),
                          {str(cwd / item) for item in ENTRYPOINTS.values()})
        except ObjectNotFound as exc:
            raise HTTPException(404, 'Evaluation not found') from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post('', status_code=202)
    def start(body: Submission):
        directory = context(body.directory)
        entrypoint = ENTRYPOINTS['infer' if body.image is not None else 'golden']
        try:
            invocation = prepare('wcs-task', ['workflow', 'run', entrypoint, str(directory), '-d'], cwd)
        except UsageError as exc:
            raise HTTPException(400, str(exc)) from exc
        invocation.args.parameters = {'runner_image': body.runner_image, 'runner_image_id': body.runner_image_id,
                                      'publications': [item.model_dump() for item in body.publications]}
        if body.image is not None:
            invocation.args.parameters['image'] = body.image
        if body.model is not None:
            invocation.args.parameters['options'] = {'execution': {'model': body.model}}
        return operations.start(invocation)

    return api
