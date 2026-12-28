from contextlib import nullcontext
from importlib import import_module
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from prefect.states import Cancelled, Completed, Failed, Running
import pytest
from wcs_cli import Settings
from wcs_exp.workflow_runtime import Runtime, runtime
from wcs_recipe.yaml_io import dump_yaml, load_yaml


entry = import_module('workflows.tasks.multi-infer')


@pytest.mark.parametrize('restart', [False, True])
def test_rerun_reuses_trial_or_cleans_only_its_environment(tmp_path, monkeypatch, restart):
    batch, previous, current = map(str, (uuid4(), uuid4(), uuid4()))
    trial = 'trial-1'
    settings = Settings(tmp_path, {})
    context = SimpleNamespace(directory=tmp_path / 'task', bind_experiment=Mock(),
                              describe=lambda: {'experiments': {}})
    batch_dir = entry.batches.folder(context, batch)
    assembled = batch_dir / 'assembled' / previous
    assembled.mkdir(parents=True)
    experiment = {'metadata': {'website': 'fixture'}, 'projects': {'sandbox': ['compose.yaml']},
                  'models': ['original-model']}
    (assembled / 'experiment.yaml').write_text(dump_yaml(experiment))
    (assembled / 'sandbox.compose.yaml').write_text(dump_yaml({
        'services': {'agent': {'image': 'fixture:original'}},
    }))
    entry.batches.write(batch_dir / 'plan.json', {
        'site': 'fixture', 'recipe': 'experiments/renamed.yaml',
        'trials': {trial: {'model': 'original-model', 'harness': 'pi', 'repetition': 1}},
    })
    old = tmp_path / 'old-experiment'
    old.mkdir()
    (old / 'experiment.yaml').write_text(dump_yaml(experiment))
    previous_result = entry.execution.record_path(old)
    entry.batches.write(previous_result, {'state': 'failed', 'checkpoint': 'mini-old'})
    entry.batches.write(entry.batches.attempt_path(context, batch, previous), {'directory': str(old)})
    run = SimpleNamespace(state=Failed(), parameters={
        'entrypoint': str(tmp_path / entry.batches.BRANCH), 'directory': str(context.directory),
        'parameters': {'batch': batch, 'trial': trial},
    })
    monkeypatch.setattr(entry, 'client', lambda _: nullcontext(SimpleNamespace(read_flow_run=lambda _: run)))
    monkeypatch.setattr(entry.batches, 'task_context', lambda _: context)
    monkeypatch.setattr(entry, 'current_settings', lambda: settings)
    monkeypatch.setattr(entry, 'assemble_experiment', Mock(side_effect=AssertionError('Read mutable recipe')))
    events = []

    def render(source, target, settings):
        assert load_yaml(source / 'experiment.yaml') == experiment
        sandbox = load_yaml(source / 'sandbox.compose.yaml')
        assert sandbox['services']['agent']['image'] == 'fixture:original'
        assert sandbox['services']['agent']['volumes'][0]['target'] == '/checkpoints'
        assert 'checkpoints' in sandbox['volumes']
        events.append(('render', target))
        target.mkdir(parents=True)
        (target / 'experiment.yaml').write_text(dump_yaml(experiment))

    monkeypatch.setattr(entry, 'render_compose', render)
    monkeypatch.setattr(entry.operations, 'destroy', lambda directory, _: events.append(('destroy', Path(directory))))
    monkeypatch.setattr(entry.operations, 'up', lambda directory, _: events.append(('up', directory)))
    token = runtime.set(Runtime(str(context.directory), current, settings))
    try:
        run.state = Running()
        with pytest.raises(ValueError, match='finished attempt'):
            entry.prepare_trial.fn(str(context.directory), batch, trial, previous, restart)
        assert events == []
        run.state = Failed()
        target = Path(entry.prepare_trial.fn(str(context.directory), batch, trial, previous, restart))
    finally:
        runtime.reset(token)

    assert previous_result.is_file()
    evidence = entry.batches.read(entry.batches.attempt_path(context, batch, current))
    assert evidence['directory'] == str(target) and 'cleanup_directory' not in evidence
    if restart:
        assert target != old and events == [('render', target), ('destroy', old), ('up', target)]
        assert not entry.execution.record_path(target).exists()
    else:
        assert target == old and events == []


