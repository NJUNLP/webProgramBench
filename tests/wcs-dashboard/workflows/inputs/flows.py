"""Controlled container business; no environment lifecycle or paid model calls."""

import asyncio
import json
import shlex
from uuid import uuid4

from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from prefect.utilities.asyncutils import run_sync_in_worker_thread
from typing import Annotated
from wcs_cli import current_settings
from wcs_exp import operations
from wcs_exp.workflow_tasks import execute
from wcs_exp.workflow_metadata import display, parameter


def event(kind, data):
    return json.dumps({'specversion':'1.0','source':'urn:wcs:test:dashboard','id':str(uuid4()),
                      'type':kind,'data':data})


def stage(name, fail=False):
    project='Endpoint-test' if name=='left' else 'Frontend-test'
    base='/workspace/AutoTestSuite/'+project+'/output'
    folder=base+'/_opencode_logs/endpoint_%2F'+name
    artifact=base+'/endpoint_%2F'+name+'.json'
    status='error' if fail else 'ok'
    item={'label':'GET /'+name,'logs':folder,'status':'failed' if fail else 'completed','artifacts':[artifact]}
    errors=[{'code':'analysis_failed','message':'Controlled first-attempt error'}] if fail else []
    result={'schema_version':2,'command':name,'status':status,'data':item,'errors':errors,'warnings':[]}
    terminal={**result,'data':{'selected':1,'results':[item]}}
    q=shlex.quote
    script=f'''mkdir -p {q(folder)}
printf '%s\\n' {q('Analyze GET /'+name)} > {q(folder+'/prompt.md')}
if [ -f {q(folder+'/result.json')} ] && grep -q '"status": "error"' {q(folder+'/result.json')}; then
  printf '%s\\n' 'Previous error feedback:' >> {q(folder+'/prompt.md')}
  cat {q(folder+'/human.log')} >> {q(folder+'/prompt.md')}
fi
touch /workspace/{name}.started
while [ ! -e /workspace/{'right' if name=='left' else 'left'}.started ]; do sleep 0.05; done
printf '%s\\n' {q(event('wcs.autotestsuite.progress',{'phase':name,'completed':0,'total':1,'label':item['label']}))} > {q(folder+'/events.jsonl')}
cat {q(folder+'/events.jsonl')}
if [ ! -e /workspace/{name}.done ]; then
  echo attempted >> /workspace/{name}.count
  printf '%s' {q(json.dumps({'error':True,'error_reason':'No frontend page'}))} > {q(artifact)}
fi
printf '%s' {q(json.dumps(result))} > {q(folder+'/result.json')}
printf '%s\\n' {q('Controlled first-attempt error' if fail else 'Analysis succeeded')} >> {q(folder+'/human.log')}
printf '%s\\n' {q(event('wcs.command.finished',{'exit_code':1 if fail else 0,'result':terminal}))}
'''
    return script+('exit 8\n' if fail else f'touch /workspace/{name}.done\n')


@display(title='接口分析')
@task(name='endpoint-multi', cache_policy=NO_CACHE)
def analyze_endpoint(directory: str, fail: bool):
    return execute.fn(directory,'ground/ground',['sh','-c',stage('left',fail)],events='stdout')


@display(title='前端分析')
@task(name='frontend-multi', cache_policy=NO_CACHE)
def analyze_frontend(directory: str):
    return execute.fn(directory,'ground/ground',['sh','-c',stage('right')],events='stdout')


@display(title='依赖图分析')
@task(name='topograph-multi', cache_policy=NO_CACHE)
def analyze_graph(directory: str):
    return execute.fn(directory,'ground/ground',['sh','-c','echo topology-ready'])


@display(title='接口分析', children=(analyze_endpoint,))
@flow(name='dashboard-endpoint-stage', persist_result=False)
async def endpoint_stage(directory: str, fail: bool = False):
    return await run_sync_in_worker_thread(analyze_endpoint, directory, fail)


@display(title='前端分析', children=(analyze_frontend,))
@flow(name='dashboard-frontend-stage', persist_result=False)
async def frontend_stage(directory: str):
    return await run_sync_in_worker_thread(analyze_frontend, directory)


@display(title='整理分析结果', children=(analyze_graph,), after=(endpoint_stage, frontend_stage))
@flow(name='dashboard-summary', persist_result=False)
def summarize(directory: str):
    return analyze_graph(directory)


@display(top_level=True, title='并行分析', description='验证接口和前端阶段并行及失败恢复',
         icon='account_tree', children=(endpoint_stage, frontend_stage, summarize))
@flow(name='dashboard-controlled-analysis', persist_result=False)
async def analyze(directory: str, fail: Annotated[bool, parameter(label='制造一次失败')] = False):
    results=await asyncio.gather(endpoint_stage(directory,fail),frontend_stage(directory),return_exceptions=True)
    for result in results:
        if isinstance(result,BaseException):raise result
    await run_sync_in_worker_thread(summarize,directory,wait_for=results)


@display(top_level=True, title='观察与取消', description='验证运行中遥测与合作式取消', icon='schedule', children=(execute,))
@flow(name='dashboard-held-command', persist_result=False)
def held(directory: str):
    script='touch /workspace/hold.started; printf "%s\\n" '+shlex.quote(event('wcs.autotestsuite.progress',{'phase':'held','completed':1,'total':2}))+'; while [ ! -e /workspace/hold.release ]; do sleep 0.05; done; touch /workspace/hold.done'
    try:
        execute(directory,'ground/ground',['sh','-c',script],events='stdout')
    except BaseException:
        # Explicit business cooperation, analogous to the AutoTestSuite multi protocol.
        operations.copy('in',directory,'ground/ground','release.txt','/workspace/hold.release',current_settings())
        raise
