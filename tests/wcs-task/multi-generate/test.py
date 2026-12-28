"""Run the production parallel wrapper with real experiments and deterministic ATS stages."""

import json
from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from managed_docker_support import remember
from image_support import ensure_images
from task_support import setup, start_worker
from workspace_support import cli, describe
from wcs_exp import operations

def main():
    describe(SCENE, '独立 Prefect 和两个常驻实验。验证分组与失败隔离，再从顶层重跑，跳过已发布组并继续未完成组。')
    ensure_images(SCENE, [(SCENE.parents[2] / 'docker/ground/compose.build.yaml', 'ground')])
    work = SCENE / 'output/manual'
    recipe, _ = setup(SCENE, work)
    directory = work / 'workspace/tasks/parallel'
    roles = ('multi-analysis', 'group-1', 'group-2')
    targets = {role: work / 'workspace/fixture' / ('generate_parallel-' + role) for role in roles}
    targets['group-1'] = targets['multi-analysis']
    for target in set(targets.values()):
        remember(work, target)

    def command(module, args, label, expected=0):
        return cli(SCENE, module, args, label, expected, cwd=work)['data']

    command('wcs_task', ['init', str(directory)], 'init')
    settings = start_worker(work)

    def submit(fail, label, expected=0):
        parameters = work / (label + '.json')
        parameters.write_text(json.dumps({'recipe': str(recipe), 'fail': fail}))
        return command('wcs_task', ['workflow', 'run', str(work / 'inputs/flows.py') + ':run',
                       str(directory), '--params', str(parameters)], label, expected)

    failed = submit(True, 'failed-group', 1)
    assert failed['state_type'] == 'FAILED'
    report = directory / 'output/multi-generate.json'
    first = json.loads(report.read_text())
    assert [row['state'] for row in first['groups']] == ['completed', 'failed'], first

    def container(role):
        return operations.status(targets[role], settings)['projects'][0]['services'][0]

    original = {role: container(role)['container_id'] for role in roles}
    assert len(set(original.values())) == 2
    assert original['group-1'] == original['multi-analysis']
    stamps = {role: directory / 'barrier' / targets[role].name for role in ('group-1', 'group-2')}
    generated_at = {role: stamp.stat().st_mtime_ns for role, stamp in stamps.items()}
    for target in set(targets.values()):
        operations.stop(target, settings)
    resumed = submit(False, 'resume-from-top')
    assert resumed['state_type'] == 'COMPLETED'
    assert {role: container(role)['container_id'] for role in roles} == original
    assert container('group-1')['state'] == 'exited'
    assert container('group-2')['state'] == 'running'
    final = json.loads(report.read_text())
    assert [row['state'] for row in final['groups']] == ['completed', 'completed']
    assert final['groups'][0]['reused']
    assert final['groups'][0]['result'] == first['groups'][0]['result']
    assert not final['groups'][1].get('reused')
    assert stamps['group-1'].stat().st_mtime_ns == generated_at['group-1']
    assert stamps['group-2'].stat().st_mtime_ns > generated_at['group-2']
    assert [row['planned_executions'] for row in final['groups']] == [2, 4]
    assert final['groups'][1]['result']['publication']['setup_suites'] == ['projects', 'update']
    assert final['groups'][1]['result']['publication']['plan'] == [
        ['users', 'test'], ['projects', 'setup'], ['update', 'setup'], ['delete', 'test'],
    ]
    bound = command('wcs_task', ['show', str(directory)], 'associations')
    assert bound['experiments'] == {role: str(target) for role, target in targets.items()}
    print(f'[通过] 候选图、局部 provider 重放、独立执行计划与环境复用。清理：uv run --extra task {SCENE / "reset.py"}', flush=True)

if __name__ == '__main__':
    main()
