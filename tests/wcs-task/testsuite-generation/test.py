#!/usr/bin/env python3
from pathlib import Path
import json
import shutil
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import cli, describe
from task_support import setup, start_worker
from managed_docker_support import remember
from wcs_task import Task
from wcs_exp import operations


def exercise(work):
    describe(SCENE, '生产 Task 生成入口：首次启动 ground、透传原 pipeline 参数、失败保留、冻结配置复用和模型默认值；付费业务子流程使用受控替身。')
    recipe, _ = setup(SCENE, work)
    (work / 'experiments').mkdir(exist_ok=True)
    shutil.copyfile(work / 'inputs/models.yaml', work / 'experiments/models.yaml')
    directory = work / 'workspace/tasks/generate-fixture'
    target = work / 'workspace/fixture/generate_generate-fixture'
    remember(work, target)
    def command(module, args, label, expected=0):
        return cli(SCENE, module, args, label, expected, cwd=work)['data']
    command('wcs_task', ['init', str(directory)], 'initialize')
    settings = start_worker(work)
    source = str(work / 'inputs/flows.py') + ':run'
    def run(fail, label, expected=0):
        params = work / (label + '.params.json')
        params.write_text(json.dumps({'recipe': str(recipe), 'fail': fail}))
        return command('wcs_task', ['workflow', 'run', source, str(directory), '--params', str(params)], label, expected)
    failed = run(True, 'controlled-failure', 1)
    assert failed['state_type'] == 'FAILED'
    assert Task.open(directory).experiment('generate') == target
    before = operations.status(target, settings)['projects'][0]['services'][0]['container_id']
    # Frozen reuse must also work when the source recipe is temporarily unavailable.
    recipe.rename(recipe.with_suffix('.unavailable'))
    succeeded = run(False, 'resume')
    assert succeeded['state_type'] == 'COMPLETED'
    assert operations.status(target, settings)['projects'][0]['services'][0]['container_id'] == before
    receipt = json.loads((target / 'received.json').read_text())
    assert receipt['directory'] == str(target)
    assert receipt['analysis_model'] == 'fixture/alpha' and receipt['test_model'] == 'fixture/beta'
    assert receipt['options']['generation_options']['static']['endpoint']['workers'] == 7
    assert 'directory' not in receipt['options']
    result = command('wcs_exp', ['exec', str(target), 'ground/ground', '--', 'cat', '/state/count'], 'retained-data')
    assert Path(result['stdout']).read_text() == 'attempt\nattempt\n'
    command('wcs_task', ['show', str(directory)], 'associations')
    print(f'[通过] 失败后复用同一容器与数据；原 pipeline 参数及模型默认值正确。清理：uv run --extra task {SCENE / "reset.py"}', flush=True)


if __name__ == '__main__': exercise(SCENE / 'output/manual')
