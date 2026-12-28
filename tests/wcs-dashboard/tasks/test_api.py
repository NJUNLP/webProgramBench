"""Task HTTP adapters, optional installation and context discovery; no services."""
from pathlib import Path
import shutil
import pytest
from fastapi.testclient import TestClient
from wcs_cli import Settings
from wcs_dashboard import catalog, commands, judge_views, task_views, queries
from wcs_dashboard.app import create_app

pytest.importorskip('wcs_task')
from wcs_task import Task

SCENE = Path(__file__).parent


def completed(app, response):
    assert response.status_code == 202, response.text
    operation = app.state.operations.get(response.json()['id'])
    operation.thread.join()
    return operation.reply


def test_create_discover_reopen_and_invalid_manifest(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as client:
        response = client.post('/api/tasks/create', json={'name': 'My Task'})
        reply = completed(app, response)
        assert reply['exit_code'] == 0
        directory = tmp_path / 'workspace/tasks/My Task'
        assert Task.open(directory).describe()['experiments'] == {}
        (directory / 'evidence.txt').write_text('keep')
        assert completed(app, client.post('/api/tasks/create', json={'name': 'My Task'}))['exit_code'] == 0
        assert (directory / 'evidence.txt').read_text() == 'keep'
        data = client.get('/api/tasks').json()
        assert data['available'] and data['items'][0]['title'] == 'My Task'
        assert client.get('/api/tasks/presentation', params={'directory': str(directory)}).json()['directory'] == str(directory)
        assert client.get('/api/files', params={'directory': str(directory)}).status_code == 200
        broken = tmp_path / 'workspace/tasks/broken'; broken.mkdir()
        (broken / 'task.yaml').write_text('experiments: []')
        assert len(client.get('/api/tasks').json()['items']) == 2
        assert any(item.get('error') for item in client.get('/api/tasks').json()['items'])
        assert client.get('/api/tasks/presentation', params={'directory': str(broken)}).status_code == 400


def test_task_presentation_reads_bindings_once_per_request(tmp_path, monkeypatch):
    task = Task.initialize(tmp_path / 'judge', kind='judge')
    read = Task._read
    reads = []

    def counted(instance):
        reads.append(instance.directory)
        return read(instance)

    monkeypatch.setattr(Task, '_read', counted)
    assert task_views.presentation(tmp_path, 'judge')['kind'] == 'judge'
    assert reads == [task.directory]


def test_judge_task_dispatches_existing_workflows(tmp_path, monkeypatch):
    import wcs_task.workflow

    calls = []

    def submit(entrypoint, directory, parameters, settings, *, detach):
        calls.append((entrypoint, directory, parameters, detach))
        return {'run_id': 'evaluation'}, 0

    monkeypatch.setattr(wcs_task.workflow, 'run', submit)
    app = create_app(tmp_path)
    with TestClient(app) as client:
        reply = completed(app, client.post('/api/tasks/create', json={'name': 'judge', 'kind': 'judge'}))
        assert reply['exit_code'] == 0
        directory = tmp_path / 'workspace/tasks/judge'
        assert Task.open(directory).describe()['kind'] == 'judge'
        assert client.get('/api/tasks').json()['items'][0]['kind'] == 'judge'
        publications = [{'package': 'origin/package', 'identity': 'package'}]
        runner = {'runner_image': 'wcs/judge-bundle/site/20261222-173000:latest', 'runner_image_id': 'sha256:fixture'}
        image = 'wcs/infer-result/site/trial:latest'
        for target in (image, None):
            response = client.post('/api/tasks/judging', json={
                'directory': str(directory), **runner, 'publications': publications,
                'image': target, 'model': 'deepseek-direct',
            })
            assert completed(app, response)['exit_code'] == 0
        general = Task.initialize(tmp_path / 'workspace/tasks/general')
        assert client.get('/api/tasks/judging', params={'directory': str(general.directory)}).status_code == 400
    parameters = {**runner, 'publications': publications,
                  'options': {'execution': {'model': 'deepseek-direct'}}}
    assert calls == [
        ('workflows/tasks/multi-judge.py:run', directory, {**parameters, 'image': image}, True),
        ('workflows/tasks/multi-judge.py:reference', directory, parameters, True),
    ]


def test_judge_snapshot_uses_latest_group_attempts_and_written_score(tmp_path, monkeypatch):
    from contextlib import nullcontext
    import json
    from types import SimpleNamespace
    from uuid import UUID, uuid4

    directory = tmp_path / 'judge'
    infer, golden, unrelated, parent = [uuid4() for _ in range(4)]
    entrypoint = str(tmp_path / 'workflows/tasks/multi-judge.py')
    runs = [
        {'run_id': str(identity), 'entrypoint': source, 'state_type': state,
         'parameters': {'generation_task': 'workspace/tasks/generate'}, 'created': '2026-12-14T12:00:00Z'}
        for identity, source, state in (
            (infer, entrypoint + ':run', 'FAILED'),
            (golden, entrypoint + ':reference', 'COMPLETED'),
            (unrelated, str(tmp_path / 'workflows/tasks/multi-infer.py:run'), 'RUNNING'),
        )
    ]
    for identity in (infer, golden):
        root = directory / 'output/evaluations' / str(identity)
        root.mkdir(parents=True)
        (root / 'plan.json').write_text(json.dumps({'groups': [{'role': 'group-1'}, {'role': 'group-2'}]}))
        if identity == golden:
            (root / 'result.json').write_text(json.dumps({
                'score_scope': 'all_nodes',
                'groups': [{'role': role, 'state': 'completed'} for role in ('group-1', 'group-2')],
                'score': {'task_score': {'score': 0.0, 'perfect': 0, 'total': 8}},
            }))
    monkeypatch.setattr(judge_views.workflow, 'list_runs', lambda *args, **kw: {'runs': runs})
    monkeypatch.setattr(judge_views, 'client', lambda settings: nullcontext(None))

    def child_runs(connection, ids, *, include_retries=True):
        if not include_retries:
            assert ids == [infer]
            return [SimpleNamespace(id=parent)]
        assert set(ids) == {infer, parent}
        return [
            SimpleNamespace(id=UUID(int=index), created=index, state_type=SimpleNamespace(value=state),
                            parameters={'parameters': {'plan': {'run_id': str(infer)}, 'role': role}})
            for index, (role, state) in enumerate((
                ('group-1', 'FAILED'), ('group-2', 'COMPLETED'), ('group-1', 'RUNNING'),
            ))
        ]

    monkeypatch.setattr(judge_views.workflow, 'child_runs', child_runs)
    running, scored = judge_views.snapshot(directory, Settings(tmp_path, {}))
    assert running['state'] == 'RUNNING' and running['native_state'] == 'FAILED'
    assert running['groups'] == {'completed': 1, 'total': 2, 'failed': 0}
    assert running['score'] is None
    assert scored['state'] == 'COMPLETED' and scored['score']['score'] == 0.0
    assert scored['groups'] == {'completed': 2, 'total': 2, 'failed': 0}


def test_judge_group_progress_keeps_all_eligible_nodes_in_denominator(tmp_path):
    from AutoTestSuiteV2.shared.lib_io import write_json

    root = tmp_path / 'evaluation'
    stages = ('ui', 'network', 'database')
    reference = {'role': 'test', 'source_status': 'passed',
                 'rewards': {stage: {'status': 'passed', 'reward': 1, 'total': stage == 'ui'} for stage in stages},
                 'ui': [{'index': 0, 'status': 'passed'}], 'network': [], 'database': []}
    write_json(root / 'package/checklist.json', {'nodes': {'E1': reference, 'E2': reference}})
    summary = root / 'output/summary.json'
    write_json(summary, {'execution_count': 2, 'executions': [{'efg_node': 'E1'}]})
    write_json(root / 'output/nodes/E1/testsuite_result.json', {'status': 'passed', 'ui': {'steps': [{'step': 1, 'status': 'passed'}]}})
    progress, score, provisional = judge_views.execution_progress({'run_directory': str(root)})
    assert progress == {'completed': 1, 'total': 2}
    assert provisional and (score['perfect'], score['total'], score['score']) == (1, 2, 0.5)
    write_json(root / 'output/nodes/E2/testsuite_result.json', {'status': 'error'})
    write_json(summary, {'execution_count': 2, 'executions': [{'efg_node': 'E1'}, {'efg_node': 'E2'}]})
    _, score, _ = judge_views.execution_progress({'run_directory': str(root)})
    assert (score['perfect'], score['total'], score['score']) == (1, 2, 0.5)


def test_judge_group_removal_route_is_scoped_to_the_task(tmp_path, monkeypatch):
    from uuid import uuid4
    from workflows.judge import group_management

    directory = Task.initialize(tmp_path / 'workspace/tasks/judge', kind='judge').directory
    general = Task.initialize(tmp_path / 'workspace/tasks/general').directory
    run_id = uuid4()
    source = tmp_path / 'workflows/judge/inputs.py'
    source.parent.mkdir(parents=True)
    source.touch()
    calls = []

    def remove(target, identity, roles, settings, entrypoints):
        calls.append((target, identity, roles))
        assert str(tmp_path / judge_views.ENTRYPOINTS['infer']) in entrypoints
        return {'deleted': roles, 'errors': []}

    monkeypatch.setattr(group_management, 'remove', remove)
    with TestClient(create_app(tmp_path)) as client:
        url = f'/api/tasks/judging/{run_id}/groups'
        result = client.request('DELETE', url, json={'directory': str(directory), 'roles': ['group-1', 'group-1']})
        assert result.status_code == 200 and result.json() == {'deleted': ['group-1'], 'errors': []}
        assert client.request('DELETE', url, json={'directory': str(general), 'roles': ['group-1']}).status_code == 400
    assert calls == [(directory, run_id, ['group-1'])]


def test_cli_adapter_rebases_source_and_forwards_once(tmp_path, monkeypatch):
    from wcs_cli import current_settings
    Task.initialize(tmp_path / 'task')
    seen = []
    def bind(self, name, source):
        seen.append((name, source, current_settings().cwd))
        return {'name': name, 'directory': str(source)}
    monkeypatch.setattr(Task, 'bind_experiment', bind)
    result = commands.prepare('wcs-task', ['experiment', 'bind', 'task', 'analysis', 'rendered'], tmp_path).run()
    assert result['exit_code'] == 0
    assert seen == [('analysis', tmp_path / 'rendered', tmp_path)]
    assert 'analysis' in commands.human('wcs-task', result['result'])


def test_inference_preview_pages_published_logs_for_the_selected_attempt(tmp_path, monkeypatch):
    import json
    from contextlib import nullcontext
    from types import SimpleNamespace
    from uuid import uuid4
    from wcs_dashboard import inference_views
    from workflows.infer import batches, log_preview

    task = Task.initialize(tmp_path / 'workspace/tasks/infer', kind='inference')
    run_id, batch, unrelated = (uuid4() for _ in range(3))
    experiment = tmp_path / 'workspace/ckan/infer_fixture'
    task._associate('native', experiment)
    batches.write(batches.attempt_path(task, batch, run_id), {'directory': str(experiment)})
    for ordinal, (session, owner) in enumerate((('mini-first', run_id), ('mini-resume', run_id), ('mini-other', unrelated))):
        execution = task.directory / 'logs/exec' / str(ordinal)
        batches.write(execution / 'attempt.json', {'directory': str(experiment), 'service': 'sandbox/agent',
                                                  'workflow': {'flow_run_id': str(owner)}})
        (execution / 'stdout.log').write_text(json.dumps({'results': '/results/' + session}) + '\n')
        log = experiment / 'artifacts/inference/trajectory' / session / 'trajectory.json.log'
        log.parent.mkdir(parents=True)
        log.write_bytes(b'earlier\n' + b'x' * log_preview.PAGE_BYTES + b'\x1b[31merror at the end\x1b[0m')
    source = tmp_path / 'workflows/infer/batches.py'
    source.parent.mkdir(parents=True)
    source.touch()
    run = SimpleNamespace(work_queue_name=batches.queue_name(task), parameters={
        'directory': str(task.directory), 'entrypoint': str(tmp_path / batches.BRANCH),
        'parameters': {'batch': str(batch), 'operation': 'infer'},
    })
    monkeypatch.setattr(inference_views, '_load', lambda *_: batches)
    monkeypatch.setattr(inference_views, 'client', lambda _: nullcontext(SimpleNamespace(read_flow_run=lambda _: run)))
    with TestClient(create_app(tmp_path)) as client:
        url = f'/api/tasks/inference/{run_id}/harness-logs'
        params = {'directory': str(task.directory)}
        response = client.get(url, params=params)
        assert response.status_code == 200, response.text
        log = response.json()
        assert log['session'] == 'mini-resume' and log['newer_end'] is None
        assert [row['id'] for row in log['sessions']] == ['mini-first', 'mini-resume']
        assert log['content'].endswith('error at the end') and '\x1b' not in log['content']
        earlier = client.get(url, params={**params, 'session': 'mini-first', 'end': log['older_end']}).json()
        assert earlier['content'].startswith('earlier') and earlier['older_end'] is None
        assert client.get(url, params={**params, 'session': 'mini-other'}).status_code == 404
        assert client.get(url, params={**params, 'session': '../secrets'}).status_code == 404


def test_destroy_task_experiments_keeps_associations_and_reports_blockers(tmp_path, monkeypatch):
    from wcs_exp import operations
    from wcs_resource_manager.ledger import ResourceError

    task = Task.initialize(tmp_path / 'workspace/tasks/parallel')
    provider, consumer, blocked, unrelated = (
        tmp_path / 'workspace/fixture' / name for name in ('provider', 'consumer', 'blocked', 'unrelated')
    )
    for directory in (provider, consumer, blocked, unrelated):
        directory.mkdir(parents=True)
        (directory / 'artifact.json').write_text('{}')
    task._associate('analysis', provider)
    task._associate('group-1', provider)
    task._associate('group-2', consumer)
    task._associate('group-3', blocked)
    original = task.path.read_bytes()
    attempts = []
    released = set()

    def destroy(directory, settings):
        attempts.append(directory)
        assert settings.cwd == tmp_path
        if directory in released:
            return {'reservation_state': 'released', 'already_released': True}
        if directory == blocked or (directory == provider and consumer not in released):
            raise ResourceError('cleanup_blocked', 'External consumers remain', conflict=True)
        released.add(directory)
        return {'reservation_state': 'released'}

    monkeypatch.setattr(operations, 'destroy', destroy)
    app = create_app(tmp_path)
    with TestClient(app) as client:
        response = client.post('/api/tasks/experiments/destroy', json={'directory': str(task.directory)})
        reply = completed(app, response)
        data = reply['result']['data']
        assert (data['destroyed'], data['total']) == (2, 3)
        assert reply['result']['status'] == 'error'
        assert reply['result']['errors'] == [{
            'code': 'cleanup_blocked', 'message': 'group-3 · External consumers remain',
        }]
        assert attempts == [provider, consumer, blocked, provider, blocked, blocked]
        assert data['experiments'][0]['roles'] == ['analysis', 'group-1']
        with client.stream('GET', response.json()['events_url']) as stream:
            assert 'task_experiments_destroy' in stream.read().decode()
    assert task.path.read_bytes() == original
    for directory in (provider, consumer, blocked, unrelated):
        assert (directory / 'artifact.json').read_text() == '{}'


def test_stop_task_experiments_skips_released_and_continues_on_error(tmp_path, monkeypatch):
    from wcs_exp import operations
    from wcs_resource_manager.ledger import ResourceError

    task = Task.initialize(tmp_path / 'workspace/tasks/parallel')
    active, released, missing, other = (tmp_path / name for name in ('active', 'released', 'missing', 'other'))
    for role, directory in [('group-1', active), ('analysis', active), ('released', released), ('missing', missing)]:
        task._associate(role, directory)
    original = task.path.read_bytes()
    monkeypatch.setattr(task_views, 'registered_workspaces', lambda settings: {
        'batches': [{'directory': str(path), 'reservation_state': phase}
                    for path, phase in [(active, 'reserved'), (released, 'released'), (other, 'reserved')]],
    })
    calls = []

    def stop(directory, settings):
        calls.append(directory)
        if directory == missing:
            raise ResourceError('reservation_not_found', 'Missing reservation')
        return {'reservation_state': 'reserved'}

    monkeypatch.setattr(operations, 'stop', stop)
    app = create_app(tmp_path)
    with TestClient(app) as client:
        reply = completed(app, client.post('/api/tasks/experiments/stop', json={'directory': str(task.directory)}))
    assert calls == [active, missing]
    assert reply['result']['status'] == 'error'
    data = reply['result']['data']
    assert (data['stopped'], data['total'], data['skipped']) == (1, 2, 1)
    assert data['experiments'][1]['result']['data']['reservation_state'] == 'released'
    assert reply['result']['errors'] == [{
        'code': 'reservation_not_found', 'message': 'missing · Missing reservation',
    }]
    assert task.path.read_bytes() == original


def test_workflow_context_filter_preserves_native_schema_and_default(tmp_path):
    folder = tmp_path / 'workflows'; folder.mkdir()
    shutil.copyfile(SCENE / 'inputs/flows.py', folder / 'flows.py')
    tasks = catalog.tasks(tmp_path, 'task')
    experiments = catalog.tasks(tmp_path, 'experiment')
    assert [t['title'] for t in tasks] == ['Task 环境检查']
    assert [t['title'] for t in experiments] == ['仅实验可见']
    assert len(catalog.tasks(tmp_path)) == 2
    assert tasks[0]['fields'][0]['widget'] == 'experiment'
    assert tasks[0]['fields'][0]['default'] == 'analysis'
    assert tasks[0]['fields'][1]['default'] == 'ready'
    assert tasks[0]['children'][0]['kind'] == 'task'
    with TestClient(create_app(tmp_path)) as client:
        assert client.get('/api/catalog').json()['tasks'][0]['context'] == 'experiment'
        assert client.get('/api/catalog?context=task').json()['tasks'][0]['context'] == 'task'


def test_task_submission_uses_optional_native_wrapper_and_parameters(tmp_path, monkeypatch):
    import wcs_task.workflow
    task = Task.initialize(tmp_path / 'workspace/tasks/check')
    calls = []
    def submit(entrypoint, directory, parameters, settings, *, detach):
        calls.append((entrypoint, directory, parameters, settings.cwd, detach))
        return {'run_id': 'controlled-run', 'directory': str(directory)}, 0
    monkeypatch.setattr(wcs_task.workflow, 'run', submit)
    app = create_app(tmp_path)
    with TestClient(app) as client:
        reply = completed(app, client.post('/api/workflows', json={'context': 'task',
            'directory': 'workspace/tasks/check', 'entrypoint': 'flows.py:check', 'parameters': {'message': 'changed'}}))
        assert reply['exit_code'] == 0 and reply['result']['data']['run_id'] == 'controlled-run'
        assert calls == [('flows.py:check', task.directory, {'message': 'changed'}, tmp_path, True)]


def test_optional_module_absent_keeps_dashboard_experiment_interfaces(tmp_path, monkeypatch):
    from wcs_cli.output import UsageError
    monkeypatch.setattr(task_views, 'available', lambda: False)
    def missing(): raise UsageError('Task extra not installed')
    monkeypatch.setattr(commands, 'task_module', missing)
    with TestClient(create_app(tmp_path)) as client:
        assert client.get('/api/tasks').json() == {'available': False, 'items': []}
        assert client.get('/api/context').status_code == 200
        assert client.get('/api/catalog').status_code == 200
        assert client.post('/api/tasks/create', json={'name': 'test'}).status_code == 400


def test_experiment_creation_links_only_after_native_success(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from wcs_exp.results import document
    from wcs_recipe.yaml_io import load_yaml
    root = tmp_path / 'experiments'; root.mkdir()
    (root / 'site.yaml').write_text('metadata: {website: example}\nprojects: {site: [compose.yaml]}\n')
    (root / 'compose.yaml').write_text('services: {web: {image: busybox:1.36}}\n')
    calls = []
    def prepare(package, argv, cwd, *, settings):
        calls.append((package, argv))
        return SimpleNamespace(run=lambda observer: {'exit_code': 0, 'result': document('fixture', 'ok', {})})
    monkeypatch.setattr(catalog, 'prepare', prepare)
    action = catalog.Creation({'recipe': 'site.yaml', 'purpose': 'generate', 'start': False,
        'task_directory': str(tmp_path / 'task'), 'task_role': 'analysis'}, Settings(tmp_path, {}))
    assert action.run()['exit_code'] == 0
    assert [package for package, _ in calls] == ['wcs-recipe', 'wcs-recipe', 'wcs-resource-manager', 'wcs-task']
    assert calls[-1][1] == ['experiment', 'bind', str(tmp_path / 'task'), 'analysis', str(action.directory)]
    assert 'task_directory' not in load_yaml(action.definition)


def test_task_command_evidence_does_not_assume_ground(tmp_path):
    (tmp_path / 'stdout.log').write_text('done')
    result = queries.execution_jobs([{'directory': '/other/experiment', 'service': 'custom/worker',
        'stdout': str(tmp_path / 'stdout.log'), 'process_exit_code': 0}])
    assert result['jobs'][0]['label'] == 'experiment · custom/worker'
    assert result['jobs'][0]['status'] == 'ok'
    assert str(tmp_path / 'stdout.log') in result['jobs'][0]['files']


def test_task_can_query_experiments_after_model_catalog_changes(tmp_path, monkeypatch):
    from wcs_recipe.yaml_io import dump_yaml

    experiments = tmp_path / 'experiments'
    experiments.mkdir()
    model_file = experiments / 'models.yaml'
    model_file.write_text('providers: {current: {models: {analysis: {}, execution: {}}}}\n')
    fixtures = {
        'legacy': ['retired', 'execution'],
        'hours': ['execution', 'analysis'],
    }
    batches = []
    for name, models in fixtures.items():
        directory = tmp_path / 'workspace' / name
        directory.mkdir(parents=True)
        (directory / 'experiment.yaml').write_text(dump_yaml({
            'metadata': {'website': name, 'purpose': 'generate'}, 'models': models,
        }))
        batches.append({'directory': str(directory), 'projects': [],
                        'reservation_state': 'released' if name == 'legacy' else 'reserved'})
    task = Task.initialize(tmp_path / 'workspace/tasks/normal')
    task._associate('analysis', tmp_path / 'workspace/hours')
    monkeypatch.setattr(queries, 'registered_workspaces',
                        lambda settings: {'batches': batches, 'resources': [], 'borrowings': []})

    with TestClient(create_app(tmp_path)) as client:
        task_data = client.get('/api/tasks/presentation', params={'directory': str(task.directory)}).json()
        listing = client.get('/api/experiments').json()
        assert listing['exit_code'] == 0
        rows = {row['directory']: row for row in listing['result']['data']['batches']}
        assert rows[task_data['experiments']['analysis']]['website'] == 'hours'
        assert rows[str(tmp_path / 'workspace/legacy')]['model_refs'] == fixtures['legacy']

        bound = client.get('/api/experiments/presentation', params={'directory': task_data['experiments']['analysis']})
        assert bound.status_code == 200
        assert [model['value'] for model in bound.json()['models']] == fixtures['hours']
        legacy = client.get('/api/experiments/presentation', params={'directory': 'workspace/legacy'})
        assert legacy.status_code == 200
        assert legacy.json()['model_refs'] == fixtures['legacy']
        assert legacy.json()['models'] == []

        model_file.unlink()
        assert client.get('/api/experiments').json()['exit_code'] == 0


def test_task_jobs_route_uses_native_execution_evidence(tmp_path, monkeypatch):
    from wcs_dashboard import app as module
    (tmp_path / 'stdout.log').write_text('done')
    monkeypatch.setattr(module.workflow, 'status', lambda run_id, settings: {'remote_executions': [{
        'directory': '/experiment', 'service': 'tools/runner', 'stdout': str(tmp_path / 'stdout.log'),
        'process_exit_code': 0}]})
    with TestClient(create_app(tmp_path)) as client:
        reply = client.get('/api/jobs', params={'directory': 'task', 'context': 'task', 'run_id': 'run'}).json()
        assert reply['exit_code'] == 0
        assert reply['result']['data']['jobs'][0]['label'] == 'experiment · tools/runner'


def test_lazy_task_import_reports_optional_installation(monkeypatch):
    import sys
    from wcs_cli.output import UsageError
    monkeypatch.setitem(sys.modules, 'wcs_task', None)
    with pytest.raises(UsageError, match='uv sync --extra task'):
        commands.task_module()


def test_optional_workflow_import_does_not_break_base_discovery(tmp_path, monkeypatch):
    import sys
    from prefect.exceptions import ScriptError
    folder = tmp_path / 'workflows'; folder.mkdir()
    (folder / 'optional.py').write_text('from wcs_task import Task\n')
    (folder / 'base.py').write_text('from prefect import flow\nfrom wcs_exp.workflow_metadata import display\n'
        '@display(top_level=True)\n@flow\ndef base(directory: str): pass\n')
    monkeypatch.setitem(sys.modules, 'wcs_task', None)
    assert [item['name'] for item in catalog.tasks(tmp_path, 'experiment')] == ['base']
    # An unrelated missing dependency is still reported, rather than hidden.
    (folder / 'broken.py').write_text('import missing_other_dependency_for_test\n')
    with pytest.raises(ScriptError):
        catalog.tasks(tmp_path, 'experiment')


def test_task_strings_and_placeholders_match_between_languages():
    import json, re
    root = Path(__file__).resolve().parents[3] / 'packages/wcs-dashboard/web/public/i18n'
    zh, en = [json.loads((root / (locale + '.json')).read_text())['tasks'] for locale in ('zh_CN', 'en_US')]
    assert zh.keys() == en.keys()
    for key in zh:
        assert zh[key] and en[key]
        assert set(re.findall(r'{{\s*(\w+)\s*}}', zh[key])) == set(re.findall(r'{{\s*(\w+)\s*}}', en[key]))


def test_inference_preset_library_is_task_scoped(tmp_path, monkeypatch):
    from wcs_dashboard import inference_views
    from workflows.infer import batches

    one = Task.initialize(tmp_path / 'workspace/tasks/one', kind='inference')
    two = Task.initialize(tmp_path / 'workspace/tasks/two', kind='inference')
    source = tmp_path / 'workflows/infer/batches.py'
    source.parent.mkdir(parents=True)
    source.touch()
    monkeypatch.setattr(inference_views, '_load', lambda *_: batches)
    monkeypatch.setattr(batches, 'available', lambda _: [])
    with TestClient(create_app(tmp_path)) as client:
        url = '/api/tasks/inference'
        preset = {'name': '  Baseline  ', 'models': [{'model': 'a'}, {'model': 'b', 'repetitions': 2}]}
        created = client.put(url + '/presets', json={'directory': str(one.directory), 'preset': preset})
        assert created.status_code == 200, created.text
        saved = created.json()
        assert saved == {'id': saved['id'], 'name': 'Baseline',
                         'models': [{'model': 'a', 'repetitions': 1}, {'model': 'b', 'repetitions': 2}]}
        options = lambda task: client.get(url + '/options', params={'directory': str(task.directory)}).json()
        assert options(one)['presets'] == [saved] and options(two)['presets'] == []
        edited = {**saved, 'name': 'Renamed'}
        assert client.put(url + '/presets', json={'directory': str(one.directory), 'preset': edited}).json() == edited
        assert options(one)['presets'] == [edited]
        assert client.delete(url + '/presets/' + saved['id'], params={'directory': str(one.directory)}).status_code == 200
        assert options(one)['presets'] == []
