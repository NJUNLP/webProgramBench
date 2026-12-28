"""Batch plans plus native Prefect queue and attempt records."""

from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import time
from typing import Annotated, Literal
from uuid import UUID, uuid4

from prefect.client.schemas.filters import FlowRunFilter
from prefect.exceptions import ObjectAlreadyExists, ObjectNotFound
from pydantic import BaseModel, Field, StringConstraints
from wcs_exp import operations, workflow
from wcs_exp.models import available
from wcs_exp.prefect_config import client
from wcs_recipe.assembly import load_experiment

root = str(Path(__file__).resolve().parents[2])
if root not in sys.path:
    sys.path.insert(0, root)
from workflows.infer.execution import DEFAULT_MAX_RETRIES
from workflows.infer.removal import remove_trial


ENTRYPOINT = 'workflows/tasks/multi-infer.py:run'
BRANCH = 'workflows/tasks/multi-infer.py:branch'
DEFAULT_LIMIT = 50
ACTIONS_LOCK = '.inference-actions.lock'
HARNESS_IMAGES = {
    'mini-swe-agent': None,  # Use the default image from the experiment.
    'opencode': 'hivekit-agent-opencode:0.1.0-integration.0',
    'pi': 'hivekit-agent-pi:0.1.0-integration.0',
}
Harness = Literal['mini-swe-agent', 'opencode', 'pi']


class ModelRuns(BaseModel):
    model: str
    repetitions: Annotated[int, Field(ge=1)] = 1


class Combination(ModelRuns):
    harness: Harness = 'mini-swe-agent'


class Preset(BaseModel):
    id: UUID | None = None
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    models: Annotated[list[ModelRuns], Field(min_length=1)]


class Target(BaseModel):
    batch: UUID
    trial: str
    attempt: UUID | None = None


def task_context(directory):
    from wcs_task import Task

    task = Task.open(directory)
    if task.describe()['kind'] != 'inference':
        raise ValueError('Create a parallel inference Task to use this workflow')
    return task


def queue_name(task):
    identity = sha256(str(task.directory).encode()).hexdigest()
    return 'wcs-infer-' + identity


def queue(task, settings, *, ensure=False, limit=None):
    name = queue_name(task)
    pool = settings.require('WCS_PREFECT_WORK_POOL')
    with client(settings) as connection:
        try:
            value = connection.read_work_queue_by_name(name, work_pool_name=pool)
        except ObjectNotFound:
            if not ensure and limit is None:
                return None
            try:
                return connection.create_work_queue(
                    name, description=f'Parallel inference · {task.directory.name}',
                    work_pool_name=pool, concurrency_limit=DEFAULT_LIMIT if limit is None else limit,
                )
            except ObjectAlreadyExists:
                value = connection.read_work_queue_by_name(name, work_pool_name=pool)
        if limit is not None and limit != value.concurrency_limit:
            connection.update_work_queue(value.id, concurrency_limit=limit)
            return connection.read_work_queue(value.id)
        return value


def capacity(task, settings, *, limit=None):
    work_queue = queue(task, settings, limit=limit)
    return {
        'limit': DEFAULT_LIMIT if work_queue is None or work_queue.concurrency_limit is None
        else work_queue.concurrency_limit,
    }


def folder(task, batch):
    return task.directory / 'output/inferences' / str(UUID(str(batch)))


def read(path):
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    operations._evidence(path, value)


def presets(task):
    return [{'id': identity, **preset} for identity, preset in
            read(task.directory / 'inference-presets.json').items()]


def save_preset(task, document):
    preset = Preset.model_validate(document)
    path = task.directory / 'inference-presets.json'
    with task._lock('.inference-presets.lock'):
        saved = read(path)
        if preset.id is None:
            preset.id = uuid4()
        elif str(preset.id) not in saved:
            raise ValueError('This preset has been deleted')
        value = preset.model_dump(mode='json', exclude={'id'})
        saved[str(preset.id)] = value
        write(path, saved)
    return {'id': str(preset.id), **value}


def delete_preset(task, preset_id):
    path = task.directory / 'inference-presets.json'
    with task._lock('.inference-presets.lock'):
        saved = read(path)
        if saved.pop(str(preset_id), None) is not None:
            write(path, saved)


