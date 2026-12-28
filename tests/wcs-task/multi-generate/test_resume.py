import asyncio
from contextlib import asynccontextmanager, nullcontext
import fcntl
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from prefect.states import Completed, Failed
from wcs_cli import Settings
from wcs_task import Task

from AutoTestSuiteV2.shared.lib_io import write_json

generate = import_module('workflows.multi-pipeline.generate')
analysis = import_module('workflows.multi-pipeline.analysis')


def test_parallel_refine_uses_six_round_limit(monkeypatch):
    refinement = import_module('workflows.multi-pipeline.refinement')
    loop = AsyncMock()
    monkeypatch.setattr(refinement.serial, '_run', loop)

    asyncio.run(refinement.run.fn('/experiment'))

    policy = loop.await_args.kwargs
    assert policy['max_rounds'] == 6
    stop = policy['stop']
    assert stop(1, 0) == 'perfect'
    assert stop(0.70, 2) is None
    assert stop(0.70, 3) == 'target_reached'
    assert stop(0.69, 4) is None
    assert stop(0.69, 5) is None
    assert stop(0.69, 6) == 'max_rounds'


def test_parallel_refine_continues_past_perfect_score_and_six_rounds(tmp_path, monkeypatch):
    flow = generate.refinement
    earned = {'score': 1, 'perfect': 3, 'planned': 3}
    remote = '/workspace/AutoTestSuiteV2'
    last = {'iteration': 6, 'stage': 'result', 'snapshot': remote + '/refine6-result',
            'run': remote + '/runs/golden6'}
    write_json(tmp_path / 'refine6-result/test_runs/golden6/statistics.json', earned)
    monkeypatch.setattr(flow.serial, 'archives', lambda *_: (tmp_path, remote, {'refine6-result': last}))
    refine_round = AsyncMock()
    monkeypatch.setattr(flow, 'round', refine_round)

    async def verify(directory, *, iteration, **kwargs):
        return {'iteration': iteration, 'snapshot': remote + f'/refine{iteration}-result',
                'run': f'golden{iteration}', 'statistics': earned}

    verify = AsyncMock(side_effect=verify)
    monkeypatch.setattr(flow.serial.verification, 'run', verify)
    monkeypatch.setattr(flow.serial, 'get_run_logger', Mock())
    monkeypatch.setattr(flow.serial, 'create_table_artifact', AsyncMock())
    loop_id = uuid4()
    monkeypatch.setattr(flow.serial.FlowRunContext, 'get',
                        lambda: SimpleNamespace(flow_run=SimpleNamespace(id=loop_id)))
    artifact = SimpleNamespace(create_artifact=AsyncMock(return_value=SimpleNamespace(id=uuid4())),
                               update_artifact=AsyncMock())

    @asynccontextmanager
    async def client():
        yield artifact

    monkeypatch.setattr(flow.serial, 'get_client', client)
    result = asyncio.run(flow.run.fn('/experiment', refine_until=9))

    assert [call.args[1] for call in refine_round.await_args_list] == [7, 8, 9]
    assert [call.kwargs['iteration'] for call in verify.await_args_list] == [7, 8, 9]
    assert result['completed_refine_rounds'] == 9
    assert result['stop_reason'] == 'additional_rounds_complete'