def test_manual_commit_preserves_failure_and_saves_image_before_release(tmp_path, monkeypatch):
    execution = entry.execution
    settings = Settings(tmp_path, {})
    run_id, original = str(uuid4()), str(uuid4())
    (tmp_path / 'experiment.yaml').write_text('metadata:\n  website: kolibri\n')
    stdout = tmp_path / 'stdout.log'
    stdout.write_text('{"exitCode":65,"results":"/results/mini-result"}\n')
    value = {'state': 'failed', 'native_status': 'failed', 'service': 'sandbox/agent',
             'flow_run_id': original, 'reason': 'retry-limit-exhausted', 'checkpoint': 'mini-before',
             'execution': {'execution_status': 'completed', 'stdout': str(stdout), 'process_exit_code': 65}}
    execution.save(tmp_path, value)
    calls = []

    def preserve(directory, service, argv):
        calls.append('preserve')
        assert argv[:2] == ['python3', '-c'] and argv[-1] == 'mini-result'

    def export(directory, service, source, target):
        calls.append('export')
        assert source == '/results/.'
        (Path(target) / 'trajectory.json').write_text('{"info":{"exit_status":"NoBashCompletion"}}')

    def commit(directory, service, settings, *, image):
        calls.append('commit')
        assert image == f'wcs/infer-result/kolibri/{tmp_path.name}'.lower()
        return {'image_id': 'sha256:controlled'}

    def destroy(directory, settings):
        calls.append('destroy')
        assert execution.record_path(directory).is_file()
        assert json.loads(execution.record_path(directory).read_text())['state'] == 'collected'
        return {'reservation_state': 'released'}

    monkeypatch.setattr(execution, 'checkpoint_status', lambda *_: pytest.fail('Manual commit inspected Harness state'))
    monkeypatch.setattr(execution.execute, 'fn', preserve)
    monkeypatch.setattr(execution.copy_out, 'fn', export)
    monkeypatch.setattr(execution, 'current_settings', lambda: settings)
    monkeypatch.setattr(execution.operations, 'commit', commit)
    monkeypatch.setattr(execution.operations, 'destroy', destroy)
    for operation in ('stop', 'up'):
        monkeypatch.setattr(execution.operations, operation, Mock(side_effect=AssertionError(operation)))
    token = runtime.set(Runtime(str(tmp_path), run_id, settings))
    try:
        saved = execution.manual_commit(tmp_path)
        assert execution.manual_commit(tmp_path) == saved
    finally:
        runtime.reset(token)
    assert calls == ['preserve', 'commit', 'export', 'destroy']
    assert saved['manual_commit'] == {'flow_run_id': run_id, 'result': 'mini-result'}
    assert {key: saved[key] for key in value} == {**value, 'state': 'completed'}
    assert saved['release']['reservation_state'] == 'released'
    assert json.loads((Path(saved['trajectory']) / 'trajectory.json').read_text())['info']['exit_status'] == 'NoBashCompletion'

    task = SimpleNamespace(directory=tmp_path / 'task')
    batch = uuid4()
    entry.batches.write(entry.batches.attempt_path(task, batch, run_id), {'directory': str(tmp_path)})
    state = Completed()
    attempt = SimpleNamespace(id=run_id, state=state, state_type=state.type, start_time=None, end_time=None)
    row = entry.batches._attempt_detail(task, batch, attempt)
    assert row['state'] == 'completed' and row['manually_committed']
    assert row['image'] == 'sha256:controlled' and not row['committable']


