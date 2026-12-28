"""Judge-scoped sessions and cancellation boundaries, without Docker effects."""
import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from workflows import run_cleanup
from workflows.judge import environment, evaluation, group_management, parallel
from workflows.pipelines import judge as pipeline
from workflows.testsuite import publish


def test_one_judge_serializes_and_cancelled_waiter_cannot_clear_owner(tmp_path):
    async def exercise():
        judge=tmp_path/'judge'
        marker=judge/'workspace/evaluations/active.json'
        async with environment.session(judge):
            original=marker.read_bytes()
            entered=asyncio.Event()
            async def waiting():
                async with environment.session(judge):entered.set()
            waiter=asyncio.create_task(waiting())
            await asyncio.sleep(0.15)
            assert not entered.is_set()
            waiter.cancel()
            try:await waiter
            except asyncio.CancelledError:pass
            assert marker.read_bytes()==original
            # A different judge has an independent mapping/session lock.
            async with environment.session(tmp_path/'other'):
                assert marker.exists()
        assert not marker.exists()
        async with environment.session(judge):assert marker.exists()
    token=environment.runtime.set(SimpleNamespace(root_flow_run_id='controlled-session'))
    try:asyncio.run(exercise())
    finally:environment.runtime.reset(token)


def test_delete_group_stops_its_attempt_and_recomputes_the_report(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock
    from uuid import uuid4
    from prefect.states import Cancelled, Running
    from wcs_cli import Settings
    from wcs_task import Task
    from AutoTestSuiteV2.shared.lib_io import write_json

    task = Task.initialize(tmp_path / 'workspace/tasks/ckan-judge', kind='judge')
    root_id, group_id, other_id, slot, nested = [uuid4() for _ in range(5)]
    entrypoint = str(tmp_path / 'workflows/tasks/multi-judge.py:run')
    root = SimpleNamespace(id=root_id, state=Running(), parameters={
        'directory': str(task.directory), 'settings_cwd': str(tmp_path), 'entrypoint': entrypoint,
    })
    attempt = SimpleNamespace(id=group_id, state=Running(), parameters={
        'parameters': {'plan': {'run_id': str(root_id)}, 'role': 'group-1'},
    }, parent_task_run_id=slot)
    other = SimpleNamespace(id=other_id, state=Running(), parameters={
        'parameters': {'plan': {'run_id': str(root_id)}, 'role': 'group-2'},
    })
    folder = task.directory / 'output/evaluations' / str(root_id)
    groups = [{'role': role} for role in ('group-1', 'group-2')]
    plan = {'run_id': str(root_id), 'file': str(folder / 'plan.json'), 'target': 'infer',
            'website': 'ckan', 'generation_task': None, 'group_removal': True, 'groups': groups}
    write_json(folder / 'plan.json', plan)
    site = tmp_path / 'workspace/ckan'
    outcomes, directories, restored = [], [], []
    for group, reward in zip(groups, (1.0, 0.0), strict=True):
        role = group['role']
        experiment = site / f'judge_{task.directory.name}_{root_id}_{role}'
        evidence = experiment / 'workspace/evaluations' / str(uuid4()) / 'result.json'
        runtime_dir = site / f'restore_{evidence.parent.name}'
        runtime_dir.mkdir(parents=True)
        score = {'per_node': {'E1': {'included': True, 'role': 'test', 'reward': reward, 'scores': {
            stage: {'passed': int(reward), 'total': 1, 'reward': reward}
            for stage in ('ui', 'network', 'database')}}}}
        write_json(evidence, {'directory': str(experiment), 'rendered': str(runtime_dir), 'score': score})
        task._associate(parallel.group_role(str(root_id), role), experiment)
        outcomes.append({**group, 'state': 'completed', 'result': str(evidence)})
        directories.append(experiment)
        restored.append(runtime_dir)
    parallel.write_report(plan, outcomes)
    assert group_management.document(folder / 'result.json')['score']['task_score']['score'] == 0.5
    for identity in (group_id, other_id):
        write_json(task.directory / 'logs/exec' / str(identity) / 'attempt.json', {'workflow': {'flow_run_id': str(identity)}})
    source = site / 'infer-original'
    source.mkdir()
    connection = Mock()
    connection.read_flow_run.side_effect = {root_id: root, group_id: attempt}.__getitem__
    connection.read_artifacts.return_value = []
    monkeypatch.setattr(group_management, 'client', lambda _: nullcontext(connection))
    monkeypatch.setattr(run_cleanup, 'client', group_management.client)
    monkeypatch.setattr(group_management, 'branches', lambda *_: [attempt, other])
    monkeypatch.setattr(group_management.workflow, '_tree', lambda *_: ({group_id: attempt, nested: None}, []))
    destroyed = []
    monkeypatch.setattr(group_management.operations, 'destroy', lambda directory, _: destroyed.append(directory))

    def cancel(identity, _):
        assert identity == group_id
        assert group_management.removals(folder) == {'group-1': 'deleting'}
        attempt.state = Cancelled()
    monkeypatch.setattr(group_management.workflow, 'cancel', cancel)
    settings = Settings(tmp_path, {})
    result = group_management.remove(task.directory, root_id, ['group-1'], settings, {entrypoint})
    assert result == {'deleted': ['group-1'], 'errors': []}
    assert destroyed == [restored[0], directories[0]]
    assert not restored[0].exists() and not directories[0].exists()
    assert directories[1].exists() and restored[1].exists() and source.exists()
    assert not (task.directory / 'logs/exec' / str(group_id)).exists()
    assert (task.directory / 'logs/exec' / str(other_id)).exists()
    assert [call.args[0] for call in connection.delete_flow_run.call_args_list] == [nested, group_id]
    connection.delete_task_run.assert_called_once_with(slot)
    assert list(task.describe()['experiments']) == [parallel.group_role(str(root_id), 'group-2')]
    report = group_management.document(folder / 'result.json')
    assert [group['role'] for group in report['groups']] == ['group-2']
    assert report['score']['task_score']['score'] == 0.0
    assert group_management.remove(task.directory, root_id, ['group-1'], settings, {entrypoint}) == result
    assert len(destroyed) == 2


def test_group_deletions_overlap_and_report_independent_outcomes(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from threading import Barrier
    from uuid import uuid4
    from prefect.states import Completed
    from wcs_cli import Settings
    from wcs_task import Task
    from AutoTestSuiteV2.shared.lib_io import write_json

    task = Task.initialize(tmp_path / 'judge', kind='judge')
    root_id = uuid4()
    entrypoint = str(tmp_path / 'workflows/tasks/multi-judge.py:run')
    root = SimpleNamespace(state=Completed(), parameters={
        'directory': str(task.directory), 'settings_cwd': str(tmp_path), 'entrypoint': entrypoint,
    })
    folder = task.directory / 'output/evaluations' / str(root_id)
    roles = [f'group-{i}' for i in range(1, 11)]
    write_json(folder / 'plan.json', {'run_id': str(root_id), 'file': str(folder / 'plan.json'),
                                    'groups': [{'role': role} for role in roles]})
    monkeypatch.setattr(group_management, 'client', lambda _: nullcontext(
        SimpleNamespace(read_flow_run=lambda _: root)))
    monkeypatch.setattr(group_management, 'branches', lambda *_: [])
    all_started = Barrier(len(roles))

    def remove_group(task, plan, role, attempts, settings):
        assert group_management.removals(folder) == dict.fromkeys(roles, 'deleting')
        all_started.wait(timeout=5)
        if role == 'group-2':
            raise RuntimeError('cleanup failed')

    monkeypatch.setattr(group_management, '_remove_group', remove_group)
    result = group_management.remove(task.directory, root_id, roles, Settings(tmp_path, {}), {entrypoint})
    assert result == {'deleted': [role for role in roles if role != 'group-2'],
                      'errors': [{'role': 'group-2', 'message': 'cleanup failed'}]}
    assert group_management.removals(folder) == {role: 'deleting' if role == 'group-2' else 'deleted' for role in roles}


@pytest.mark.parametrize('failure,cleanup_error', [(asyncio.CancelledError, False), (RuntimeError, True)])
def test_interruption_stops_only_own_processes_and_keeps_original_error(tmp_path, failure, cleanup_error):
    from wcs_cli import Settings
    from wcs_cli.settings import invocation_settings

    judge=tmp_path/'judge'
    root=judge/'workspace/evaluations/run'
    root.mkdir(parents=True)
    (root/'result.json').write_text(json.dumps({'rendered':str(tmp_path/'restore')}))
    observed=[]
    async def interrupted(function,*args,**kwargs):
        if function in (environment.application_task,evaluation.execute_task):
            raise failure('original interruption')
        assert function is environment.operations.execute
        observed.append(args)
        if cleanup_error:
            raise OSError('cleanup failed')
        return {}
    async def exercise():
        for function in (environment.application.fn,evaluation.run.fn):
            with pytest.raises(failure, match='original interruption'):
                await function(str(judge),str(root))
    settings = invocation_settings.set(Settings(tmp_path, {}))
    try:
        with patch.object(environment,'run_sync_in_worker_thread',interrupted), \
             patch.object(evaluation,'run_sync_in_worker_thread',interrupted), \
             patch.object(environment,'get_run_logger'), patch.object(evaluation,'get_run_logger'):
            asyncio.run(exercise())
    finally:
        invocation_settings.reset(settings)
    assert observed[0][0]==str(tmp_path/'restore')
    assert observed[0][1]=='sandbox/agent' and 'killpg' in observed[0][2][-1]
    assert observed[1][0]==str(judge) and observed[1][1]=='runner/runner'
    assert '/evaluations/run/control' in str(observed[1][2])


def test_harness_error_or_incomplete_plan_cannot_publish_a_benchmark_score(tmp_path):
    judge=tmp_path/'judge'
    for name,parsed in [('agent-error',{'complete':True,'agent_errors':['agent_error.json']}),
                        ('incomplete',{'complete':False,'agent_errors':[]})]:
        root=judge/'workspace/evaluations'/name
        root.mkdir(parents=True)
        (root/'result.json').write_text(json.dumps({'directory':str(judge),'state':'started'}))
        with patch.object(evaluation.execute,'fn',return_value={}), \
             patch.object(evaluation,'reply',return_value=parsed), \
             patch.object(evaluation,'default_model',return_value='test/executor'), \
             patch('prefect.artifacts.create_table_artifact') as table:
            try:evaluation.execute_task.fn(str(judge),str(root),'test/executor','runner/runner')
            except RuntimeError as error:assert 'Harness' in str(error)
            else:raise AssertionError('Invalid benchmark score accepted')
            table.assert_not_called()
        saved=json.loads((root/'result.json').read_text())
        assert saved['state']=='execution_failed' and 'score' not in saved


def test_complete_business_failure_keeps_its_valid_zero_score(tmp_path):
    judge=tmp_path/'judge';root=judge/'workspace/evaluations/low-score'
    (root/'output').mkdir(parents=True)
    (root/'result.json').write_text(json.dumps({'directory':str(judge),'state':'started'}))
    score={'task_score':{'score':0},'aggregates':{'all_nodes':{'task_score':{'score':0}}}}
    (root/'output/score.json').write_text(json.dumps(score))
    with patch.object(evaluation.execute,'fn',return_value={}), \
         patch.object(evaluation,'reply',return_value={'complete':True,'agent_errors':[]}), \
         patch.object(evaluation,'default_model',return_value='test/executor'), \
         patch('prefect.artifacts.create_table_artifact') as table, \
         patch('prefect.artifacts.create_link_artifact'):
        result=evaluation.execute_task.fn(str(judge),str(root),'test/executor','runner/runner')
        table.assert_called_once()
    assert result['state']=='completed' and result['score']['task_score']['score']==0


@pytest.mark.parametrize('failure',[None,RuntimeError,asyncio.CancelledError])
def test_pipeline_releases_only_its_completed_runtime_and_keeps_evidence(tmp_path,monkeypatch,failure):
    judge=tmp_path/'judge'
    root=judge/'workspace/evaluations/current'
    restored=tmp_path/'restore_current';restored.mkdir()
    other=judge/'workspace/evaluations/other'
    previous={'directory':str(judge),'rendered':str(tmp_path/'restore_other'),'state':'failed'}
    environment.save(other,previous)
    observed=[]
    async def call(function,*args,**kwargs):
        observed.append(function.name)
        if function is environment.restore:
            result={'directory':str(judge),'rendered':str(restored),'state':'restored'}
            environment.save(root,result)
            return result
        if function is environment.release:
            return await function.fn(*args)
        return {}
    async def invoke(*args,**kwargs):return {}
    async def evaluate(*args,**kwargs):
        observed.append('evaluated')
        if failure:raise failure()
        result=environment.context(judge,root)
        result.update(state='completed',score={'task_score':{'score':0}})
        environment.save(root,result)
        return result
    async def threaded(function,*args):return function.fn(*args)
    monkeypatch.setattr(pipeline.FlowRunContext,'get',lambda:SimpleNamespace(flow_run=SimpleNamespace(id='current')))
    monkeypatch.setattr(pipeline,'call',call)
    monkeypatch.setattr(pipeline,'invoke',invoke)
    monkeypatch.setattr(evaluation,'run',evaluate)
    monkeypatch.setattr(environment,'run_sync_in_worker_thread',threaded)
    monkeypatch.setattr(environment,'current_settings',lambda:None)
    with patch.object(environment,'bind_dns') as dns, \
         patch.object(environment.operations,'status',return_value={
             'reservation_state':'reserved','dependencies':[{'directory':str(judge)}]}) as status, \
         patch.object(environment.operations,'destroy') as destroy:
        token=environment.runtime.set(SimpleNamespace(root_flow_run_id='current'))
        try:
            if failure:
                with pytest.raises(failure):asyncio.run(pipeline.run.fn(str(judge),'source','package'))
                status.assert_not_called();destroy.assert_not_called();dns.assert_not_called()
                result=environment.context(judge,root)
                assert result['state']==('cancelled' if failure is asyncio.CancelledError else 'failed')
                assert not result.get('runtime_released')
            else:
                result=asyncio.run(pipeline.run.fn(str(judge),'source','package'))
                assert observed[-2:]==['evaluated','release-judge-runtime']
                destroy.assert_called_once_with(restored,None)
                status.assert_called_once_with(restored,None)
                dns.assert_called_once_with(str(judge),None)
                assert result['state']=='completed' and result['score']['task_score']['score']==0
                assert result['runtime_released'] and result==environment.context(judge,root)
        finally:environment.runtime.reset(token)
    assert environment.context(judge,other)==previous
    assert not (judge/'workspace/evaluations/active.json').exists()


@pytest.mark.parametrize('source_kind',['host','relative','container'])
def test_publish_reuses_host_package_original_timestamp(tmp_path,monkeypatch,source_kind):
    package=tmp_path/'published/content-identity';package.mkdir(parents=True)
    manifest={'files':{},'identity':'content-identity','published_at':'2026-11-01T00:00:00+00:00'}
    (package/'publication.json').write_text(json.dumps(manifest))
    @contextmanager
    def temporary(*args):yield None,'/temporary-compiler'
    monkeypatch.setattr(publish,'staging',temporary)
    monkeypatch.setattr(publish,'_location',lambda *args:(tmp_path/'pipeline','/workspace/AutoTestSuite'))
    monkeypatch.setattr(publish,'sync_files',lambda *args:None)
    monkeypatch.setattr(publish,'reply',lambda _:dict(identity='content-identity',package='/temporary-compiler/published/content-identity',
        published_at='2026-11-05T00:00:00+00:00',reused=False))
    source={'host':str(tmp_path/'pipeline/golden'),'relative':'pipeline/golden',
        'container':'/workspace/AutoTestSuite/golden'}[source_kind]
    with patch.object(publish.execute,'fn',return_value={}) as execute,patch.object(publish.copy_out,'fn') as copied:
        result=publish.publish_task.fn(str(tmp_path),source,'ground/ground','AutoTestSuite')
        copied.assert_not_called()
        argv=execute.call_args.args[2]
        assert argv[argv.index('--run')+1]=='/workspace/AutoTestSuite/golden'
    assert result['reused'] and result['published_at']==manifest['published_at']
    assert result['package']==str(package)
    assert json.loads((package/'publication.json').read_text())==manifest
