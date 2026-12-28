"""Verify multiple independent Task evaluations with real Prefect and Docker."""

import json
from pathlib import Path
import sys
from uuid import UUID

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from task_support import setup, start_worker, wait_terminal
from workspace_support import cli, describe
from wcs_exp.operations import status
from wcs_exp.prefect_config import client
from wcs_task import Task


def main():
    describe(SCENE, '同一 Task 并行执行推理和原站评测。注入执行和释放中断，验证重置重测或继续释放，所有组成功后才汇总。')
    work = SCENE / 'output/manual'
    recipe, _ = setup(SCENE, work)
    generation = Task.initialize(work / 'workspace/tasks/generation')
    judge = Task.initialize(work / 'workspace/tasks/evaluation')
    groups = []
    for index in (1, 2):
        role = f'group-{index}'
        directory = work / 'workspace/fixture' / role
        for stamp, identity in [('2026-01-01T00:00:00+00:00', 'old'),
                                ('2026-01-02T00:00:00+00:00', 'new')]:
            publication = directory / 'published' / identity / 'publication.json'
            publication.parent.mkdir(parents=True)
            publication.write_text(json.dumps({'published_at': stamp, 'identity': identity}))
        (directory / 'experiment.yaml').write_bytes(recipe.read_bytes())
        generation._associate(role, directory)
        groups.append({'role': role, 'targets': 1, 'state': 'completed'})
        if index == 1:
            generation._associate('multi-analysis', directory)
    report = generation.directory / 'output/multi-generate.json'
    report.parent.mkdir()
    report.write_text(json.dumps({'groups': groups}))
    settings = start_worker(work)
    submitted = {}
    for mode in ('infer', 'golden'):
        options = {'generation_task': str(generation.directory)}
        if mode == 'infer':
            options['image'] = 'wcs/infer-result/fixture/infer_model:latest'
        params = work / f'{mode}.json'
        params.write_text(json.dumps(options))
        reply = cli(SCENE, 'wcs_task', ['workflow', 'run', str(work / 'inputs/flows.py') + ':run',
                    str(judge.directory), '--params', str(params), '-d'], mode, 0, cwd=work)
        submitted[mode] = reply['data']['run_id']
    for mode, run_id in submitted.items():
        final = wait_terminal(run_id, settings)
        assert final.state.is_completed(), final.state
        evidence = judge.directory / 'output/evaluations' / run_id / 'result.json'
        result = json.loads(evidence.read_text())
        print(mode, json.dumps(result['score'], ensure_ascii=False), flush=True)
        assert result['target'] == mode
        assert result['score']['task_score']['total'] == 4
        assert result['score']['task_score']['score'] == 1.0
        assert [group['publication'] for group in result['groups']] == ['new', 'new']
        with client(settings) as connection:
            for group, count in zip(result['groups'], (1, 3), strict=True):
                attempts = judge.directory / 'attempts' / run_id / group['role']
                evaluations = {path.name for path in attempts.iterdir()}
                assert len(evaluations) == count
                if mode == 'golden' and group['role'] == 'group-1':
                    assert group['branch_run_id'] not in evaluations
                runs = [connection.read_flow_run(UUID(identity))
                        for identity in evaluations | {group['branch_run_id']}]
                assert len({run.parent_task_run_id for run in runs}) == 1
                succeeded = [str(run.id) for run in runs if run.state.is_completed()]
                assert succeeded == [group['branch_run_id']]
                for run in runs:
                    if run.state.is_failed():
                        receipt = judge.directory / 'logs/workflows' / str(run.id) / 'cancellation.json'
                        assert json.loads(receipt.read_text())['confirmed']
                    else:
                        assert run.state.is_completed()
    associations = Task.open(judge.directory).describe()['experiments']
    assert len(set(associations.values())) == 4
    for directory in associations.values():
        assert status(directory, settings)['reservation_state'] == 'released'
    print(f'[通过] 原站和推理评测均只重试失败组，恢复干净状态并汇总；清理入口 {SCENE / "reset.py"}。', flush=True)


if __name__ == '__main__':
    main()