def test_release_saved_manual_commit_reuses_image(tmp_path, monkeypatch):
    execution = entry.execution
    settings = Settings(tmp_path, {})
    context = SimpleNamespace(directory=tmp_path / 'task')
    batch, prior, current = map(str, (uuid4(), uuid4(), uuid4()))
    record = {'state': 'failed', 'native_status': 'failed', 'service': 'sandbox/agent',
              'commit': {'image_id': 'sha256:original'}, 'manual_commit': {'flow_run_id': prior},
              'trajectory': str(tmp_path / 'trajectory')}
    execution.save(tmp_path, record)
    entry.batches.write(entry.batches.attempt_path(context, batch, prior), {'directory': str(tmp_path)})
    state = Completed()
    attempt = SimpleNamespace(id=prior, state=state, state_type=state.type, start_time=None, end_time=None)
    assert entry.batches._attempt_detail(context, batch, attempt)['state'] == 'cleanup'
    monkeypatch.setattr(entry.batches, 'task_context', lambda _: context)
    monkeypatch.setattr(execution, 'current_settings', lambda: settings)
    monkeypatch.setattr(execution, 'commit_container', Mock(side_effect=AssertionError('Duplicate commit')))
    destroy = Mock(side_effect=[OSError('Docker unavailable'), {'reservation_state': 'released'}])
    monkeypatch.setattr(execution.operations, 'destroy', destroy)
    token = runtime.set(Runtime(str(context.directory), current, settings))
    try:
        with pytest.raises(OSError, match='Docker unavailable'):
            entry.release_trial.fn(context.directory, batch, prior)
        assert json.loads(execution.record_path(tmp_path).read_text()) == record
        saved = entry.release_trial.fn(context.directory, batch, prior)
        assert entry.release_trial.fn(context.directory, batch, prior) == saved
    finally:
        runtime.reset(token)
    assert destroy.call_count == 2
    assert saved == {**record, 'state': 'completed', 'release': {'reservation_state': 'released'}}


@pytest.mark.parametrize('state,committable', [(Failed(), True), (Cancelled(), True), (Running(), False)])
def test_manual_commit_is_available_without_a_harness_result(tmp_path, state, committable):
    task = SimpleNamespace(directory=tmp_path / 'task')
    batch, run_id = uuid4(), uuid4()
    entry.batches.write(entry.batches.attempt_path(task, batch, run_id), {'directory': str(tmp_path)})
    attempt = SimpleNamespace(id=run_id, state=state, state_type=state.type, start_time=None, end_time=None)
    assert entry.batches._attempt_detail(task, batch, attempt)['committable'] is committable


def test_delete_cancelled_trial_retries_cleanup_and_keeps_committed_source(tmp_path, monkeypatch):
    from wcs_task import Task
    from workflows.infer import removal

    batch, previous, current = (uuid4() for _ in range(3))
    trial, sibling = 'trial-1', 'trial-2'
    settings = Settings(tmp_path, {})
    task = Task.initialize(tmp_path / 'workspace/tasks/inference', kind='inference')
    folder = entry.batches.folder(task, batch)
    prefix = f'inference/{batch}/{trial}/'
    old = tmp_path / 'workspace/fixture/committed'
    new = tmp_path / 'workspace/fixture/cancelled'
    other = tmp_path / 'workspace/fixture/running'
    for path in (old, new, other):
        path.mkdir(parents=True)
    commit = old / 'artifacts/containers/sandbox/agent/commit.json'
    entry.batches.write(commit, {'image': 'fixture:committed'})
    for identity, path in ((previous, old), (current, new)):
        task._associate(prefix + str(identity), path)
        entry.batches.write(entry.batches.attempt_path(task, batch, identity), {'directory': str(path)})
    sibling_role = f'inference/{batch}/{sibling}/{uuid4()}'
    task._associate(sibling_role, other)
    plan = {'id': str(batch), 'site': 'fixture', 'trials': {trial: {}, sibling: {}}}
    entry.batches.write(folder / 'plan.json', plan)
    entry.batches.write(folder / 'result.json', {trial: {'state': 'CANCELLED'}, sibling: {'state': 'COMPLETED'}})
    destroy = Mock(side_effect=[OSError('Docker unavailable'), None])
    clean = Mock()
    monkeypatch.setattr(removal.operations, 'destroy', destroy)
    monkeypatch.setattr(removal, 'remove_records', clean)
    runs = [SimpleNamespace(id=identity, parent_task_run_id=None, tags=[]) for identity in (previous, current)]
    detail = {'id': str(current)}

    with pytest.raises(OSError, match='Docker unavailable'):
        entry.batches._delete_trial(task, settings, plan, trial, runs, detail)
    plan = entry.batches.read(folder / 'plan.json')
    assert plan['trials'][trial]['deletion']['attempt'] == str(current)
    assert entry.batches._describe_trial(task, plan, plan['trials'][trial], [], None)['deletable']
    assert entry.batches._delete_trial(task, settings, plan, trial, runs, detail) == {'deleted': True}
    assert commit.is_file() and other.is_dir() and not new.exists()
    assert task.describe()['experiments'] == {prefix + str(previous): str(old), sibling_role: str(other)}
    assert list(entry.batches.read(folder / 'plan.json')['trials']) == [sibling]
    assert list(entry.batches.read(folder / 'result.json')) == [sibling]
    assert not list((folder / 'attempts').glob('*.json'))
    assert [call.args[0] for call in destroy.call_args_list] == [new, new]
    assert clean.call_args.kwargs['run_ids'] == [str(previous), str(current)]


