"""Task entrypoints for parallel evaluation of a commit or the original website."""

import asyncio
from importlib import import_module
from pathlib import Path
import sys
from typing import Annotated
from uuid import UUID

from prefect import flow, get_run_logger, task
from prefect.cache_policies import NO_CACHE
from prefect.client.schemas.filters import FlowRunFilter
from wcs_cli import current_settings
from wcs_exp import workflow
from wcs_exp.models import resolve
from wcs_exp.prefect_config import read_for_coordinator
from wcs_exp.workflow_metadata import display, parameter
from wcs_exp.workflow_runtime import runtime
from wcs_recipe.yaml_io import dump_yaml

root = str(Path(__file__).resolve().parents[2])
if root not in sys.path:
    sys.path.insert(0, root)

from AutoTestSuiteV2.shared.lib_io import write_json
from workflows.judge import capacity, environment, golden, group_management, group_resources, inputs, parallel
from workflows.pipelines import judge
from workflows.pipelines.parameters import call, parameters_for

branch_runs = import_module('workflows.multi-pipeline.branch_runs')
Internal = parallel.Internal
InternalText = parallel.InternalText
RunnerImage = Annotated[str, parameter(label_key='judging.runnerImage')]
Publications = Annotated[list[dict], parameter(internal=True)]
JudgeOptions = parameters_for(judge.run, 'JudgeOptions', __name__,
                              exclude=('infer_directory', 'publication', 'image_id'))
GoldenOptions = parameters_for(golden.run, 'GoldenOptions', __name__, exclude=('publication',))


@display(title_key='multi_judge.inputs', icon='inventory_2')
@task(name='pin-multi-judge-inputs', retries=0, cache_policy=NO_CACHE, persist_result=False)
def select_task(directory, runner_image, runner_image_id, publications, image=None, model=None):
    settings = current_settings()
    cwd = settings.cwd
    runner, rows = inputs.runner_bundle(settings, runner_image, runner_image_id)
    website = runner['website']
    definition = inputs.website_definition(cwd, website)
    groups = inputs.pinned_groups(rows, publications)
    infer = None
    if image is not None:
        infer = next((item for item in inputs.image_choices(settings)
                      if item['value'] == image and item['website'] == website), None)
        if infer is None:
            raise ValueError(f'No local inference image {image} for {website}')
    recipe = parallel.judge_recipe(cwd, website, definition, golden=infer is None)
    if model is not None:
        # The rendered evaluator references the chosen model, so the existing
        # provider injection and model resolution use the same selection.
        recipe['models'] = [model.split('/', 1)[-1]]
        resolve(recipe, settings)
    run_id = runtime.get().root_flow_run_id
    output = Path(directory) / 'output/evaluations' / run_id
    output.mkdir(parents=True, exist_ok=True)
    overlay = output / 'runner.compose.yaml'
    overlay.write_text(dump_yaml({'services': {'runner': {'image': runner['image_id']}}}))
    recipe['projects']['runner'].append(str(overlay.resolve()))
    (output / 'experiment.yaml').write_text(dump_yaml(recipe))
    plan = {'file': str(output / 'plan.json'), 'run_id': run_id, 'website': website,
            'runner': runner, 'groups': groups, 'image': infer,
            'target': 'golden' if infer is None else 'infer', 'group_removal': True}
    write_json(Path(plan['file']), plan)
    return plan


@display(title_key='multi_judge.inputs', icon='inventory_2', children=(select_task,))
@flow(name='select-multi-judge-inputs', retries=0, persist_result=False)
def select(directory: str, runner_image: RunnerImage, runner_image_id: InternalText,
           publications: Publications, image: Annotated[str | None, parameter(internal=True)] = None,
           model: Annotated[str | None, parameter(internal=True)] = None):
    return select_task(directory, runner_image, runner_image_id, publications, image, model)


def cancel_branch(flow, flow_run, state):
    from wcs_task import Task
    from wcs_task.context import TaskError

    args = flow_run.parameters
    role = parallel.group_role(args['plan']['run_id'], args['role'])
    try:
        directory = Task.open(args['directory']).experiment(role)
    except TaskError as error:
        if error.code != 'experiment_unbound':
            raise
        return
    run = flow_run.model_copy(update={'parameters': {**args, 'directory': str(directory)}})
    environment.cancel_run(flow, run, state)