def create_plan(task, settings, batch, recipe, combinations, timeout_seconds, name, *,
                max_retries=DEFAULT_MAX_RETRIES, include_endpoints=True, include_database_contracts=True,
                include_live_reference=True):
    source = (settings.cwd / recipe).resolve()
    if not source.is_relative_to(settings.cwd / 'experiments'):
        raise ValueError('Select an inference definition from experiments/')
    definition = load_experiment(source)
    metadata = definition.get('metadata', {})
    website = metadata.get('website')
    if metadata.get('purpose') != 'infer' or not website:
        raise ValueError('Select an inference definition with a website')
    if not combinations:
        raise ValueError('Select at least one model and Harness')
    models = {item['value'] for item in available(settings)}
    missing = {item.model for item in combinations} - models
    if missing:
        raise ValueError('Unknown inference models: ' + ', '.join(sorted(missing)))
    trials = [
        {'model': item.model, 'harness': item.harness, 'repetition': repetition}
        for item in combinations
        for repetition in range(1, item.repetitions + 1)
    ]
    return {
        'id': str(batch), 'task': task.directory.name, 'directory': str(task.directory),
        'site': website, 'site_title': metadata.get('title', website),
        'recipe': str(source.relative_to(settings.cwd)),
        'title': name.strip(), 'created': datetime.now(timezone.utc).isoformat(),
        'timeout_seconds': timeout_seconds,
        'max_retries': max_retries,
        'include_endpoints': include_endpoints,
        'include_database_contracts': include_database_contracts,
        'include_live_reference': include_live_reference,
        'trial_removal': True,
        'trials': {f'trial-{index}': row for index, row in enumerate(trials, 1)},
    }


def attempt_path(task, batch, attempt):
    return folder(task, batch) / 'attempts' / (str(attempt) + '.json')


def _batch_tag(batch):
    return 'wcs:infer-batch:' + str(batch)


def attempts(connection, task, settings, batch=None):
    filters = FlowRunFilter(
        work_queue_name={'any_': [queue_name(task)]},
        tags={'all_': [_batch_tag(batch)]} if batch else None,
    )
    source = str(settings.cwd / BRANCH)
    for run in workflow._pages(connection.read_flow_runs, flow_run_filter=filters):
        if run.parameters.get('entrypoint') == source and run.parameters.get('directory') == str(task.directory):
            yield run


def trial_parameters(run):
    return run.parameters['parameters']


def submit_trial(task, settings, batch, trial, *, slot=None, prior=None, operation='infer'):
    # A finished attempt can have only one successor, even when two clients
    # select different actions before either has seen the new queue entry.
    key = f'wcs:infer:{batch}:{trial}' if prior is None else f'wcs:infer:next:{prior}'
    return workflow.submit(
        BRANCH, str(task.directory),
        {'batch': str(batch), 'trial': trial, 'prior': str(prior) if prior else None, 'operation': operation},
        settings, parent_task_run_id=slot, name=trial, idempotency_key=key,
        tags=[_batch_tag(batch)], work_queue_name=queue_name(task),
    )


def _attempt_detail(task, batch, run):
    recorded = read(attempt_path(task, batch, run.id))
    path = recorded.get('directory')
    result = read(Path(path) / 'artifacts/inference/result.json') if path else {}
    state = run.state_type.value if run.state_type else 'SCHEDULED'
    phase = result.get('state')
    stage = {'executed': 2, 'collected': 3, 'completed': 3}.get(phase, 1 if result else 0)
    manual = bool(result.get('manual_commit') and result.get('commit'))
    restartable = state in {'FAILED', 'CRASHED', 'COMPLETED', 'CANCELLED'}
    if restartable and (phase == 'collected' or (manual and phase != 'completed')):
        status = 'cleanup'
        stage = 3
    else:
        status = {
            'SCHEDULED': 'queued', 'PENDING': 'running', 'RUNNING': 'running',
            'COMPLETED': 'completed', 'CANCELLED': 'cancelled', 'CANCELLING': 'cancelling',
        }.get(state, 'failed')
    retryable = state in {'FAILED', 'CRASHED', 'CANCELLED'} and status in {'failed', 'cancelled'} and (
        (not result and status == 'failed') or
        (status == 'failed' and result.get('native_status') == 'completed') or (
            phase != 'timed_out'
            and result.get('reason') != 'no-usable-checkpoint'
            and result.get('deadline', 0) - time() >= 1
        )
    )
    return {
        'id': str(run.id), 'directory': path, 'state': status, 'stage': stage,
        'retryable': retryable, 'restartable': restartable,
        'committable': bool(restartable and path and not result.get('commit')),
        'manually_committed': manual,
        'started': run.start_time.isoformat() if run.start_time else None,
        'ended': run.end_time.isoformat() if run.end_time else None,
        'error': run.state.message if run.state and state != 'COMPLETED' and status in {'failed', 'cleanup'} else None,
        'image': result.get('commit', {}).get('image_id'), 'trajectory': result.get('trajectory'),
    }


def plans(task):
    return sorted(
        (read(path) for path in (task.directory / 'output/inferences').glob('*/plan.json')),
        key=lambda item: item['created'], reverse=True,
    )


def coordinator_status(connection, documents):
    identities = [UUID(plan['id']) for plan in documents]
    if not identities:
        return {}
    return {
        str(run.id): run.state for run in workflow._pages(
            connection.read_flow_runs, flow_run_filter=FlowRunFilter(id={'any_': identities}),
        )
    }


def _unsubmitted(state):
    if state and state.is_final():
        return {'state': 'cancelled' if state.is_cancelled() else 'failed',
                'retryable': not state.is_cancelled(), 'restartable': True,
                'stage': -1, 'error': state.message}
    return {'state': 'queued', 'stage': -1}