@pytest.mark.parametrize(('endpoints', 'database'), [(True, True), (False, True), (True, False), (False, False)])
def test_contract_ablation_controls_uploaded_files_and_agent_prompt(tmp_path, monkeypatch, endpoints, database):
    from workflows.infer import prepare
    from workflows.infer.task_contract import render_agent_prompt

    settings = Settings(tmp_path, {})
    monkeypatch.setattr(prepare, 'current_settings', lambda: settings)
    task_source = tmp_path / 'docker/websites/fixture/task'
    task_source.mkdir(parents=True)
    (task_source / 'README.md').write_text('Benchmark task')
    experiment = tmp_path / 'experiment'
    exports = experiment / 'exports'
    exports.mkdir(parents=True)
    (experiment / 'experiment.yaml').write_text('metadata: {website: fixture}\n')
    (exports / 'provided_resource_values.json').write_text('{"resources": {"account": "demo"}}')
    sent = {}
    monkeypatch.setattr(prepare.execute, 'fn', Mock())

    def copy_in(directory, service, source, remote):
        if remote.startswith('/tmp/prep/task-inputs/'):
            sent[Path(remote).name] = json.loads(Path(source).read_text())

    staging = tmp_path / 'staging'
    staging.mkdir()
    monkeypatch.setattr(prepare, 'staging', lambda *_: nullcontext((staging, '/tmp/prep')))
    monkeypatch.setattr(prepare.copy_in, 'fn', copy_in)
    inputs = experiment / 'artifacts/inference/task-inputs'
    inputs.mkdir(parents=True)
    names = [('endpoints.json', 'endpoints.json', endpoints, {'endpoints': [{'path': '/demo', 'methods': ['GET']}]}),
             ('schema.json', 'database_schema.json', database, {'tables': [{'name': 'demo', 'columns': []}]})]
    for exported, public, enabled, value in names:
        (inputs / public).write_text('stale public contract')
        if enabled:
            (exports / exported).write_text(json.dumps(value))

    prepared = prepare.prepare_task.fn(str(experiment), 'sandbox/agent', endpoints, database)
    assert prepared['task'] == '/workspace/task/README.md'
    prompt = render_agent_prompt(inputs)
    assert 'accounts.json' in prompt and 'HTTP routes' in prompt and 'persistent PostgreSQL' in prompt
    assert '`http://website.test`' in prompt and '# Required exploration' in prompt
    assert sent['accounts.json']['resources'] == {'account': 'demo'}
    for _, public, enabled, _ in names:
        assert (public in sent) == enabled
        assert (inputs / public).is_file() == enabled
        assert (f'/workspace/task-inputs/{public}' in prompt) == enabled
    assert ('use the endpoint contract as a coverage checklist' in prompt) == endpoints
    assert ('primary keys required by the\ndatabase contract' in prompt) == database
    without_live_reference = render_agent_prompt(inputs, include_live_reference=False)
    assert 'reference' not in without_live_reference.lower()
    assert 'http://website.test:18000' in without_live_reference
    assert 'accounts.json' in without_live_reference
    for _, public, enabled, _ in names:
        assert (f'/workspace/task-inputs/{public}' in without_live_reference) == enabled


