import json
import logging

import prefect.artifacts
import pytest
import yaml

from workflows.judge import environment, evaluation, parallel
from workflows.testsuite import static_analysis


@pytest.mark.parametrize(
    'local_status,runner_status,started',
    [(None, None, False), (None, 200, None), (200, None, None), (404, 500, True)],
)
def test_candidate_readiness(tmp_path, monkeypatch, caplog, local_status, runner_status, started):
    restored = tmp_path / 'restored'
    environment.save(tmp_path, {'rendered': str(restored)})
    calls = []

    def execute(directory, service, argv):
        calls.append((directory, service, argv))
        if len(calls) == 1:
            return {}
        path = tmp_path / f'probe-{len(calls)}.log'
        path.write_text(json.dumps(local_status if len(calls) == 2 else runner_status))
        return {'stdout': str(path), 'stderr': str(tmp_path / 'startup.stderr.log')}

    monkeypatch.setattr(environment.execute, 'fn', execute)
    monkeypatch.setattr(environment, 'get_run_logger', lambda: logging.getLogger(__name__))
    if started is None:
        with pytest.raises(RuntimeError, match='readiness probes disagree'):
            environment.application_task.fn(tmp_path, tmp_path)
    else:
        assert environment.application_task.fn(tmp_path, tmp_path)['started'] is started

    assert [(str(directory), service) for directory, service, _ in calls] == [
        (str(restored), 'sandbox/agent'), (str(restored), 'sandbox/agent'), (str(tmp_path), 'runner/runner'),
    ]
    result = environment.context(tmp_path, tmp_path)
    if started is False:
        assert result['reason'] == 'candidate_start_failed'
        assert result['startup_log'] == str(tmp_path / 'startup.stderr.log')
        assert 'both HTTP probes failed' in caplog.text
    else:
        assert 'reason' not in result


@pytest.mark.parametrize('target,base_url', [('golden', 'http://website.test'), ('infer', 'http://website.test:18000')])
def test_selected_publication_is_prepared_and_executed_in_runner(tmp_path, monkeypatch, target, base_url):
    directory = tmp_path / 'judge'
    root = directory / 'workspace/evaluations/attempt'
    rendered = tmp_path / 'target'
    rendered.mkdir()
    (rendered / 'experiment.yaml').write_text('database_password: fixture\n')
    environment.save(root, {'target': target, 'rendered': str(rendered)})
    monkeypatch.setattr(static_analysis, 'database_configuration', lambda _: {'host': 'database'})
    monkeypatch.setattr(evaluation, 'models', lambda _: {'sandbox': {'services': {
        'postgres': {'networks': {'hub': {'ipv4_address': '192.0.2.32'}}},
        'agent': {'environment': {'HIVEKIT_DATABASE': 'fixture', 'HIVEKIT_DATABASE_USER': 'fixture'}},
    }}})
    calls = []

    def execute(directory, service, argv, **kwargs):
        calls.append((service, argv, kwargs))
        if argv[0] == 'python3' and argv[-4] == 'prepare':
            package = root / 'package'
            package.mkdir()
            (package / 'checklist.json').write_text('{"nodes": {}}')
            (package / 'publication.json').write_text('{"identity": "fixture"}')
            (package / 'Redistributable').mkdir()
            (package / 'Redistributable/execute.py').write_text('# fixture\n')
        return {}

    monkeypatch.setattr(evaluation.execute, 'fn', execute)
    monkeypatch.setattr(evaluation, 'reply', lambda _: {'complete': True})
    publication = {'package': 'group/first', 'identity': 'fixture'}
    package = '/workspace/evaluations/attempt/package'
    evaluation.prepare_task.fn(str(directory), str(root), publication, 'runner/runner')
    assert calls == [
        ('runner/runner', ['python3', '-c', evaluation.BUNDLE_HELPER.read_text(), 'prepare',
                          'group/first', 'fixture', package], {}),
        ('runner/runner', ['rm', '-rf', '--', '/opt/wcs/judge-bundle'], {'user': '0'}),
    ]
    assert (root / 'package/Redistributable/execute.py').is_file()
    assert yaml.safe_load((root / 'config.yaml').read_text())['project']['base_url'] == base_url
    assert environment.context(directory, root)['publication'] == 'fixture'
    evaluation.run_package(str(directory), root, 'fixture/model', 'runner/runner')
    assert package + '/Redistributable/execute.py' in calls[2][1]
    assert calls[2][1][calls[2][1].index('--package') + 1] == package


def test_startup_failure_scores_zero_and_completes_group(tmp_path, monkeypatch):
    directory = tmp_path / 'judge'
    root = directory / 'workspace/evaluations/attempt'
    package = root / 'package'
    package.mkdir(parents=True)
    eligible = {
        'source_status': 'passed',
        'rewards': {stage: {'status': 'passed', 'total': 1, 'reward': 1}
                    for stage in ('ui', 'network', 'database')},
        'ui': [{'index': 0, 'status': 'passed'}],
        'network': [{'category': 'response', 'name': 'example', 'status': 'passed'}],
        'database': [{'category': 'database', 'name': 'example', 'status': 'passed'}],
    }
    (package / 'checklist.json').write_text(json.dumps({'nodes': {
        'E000001': {**eligible, 'role': 'setup'},
        'E000002': {**eligible, 'role': 'test'},
        'E000003': {**eligible, 'role': 'test', 'source_status': 'skipped'},
    }}))
    environment.save(root, {'state': 'rendered', 'reason': 'candidate_start_failed',
                            'run_directory': str(root), 'publication': 'test-publication'})
    monkeypatch.setattr(evaluation, 'default_model', lambda *args, **kwargs: 'example/model')
    monkeypatch.setattr(evaluation, 'run_package', lambda *args: pytest.fail('Ran tests against a failed candidate'))
    monkeypatch.setattr(prefect.artifacts, 'create_table_artifact', lambda **kwargs: None)
    monkeypatch.setattr(prefect.artifacts, 'create_link_artifact', lambda **kwargs: None)
    monkeypatch.setattr(parallel, 'current_settings', lambda: None)
    monkeypatch.setattr(parallel.operations, 'destroy', lambda target, settings: None)

    result = evaluation.execute_task.fn(str(directory), str(root), None, 'runner/runner')
    assert result['state'] == 'completed'
    assert result['score']['task_score']['score'] == 0
    assert result['score']['task_score']['total'] == 2
    for stage in ('ui', 'network', 'database'):
        assert result['score']['scores'][stage] == {'passed': 0, 'total': 2, 'reward': 0.0}
    assert (root / 'output/score.json').is_file()

    summary = parallel.release_task.fn(str(directory), str(root))
    plan = {'file': str(tmp_path / 'plan.json'), 'run_id': 'demo', 'website': 'example',
            'generation_task': None, 'target': 'infer'}
    report = parallel.write_report(plan, [{**summary, 'state': 'completed'}])
    assert report['state'] == 'completed'
    assert report['groups'][0]['reason'] == 'candidate_start_failed'
    scope = report.get('score_scope', 'all_test_nodes')
    assert report['score']['task_score'] == result['score']['aggregates'][scope]['task_score']
