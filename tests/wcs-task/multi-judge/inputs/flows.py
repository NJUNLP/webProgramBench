"""Control evaluator outputs while exercising real worker fan-out and WCS teardown."""

import asyncio
from importlib import import_module
import json
from pathlib import Path
import sys
from unittest.mock import patch

from prefect import flow
from wcs_cli import current_settings
from wcs_exp import operations, workflow
from wcs_exp.workflow_runtime import runtime
from wcs_exp.workflow_tasks import execute
from wcs_recipe.yaml_io import load_yaml
from wcs_resource_manager.workspace import Workspace

if __file__.endswith('/inputs/flows.py'):
    for parent in Path(__file__).resolve().parents:
        if (parent / 'AutoTestSuiteV2').is_dir():
            sys.path.insert(0, str(parent))
            break

from workflows.judge import environment, parallel
from workflows.pipelines.parameters import call

multi = import_module('workflows.tasks.multi-judge')


@flow(persist_result=False)
async def evaluate(directory, testsuite_directory, plan, role, task_directory, **options):
    if plan['target'] == 'infer':
        assert options['image_id'] == plan['image']['image_id']
        assert options['infer_directory'] == plan['image']['directory']
    await asyncio.to_thread(operations.reset_project, directory, 'runner', current_settings())
    data = await call(execute, directory, 'runner/resident',
                      ['sh', '-ec', 'test ! -e /tmp/previous-evaluation; touch /tmp/previous-evaluation; echo resident'])
    assert Path(data['stdout']).read_text().strip() == 'resident'

    attempts = Path(task_directory) / 'attempts' / plan['run_id'] / role
    attempts.mkdir(parents=True, exist_ok=True)
    attempt_number = len(list(attempts.iterdir())) + 1
    attempt_id = runtime.get().root_flow_run_id
    (attempts / attempt_id).touch()
    # Both parent runs and both groups must reach this boundary before any can finish.
    entered = Path(task_directory) / 'entered'
    entered.mkdir(exist_ok=True)
    (entered / (plan['run_id'] + '-' + role)).touch()
    while len(list(entered.iterdir())) < 4:
        await asyncio.sleep(0.1)
    if role == 'group-2' and attempt_number <= 2:
        assert not (Path(plan['file']).parent / 'result.json').exists()
        raise RuntimeError('Fixture: evaluation interrupted after mutating the website')

    publication = json.loads((Path(testsuite_directory) / 'publication.json').read_text())['identity']
    scopes = {stage: {'passed': 1, 'total': 1, 'reward': 1.0} for stage in ('ui', 'network', 'database')}
    tests = {str(i): {'included': True, 'role': 'test', 'scores': scopes, 'reward': 1.0}
             for i in range(1 if role == 'group-1' else 3)}
    tests['setup'] = {'included': True, 'role': 'setup', 'scores': scopes, 'reward': 1.0}
    result = {'directory': directory, 'run_directory': str(Path(directory) / 'workspace/evaluations' / attempt_id),
              'state': 'completed', 'target': plan['target'], 'publication': publication,
              'score': {'per_node': tests}}
    environment.save(Path(result['run_directory']), result)
    return result


@flow(persist_result=False)
async def branch(directory, plan, role, options):
    options = {**options, 'plan': plan, 'role': role, 'task_directory': directory}
    if plan['target'] == 'golden':
        destroy = operations.destroy

        def release_once(target, settings):
            interruption = Path(plan['file']).parent / 'release-interrupted'
            if role == 'group-1' and not interruption.exists():
                with Workspace(target, settings) as workspace, workspace.operation():
                    workspace.begin_closing()
                interruption.touch()
                raise RuntimeError('Fixture: interrupted release after a completed evaluation')
            return destroy(target, settings)

        with patch.object(multi.golden, 'run', evaluate), patch.object(operations, 'destroy', release_once):
            return await multi.golden_group(directory, plan, role, options)
    with patch.object(multi.judge, 'run', evaluate):
        return await multi.infer_group(directory, plan, role, options)


@flow(persist_result=False)
async def run(directory: str, generation_task: str, image: str | None = None):
    work = current_settings().cwd

    def recipe(*args, **kwargs):
        definition = load_yaml(work / 'inputs/experiment.yaml')
        definition['projects']['runner'] = [str(work / 'inputs/resident.compose.yaml')]
        return definition

    def submit(params, slot, key, settings):
        return workflow.submit(str(Path(__file__)) + ':branch', params['directory'],
                               {name: params[name] for name in ('plan', 'role', 'options')}, settings,
                               parent_task_run_id=slot, name=params['role'], idempotency_key=key)

    image_choices = [{'value': 'wcs/infer-result/fixture/infer_model:latest', 'website': 'fixture',
                      'directory': str(work / 'infer'), 'image_id': 'sha256:fixture'}]
    with patch.object(parallel, 'judge_recipe', recipe), patch.object(multi, 'submit_group', submit), \
            patch.object(multi.inputs, 'image_choices', return_value=image_choices):
        if image is None:
            return await multi.reference(directory, generation_task)
        return await multi.run(directory, generation_task, image)
