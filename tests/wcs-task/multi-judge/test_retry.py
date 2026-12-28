"""Retry one parallel branch under its original native parent."""

from contextlib import nullcontext
from importlib import import_module
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from prefect.states import Cancelled, Cancelling, Completed, Failed, Running, Scheduled
import pytest
from wcs_cli import Settings
from wcs_cli.output import UsageError

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from AutoTestSuiteV2.shared.lib_io import load_json, write_json

judge = import_module('workflows.tasks.multi-judge')
branches = judge.branch_runs


@pytest.mark.parametrize(('kind', 'state'), [
    ('infer', Failed),
    ('golden', Failed),
    ('golden', Cancelled),
    ('generate', Cancelled),
])
def test_retry_reuses_plan_slot_and_latest_attempt(tmp_path, monkeypatch, kind, state):
    settings = Settings(tmp_path, {})
    root = SimpleNamespace(id=uuid4(), state=state(),
                           parameters={'settings_cwd': str(tmp_path), 'directory': str(tmp_path / 'task')})
    owner = SimpleNamespace(id=uuid4(), parent_task_run_id=uuid4(), state=state())
    slot = uuid4()
    if kind == 'generate':
        entrypoint = branches.ENTRYPOINT
        inputs = {'recipe': 'original.yaml', 'analysis_directory': '/analysis',
                  'partition': '/analysis/partition.json', 'role': 'group-10',
                  'options': {'gathering': {'model': 'pinned-model'}}}
    else:
        entrypoint = f'workflows/tasks/multi-judge.py:{kind}_group'
        inputs = {'plan': {'run_id': str(root.id), 'image': {'image_id': 'pinned'}}, 'role': 'group-10',
                  'options': {'execution': {'model': 'pinned-model'}}}
    failed = SimpleNamespace(id=uuid4(), name='group-10', state=state(), parent_task_run_id=slot,
                             parameters={**root.parameters, 'entrypoint': str(tmp_path / entrypoint),
                                         'parameters': inputs}, deployment_id=uuid4(), created=0)
    runs = {run.id: run for run in (root, owner, failed)}
    parents = {slot: owner.id, owner.parent_task_run_id: root.id}
    attempts = [failed]
    connection = SimpleNamespace(read_flow_run=runs.__getitem__, read_flow_runs=lambda **_: attempts,
                                 read_task_run=lambda key: SimpleNamespace(flow_run_id=parents[key]))
    monkeypatch.setattr(branches, 'client', lambda _: nullcontext(connection))
    monkeypatch.setattr(branches.workflow, '_pages', lambda read, **kwargs: iter(read(**kwargs)))
    submit = Mock(return_value={'run_id': 'new'})
    stop = Mock()
    monkeypatch.setattr(branches.workflow, 'submit', submit)
    monkeypatch.setattr(branches.workflow_processes, 'terminate', stop)
    if kind == 'generate':
        failed.state = Cancelling()
        with pytest.raises(UsageError, match='cancelled parallel group'):
            branches.retry(root.id, failed.id, settings)
        failed.state = state()
        stop.side_effect = RuntimeError('cleanup failed')
        with pytest.raises(RuntimeError, match='cleanup failed'):
            branches.retry(root.id, failed.id, settings)
        submit.assert_not_called()
        stop.reset_mock(side_effect=True)
    else:
        with pytest.raises(UsageError, match='belong'):
            original = inputs['plan']['run_id']
            inputs['plan']['run_id'] = str(uuid4())
            try:
                branches.retry(root.id, failed.id, settings)
            finally:
                inputs['plan']['run_id'] = original
    assert branches.retry(root.id, failed.id, settings) == {'run_id': 'new'}
    association = (
        {'tags': branches.workflow.parallel_retry_tags(owner.id, slot)}
        if state is Cancelled else {'parent_task_run_id': slot}
    )
    submit.assert_called_once_with(entrypoint, root.parameters['directory'], inputs, settings,
                                   name='group-10', idempotency_key=f'wcs:retry:{failed.id}', **association)
    stop.assert_called_once_with(failed)

    scheduled = SimpleNamespace(**{**vars(failed), 'id': uuid4(), 'state': Scheduled(),
                                   'state_name': 'Scheduled', 'created': 1})
    if state is Cancelled:
        scheduled.parent_task_run_id = None
        scheduled.tags = association['tags']
    attempts.append(scheduled)
    assert branches.retry(root.id, failed.id, settings) == {
        'run_id': str(scheduled.id), 'state': 'Scheduled', 'reused': True}
    submit.assert_called_once()


def test_report_preserves_completed_groups_when_retries_finish_together(tmp_path, monkeypatch):
    root = SimpleNamespace(id=uuid4(), state=Failed())
    candidates = {f'group-{i}': SimpleNamespace(id=uuid4(), parent_task_run_id=uuid4(), state=Running(),
                                              state_type=Running().type, name=f'group-{i}') for i in range(1, 4)}
    slot = candidates['group-2'].parent_task_run_id
    candidates['group-2'].parent_task_run_id = None
    candidates['group-2'].tags = branches.workflow.parallel_retry_tags(uuid4(), slot)
    candidates['group-1'].state = Completed()
    plan = {'file': str(tmp_path / 'plan.json'), 'run_id': str(root.id), 'target': 'golden',
            'website': 'fixture', 'generation_task': '/generation',
            'groups': [{'role': name, 'identity': f'package-{name}'} for name in candidates]}
    evidence = {}
    for name in candidates:
        path = tmp_path / f'{name}.json'
        scores = {layer: {'passed': 1, 'total': 1, 'reward': 1} for layer in ('ui', 'network', 'database')}
        write_json(path, {'score': {'per_node': {'test': {'role': 'test', 'included': True, 'reward': 1,
                                                        'scores': scores}}}})
        evidence[name] = {'result': str(path), 'directory': f'/judge/{name}'}
    old = {'role': 'group-1', 'state': 'completed', 'branch_run_id': str(candidates['group-1'].id),
           **evidence['group-1']}
    report = tmp_path / 'result.json'
    write_json(report, {'groups': [old]})
    runs = {run.id: run for run in [root, *candidates.values()]}
    connection = SimpleNamespace(read_flow_run=runs.__getitem__,
                                 read_task_run=lambda _: SimpleNamespace(flow_run_id=uuid4()))
    monkeypatch.setattr(judge, 'client', lambda _: nullcontext(connection))
    monkeypatch.setattr(judge, 'current_settings', lambda: Settings(tmp_path, {}))
    monkeypatch.setattr(branches, 'latest_groups', lambda *args: candidates)

    def finish(name):
        token = judge.runtime.set(SimpleNamespace(root_flow_run_id=str(candidates[name].id)))
        try:
            judge.refresh_group_report(plan, name, evidence[name])
        finally:
            judge.runtime.reset(token)

    finish('group-2')
    assert load_json(report)['score'] is None
    # Group 2 has published valid evidence but its outer worker still reports Running.
    finish('group-3')
    result = load_json(report)
    assert result['score']['task_score']['total'] == 3
    assert result['state'] == 'completed'
    assert [row['branch_run_id'] for row in result['groups']] == [str(run.id) for run in candidates.values()]
    assert [row['result'] for row in result['groups']] == [value['result'] for value in evidence.values()]