@pytest.mark.parametrize('saved_flags', [{}, {'include_endpoints': False, 'include_database_contracts': False,
                                            'include_live_reference': False}])
def test_branch_uses_flags_from_the_immutable_batch_plan(tmp_path, monkeypatch, saved_flags):
    import asyncio

    batch = str(uuid4())
    task = SimpleNamespace(directory=tmp_path)
    plan = {'trials': {'trial-1': {'model': 'demo'}}, 'timeout_seconds': 3600, **saved_flags}
    entry.batches.write(entry.batches.folder(task, batch) / 'plan.json', plan)
    monkeypatch.setattr(entry.batches, 'task_context', lambda _: task)
    monkeypatch.setattr(entry, 'prepare', lambda *_: str(tmp_path / 'experiment'))

    async def run_infer(target, *, task, inference, **kwargs):
        assert target == str(tmp_path / 'experiment')
        assert task.include_endpoints == saved_flags.get('include_endpoints', True)
        assert task.include_database_contracts == saved_flags.get('include_database_contracts', True)
        assert inference.include_live_reference == saved_flags.get('include_live_reference', True)
        return 'submitted'

    monkeypatch.setattr(entry.infer, 'run', run_infer)
    assert asyncio.run(entry.branch.fn(str(tmp_path), batch, 'trial-1', operation='restart')) == 'submitted'


@pytest.mark.parametrize('live_reference', [True, False])
def test_native_session_receives_prompt_after_optional_website_stop(tmp_path, monkeypatch, live_reference):
    execution = entry.execution
    settings = Settings(tmp_path, {})
    record = execution.record_path(tmp_path)
    record.parent.mkdir(parents=True)
    (record.parent / 'model.json').write_text('{"model": "fixture"}')
    staging = tmp_path / 'staging'
    staging.mkdir()
    calls = Mock()
    monkeypatch.setattr(execution, 'current_settings', lambda: settings)
    monkeypatch.setattr(execution.operations, 'stop_project', calls.stop_project)
    monkeypatch.setattr(execution, 'staging', lambda *_: nullcontext((staging, '/tmp/staging')))
    monkeypatch.setattr(execution, 'upload', Mock())
    monkeypatch.setattr(execution, 'run_in_container', Mock(return_value='/tmp/system.md'))
    monkeypatch.setattr(execution, 'checkpoint_status', lambda *_: {
        'checkpoints': {}, 'native': {'status': 'completed'},
    })
    monkeypatch.setattr(execution, 'cancelled', lambda: False)
    monkeypatch.setattr(execution.execute, 'fn', calls.hivekit)
    calls.hivekit.return_value = {'process_exit_code': 0}
    token = runtime.set(Runtime(str(tmp_path), str(uuid4()), settings))
    try:
        completed = execution.execute_session(str(tmp_path), 'sandbox/agent', 3600, 10, record, live_reference)
    finally:
        runtime.reset(token)
    assert completed['state'] == 'executed'
    assert completed['include_live_reference'] == live_reference
    assert [call[0] for call in calls.mock_calls] == (['hivekit'] if live_reference else ['stop_project', 'hivekit'])
    if not live_reference:
        calls.stop_project.assert_called_once_with(str(tmp_path), 'website', settings)
    assert ('`http://website.test`' in (staging / 'agent-v2.md').read_text()) == live_reference
