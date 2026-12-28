"""Exercise native nested Prefect flows using isolated, model-free task bodies."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import patch

SCENE=Path(__file__).resolve().parent
OUT=SCENE/'output/native'
OUT.mkdir(parents=True,exist_ok=True)
(OUT/'tmp').mkdir(exist_ok=True)
os.environ['PREFECT_HOME']=str(OUT/'home')
os.environ['PREFECT_SERVER_ANALYTICS_ENABLED']='false'
os.environ['TMPDIR']=str(OUT/'tmp')
tempfile.tempdir=None
sys.path.insert(0,str(SCENE.parents[2]))

from importlib.util import find_spec
if find_spec('networkx') is None:
    import subprocess
    raise SystemExit(subprocess.call(['uv','run','--with','networkx==3.6.1','python',str(Path(__file__).resolve())],cwd=SCENE.parents[2]))
sys.path.insert(0,str(SCENE/'inputs'))
from graph_pipeline import Pipeline

from prefect import task
from prefect.client.orchestration import get_client
from prefect.testing.utilities import prefect_test_harness
from workflows.testsuite import static_analysis as source
from wcs_exp.workflow import _tree, status
from wcs_cli import Settings
from prefect.settings import PREFECT_API_URL
from wcs_dashboard.workflow_views import snapshot


async def exercise():
    starts={stage:threading.Event() for stage in ('endpoint','frontend')}
    completed=set()
    recorded={}
    pipeline=Pipeline(SCENE.parents[2],OUT)
    @task(persist_result=False)
    def model_free_multi(directory,service,argv):
        stage=next(stage for stage,folder in source.STAGES.items() if any('/'+folder+'/' in value for value in argv))
        model=argv[argv.index('--model')+1]
        workers=int(argv[argv.index('--workers')+1])
        indices=[int(argv[index+1]) for index,value in enumerate(argv) if value=='--index'] or None
        recorded[stage]={'model':model,'workers':workers,'indices':indices,'force':'--force' in argv,'dry_run':'--dry-run' in argv}
        if stage == 'prior':
            assert not any(event.is_set() for event in starts.values())
        elif stage in starts:
            starts[stage].set()
            starts['frontend' if stage=='endpoint' else 'endpoint'].wait()
            completed.add(stage)
        else:assert completed=={'endpoint','frontend'}
        path=OUT/(stage+'.events.jsonl')
        terminal={'schema_version':2,'command':stage,'status':'ok','errors':[],'warnings':[],
                  'data':{'selected':0,'results':[],'workers':workers,'completed':0,'skipped':0,'failed':0}}
        path.write_text(json.dumps({'specversion':'1.0','id':stage,'source':'urn:test:native',
            'type':'wcs.command.finished','data':{'exit_code':0,'result':terminal}})+'\n')
        return {'stdout':str(path)}
    with patch.object(source,'_location',lambda *args:(pipeline.root,str(pipeline.root))), \
         patch.object(source,'default_model',lambda directory,model:model), \
         patch.dict(source.MULTI_TASKS,{stage:model_free_multi for stage in ('prior','endpoint','frontend')}), \
         patch.object(source.execute,'fn',pipeline.execute):
        state=await source.run(str(OUT),
            prior=source.PriorOptions(model='test/prior',dry_run=True),
            endpoint=source.EndpointOptions(model='test/endpoint',workers=7,indices=[1],force=True,dry_run=True),
            frontend=source.FrontendOptions(model='test/frontend',workers=2,dry_run=True),
            topograph=source.TopographOptions(model='test/graph',workers=3),return_state=True)
    assert state.is_completed(),state
    assert recorded['prior']=={'model':'test/prior','workers':1,'indices':None,'force':False,'dry_run':True}
    assert recorded['endpoint']=={'model':'test/endpoint','workers':7,'indices':[1],'force':True,'dry_run':True}
    assert recorded['frontend']['model']=='test/frontend' and recorded['frontend']['dry_run']
    assert pipeline.commands==['resolve-missing-provider','resolve-cycles'],pipeline.commands
    assert pipeline.calls=={'profiles':2,'seeded':1,'cycles':3},pipeline.calls
    graph=json.loads((pipeline.root/'TopoGraph-test/output/behavior-dag.json').read_text())
    assert not graph['cycles']
    assert any(item['table']=='seeded' for item in graph['missing_provider_warnings'])
    recorded['repair_agents']=pipeline.calls
    async with get_client() as client:
        root=await client.read_flow_run(state.state_details.flow_run_id)
    return root,recorded


async def cancellation():
    running=threading.Event();released=threading.Event();cancelled=[]
    def execute(*args):
        running.set();released.wait()
        return {}
    def cancel(*args):
        cancelled.append(args[-1]);released.set()
    fake_context=SimpleNamespace(get=lambda:SimpleNamespace(flow_run=SimpleNamespace(id='owned-test',run_count=1)))
    with patch.object(source,'_location',lambda *args:(OUT,'/workspace/AutoTestSuite')), \
         patch.object(source,'default_model',lambda directory,model:model), \
         patch.object(source,'_execute_stages',execute),patch.object(source,'_cancel',cancel), \
         patch.object(source,'FlowRunContext',fake_context),patch.object(source,'get_run_logger',lambda:SimpleNamespace(exception=lambda *args:None)):
        operation=asyncio.create_task(source._run(str(OUT),'test/model',['endpoint'],'ground/ground','AutoTestSuite',{}, {},False,False))
        while not running.is_set():await asyncio.sleep(0.01)
        operation.cancel()
        try:await operation
        except asyncio.CancelledError:pass
        assert cancelled and released.is_set()


async def disabled_prior():
    """The experiment control must suppress both the model call and stale JSON injection."""
    host=OUT/'disabled-pipeline'
    prior_file=host/'ProjectAnalysis/output/project-prior.json'
    prior_file.parent.mkdir(parents=True,exist_ok=True)
    prior_file.write_text('{"stale": true}\n')
    async def unexpected_prior(*args,**kwargs):
        raise AssertionError('disabled prior unexpectedly invoked its model flow')
    async def graph_result(directory,options,wait_for):
        return {'workspace':'/workspace/AutoTestSuite','stages':{'topograph':{}},'results':{'topograph':[]}}
    with patch.object(source,'_location',lambda *args:(host,'/workspace/AutoTestSuite')), \
         patch.object(source,'PRIOR_FLOW',unexpected_prior), \
         patch.object(source,'ANALYSIS_BRANCHES',()), \
         patch.object(source,'GRAPH_FLOW',graph_result):
        result=await source.run(str(OUT),prior=source.PriorOptions(enabled=False))
    assert (host/'ProjectAnalysis/output/disabled').is_file()
    from AutoTestSuite.shared.lib_prior import prompt_context
    assert prompt_context(host)==''
    assert result['stages']['prior']['enabled'] is False


def main():
    print('[测试] 独立 Prefect API：实际四个子 flow、共享先验前置、并行分支、原生依赖、各阶段独立模型/参数、取消清理；不使用 Docker 或模型。',flush=True)
    with prefect_test_harness(server_startup_timeout=None):
        root,recorded=asyncio.run(exercise())
        with get_client(sync_client=True) as client:
            flows,tasks=_tree(client,root)
            assert len(flows)==5
            root_tasks=[item for item in tasks if item.flow_run_id==root.id]
            assert len(root_tasks)==4
            assert all(item.flow_run_id!=root.id for item in tasks if item.name.startswith('model_free_multi'))
            repair_tasks=[item for item in tasks if item.name.startswith(('topograph-missing-provider','topograph-cycles'))]
            assert len(repair_tasks)==2
            assert all(item.run_count==1 for item in repair_tasks)
            missing=next(item for item in repair_tasks if item.name.startswith('topograph-missing-provider'))
            cycles=next(item for item in repair_tasks if item.name.startswith('topograph-cycles'))
            assert cycles.task_inputs['previous'][0].id==missing.id
            graph_task=next(item for item in root_tasks if item.name.startswith('testsuite-topograph'))
            assert len(graph_task.task_inputs['wait_for'])==2,graph_task.task_inputs
            data=status(str(root.id),Settings(OUT,{'PREFECT_API_URL':PREFECT_API_URL.value()}),include_evidence=False)
            data.update(run_id='submission',entrypoint=str(Path(source.__file__).resolve())+':run')
            graph=snapshot(SCENE.parents[2],data)['graph']
            assert len(graph['edges'])==5,graph['edges']
            assert all(node['kind']=='flow' for node in graph['nodes'] if node['scope_id']==str(root.id))
        asyncio.run(cancellation())
        asyncio.run(disabled_prior())
    (OUT/'result.json').write_text(json.dumps({'parameters':recorded,'flow_count':4,'dependencies':graph['edges'],'cancel_cleanup':True,'prior_disabled':True},indent=2))
    print('[通过] 两个原生子工作流同时进入任务，图工作流等待两者；模型参数分别传递，取消执行清理；禁用先验不调用模型且不注入旧文件。',flush=True)


if __name__=='__main__':main()
