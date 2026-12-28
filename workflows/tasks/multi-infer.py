"""Schedule an inference batch on the Task's live Prefect work queue."""

import asyncio
from datetime import datetime, timezone
from pathlib import Path
import re
import sys
from typing import Annotated, Literal
from uuid import UUID

from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from prefect.utilities.asyncutils import run_sync_in_worker_thread
from pydantic import Field
from wcs_cli import current_settings
from wcs_exp import operations, workflow, workflow_processes
from wcs_exp.prefect_config import client, read_for_coordinator
from wcs_exp.workflow_metadata import display, parameter
from wcs_exp.workflow_runtime import runtime
from wcs_recipe.assembly import Assembly, assemble_experiment, export_assembly, parse_experiment
from wcs_recipe.yaml_io import dump_yaml
from wcs_resource_manager.allocation import read_batch
from wcs_resource_manager.compose_render import render_compose
from wcs_resource_manager.workspace import Workspace

root = str(Path(__file__).resolve().parents[2])
if root not in sys.path:
    sys.path.insert(0, root)

from workflows.infer import batches, execution
from workflows.pipelines import infer


def cancel_branch(_flow, flow_run, _state):
    directory = flow_run.parameters['directory']
    context = batches.task_context(directory)
    batch = flow_run.parameters['batch']
    run_id = runtime.get().root_flow_run_id
    attempt = batches.read(batches.attempt_path(context, batch, run_id))
    target = attempt.get('directory')
    if not target:
        return
    submitted = flow_run.model_copy(update={'parameters': {'directory': target}})
    execution.cancel_run(_flow, submitted, _state)


def component(value):
    return re.sub(r'[^a-zA-Z0-9.-]+', '-', value).strip('.-')


def previous_attempt(context, batch, trial, prior, settings):
    if prior:
        with client(settings) as connection:
            while prior:
                run = connection.read_flow_run(UUID(str(prior)))
                params = run.parameters.get('parameters', {})
                if (run.parameters.get('entrypoint') != str(settings.cwd / batches.BRANCH)
                        or run.parameters.get('directory') != str(context.directory)
                        or (params.get('batch'), params.get('trial')) != (batch, trial)
                        or not run.state or not run.state.is_final()):
                    raise ValueError('Select a finished attempt of this inference trial')
                value = batches.read(batches.attempt_path(context, batch, prior))
                if value:
                    return prior, value
                # A queued attempt can be cancelled before it writes a local record.
                prior = params.get('prior')
    return None, {}


def restart_assembly(source, destination, target):
    projects, _, snapshot = read_batch(source, target)
    sandbox = projects['sandbox']
    mounts = sandbox['services']['agent'].setdefault('volumes', [])
    if any(mount.get('target') == '/checkpoints' for mount in mounts):
        return source
    # Historical inference snapshots predate the independent checkpoint volume.
    mounts.append({'type': 'volume', 'source': 'checkpoints', 'target': '/checkpoints'})
    sandbox.setdefault('volumes', {})['checkpoints'] = {}
    export_assembly(
        Assembly(source / 'experiment.yaml', projects, {}, [], experiment_bytes=snapshot,
                 dependencies=batches.read(source / 'dependencies.json')),
        destination,
    )
    return destination