async def evaluate(directory, plan, role, options, evaluator):
    group = next(group for group in plan['groups'] if group['role'] == role)
    publication = {key: group[key] for key in ('package', 'identity')}
    prepared = await call(parallel.prepare, directory, plan, role)
    target = prepared['directory']
    run_directory = prepared.get('release_directory')
    dependency = prepared
    if run_directory is None:
        dependency = await call(evaluator, target, publication=publication, **options, wait_for=[prepared])
        run_directory = dependency['run_directory']
    return await call(parallel.release, target, run_directory, wait_for=[dependency])


@display(title_key='multi_judge.group', icon='fact_check',
         children=(parallel.prepare, judge.run, parallel.release), sequential=True)
@flow(name='multi-judge-group', retries=0, persist_result=False, on_cancellation=[cancel_branch])
async def infer_group(directory: str, plan: Internal, role: InternalText, options: Internal):
    image = plan['image']
    return await evaluate(directory, plan, role,
                          {**options, 'infer_directory': image['directory'], 'image_id': image['image_id']}, judge.run)


@display(title_key='multi_judge.group', icon='fact_check',
         children=(parallel.prepare, golden.run, parallel.release), sequential=True)
@flow(name='multi-golden-judge-group', retries=0, persist_result=False, on_cancellation=[cancel_branch])
async def golden_group(directory: str, plan: Internal, role: InternalText, options: Internal):
    return await evaluate(directory, plan, role, options, golden.run)


def submit_group(params, slot, key, settings):
    plan = params['plan']
    folder = Path(plan['file']).parent
    with group_management.locked(folder):
        if params['role'] in group_management.removals(folder):
            return {'removed': True}
        name = 'golden_group' if plan['target'] == 'golden' else 'infer_group'
        return workflow.submit(f'{Path(__file__).resolve()}:{name}', params['directory'],
                               {key: params[key] for key in ('plan', 'role', 'options')}, settings,
                               parent_task_run_id=slot, name=params['role'], idempotency_key=key)


def finished_attempts(settings, identities):
    def read(connection):
        runs = workflow._pages(connection.read_flow_runs,
                               flow_run_filter=FlowRunFilter(id={'any_': identities}))
        return [run for run in runs if run.state and run.state.is_final()]

    return read_for_coordinator(settings, read)


async def evaluate_groups(directory, plan, options):
    from wcs_task import Task

    parameters = [{'directory': directory, 'plan': plan, 'role': group['role'], 'options': options}
                  for group in plan['groups']]
    launched = await asyncio.gather(*(branch_runs.launch(params, wait_for=plan, submitter=submit_group)
                                      for params in parameters), return_exceptions=True)
    for attempt in launched:
        if isinstance(attempt, BaseException):
            raise attempt
    if any(attempt is None for attempt in launched):
        raise asyncio.CancelledError
    pending = {UUID(attempt['run_id']): params for attempt, params in zip(launched, parameters, strict=True)
               if not attempt.get('removed')}
    folder = Path(plan['file']).parent
    completed = {}
    settings = current_settings()
    logger = get_run_logger()
    while pending:
        removed = group_management.removals(folder)
        pending = {identity: params for identity, params in pending.items() if removed.get(params['role']) != 'deleted'}
        if not pending:
            break
        for run in await asyncio.to_thread(finished_attempts, settings, list(pending)):
            params = pending[run.id]
            if params['role'] in removed:
                del pending[run.id]
                continue
            if run.state.is_completed():
                completed[params['role']] = await asyncio.to_thread(branch_runs.outcome, run)
            else:
                try:
                    if not await asyncio.to_thread(group_management.clean_attempt, folder, params['role'], run):
                        del pending[run.id]
                        continue
                except Exception:
                    logger.exception('Could not clean up evaluation %s (attempt %s). Will retry cleanup.',
                                     params['role'], run.id)
                    continue
                logger.warning('Evaluation %s ended in %s. Reinitializing and retrying this group (attempt %s).',
                               params['role'], run.state.name, run.id)
                attempt = await asyncio.to_thread(branch_runs.submit_attempt, params, run.parent_task_run_id,
                                                  f'wcs:retry:{run.id}', settings, submit_group)
                if attempt is None:
                    raise asyncio.CancelledError
                if not attempt.get('removed'):
                    pending[UUID(attempt['run_id'])] = params
            del pending[run.id]
        if pending:
            await asyncio.sleep(2)

    associations = Task.open(directory).describe()['experiments']
    rows = []
    removed = group_management.removals(folder)
    for group in plan['groups']:
        if group['role'] in removed:
            continue
        row = completed[group['role']]
        row.update(group)
        target = associations.get(parallel.group_role(plan['run_id'], group['role']))
        if target:
            row.setdefault('directory', target)
        rows.append(row)
    return await call(parallel.report, directory, plan, rows)


