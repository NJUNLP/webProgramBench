"""The worker hook reconstructs the submitted invocation, not the worker cwd."""
from types import SimpleNamespace
from wcs_cli import current_settings
from wcs_exp import workflow_runtime


def test_submitted_native_hooks_receive_invocation_settings_and_root_id(tmp_path,monkeypatch):
    from wcs_exp import workflow, workflow_processes
    monkeypatch.setattr(workflow_processes,'terminate',lambda root: {'confirmed':True})
    linked = []
    monkeypatch.setattr(workflow, 'cancel_linked_runs', lambda root, settings: linked.append((root.id, settings.cwd)))
    (tmp_path/'.env').write_text('WCS_RESOURCE_STATE_DIR=./own-state\n')
    calls=[]
    def check(flow,run,state):
        calls.append(('sync',run.parameters))
        assert current_settings().path('WCS_RESOURCE_STATE_DIR')==tmp_path/'own-state'
        assert workflow_runtime.runtime.get().root_flow_run_id=='native-root'
        assert run.id=='native-root'
    async def asynchronous(flow,run,state):calls.append(('async',run.parameters))
    definition=SimpleNamespace(on_cancellation_hooks=[check,asynchronous])
    monkeypatch.setattr(workflow_runtime,'load_flow_from_entrypoint',lambda *args,**kwargs:definition)
    class Run(SimpleNamespace):
        def model_copy(self,*,update):return Run(**(vars(self)|update))
    run=Run(id='native-root',parameters={'entrypoint':'fixture.py:run','directory':'/explicit/experiment',
        'settings_cwd':str(tmp_path),'parameters':{'service':'custom/worker'}})
    workflow_runtime.cancellation_hooks(None,run,None)
    assert calls==[(kind,{'directory':'/explicit/experiment','service':'custom/worker'}) for kind in ('sync','async')]
    assert linked == [('native-root', tmp_path)]