@display(title_key='inference.stage.prepare', icon='science')
@task(name='prepare-inference-environment', retries=0, cache_policy=NO_CACHE, persist_result=False)
def prepare_trial(directory, batch, trial, prior, restart=False):
    context = batches.task_context(directory)
    settings = current_settings()
    batch_dir = batches.folder(context, batch)
    plan = batches.read(batch_dir / 'plan.json')
    selection = plan['trials'][trial]
    run_id = runtime.get().root_flow_run_id
    prior, previous = previous_attempt(context, batch, trial, prior, settings)
    old = Path(previous['directory']) if previous.get('directory') else None
    cleanup = previous.get('cleanup_directory')
    assembled = Path(previous['assembled']) if previous.get('assembled') else batch_dir / 'assembled' / str(prior)
    if not (assembled / 'experiment.yaml').is_file():
        assembled = None
    target = old
    if restart:
        target = None
        if old and (old / 'experiment.yaml').is_file():
            cleanup = str(old)
            if assembled is None:
                with Workspace(old, settings, readonly=True) as workspace:
                    source = workspace.batch.get('source')
                if not source or not (Path(source) / 'experiment.yaml').is_file():
                    raise RuntimeError(f'The original inference configuration is unavailable for {old}')
                assembled = Path(source)
    if target is None:
        timestamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
        suffix = UUID(run_id).hex[:12]
        name = (
            f"infer_{component(selection['model'])}_{selection['harness']}_"
            f"r{selection['repetition']}-{suffix}_{timestamp}"
        )
        target = settings.cwd / 'workspace' / plan['site'] / name
    attempt = batches.attempt_path(context, batch, run_id)
    evidence = {'directory': str(target)}
    if assembled:
        evidence['assembled'] = str(assembled)
    if cleanup:
        evidence['cleanup_directory'] = cleanup
    batches.write(attempt, evidence)
    if execution.record_path(target).is_file():
        return str(target)
    if not (target / 'experiment.yaml').is_file():
        destination = batch_dir / 'assembled' / run_id
        if assembled is None:
            assembly = assemble_experiment(settings.cwd / plan['recipe'])
            definition = parse_experiment(assembly.experiment_bytes, assembly.experiment)
            definition['models'] = [selection['model']]
            definition['metadata']['harness'] = selection['harness']
            definition['metadata']['note'] = f"{trial} / {run_id}"
            assembly.experiment_bytes = dump_yaml(definition).encode()
            agent = assembly.projects['sandbox']['services']['agent']
            agent['image'] = batches.HARNESS_IMAGES[selection['harness']] or agent['image']
            export_assembly(assembly, destination)
            assembled = destination
        elif cleanup:
            assembled = restart_assembly(assembled, destination, target)
        evidence['assembled'] = str(assembled)
        batches.write(attempt, evidence)
        render_compose(assembled, target, settings)
    if cleanup:
        operations.destroy(cleanup, settings)
        evidence.pop('cleanup_directory')
        batches.write(attempt, evidence)
    if str(target) not in context.describe()['experiments'].values():
        context.bind_experiment(f'inference/{batch}/{trial}/{run_id}', target, settings)
    operations.up(target, settings)
    return str(target)


@display(context='task', title_key='inference.stage.prepare', icon='science', children=(prepare_trial,))
@flow(name='prepare-inference-trial', retries=0, persist_result=False)
def prepare(directory: str, batch: str, trial: str, prior: str | None, restart: bool = False):
    return prepare_trial(directory, batch, trial, prior, restart)


@display(title_key='inference.stage.release', icon='power_settings_new')
@task(name='release-saved-inference', retries=0, cache_policy=NO_CACHE, persist_result=False)
def release_trial(directory, batch, prior):
    context = batches.task_context(directory)
    run_id = runtime.get().root_flow_run_id
    attempt = batches.read(batches.attempt_path(context, batch, prior))
    target = attempt['directory']
    batches.write(batches.attempt_path(context, batch, run_id), attempt)
    record = batches.read(execution.record_path(target))
    return execution.finish_release(target, record)


@display(context='task', title_key='inference.stage.release', icon='power_settings_new', children=(release_trial,))
@flow(name='release-saved-inference', retries=0, persist_result=False)
def release(directory: str, batch: str, prior: str):
    return release_trial(directory, batch, prior)


@display(title_key='inference.operation.commit', icon='inventory_2')
@task(name='commit-failed-inference', retries=0, cache_policy=NO_CACHE, persist_result=False)
def commit_trial(directory, batch, trial, prior):
    context = batches.task_context(directory)
    _, attempt = previous_attempt(context, batch, trial, prior, current_settings())
    if not attempt.get('directory'):
        raise ValueError('Select an inference with its original environment')
    run_id = runtime.get().root_flow_run_id
    batches.write(batches.attempt_path(context, batch, run_id), attempt)
    return execution.manual_commit(attempt['directory'])


@display(context='task', title_key='inference.operation.commit', icon='inventory_2', children=(commit_trial,))
@flow(name='manually-commit-inference', retries=0, persist_result=False)
def commit(directory: str, batch: str, trial: str, prior: str):
    return commit_trial(directory, batch, trial, prior)


@display(context='task', title_key='inference.detail', icon='science',
         children=(prepare, infer.run, release, commit))
