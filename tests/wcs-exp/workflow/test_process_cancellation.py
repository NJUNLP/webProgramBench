import json
from types import SimpleNamespace
from unittest.mock import Mock
from docker.errors import APIError, NotFound

import pytest
from wcs_resource_manager.ledger import ResourceError
from wcs_exp import workflow_processes, workflow_runtime
from wcs_exp import workflow
from wcs_cli import Settings
from wcs_cli.output import UsageError
from contextlib import contextmanager
from uuid import uuid4


def test_child_cli_and_library_execs_keep_the_submission_owner(tmp_path, monkeypatch):
    monkeypatch.setenv('WCS_WORKFLOW_RUN_ID', 'inherited-root')
    monkeypatch.setenv('WCS_WORKFLOW_DIRECTORY', str(tmp_path/'owner'))
    target = tmp_path/'dependency'
    owner, values = workflow_processes.execution_context(target, {})
    assert owner == tmp_path/'owner'
    assert values['flow_run_id'] == 'inherited-root'
    token = workflow_runtime.runtime.set(workflow_runtime.Runtime(str(tmp_path/'native'), 'native-root', None))
    try:
        owner, values = workflow_processes.execution_context(target, {'task_run_id': 'task'})
        assert owner == tmp_path/'native' and values == {'flow_run_id': 'native-root', 'task_run_id': 'task'}
    finally:
        workflow_runtime.runtime.reset(token)


def test_cancel_marker_rejects_only_the_cancelled_submission(tmp_path):
    root = SimpleNamespace(id='cancelled', parameters={'directory': str(tmp_path)})
    workflow_processes.mark(root)
    with pytest.raises(ResourceError, match='no new exec'):
        workflow_processes.check(tmp_path, {'flow_run_id': 'cancelled'})
    workflow_processes.check(tmp_path, {'flow_run_id': 'another-run'})
    workflow_processes.check(tmp_path, {})


def test_failed_process_control_is_never_confirmed(tmp_path, monkeypatch):
    root = SimpleNamespace(id='root', parameters={'directory': str(tmp_path)})
    record = tmp_path/'logs/exec/exec-ours/attempt.json'
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'workflow': {'flow_run_id': 'root'}, 'exec_id': 'exec',
        'container_id': 'container', 'execution_token': 'exec-ours'}))
    engine = Mock()
    engine.api.exec_inspect.side_effect = [{'Running': False}, {'ExitCode': 127}]
    engine.api.exec_create.return_value = {'Id': 'control'}
    engine.api.exec_start.return_value = b'required process control utility unavailable'
    engine.containers.get.return_value.attrs = {'State': {'Running': True}}
    monkeypatch.setattr(workflow_processes, 'docker_connection', lambda: SimpleNamespace(client=lambda: engine))
    with pytest.raises(ResourceError) as failure:
        workflow_processes.terminate(root)
    assert failure.value.code == 'cancellation_unconfirmed'
    receipt = workflow_processes.receipt(root)
    assert receipt['confirmed'] is False
    engine.close.assert_called_once()


@pytest.mark.parametrize('attached', [True, False])
def test_process_cleanup_uses_busybox_when_the_container_has_no_standalone_shell(attached):
    api = Mock()
    api.exec_create.return_value = {'Id': 'control'}
    message = 'exec: "sh": executable file not found in $PATH'
    api.exec_start.side_effect = [message.encode() if attached else APIError('exec failed', explanation=message),
                                  b'terminated=1']
    api.exec_inspect.side_effect = ([{'ExitCode': 127}] if attached else []) + [{'ExitCode': 0}]
    assert workflow_processes._stop_family(api, 'container', {'e:ours'}) == (b'terminated=1', {'ExitCode': 0})
    arguments = api.exec_create.call_args.args[1]
    assert arguments[:3] == ['/bin/busybox', 'sh', '-c']
    assert arguments[-2:] == ['wcs-cancel-busybox', 'e:ours']


def test_native_hook_failure_still_runs_generic_cleanup(tmp_path, monkeypatch):
    (tmp_path/'.env').write_text('WCS_RESOURCE_STATE_DIR=state\n')
    def fails(*args):
        raise RuntimeError('business hook failed')
    monkeypatch.setattr(workflow_runtime,'load_flow_from_entrypoint',lambda *a,**k:SimpleNamespace(on_cancellation_hooks=[fails]))
    cleaned=[]
    monkeypatch.setattr(workflow, 'cancel_linked_runs', lambda root, settings: cleaned.append('linked'))
    monkeypatch.setattr(workflow_processes,'terminate',lambda root:cleaned.append(root.id))
    class Run(SimpleNamespace):
        def model_copy(self, *, update):
            return Run(**(vars(self)|update))
    run=Run(id='native', parameters={'directory':str(tmp_path),'entrypoint':'flow.py:run',
        'settings_cwd':str(tmp_path),'parameters':{}})
    with pytest.raises(RuntimeError,match='business hook failed'):
        workflow_runtime.cancellation_hooks(None, run, None)
    assert cleaned == ['linked', 'native']


def test_missing_exec_metadata_still_cleans_tagged_descendants(tmp_path, monkeypatch):
    root = SimpleNamespace(id='root', parameters={'directory': str(tmp_path)})
    record = tmp_path/'logs/exec/exec-ours/attempt.json'
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'workflow': {'flow_run_id': 'root'}, 'exec_id': 'gone',
        'container_id': 'container', 'execution_token': 'root/exec-ours'}))
    engine = Mock()
    engine.api.exec_inspect.side_effect = [NotFound('gone'), {'ExitCode': 0}, NotFound('gone')]
    engine.api.exec_create.return_value = {'Id': 'control'}
    engine.api.exec_start.return_value = b'terminated=1'
    engine.containers.get.return_value.attrs = {'State': {'Running': True}}
    monkeypatch.setattr(workflow_processes, 'docker_connection', lambda: SimpleNamespace(client=lambda: engine))
    result = workflow_processes.terminate(root)
    assert result['confirmed'] and result['containers'][0]['result'] == 'terminated=1'
    assert 'e:root/exec-ours' in engine.api.exec_create.call_args.args[1]


def test_subflow_without_submission_scope_is_not_falsely_confirmed(tmp_path, monkeypatch):
    engine = Mock()
    engine.read_flow_run.return_value = SimpleNamespace(parameters={'directory': str(tmp_path)})
    @contextmanager
    def client(settings):
        yield engine
    monkeypatch.setattr(workflow, 'client', client)
    with pytest.raises(UsageError, match='submission run ID'):
        workflow.cancel(str(uuid4()), Settings(tmp_path, {}))
    engine.set_flow_run_state.assert_not_called()
    assert not (tmp_path/'logs').exists()
