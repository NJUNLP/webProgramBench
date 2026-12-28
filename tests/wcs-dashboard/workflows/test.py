from pathlib import Path
import json
import shutil
import subprocess
import sys
import time
from urllib.parse import quote, urlsplit
from urllib.request import urlopen
from urllib.error import URLError

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from support import start,browser,request,action,fixture,finish_server,free_port,remember,REPO

SCENE=Path(__file__).resolve().parent

def terminal(url, identity):
    while True:
        result=request(url,'workflows/'+identity)
        if result['result'].get('data',{}).get('state_type') in ['COMPLETED','FAILED','CANCELLED','CRASHED']:
            return result
        time.sleep(0.1)


def main():
    print('[测试] 独立 Prefect/worker、常驻 BusyBox；GUI/CLI 提交、阶段并行、失败重跑、实时重连、合作式取消和标准日志产物。',flush=True)
    work,url=start(SCENE);source=fixture(SCENE,work)
    port=free_port()
    env=(work/'.env').read_text().splitlines()
    env=[line for line in env if not line.startswith('PREFECT_API_URL=')]
    env += [f'PREFECT_API_URL=http://127.0.0.1:{port}/api',f'PREFECT_HOME={work}/prefect',
            'PREFECT_SERVER_API_HOST=127.0.0.1',f'PREFECT_SERVER_API_PORT={port}',
            'PREFECT_SERVER_ANALYTICS_ENABLED=false','WCS_PREFECT_WORK_POOL=dashboard-test']
    (work/'.env').write_text('\n'.join(env)+'\n')
    (work/'prefect-owned.json').write_text('{}')
    action(SCENE,url,'wcs-exp',['prefect','server','start','-d','--server-only'],'server-start')
    while True:
        try:
            with urlopen(f'http://127.0.0.1:{port}/api/health') as response:
                if response.status==200:break
        except URLError:pass
        time.sleep(0.1)
    from wcs_cli import load_settings
    from wcs_exp.prefect_config import client,prefect_context,subprocess_environment
    from prefect.client.schemas.actions import WorkPoolCreate
    from prefect.workers.process import ProcessWorker
    settings=load_settings(work)
    with client(settings) as connection:
        connection.create_work_pool(WorkPoolCreate(name='dashboard-test',type='process',base_job_template=ProcessWorker.get_default_base_job_template()))
    directory=work/'workspace/fixture/generate';assembled=work/'workspace/fixture/assembled/generate'
    (work/'rendered.json').write_text(json.dumps([str(directory)]))
    action(SCENE,url,'wcs-recipe',['assemble',source,'-dest',str(assembled)],'assemble')
    action(SCENE,url,'wcs-resource-manager',['compose','render',str(assembled),'-dest',str(directory)],'render')
    action(SCENE,url,'wcs-exp',['up',str(directory)],'up')
    pipeline=directory/'workspace/AutoTestSuite';pipeline.mkdir()
    shutil.copytree(REPO/'AutoTestSuite/shared',pipeline/'shared')
    entry=str(SCENE/'inputs/flows.py')
    definitions=request(url,'catalog')['tasks']
    assert [item['title'] for item in definitions]==['并行分析','观察与取消'],definitions
    page,close=browser(SCENE)
    try:
        page.goto(url+'/experiments/workflows/new?directory='+quote(str(directory)))
        page.get_by_role('button').filter(has=page.get_by_role('heading',name='并行分析',exact=True)).click()
        page.get_by_role('button',name='下一步',exact=True).click()
        page.get_by_role('checkbox',name='制造一次失败').check()
        page.get_by_role('button',name='下一步',exact=True).click()
        page.get_by_role('button',name='开始执行',exact=True).click()
        page.wait_for_url('**/experiments/workflows/runs/*')
        failed=urlsplit(page.url).path.rsplit('/',1)[1]
        queued=request(url,'workflows/'+failed)['result']['data']
        assert queued['state_type'] in ('SCHEDULED','PENDING'),queued
        assert request(url,'infrastructure')['result']['data']['pools'][0]['workers']==[]
        print('[排队] 未启动 worker 时保留原生 Scheduled；现在显式启动本场景 worker。',flush=True)
        with prefect_context(settings) as config,(SCENE/'output/worker.log').open('w') as log:
            worker=subprocess.Popen([sys.executable,'-m','prefect','worker','start','--pool','dashboard-test'],cwd=work,env=subprocess_environment(config),stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        remember(worker,work/'worker-process.json')
        assert terminal(url,failed)['result']['data']['state_type']=='FAILED'
        page.reload()
        page.get_by_text('任务执行失败',exact=True).wait_for()
        page.screenshot(path=str(SCENE/'output/failed.png'),full_page=True)
        assert (directory/'workspace/right.count').read_text()=='attempted\n'
        # Native records retain stage-level parallel tasks and both started before completion.
        evidence=request(url,'workflows/'+failed)['result']['data']
        assert len([t for t in evidence['tasks'] if t['name'].startswith(('endpoint-multi','frontend-multi'))])==2
        page.get_by_role('button',name='再次执行',exact=True).click()
        page.get_by_role('button',name='下一步',exact=True).click()
        page.get_by_role('checkbox',name='制造一次失败').uncheck()
        page.get_by_role('button',name='下一步',exact=True).click()
        page.get_by_role('button',name='开始执行',exact=True).click()
        page.wait_for_url('**/experiments/workflows/runs/*');success=urlsplit(page.url).path.rsplit('/',1)[1]
        assert terminal(url,success)['result']['data']['state_type']=='COMPLETED'
        assert terminal(url,failed)['result']['data']['state_type']=='FAILED'
        complete=request(url,'workflows/'+success)['result']['data']
        assert len(complete['graph']['edges'])==2,complete['graph']
        nested=next(n for n in complete['graph']['nodes'] if n['kind']=='flow' and n['title']=='整理分析结果')
        child_scope=next(s for s in complete['graph']['scopes'] if s['id']==nested['child_flow_run_id'])
        assert child_scope['parent_id']==complete['graph']['root']
        assert nested['title']=='整理分析结果'
        graph_task=next(n for n in complete['graph']['nodes'] if n['name'].startswith('topograph-multi'))
        assert graph_task['scope_id']==child_scope['id'] and graph_task['title']=='依赖图分析'
        page.reload()
        page.locator('.runtime-workflow').filter(has=page.get_by_role('heading',name='整理分析结果',exact=True)).get_by_role('button',name='进入子工作流',exact=True).click()
        page.locator('.mini-task').filter(has_text='依赖图分析').wait_for()
        page.screenshot(path=str(SCENE/'output/native-subflow.png'),full_page=True)
        assert any(a.get('metadata',{}).get('wcs_progress') for a in complete['artifacts']),complete['artifacts']
        assert (directory/'workspace/right.count').read_text()=='attempted\n'
        jobs=request(url,'jobs?directory='+quote(str(directory))+'&run_id='+success)
        assert jobs['exit_code']==0,jobs
        assert jobs['result']['data']['inspection']['success']
        assert all(job['status']=='ok' for job in jobs['result']['data']['jobs'])
        left=next(job for job in jobs['result']['data']['jobs'] if job['label']=='GET /left')
        prompt=(Path(left['logs'])/'prompt.md').read_text()
        assert prompt.startswith('Analyze GET /left') and 'Controlled first-attempt error' in prompt
        # Check exactly the expected logs via the pipeline helper, including missing files.
        human=Path(jobs['result']['data']['jobs'][0]['logs'])/'human.log'
        saved=human.read_bytes();human.unlink()
        missing=request(url,'jobs?directory='+quote(str(directory))+'&run_id='+success)
        assert not missing['result']['data']['inspection']['success']
        assert 'missing human.log' in missing['result']['data']['inspection']['errors'][0]['message']
        human.write_bytes(saved)
        assert terminal(url,success)['result']['data']['state_type']=='COMPLETED'
        page.get_by_role('button',name='业务任务',exact=True).click()
        page.locator('.workflow-jobs-panel').get_by_role('button',name='刷新',exact=True).click()
        page.get_by_role('cell',name='GET /right',exact=True).wait_for()
        page.screenshot(path=str(SCENE/'output/jobs.png'),full_page=True)
        # Business graph diagnostics remain data; HTML executes only in an opaque sandbox.
        graphs=pipeline/'TopoGraph-test/output';graphs.mkdir(parents=True)
        graph=graphs/'diagnostics.json'
        graph.write_text(json.dumps({'missing_providers':['GET /unavailable'],'scc':[['GET /a','GET /b']]}))
        html=graphs/'graph.html'
        html.write_text('<h1>Graph diagnostics</h1><script>try { parent.document.body.dataset.artifactEscape="yes" } catch { document.body.dataset.isolated="yes" }</script>')
        page.get_by_role('button',name='文件与产物',exact=True).click()
        for folder in ['workspace','AutoTestSuite','TopoGraph-test','output']:
            page.locator('wcs-files').get_by_role('button',name=folder,exact=True).click()
        page.get_by_role('button',name='diagnostics.json',exact=True).click()
        page.locator('wcs-files .cm-content').filter(has_text='missing_providers').wait_for()
        assert json.loads(urlopen(url+'/api/download?path='+quote(str(graph))).read())['scc']
        page.get_by_role('button',name='graph.html',exact=True).click()
        page.get_by_role('button',name='预览 HTML',exact=True).click()
        frame=page.frame_locator('iframe[title="Artifact preview"]')
        frame.get_by_role('heading',name='Graph diagnostics').wait_for()
        assert frame.locator('body').get_attribute('data-isolated')=='yes'
        assert page.locator('body').get_attribute('data-artifact-escape') is None
        page.screenshot(path=str(SCENE/'output/graph.png'),full_page=True)
        # CLI submits a held run; GUI lists it without registration or resubmission.
        params=work/'held.json';params.write_text('{}');(directory/'release.txt').write_text('release')
        print('[CLI 提交] 相同工作区的原生 run 由 Dashboard 直接发现。',flush=True)
        out=SCENE/'output'
        submitted=subprocess.run([sys.executable,'-m','wcs_exp','workflow','run',entry+':held',str(directory),'--params',str(params),'-d',
            '-o','human','-o','json='+str(out/'held-submit.json'),'-o','event='+str(out/'held-submit.events.jsonl')],cwd=work,text=True,capture_output=True)
        print(submitted.stdout,flush=True);assert submitted.returncode==0,submitted.stderr
        (out/'held-submit.human.log').write_text(submitted.stdout)
        held=json.loads((out/'held-submit.json').read_text())['data']['run_id']
        while not (directory/'workspace/hold.started').exists():time.sleep(0.05)
        listed=request(url,'workflows?directory='+quote(str(directory)))['result']['data']['runs']
        assert [run['run_id'] for run in listed] == [held,success,failed]
        roots=request(url,'workflows?directory='+quote(str(directory))+'&limit=1')['result']['data']
        assert len(roots['runs'])==1 and roots['next_offset']==1
        assert roots['runs'][0]['run_id']==held
        next_page=request(url,'workflows?directory='+quote(str(directory))+'&limit=1&offset=1')['result']['data']
        assert next_page['runs'][0]['run_id']==success
        assert len(listed)==3,listed
        # Observe actual progress before releasing the business process, then disconnect.
        events=[]
        with urlopen(url+'/api/workflows/'+held+'/events') as stream:
            for line in stream:
                if line.startswith(b'data:'):
                    event=json.loads(line[5:]);events.append(event)
                    if event['data'].get('phase')=='held':break
        assert not (directory/'workspace/hold.done').exists()
        print('[重启 Dashboard] 仅重启观察服务，worker 中同一运行继续。',flush=True)
        finish_server(SCENE)
        for name in ('server.human.log','server.json','server.events.jsonl'):
            shutil.copyfile(SCENE/'output'/name,SCENE/'output'/('before-restart.'+name))
        work,url=start(SCENE)
        assert request(url,'workflows/'+held)['result']['data']['state_type']=='RUNNING'
        assert not (directory/'workspace/hold.done').exists()
        observed=[];page.on('request',lambda r:observed.append((r.method,r.url)))
        page.goto(url+'/experiments/workflows/runs/'+held+'?directory='+quote(str(directory)))
        page.get_by_role('heading',name='执行步骤').wait_for()
        page.locator('.mini-task').filter(has_text='1 / 2').wait_for()
        current=request(url,'workflows/'+held)['result']['data']
        assert 'remote_executions' not in current
        assert any(p.get('completed')==1 and p.get('total')==2 for n in current['graph']['nodes'] for p in n['progress']),current
        page.reload();page.locator('.mini-task').filter(has_text='1 / 2').wait_for()
        assert not any('/events' in path for _,path in observed),observed
        page.screenshot(path=str(SCENE/'output/current-progress.png'),full_page=True)
        assert request(url,'workflows/'+held+'/logs')['exit_code']==0
        page.goto(url+'/');assert not (directory/'workspace/hold.done').exists()
        action(SCENE,url,'wcs-exp',['workflow','cancel',held],'cancel')
        assert terminal(url,held)['result']['data']['state_type']=='CANCELLED'
        while not (directory/'workspace/hold.done').exists():time.sleep(0.05)
        assert request(url,'experiments/status?directory='+quote(str(directory)))['result']['data']['projects'][0]['services'][0]['state']=='running'
        (SCENE/'output/verification.json').write_text(json.dumps({'failed':failed,'success':success,'cancelled':held,'jobs':jobs},indent=2))
    except BaseException:
        page.screenshot(path=str(SCENE/'output/failure.png'),full_page=True)
        (SCENE/'output/failure.html').write_text(page.content())
        (SCENE/'output/catalog.json').write_text(json.dumps(request(url,'catalog'),ensure_ascii=False,indent=2))
        raise
    finally:
        close();finish_server(SCENE)
    print('[通过] 现场保留到 reset.py；它只停止本场景 worker/Server 并释放本场景 Docker 资源。',flush=True)

if __name__=='__main__':main()