def test_additional_refine_and_retry_submit_same_fixed_round_target(tmp_path, monkeypatch):
    branches = generate.branch_runs
    settings = Settings(tmp_path, {})
    directory = str(tmp_path / 'task')
    slot, owner_slot = uuid4(), uuid4()
    root = SimpleNamespace(id=uuid4(), state=Completed(),
                           parameters={'directory': directory, 'settings_cwd': str(tmp_path)})
    pipeline = SimpleNamespace(id=uuid4(), state=Completed(), parent_task_run_id=owner_slot)
    partition = tmp_path / 'partition.json'
    write_json(partition, {'input_sha256': 'partition'})
    business = {'recipe': 'site.yaml', 'analysis_directory': '/analysis', 'partition': str(partition),
                'role': 'group-1', 'options': {}}
    selected = SimpleNamespace(id=uuid4(), name='group-1', created=0, state=Completed(),
                               parent_task_run_id=slot, deployment_id=uuid4(),
                               parameters={**root.parameters, 'entrypoint': str(tmp_path / branches.ENTRYPOINT),
                                           'parameters': business})
    runs = {r.id: r for r in (root, pipeline, selected)}
    children = [selected]
    parents = {slot: pipeline.id, owner_slot: root.id}
    connection = SimpleNamespace(read_flow_run=runs.__getitem__,
                                 read_task_run=lambda slot: SimpleNamespace(flow_run_id=parents[slot]))
    monkeypatch.setattr(branches, 'client', lambda _: nullcontext(connection))
    monkeypatch.setattr(branches.workflow, 'child_runs', lambda *_: children)
    context = SimpleNamespace(directory=Path(directory))
    monkeypatch.setattr(Task, 'open', lambda _: context)
    published = Mock(return_value={'result': {'completed_refine_rounds': 6}})
    monkeypatch.setattr(generate, 'published_group', published)
    submit = Mock(return_value={'run_id': 'new'})
    monkeypatch.setattr(branches.workflow, 'submit', submit)

    assert branches.retry(root.id, selected.id, settings, extra_rounds=4) == {'run_id': 'new'}
    published.assert_called_once_with(context, {'input_sha256': 'partition'}, 'group-1',
                                      source_run=selected.id)
    submitted = {**business, 'refine_until': 10}
    submit.assert_called_once_with(branches.ENTRYPOINT, directory, submitted, settings,
                                   name='group-1', parent_task_run_id=slot,
                                   idempotency_key=f'wcs:refine:{selected.id}')

    failed = SimpleNamespace(**{**vars(selected), 'id': uuid4(), 'created': 1, 'state': Failed(),
                                'parameters': {**selected.parameters, 'parameters': submitted}})
    runs[failed.id] = failed
    children.append(failed)
    submit.reset_mock()
    assert branches.retry(root.id, failed.id, settings) == {'run_id': 'new'}
    submit.assert_called_once_with(branches.ENTRYPOINT, directory, submitted, settings,
                                   name='group-1', parent_task_run_id=slot,
                                   idempotency_key=f'wcs:retry:{failed.id}')


def test_group_restores_model_and_mcp_configuration_before_resuming(monkeypatch):
    monkeypatch.setattr(generate, 'archives', lambda *_: (None, None, {'original': {}}))
    invoke = AsyncMock(side_effect=[{'models': []}, {'mcp': []}])
    call = AsyncMock(side_effect=[{'statistics': {'run': 'refine8'}}, {'package': 'package-8'}])
    monkeypatch.setattr(generate, 'invoke', invoke)
    monkeypatch.setattr(generate, 'call', call)

    result = asyncio.run(generate.generate_group.fn('/group-1', refine_until=8))

    assert [entry.args[0] for entry in invoke.await_args_list] == [generate.ground.configure, generate.mcp.configure]
    refine, publish = call.await_args_list
    assert refine.args[0] is generate.refinement.run
    assert refine.kwargs['refine_until'] == 8
    assert refine.kwargs['wait_for'] == [{'mcp': []}]
    assert publish.args[:3] == (generate.templates.publish, '/group-1', 'refine8')
    assert result['publication'] == {'package': 'package-8'}


def test_partition_checkpoint_uses_stopped_ground(tmp_path, monkeypatch):
    locate = Mock(return_value=(tmp_path, '/workspace/AutoTestSuiteV2'))
    monkeypatch.setattr(analysis, '_location', locate)
    folder = tmp_path / 'MultiPartition/output'
    plan = folder / 'partition.json'
    grouping = analysis.Partition(groups=2)

    write_json(plan, {'complete': False, 'group_count': 2})
    assert analysis.partition_checkpoint('/experiment', grouping) is None
    write_json(plan, {'complete': True, 'group_count': 2})
    assert analysis.partition_checkpoint('/experiment', grouping) == plan
    locate.assert_called_with('/experiment', 'ground/ground', 'AutoTestSuiteV2', running=False)
    with pytest.raises(ValueError, match='different group count'):
        analysis.partition_checkpoint('/experiment', analysis.Partition(groups=3))


