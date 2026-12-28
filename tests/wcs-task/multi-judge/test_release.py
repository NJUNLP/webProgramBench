"""Large scores stay on disk even if Prefect never created the release flow."""

import asyncio
from importlib import import_module
import json
from types import SimpleNamespace

import pytest
from wcs_task import Task

from workflows.judge import environment, parallel

multi = import_module('workflows.tasks.multi-judge')


@pytest.mark.parametrize('target', ['infer', 'golden'])
def test_release_by_reference_and_recover_before_release(tmp_path, monkeypatch, target):
    task = Task.initialize(tmp_path / 'workspace/tasks/evaluation')
    directory = tmp_path / 'workspace/fixture/judge_evaluation_batch_group-1'
    task._associate('batch/group-1', directory)
    plan = {'target': target, 'file': str(tmp_path / 'plan.json'), 'run_id': 'batch',
            'website': 'fixture', 'groups': [{'role': 'group-1', 'package': 'fixture', 'identity': 'published'}]}
    run = directory / 'workspace/evaluations/first'
    score = {'per_node': {'E000001': {'failures': ['x' * 720000]}}}
    result = {'state': 'completed', 'target': target, 'run_directory': str(run),
              'publication': 'published', 'score': score}
    monkeypatch.setattr(parallel, 'current_settings', lambda: SimpleNamespace(cwd=tmp_path))
    destroyed = []
    monkeypatch.setattr(parallel.operations, 'destroy', lambda d, settings: destroyed.append(d))
    evaluator = object()
    calls = []

    async def call(flow, *args, **kwargs):
        calls.append(flow)
        if flow is parallel.prepare:
            if len(calls) == 1:
                return {'directory': str(directory)}
            return parallel.prepare_task.fn(*args)
        if flow is evaluator:
            environment.save(run, result)
            return result
        assert flow is parallel.release
        assert args == (str(directory), str(run))
        assert len(json.dumps(args)) < 1024
        if calls.count(flow) == 1:
            raise RuntimeError('Interrupted before release')
        return parallel.release_task.fn(*args)

    monkeypatch.setattr(multi, 'call', call)
    args = (str(task.directory), plan, 'group-1', {}, evaluator)
    with pytest.raises(RuntimeError, match='Interrupted before release'):
        asyncio.run(multi.evaluate(*args))
    assert 'judge_released' not in environment.context(directory, run)
    summary = asyncio.run(multi.evaluate(*args))
    assert calls.count(evaluator) == 1
    assert destroyed == [str(directory)]
    assert summary['result'] == str(run / 'result.json')
    saved = environment.context(directory, run)
    assert saved['judge_released'] and saved['score'] == score
    if target == 'golden':
        assert saved['runtime_released']
