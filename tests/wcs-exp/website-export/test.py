"""Real Docker and Prefect export discovery; no website images or model calls."""
import json
import os
from pathlib import Path
import sys

SCENE=Path(__file__).resolve().parent
REPO=SCENE.parents[2]
sys.path.insert(0,str(REPO/'tests'))
sys.path.insert(0,str(REPO))
from workspace_support import cli,describe


def main():
    describe(SCENE,'真实 Docker + 独立 Prefect API：前端没有导出脚本，标签只在 backend/api；默认发现、重复导出及显式覆盖。无模型请求。')
    work=SCENE/'output/work';work.mkdir(parents=True,exist_ok=True)
    if (work/'rendered/experiment.yaml').exists():raise RuntimeError('Run this scene reset.py first')
    (work/'.env').write_text('WCS_RESOURCE_STATE_DIR=state\nWCS_RESOURCE_IPV4_POOLS=10.250.0.0/16\nWCS_RESOURCE_HOST_PORT_RANGES=58000-58999\nWCS_RESOURCE_DEFAULT_SUBNET_PREFIX=28\n')
    import docker
    client=docker.from_env()
    try:
        try:client.images.get('busybox:1.36')
        except docker.errors.ImageNotFound:client.images.pull('busybox:1.36')
    finally:client.close()
    def command(module,args,label):return cli(SCENE,module,list(map(str,args)),label,cwd=work)['data']
    command('wcs_recipe.cli',['assemble',SCENE/'inputs/experiment.yaml','-dest',work/'assembled'],'assemble')
    command('wcs_resource_manager',['compose','render',work/'assembled','-dest',work/'rendered'],'render')
    command('wcs_exp',['up',work/'rendered'],'up')
    exports=work/'rendered/exports';exports.mkdir()
    (exports/'notes.txt').write_text('unrelated file retained')
    os.environ['PREFECT_HOME']=str(work/'prefect')
    os.environ['PREFECT_SERVER_ANALYTICS_ENABLED']='false'
    os.environ['PREFECT_API_URL']=''
    from prefect.testing.utilities import prefect_test_harness
    from prefect.settings import PREFECT_API_URL
    from wcs_exp.workflow_runtime import run_workflow
    with prefect_test_harness():
        with (work/'.env').open('a') as stream:stream.write('PREFECT_API_URL='+str(PREFECT_API_URL.value())+'\n')
        entry=str(REPO/'workflows/testsuite/export.py')+':run'
        for label,parameters in [('automatic',{}),('repeat',{}),('explicit',{'service':'backend/api'})]:
            print('[工作流]',label,'默认按 label 发现 backend/api' if not parameters else parameters,flush=True)
            result=run_workflow(entry,str(work/'rendered'),str(work),parameters)
            assert result['export']['service']==result['copy']['service']=='backend/api'
            for source in (SCENE/'inputs/export').glob('*.json'):
                if source.name in ('endpoints.json','schema.json'):
                    expected=json.loads(source.read_text())
                    assert (exports/source.name).read_text()==json.dumps(expected,ensure_ascii=False,indent=2)+'\n'
                else:
                    assert (exports/source.name).read_bytes()==source.read_bytes()
            assert (exports/'notes.txt').read_text()=='unrelated file retained'
            (SCENE/'output'/f'{label}.json').write_text(json.dumps(result,indent=2)+'\n')
    status=command('wcs_exp',['status',work/'rendered'],'resident-after-workflow')
    assert all(s['state']=='running' for p in status['projects'] for s in p['services'])
    print('[通过] 自动发现后端，执行与取回使用同一服务；endpoint/schema 使用两空格缩进且数据不变，三份初始 JSON 字节一致；重复执行保留旁置文件，容器常驻。')
    print('[保留] Docker 环境保留；释放：uv run python '+str(SCENE/'reset.py'),flush=True)


if __name__=='__main__':main()