def test_resume_preserves_other_groups_and_checks_publication(tmp_path):
    task = tmp_path / 'task'
    experiment = tmp_path / 'group-1'
    package = experiment / 'published/package'
    data = b'Testsuite'
    write_json(package / 'publication.json', {'files': {'test.txt': sha256(data).hexdigest()}})
    (package / 'test.txt').write_bytes(data)
    context = SimpleNamespace(directory=task, describe=lambda: {'experiments': {'group-1': str(experiment)}})
    plan = {'input_sha256': 'current', 'metrics': {}, 'unresolved': [], 'groups': [
        {'role': role, 'accepted': ['suite'], 'executions': ['suite']}
        for role in ('group-1', 'group-2')
    ]}
    result = {'publication': {'package': str(package)}}
    generate.write_report(task, plan, [{'role': 'group-1', 'state': 'completed',
                                        'directory': str(experiment), 'result': result}])
    report = generate.write_report(task, plan, [{'role': 'group-2', 'state': 'failed'}])
    assert [row['state'] for row in report['groups']] == ['completed', 'failed']
    assert generate.published_group(context, plan, 'group-1') == {
        'role': 'group-1', 'directory': str(experiment), 'result': result, 'reused': True,
    }
    assert generate.published_group(context, plan, 'group-2') is None
    assert generate.published_group(context, {**plan, 'input_sha256': 'old'}, 'group-1') is None
    (package / 'test.txt').unlink()
    assert generate.published_group(context, plan, 'group-1') is None


def test_extra_refine_reports_keep_last_publication_until_success(tmp_path):
    plan = {'input_sha256': 'current', 'metrics': {}, 'unresolved': [],
            'groups': [{'role': 'group-1', 'accepted': ['suite'], 'executions': ['suite']}]}
    original = {'role': 'group-1', 'state': 'completed', 'branch_run_id': 'initial',
                'result': {'completed_refine_rounds': 6}}
    generate.write_report(tmp_path, plan, [original])
    failed = {'role': 'group-1', 'state': 'failed', 'branch_run_id': 'extra', 'refine_until': 8}
    report = generate.write_report(tmp_path, plan, [failed])
    assert report['groups'][0]['branch_run_id'] == 'initial'
    updated = {**original, 'branch_run_id': 'extra', 'result': {'completed_refine_rounds': 8}}
    generate.write_report(tmp_path, plan, [updated])
    report = generate.write_report(tmp_path, plan, [original])
    assert report['groups'][0]['branch_run_id'] == 'extra'
    assert report['groups'][0]['result']['completed_refine_rounds'] == 8


def test_group_waits_for_active_attempt(tmp_path, monkeypatch):
    path = tmp_path / 'group.lock'
    logger = Mock()
    monkeypatch.setattr(generate, 'get_run_logger', lambda: logger)
    paused = asyncio.Event()
    resume = asyncio.Event()

    async def wait(_delay):
        paused.set()
        await resume.wait()

    monkeypatch.setattr(generate.asyncio, 'sleep', wait)

    async def exercise():
        with path.open('a') as active, path.open('a') as new:
            fcntl.flock(active, fcntl.LOCK_EX)
            waiting = asyncio.create_task(generate.lock_group(new, 'group-1'))
            await paused.wait()
            assert not waiting.done()
            fcntl.flock(active, fcntl.LOCK_UN)
            resume.set()
            await waiting
            with pytest.raises(BlockingIOError):
                fcntl.flock(active, fcntl.LOCK_EX | fcntl.LOCK_NB)

    asyncio.run(exercise())
    logger.info.assert_called_once()