def _describe_trial(task, plan, configuration, history, root_state):
    if deletion := configuration.get('deletion'):
        return {'state': 'cancelled', 'stage': -1, 'id': deletion['attempt'], 'deletable': True}
    latest = _attempt_detail(task, plan['id'], history[-1]) if history else _unsubmitted(root_state)
    latest['deletable'] = latest['state'] == 'cancelled' and (
        plan.get('trial_removal') or root_state is None or root_state.is_final()
    )
    return latest


def snapshot(task, settings):
    documents = plans(task)
    grouped = defaultdict(list)
    with client(settings) as connection:
        root_states = coordinator_status(connection, documents)
        if documents:
            for run in attempts(connection, task, settings):
                params = trial_parameters(run)
                grouped[params['batch'], params['trial']].append(run)
    rows = []
    summaries = []
    for plan in documents:
        if not plan['trials']:
            continue
        batch = {key: value for key, value in plan.items() if key != 'trials'}
        summaries.append(batch)
        # The producer can be still enqueuing initial attempts.
        for trial, configuration in plan['trials'].items():
            history = sorted(grouped[plan['id'], trial], key=lambda run: (run.created, run.id))
            latest = _describe_trial(task, plan, configuration, history, root_states.get(plan['id']))
            rows.append({
                'trial': trial, 'batch': batch,
                **{key: value for key, value in configuration.items() if key != 'deletion'}, **latest,
                'attempt': latest.get('id'), 'id': f"{plan['id']}/{trial}",
                'attempts': [
                    {'id': str(run.id), 'state': (
                        'cancelled' if run.state.is_cancelled() else 'failed'
                        if not run.state.is_completed() else 'committed'
                        if trial_parameters(run).get('operation') == 'commit' else 'completed'
                    )} for run in history[:-1]
                ],
            })
    return {'batches': summaries, 'runs': rows, **capacity(task, settings)}


def _delete_trial(task, settings, plan, trial, history, detail):
    batch = plan['id']
    path = folder(task, batch)
    selection = plan['trials'][trial]
    if 'deletion' not in selection:
        # Keep enough evidence to retry after partial cleanup, including if Prefect
        # has already deleted the cancelled run itself.
        selection['deletion'] = {
            'attempt': detail.get('id'),
            'runs': [str(run.id) for run in history],
            'slots': sorted({str(slot) for run in history if (slot := workflow.parallel_slot(run))}),
        }
        write(path / 'plan.json', plan)
    records = [read(attempt_path(task, batch, identity)) for identity in selection['deletion']['runs']]
    remove_trial(task, settings, plan, trial, history, path, records)
    result = read(path / 'result.json')
    if trial in result:
        del result[trial]
        write(path / 'result.json', result)
    del plan['trials'][trial]
    write(path / 'plan.json', plan)
    return {'deleted': True}


def act(task, settings, action, targets):
    if action != 'delete':
        queue(task, settings, ensure=True)
    response = []
    with task._lock(ACTIONS_LOCK), client(settings) as connection:
        documents = {plan['id']: plan for plan in plans(task)}
        root_states = coordinator_status(connection, list(documents.values()))
        by_trial = defaultdict(list)
        submitted = set()
        for run in attempts(connection, task, settings):
            params = trial_parameters(run)
            by_trial[(params['batch'], params['trial'])].append(run)
        for target in targets:
            batch = str(target.batch)
            trial = target.trial
            key = (batch, trial)
            plan = read(folder(task, batch) / 'plan.json') if batch in documents else {}
            configuration = plan.get('trials', {}).get(trial)
            history = sorted(by_trial[key], key=lambda run: (run.created, run.id))
            if key in submitted or configuration is None:
                response.append({'trial': trial, 'batch': batch, 'skipped': True})
                continue
            detail = _describe_trial(task, plan, configuration, history, root_states.get(batch))
            if (str(target.attempt) if target.attempt else None) != detail.get('id'):
                response.append({'trial': trial, 'batch': batch, 'skipped': True})
                continue
            current = history[-1] if history else None
            try:
                if action == 'delete' and detail['deletable']:
                    result = _delete_trial(task, settings, plan, trial, history, detail)
                elif action == 'cancel' and current and detail['state'] in {'queued', 'running'}:
                    result = workflow.cancel(str(current.id), settings)
                elif action == 'retry' and detail.get('retryable'):
                    result = submit_trial(task, settings, batch, trial, prior=current.id if current else None)
                elif action == 'restart' and detail.get('restartable'):
                    result = submit_trial(task, settings, batch, trial, prior=current.id if current else None,
                                          operation='restart')
                elif action == 'release' and current and detail['state'] == 'cleanup':
                    result = submit_trial(task, settings, batch, trial, prior=current.id, operation='release')
                elif action == 'commit' and current and detail['committable']:
                    result = submit_trial(task, settings, batch, trial, prior=current.id, operation='commit')
                else:
                    result = {'skipped': True}
                if not result.get('skipped'):
                    submitted.add(key)
            except Exception as exc:
                result = {'error': str(exc)}
            response.append({'trial': trial, 'batch': batch, **result})
    return response
