from dataclasses import replace
import json
from pathlib import Path

import pytest
from docker.errors import DockerException
from exp_unit_support import populate
from wcs_cli import event_scope
from wcs_exp import operations
from wcs_exp.cli import main
from wcs_resource_manager.ledger import ResourceError

IMAGE = 'sha256:' + 'b' * 64


@pytest.mark.parametrize('state', ['running', 'exited'])
def test_native_commit_has_one_source_and_observable_progress(registered, state):
    directory, settings, client, observation, *_ = registered
    source, _ = populate(registered)
    observation['inventory'] = replace(observation['inventory'], containers=({**source, 'state': state},))
    events = []
    def commit(*args, **kwargs):
        assert any(e['type'].endswith('.progress') and e['data']['phase'] == 'container_commit' for e in events)
        assert kwargs['pause'] is True
        return {'Id': IMAGE}
    client.api.commit.side_effect = commit
    with event_scope('urn:wcs:test', events.append):
        result = operations.commit(directory, 'zeta/worker', settings)
    assert result['image_id'] == IMAGE
    assert json.loads(Path(result['record']).read_text()) == result
    assert json.loads(Path(result['operation']).read_text())['state'] == 'committed'
    client.api.commit.assert_called_once()
    assert not client.containers.get.called


def test_new_failure_does_not_replace_successful_artifact(registered):
    directory, settings, client, *_ = registered
    populate(registered)
    client.api.commit.return_value = {'Id': IMAGE}
    previous = operations.commit(directory, 'zeta/worker', settings)
    client.api.commit.side_effect = DockerException('controlled disconnect')
    with pytest.raises(ResourceError) as error:
        operations.commit(directory, 'zeta/worker', settings)
    assert error.value.code == 'commit_failed'
    assert error.value.data['state'] == 'unknown'
    assert json.loads(Path(previous['record']).read_text()) == previous
    assert Path(error.value.data['operation']).exists()
    assert client.api.commit.call_count == 2


def test_record_publication_failure_preserves_created_image(registered, monkeypatch):
    directory, settings, client, *_ = registered
    populate(registered)
    client.api.commit.return_value = {'Id': IMAGE}
    original = operations._evidence
    def fail(path, value):
        if path.name == 'commit.json':
            raise OSError('controlled record error')
        original(path, value)
    monkeypatch.setattr(operations, '_evidence', fail)
    with pytest.raises(ResourceError) as error:
        operations.commit(directory, 'zeta/worker', settings)
    assert error.value.data['image_id'] == IMAGE
    assert error.value.data['state'] == 'committed_record_failed'
    assert Path(error.value.data['operation']).exists()
    client.api.commit.assert_called_once()


def test_cli_all_outputs_share_one_named_commit(registered, monkeypatch, capsys):
    directory, settings, client, *_ = registered
    populate(registered)
    monkeypatch.chdir(settings.cwd)
    (settings.cwd / '.env').write_text('WCS_RESOURCE_STATE_DIR=state\n')
    client.api.commit.return_value = {'Id': IMAGE}
    output, events = settings.cwd / 'result.json', settings.cwd / 'events.jsonl'
    assert main(['container', 'commit', str(directory), 'zeta/worker', '--image','wcs/infer-result/hours/example','-o', 'human', '-o', 'json=' + str(output), '-o', 'event=' + str(events)]) == 0
    assert IMAGE in capsys.readouterr().out
    document = json.loads(output.read_text())
    assert document['command'] == 'container.commit'
    assert document['data']['image_id'] == IMAGE
    assert document['data']['image']=='wcs/infer-result/hours/example:latest'
    assert client.api.commit.call_args.kwargs['repository']=='wcs/infer-result/hours/example'
    assert client.api.commit.call_args.kwargs['tag']=='latest'
    rows = [json.loads(line) for line in events.read_text().splitlines()]
    assert rows[-1]['data']['result'] == document
    client.api.commit.assert_called_once()


def test_native_repository_parser_preserves_registry_port_and_tag(registered):
    directory,settings,client,*_=registered
    populate(registered)
    client.api.commit.return_value={'Id':IMAGE}
    result=operations.commit(directory,'zeta/worker',settings,image='localhost:5000/team/example:trial')
    assert result['image']=='localhost:5000/team/example:trial'
    assert client.api.commit.call_args.kwargs['repository']=='localhost:5000/team/example'
    assert client.api.commit.call_args.kwargs['tag']=='trial'


def test_foreign_owner_is_not_committed(registered):
    directory, settings, client, observation, *_ = registered
    source, _ = populate(registered)
    observation['inventory'] = replace(observation['inventory'], containers=({**source, 'workspace': '/foreign'},))
    with pytest.raises(ResourceError) as error:
        operations.commit(directory, 'zeta/worker', settings)
    assert error.value.code == 'ownership_mismatch'
    assert not client.api.commit.called


def test_commit_holds_source_lock_until_native_call_finishes(registered):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from wcs_resource_manager.workspace import Workspace
    directory, settings, client, *_ = registered
    populate(registered)
    started, finish, exclusive = Event(), Event(), Event()
    def native(*args, **kwargs):
        started.set()
        assert finish.wait(10)
        return {'Id': IMAGE}
    def close_lock():
        with Workspace(directory, settings) as workspace:
            with workspace.operation():
                exclusive.set()
    client.api.commit.side_effect = native
    with ThreadPoolExecutor(2) as pool:
        pending = pool.submit(operations.commit, directory, 'zeta/worker', settings)
        assert started.wait(10)
        closing = pool.submit(close_lock)
        try:
            assert not exclusive.wait(0.1)
        finally:
            finish.set()
        assert pending.result()['image_id'] == IMAGE
        closing.result()
    assert exclusive.is_set()