@flow(name='task-inference-trial', retries=0, persist_result=False, on_cancellation=[cancel_branch])
async def branch(directory: str, batch: str, trial: str, prior: str | None = None,
                 operation: Literal['infer', 'restart', 'release', 'commit'] = 'infer'):
    if operation == 'commit':
        return await run_sync_in_worker_thread(commit, directory, batch, trial, prior)
    if operation == 'release':
        result = await run_sync_in_worker_thread(release, directory, batch, prior)
        if result.get('state') != 'completed':
            raise RuntimeError('The inference attempt failed before releasing its environment')
        return result
    context = batches.task_context(directory)
    plan = batches.read(batches.folder(context, batch) / 'plan.json')
    target = await run_sync_in_worker_thread(prepare, directory, batch, trial, prior, operation == 'restart')
    return await infer.run(
        target, models=infer.Models(model=plan['trials'][trial]['model']),
        task=infer.Task(include_endpoints=plan.get('include_endpoints', True),
                        include_database_contracts=plan.get('include_database_contracts', True)),
        inference=infer.Execution(timeout_seconds=plan['timeout_seconds'],
                                  max_retries=plan.get('max_retries', execution.DEFAULT_MAX_RETRIES),
                                  include_live_reference=plan.get('include_live_reference', True)),
    )


@task(name='inference-trial-slot', retries=0, persist_result=False)
def trial_slot():
    """Native parent link for a queued trial."""


def finished(context, settings, identity):
    folder = batches.folder(context, identity)

    def read(connection):
        with context._lock(batches.ACTIONS_LOCK):
            plan = batches.read(folder / 'plan.json')
            roles = [role for role, trial in plan['trials'].items() if 'deletion' not in trial]
            runs = sorted(batches.attempts(connection, context, settings, identity),
                          key=lambda run: (run.created, run.id))
            latest = {batches.trial_parameters(run)['trial']: run for run in runs}
            if any(role not in latest or not latest[role].state or not latest[role].state.is_final()
                   for role in roles):
                return None
            result = {role: {'run_id': str(latest[role].id),
                             'state': 'FAILED' if batches.trial_parameters(latest[role]).get('operation') == 'commit'
                             else latest[role].state_type.value}
                      for role in roles}
            batches.write(folder / 'result.json', result)
            return result

    return read_for_coordinator(settings, read)


@display(context='task', title_key='inference.title', icon='play_circle',
         children=(branch,), parallel=(branch,))
@flow(name='task-parallel-inference', retries=0, persist_result=False)
async def run(
    directory: str,
    recipe: Annotated[str, parameter(widget='recipe', recipe_purpose='infer', label_key='task_workflows.recipe')],
    combinations: list[batches.Combination],
    timeout_seconds: Annotated[int, Field(ge=1, le=86400), parameter(label_key='fields.inference_timeout_seconds')] = 21600,
    name: str = '',
    max_retries: execution.InferenceRetries = execution.DEFAULT_MAX_RETRIES,
    include_endpoints: Annotated[bool, parameter(label_key='inference.includeEndpoints')] = True,
    include_database_contracts: Annotated[bool, parameter(label_key='inference.includeDatabaseContracts')] = True,
    include_live_reference: Annotated[bool, parameter(label_key='inference.includeLiveReference')] = True,
):
    context = batches.task_context(directory)
    settings = current_settings()
    identity = runtime.get().root_flow_run_id
    plan = batches.create_plan(
        context, settings, identity, recipe, combinations, timeout_seconds, name,
        max_retries=max_retries, include_endpoints=include_endpoints,
        include_database_contracts=include_database_contracts, include_live_reference=include_live_reference,
    )
    await asyncio.to_thread(batches.queue, context, settings, ensure=True)
    batches.write(batches.folder(context, identity) / 'plan.json', plan)
    cancel = workflow_processes.marker(directory, identity)
    for trial in plan['trials']:
        if cancel.exists():
            return
        slot = await trial_slot.create_run()
        attempt = await asyncio.to_thread(batches.submit_trial, context, settings, identity, trial, slot=slot.id)
        if cancel.exists():
            await asyncio.to_thread(workflow.cancel, attempt['run_id'], settings)
            return
    while (result := await asyncio.to_thread(finished, context, settings, identity)) is None:
        await asyncio.sleep(3)
    if any(row['state'] != 'COMPLETED' for row in result.values()):
        raise RuntimeError('Some inference trials require attention')
    return result