async def stop_evaluation_groups(settings, run_id):
    from wcs_exp import workflow_processes

    identity = UUID(run_id)
    root = await asyncio.to_thread(read_for_coordinator, settings, lambda connection: connection.read_flow_run(identity))
    workflow_processes.mark(root)
    await asyncio.to_thread(workflow.cancel_linked_runs, root, settings)

    def groups_active(connection):
        return any(not branch.state.is_final()
                   for branch in group_management.branches(connection, [identity])
                   if branch.parameters.get('parameters', {}).get('plan', {}).get('run_id') == run_id)

    while await asyncio.to_thread(read_for_coordinator, settings, groups_active):
        await asyncio.sleep(2)


async def cancel_evaluation(flow, flow_run, state):
    from wcs_task import Task

    directory = Path(flow_run.parameters['directory'])
    run_id = str(flow_run.id)
    plan = group_management.document(directory / 'output/evaluations' / run_id / 'plan.json')
    if not plan:
        return  # Queued or still selecting inputs when cancelled.
    settings = current_settings()
    await stop_evaluation_groups(settings, run_id)
    target = Task.open(directory)
    roles = [group['role'] for group in plan['groups']]

    def release_group(role):
        with group_management.group_lock(Path(plan['file']).parent, role):
            _, group_directory = group_resources.group_directory(target, plan, role, settings)
            group_resources.release(group_directory, settings)

    outcomes = await asyncio.gather(
        *(asyncio.to_thread(release_group, role) for role in roles),
        return_exceptions=True,
    )
    failures = []
    for role, outcome in zip(roles, outcomes, strict=True):
        if isinstance(outcome, BaseException):
            outcome.add_note(f'Evaluation group: {role}')
            failures.append(outcome)
    if failures:
        raise BaseExceptionGroup('Could not release all cancelled evaluation groups', failures)


async def evaluate_target(directory, plan, options):
    settings = current_settings()
    async with capacity.reserve(directory, settings, len(plan['groups']), plan['run_id']):
        try:
            return await evaluate_groups(directory, plan, options)
        except (Exception, asyncio.CancelledError):
            # A coordinator error must not leave its independent groups running
            # after the reservation is returned.
            await stop_evaluation_groups(settings, plan['run_id'])
            raise


Image = Annotated[str, parameter(node=select, widget='infer_image', label_key='multi_judge.image')]


@display(top_level=True, context='task', title_key='multi_judge.title', icon='fact_check',
         children=(select, infer_group, parallel.report), sequential=True, parallel=(infer_group,))
@flow(name='multi-judge', retries=0, persist_result=False, on_cancellation=[cancel_evaluation])
async def run(directory: str, runner_image: RunnerImage, runner_image_id: InternalText,
              publications: Publications, image: Image,
              options: Annotated[JudgeOptions, parameter(node=judge.run)] = JudgeOptions()):
    plan = await call(select, directory, runner_image, runner_image_id, publications, image, options.execution.model)
    return await evaluate_target(directory, plan, options.model_dump(mode='json'))


@display(top_level=True, context='task', title_key='multi_judge.golden_title', icon='science',
         children=(select, golden_group, parallel.report), sequential=True, parallel=(golden_group,))
@flow(name='multi-golden-judge', retries=0, persist_result=False, on_cancellation=[cancel_evaluation])
async def reference(directory: str, runner_image: RunnerImage, runner_image_id: InternalText,
                    publications: Publications,
                    options: Annotated[GoldenOptions, parameter(node=golden.run)] = GoldenOptions()):
    plan = await call(select, directory, runner_image, runner_image_id, publications, model=options.execution.model)
    return await evaluate_target(directory, plan, options.model_dump(mode='json'))
