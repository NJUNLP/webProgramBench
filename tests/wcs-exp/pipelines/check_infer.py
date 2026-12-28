"""Controlled native-command boundaries; no paid model or Docker effects."""
import asyncio
from contextlib import nullcontext
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
from prefect import flow
from wcs_cli import Settings, load_settings
from wcs_cli.settings import invocation_settings
from wcs_exp.workflow_runtime import runtime,Runtime
from wcs_exp.workflow_tasks import TaskExecutionError
import importlib.util
import sys
_execution_spec=importlib.util.spec_from_file_location('controlled_native_inference',Path(__file__).resolve().parents[3]/'workflows/infer/execution.py')
execution=importlib.util.module_from_spec(_execution_spec)
sys.modules[_execution_spec.name]=execution
_execution_spec.loader.exec_module(execution)
from workflows.pipelines import infer
from workflows.llm.infer import compile_model


def exercise_inference(output):
    results=[]
    cases = {
        'completed': [(7, 'completed', 1)],
        'resumed': [(137, None, 10), (0, 'completed', 2)],
        'timeout': [(124, 'timeout', 120)],
        'cancelled': [(143, 'cancelled', 2)],
        'invalid': [(0, None, 1)],
        'limit': [(137, None, 1)] * 11,
        'disabled': [(137, None, 1)],
    }
    for case, attempts in cases.items():
        directory=output/('native-infer-'+case);directory.mkdir(parents=True,exist_ok=True)
        (directory/'experiment.yaml').write_text('metadata:\n  website: hours\nmodels: [first]\n')
        configured=directory/'artifacts/inference/model.json'
        configured.parent.mkdir(parents=True,exist_ok=True)
        model_config={'model':'test/first'}
        if case in ('resumed', 'limit'):
            model_config['harness_instructions_enabled']='chrome,database,mailu,runtime'
        configured.write_text(json.dumps(model_config))
        calls=[]
        prompt_output=directory/'prompt.stdout'
        prefix='/workspace/.wcs-agent.md' if case=='completed' else ''
        prompt_output.write_text(prefix)
        timeout_seconds=120
        clock=1000
        pending=iter(attempts+[(0, 'completed', 1)] if case=='limit' else attempts)
        latest_status=None
        checkpoint='mini-fixture'
        settings=load_settings(directory)
        run_id=str(uuid4())
        settings_token=invocation_settings.set(settings)
        token=runtime.set(Runtime(str(directory),run_id,settings))
        record=directory/'artifacts/containers/sandbox/agent/commit.json'
        def native(directory,service,argv):
            nonlocal clock, latest_status
            if argv[:2]==['/bin/sh','-ec']:
                assert argv[-2:]==['/tmp/prompt/apply_system_prompt.py','/tmp/prompt/agent-v2.md']
                calls.append('system-prompt')
                return {'stdout': str(prompt_output)}
            calls.append(argv)
            if len(calls)==2:
                expected=['hivekit-agent','run','--task','/workspace/task/README.md','--timeout','120']
                if prefix:
                    expected.extend(['--system-message-file', prefix])
            else:
                expected=['hivekit-agent','resume','--session',checkpoint,'--timeout',
                          str(1120-clock),'--no-system-message']
            if 'harness_instructions_enabled' in model_config:
                expected=['env','HIVEKIT_HARNESS_INSTRUCTIONS_ENABLED=chrome,database,mailu,runtime',*expected]
            assert argv==expected
            code, latest_status, elapsed=next(pending)
            clock+=elapsed
            value={'service':service,'execution_status':'completed','process_exit_code':code,'stdout':str(Path(directory)/'stdout'),'stderr':str(Path(directory)/'stderr')}
            Path(value['stdout']).write_text(json.dumps({'results': '/results/mini-result'})+'\n')
            if code:raise TaskExecutionError(value,1)
            return value
        def evidence(directory,service,result_name=''):
            if not result_name and len(calls)==1:
                return {'checkpoints': {'mini-stale': True}}
            available={'mini-stale': True}
            if case!='invalid':
                available[checkpoint]=True
            return {'checkpoints': available, 'native': {'status': latest_status}}
        def commit(*args,**kwargs):
            assert kwargs['image']=='wcs/infer-result/hours/'+directory.name
            calls.append('commit');record.parent.mkdir(parents=True,exist_ok=True)
            value={'image_id':'sha256:controlled-'+case,'image':kwargs['image']+':latest','record':str(record)}
            record.write_text(json.dumps(value));return value
        def stop(*args):calls.append('stop')
        def destroy(*args):
            assert record.exists() and calls[-1]=='trajectory-export'
            calls.append('destroy');return {'reservation_state':'released'}
        def copy(*args):calls.append('trajectory-export');return {}
        @flow(persist_result=False)
        async def run():
            options={'max_retries': 0} if case=='disabled' else {}
            value=await execution.run(str(directory), timeout_seconds=timeout_seconds, **options)
            saved=execution.collect(str(directory)) if value['state']=='executed' else None
            return value,saved
        try:
            with (patch.object(execution.execute,'fn',native),
                  patch.object(execution,'checkpoint_status',evidence),
                  patch.object(execution,'time',SimpleNamespace(time=lambda:clock,sleep=lambda _: None)),
                  patch.object(execution,'staging',return_value=nullcontext((directory,'/tmp/prompt'))),
                  patch.object(execution,'upload') as upload,
                  patch.object(execution.operations,'stop',stop),
                  patch.object(execution.operations,'commit',commit),
                  patch.object(execution.operations,'destroy',destroy),patch.object(execution.copy_out,'fn',copy)):
                value,saved=asyncio.run(run())
                assert value['deadline']==1120
                assert value['exit_code']==attempts[-1][0]
                assert calls[0]=='system-prompt' and upload.call_count==3
                assert value['resumes']==len(attempts)-1
                if case in ('completed','resumed'):
                    assert calls[-4:]==['stop','commit','trajectory-export','destroy']
                    assert saved['state']=='completed'
                    assert saved['release']['reservation_state']=='released'
                    assert saved['container_workspace']=='/workspace' and saved['container_results']=='/results'
                    before=len(calls)
                    again=asyncio.run(infer.run(str(directory)))
                    assert again==saved and len(calls)==before
                else:
                    assert value['state']=={'timeout':'timed_out','cancelled':'cancelled','invalid':'failed',
                                            'limit':'failed','disabled':'failed'}[case]
                    assert len(calls)==len(attempts)+1 and not record.exists() and execution.previous(directory) is None
                    try:
                        execution.collect_task.fn(str(directory), 'sandbox/agent')
                    except RuntimeError:
                        pass
                    else:
                        raise AssertionError('Incomplete inference was accepted by collect')
                if case in ('limit','disabled'):
                    assert value['reason']=='retry-limit-exhausted' and value['checkpoint']==checkpoint
                if case=='limit':
                    continuation=runtime.set(Runtime(str(directory),str(uuid4()),settings))
                    try:
                        resumed=execution.execute_task.fn(str(directory),'sandbox/agent',300,20)
                    finally:
                        runtime.reset(continuation)
                    assert resumed['state']=='executed' and resumed['resumes']==11
                    assert resumed['deadline']==1120 and resumed['retry_limit']==20
                    assert resumed['max_retries']==10 and upload.call_count==3
                    assert not record.exists()
                results.append({'case':case,'state':saved['state'] if saved else value['state'],
                                'image_retained':record.exists()})
        finally:runtime.reset(token);invocation_settings.reset(settings_token)
    cancelled=[]
    async def interrupted(func,*args,**kwargs):
        if func is execution.execute_task:raise asyncio.CancelledError()
        cancelled.append(args)
        return {}
    async def cancellation():
        try:
            with patch.object(execution,'run_sync_in_worker_thread',interrupted):
                await execution.run.fn('/controlled','sandbox/agent')
        except asyncio.CancelledError:pass
        else:raise AssertionError('Cancellation swallowed')
    asyncio.run(cancellation())
    assert cancelled==[('/controlled','sandbox/agent',['hivekit-agent','cancel'])]
    for provider in ({'api':'responses'},{'api':'chat','settings':{'temperature':0}}):
        model={'metadata_model':'example/model'}
        if 'settings' in provider:model['settings']=provider.pop('settings')
        provider.update(base_url_env='TEST_URL',api_key_env='TEST_KEY',models={'model':model})
        settings=Settings(output,{'TEST_URL':'https://example.invalid/v1'})
        native=compile_model({'test':provider},{'example/model':{}},'test/model',settings)[2]
        assert native['api']==provider['api']
        assert native.get('settings')==model.get('settings')
    print('[通过] Harness 崩溃后使用原 checkpoint 和剩余预算续跑；取消、超时和缺失产物均不提交或释放。',flush=True)
    return {'cases':results,'cancelled':True,'paid_models':False}
