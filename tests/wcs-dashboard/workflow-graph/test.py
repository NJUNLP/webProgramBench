"""Native observation fixtures exercise flow cards with contained task diagrams."""
import json
from copy import deepcopy
from pathlib import Path
import shutil
import sys
from urllib.parse import urlsplit, parse_qs, quote

from playwright.sync_api import expect

SCENE=Path(__file__).resolve().parent
sys.path.insert(0,str(SCENE.parent))
from support import start,browser,finish_server,request


def main():
    print('[测试] 工作流节点图、进度、全屏查看与参数编辑、原生层级、大图虚拟化；不执行业务。',flush=True)
    work=SCENE/'output/work';(work/'workflows').mkdir(parents=True,exist_ok=True)
    shutil.copyfile(SCENE/'inputs/flows.py',work/'workflows/flows.py')
    _,url=start(SCENE)
    definitions={item['name']:item for item in request(url,'catalog')['tasks']}
    definition=definitions['analysis']
    directory=str(work/'workspace/hours/generate');run_id='current-run'
    progress={'phase':'endpoint','completed':75,'total':100,'percent':75,'label':'GET /projects','updated':'2026-10-26T10:00:00Z'}
    progress.update(iteration=2,attempt=3,remaining=1)
    def leaf(identity,scope,title,state,progress=[]):
        return {'task_run_id':identity,'key':identity,'scope_id':scope,'kind':'task','name':identity,
                'title':title,'state_type':state,'run_count':1,'progress':progress,
                **({'loop_until_key':'workflows.missingComplete'} if identity=='endpoint' else {})}
    def child(identity,scope,title):
        return {'task_run_id':identity+'-wrapper','key':identity+'-wrapper','scope_id':scope,'kind':'flow',
                'child_flow_run_id':identity,'name':identity,'title':title,'state_type':'RUNNING','run_count':1,'progress':[]}
    def scope(identity,parent,title):
        return {'id':identity,'key':identity,'parent_id':parent,'title':title,'kind':'flow','state_type':'RUNNING'}
    data={'run_id':run_id,'state':'Running','state_type':'RUNNING','directory':directory,
          'entrypoint':definition['entrypoint'],'parameters':{'scan_workers':3,'graph_workers':4},'definition':{},
          'graph':{'root':'user-flow','scopes':[scope('user-flow',None,'并行分析'),scope('scan','user-flow','扫描接口与页面'),scope('final','user-flow','构建依赖图')],
          'nodes':[child('scan','user-flow','扫描接口与页面'),child('final','user-flow','构建依赖图'),
                   leaf('endpoint','scan','接口分析','RUNNING',[progress]),leaf('frontend','scan','前端分析','COMPLETED'),
                   leaf('graph','final','依赖图分析','PENDING')],
          'edges':[{'source':'scan-wrapper','target':'final-wrapper'},{'source':'endpoint','target':'frontend'}]}}
    def reply(value):return {'exit_code':0,'result':{'status':'ok','data':value,'errors':[],'warnings':[]}}
    page,close=browser(SCENE);requests=[]
    page.on('request',lambda r:requests.append((r.method,r.url)))
    def route(route):
        path=urlsplit(route.request.url).path;query=parse_qs(urlsplit(route.request.url).query)
        if path=='/api/experiments/presentation':route.fulfill(json={'title':'Hours','purpose':'generate'})
        elif path=='/api/experiments/detail':route.fulfill(json={'reservation':{'experiment_file':'example/experiment.yaml'}})
        elif path=='/api/experiments/status':route.fulfill(json=reply({'projects':[]}))
        elif path=='/api/workflows':
            assert query['directory']==[directory];route.fulfill(json=reply({'runs':[data],'next_offset':None}))
        elif path=='/api/workflows/'+run_id:route.fulfill(json=reply(data))
        elif path=='/api/workflows/'+run_id+'/logs':route.fulfill(json=reply({'logs':[{'id':'one','time':'2026-10-26','message':'Current Prefect log snapshot'}],'next_offset':None}))
        else:route.continue_()
    page.route('**/api/**',route)
    def fit(name):
        page.wait_for_function('''() => {const m=document.querySelector('main');return document.documentElement.scrollHeight<=innerHeight+1&&document.documentElement.scrollWidth<=innerWidth+1&&m.scrollHeight<=m.clientHeight+1;}''')
        page.screenshot(path=str(SCENE/'output'/f'{name}.png'),full_page=True,animations='disabled')
    def observe():page.goto(url+'/experiments/workflows/runs/'+run_id+'?directory='+quote(directory))
    fullscreen_checks=[]
    def fullscreen(name, *, picker=False, browser_exit=False):
        graph=page.locator('wcs-workflow-graph')
        graph.evaluate("node=>node.__fullscreenRetained=true")
        graph.get_by_role('button',name='全屏查看',exact=True).click()
        page.wait_for_function("document.fullscreenElement?.tagName === 'WCS-WORKFLOW-GRAPH'")
        expect(graph.get_by_role('button',name='退出全屏',exact=True)).to_have_attribute('aria-pressed','true')
        page.wait_for_function('''() => {
            const box=document.fullscreenElement.getBoundingClientRect();
            return Math.abs(box.width-innerWidth)<2 && Math.abs(box.height-innerHeight)<2;
        }''')
        if picker:
            graph.get_by_role('combobox',name='定位节点',exact=True).click()
            option=page.get_by_role('option',name='扫描接口与页面 · 工作流',exact=True)
            expect(option).to_be_visible()
            assert option.evaluate('node=>document.fullscreenElement.contains(node)')
            option.click()
            page.locator('.mat-mdc-select-panel').wait_for(state='hidden')
        page.screenshot(path=str(SCENE/'output'/f'{name}.png'),animations='disabled')
        # Headless synthetic keys do not execute browser-chrome shortcuts.
        # Exercise native exit and fullscreenchange without the toggle button.
        if browser_exit:page.evaluate('document.exitFullscreen()')
        else:graph.get_by_role('button',name='退出全屏',exact=True).click()
        page.wait_for_function('document.fullscreenElement === null')
        expect(graph.get_by_role('button',name='全屏查看',exact=True)).to_have_attribute('aria-pressed','false')
        assert graph.evaluate('node=>node.__fullscreenRetained')
        fullscreen_checks.append({'scene':name,'dropdown':picker,'exit':'native API' if browser_exit else 'button'})
    def task_contents_fit():
        # Text can exist in the DOM while SVG foreignObject silently clips it.
        page.wait_for_function('''() => [...document.querySelectorAll('.runtime-workflow .mini-task')].every(task => {
            const frame=task.closest('foreignObject').getBoundingClientRect();
            return task.scrollHeight<=task.clientHeight+1 && [...task.querySelectorAll('.mini-progress, mat-progress-bar')].every(child => {
                const box=child.getBoundingClientRect();
                return box.top>=frame.top-1 && box.bottom<=frame.bottom+1 && box.left>=frame.left-1 && box.right<=frame.right+1;
            });
        })''')
    try:
        from check_runtime import check_parallel, check_runtime
        check_runtime(page, data, definition, observe, fit)
        check_parallel(page, data, definitions['parallel'], work, observe, fit)
        observe()
        endpoint=page.locator('.mini-task[data-task-id="endpoint"]')
        expect(page.locator('.runtime-workflow')).to_have_count(2)
        expect(endpoint).to_contain_text('75 / 100')
        expect(endpoint).to_contain_text('第 2 轮')
        task_contents_fit()
        expect(endpoint.locator('mat-icon').filter(has_text='sync')).to_have_count(1)
        assert not page.locator('.task-node').count()
        assert page.locator('.runtime-workflow wcs-workflow-tasks').count()==2
        points=[card.bounding_box() for card in page.locator('.runtime-workflow').all()]
        assert points[0]['x']<points[1]['x'],points
        endpoint.evaluate('n=>n.__retained=true')
        progress.update(completed=83,percent=83,updated='2026-10-26T10:01:00Z')
        page.locator('nav.tabs').get_by_role('button',name='刷新',exact=True).click()
        expect(endpoint).to_contain_text('83 / 100')
        assert endpoint.evaluate('n=>n.__retained')
        # A non-loop task starts pending, then gains state, round, count and bar
        # on the same topology. It must grow without replacing existing cards.
        graph_task=next(node for node in data['graph']['nodes'] if node['task_run_id']=='graph')
        graph_task.update(state_type='RUNNING',progress=[{
            'phase':'variables','completed':11,'total':38,'percent':100*11/38,
            'iteration':1,'updated':'2026-10-26T10:02:00Z'}])
        page.locator('nav.tabs').get_by_role('button',name='刷新',exact=True).click()
        expect(page.locator('.mini-task[data-task-id="graph"]')).to_contain_text('11 / 38')
        task_contents_fit()
        endpoint.click();expect(page.locator('.task-inspector')).to_contain_text('83 / 100')
        page.get_by_role('button',name='关闭',exact=True).click()
        for width,height in [(1440,1000),(1024,768),(390,844)]:
            page.set_viewport_size({'width':width,'height':height});observe()
            expect(endpoint).to_contain_text('83 / 100');task_contents_fit();fit(f'graph-{width}')
            fullscreen(f'runtime-fullscreen-{width}',browser_exit=width==1440)
            expect(endpoint).to_contain_text('83 / 100');task_contents_fit()
            page.get_by_role('button',name='日志',exact=True).click()
            expect(page.locator('.cm-content')).to_contain_text('Current Prefect log snapshot');fit(f'logs-{width}')
            page.goto(url+'/experiments/workflows?directory='+quote(directory))
            expect(page.locator('.workflow-run-row')).to_have_count(1);fit(f'history-{width}')
            page.get_by_role('link',name='运行任务',exact=True).click()
            page.get_by_role('button',name='并行分析',exact=True).click()
            page.get_by_role('button',name='下一步',exact=True).click()
            page.get_by_role('combobox',name='定位节点',exact=True).click()
            page.get_by_role('option',name='扫描接口与页面 · 工作流',exact=True).click()
            page.locator('.mat-mdc-select-panel').wait_for(state='hidden')
            card=page.locator('.parameter-node[data-node-key$="flows.py:scan"]')
            card.get_by_role('spinbutton',name='同时分析的任务数',exact=True).fill('5');fit(f'parameters-{width}')
            if width==1440:
                fullscreen('parameters-fullscreen',picker=True)
                expect(card.get_by_role('spinbutton',name='同时分析的任务数',exact=True)).to_have_value('5')
                page.get_by_role('button',name='下一步',exact=True).click()
                fullscreen('review-fullscreen',picker=True)
                expect(card).to_contain_text('5')
                page.get_by_role('button',name='上一步',exact=True).click()
            page.get_by_test_id('language-switch').click();page.locator('button[lang="en-US"]').click()
            expect(card.get_by_role('spinbutton',name='Concurrent analysis tasks',exact=True)).to_have_value('5')
            page.get_by_test_id('language-switch').click();page.locator('button[lang="zh-CN"]').click()
        page.set_viewport_size({'width':1440,'height':1000});observe()
        page.locator('.workflow-execution-tree .tree-label[title="扫描接口与页面"]').click()
        expect(page.locator('.runtime-workflow')).to_have_count(1)
        expect(page.locator('.runtime-workflow .mini-task')).to_have_count(2)
        expect(endpoint).to_contain_text('83 / 100');fit('nested-children')
        page.locator('.workflow-scope-path').get_by_role('button',name='并行分析',exact=True).click()
        expect(page.locator('.runtime-workflow')).to_have_count(2)
        # A composite remains a card with an inset transparent dashed body;
        # each contained task-only flow retains its current progress.
        original=deepcopy(data['graph'])
        for node in data['graph']['nodes']:
            if node['scope_id']=='user-flow':node['scope_id']='group'
        for item in data['graph']['scopes']:
            if item['parent_id']=='user-flow':item['parent_id']='group'
        data['graph']['nodes'].append(child('group','user-flow','分析分组'))
        data['graph']['scopes'].append(scope('group','user-flow','分析分组'))
        observe()
        expect(page.locator('.workflow-group')).to_have_count(1)
        expect(page.locator('.runtime-workflow')).to_have_count(2)
        expect(endpoint).to_contain_text('83 / 100')
        assert page.locator('.runtime-workflow.in-group').evaluate_all("nodes=>nodes.every(node=>getComputedStyle(node).backgroundColor!=='rgba(0, 0, 0, 0)')")
        page.wait_for_function('''() => {
          const cards=[...document.querySelectorAll('.runtime-workflow')].map(node=>node.getBoundingClientRect()).sort((a,b)=>a.y-b.y);
          const element=document.querySelector('.workflow-group-frame');
          if(!element)return false;
          const frame=element.getBoundingClientRect(),body=document.querySelector('.workflow-group-body').getBoundingClientRect(),view=document.querySelector('vflow').getBoundingClientRect();
          return cards.length===2&&cards[0].bottom<cards[1].top&&cards.every(box=>box.top>=body.top&&box.bottom<=body.bottom+1)&&frame.top>=view.top&&frame.bottom<=view.bottom;
        }''')
        task_contents_fit();fit('runtime-groups')
        data['graph']=original
        # Many workflows keep outer virtualization; tasks are contained, never outer nodes.
        data['graph']['nodes']=[];data['graph']['scopes']=[scope('user-flow',None,'并行分析')]
        for n in range(300):
            identity='flow-'+str(n)
            data['graph']['nodes'].extend([child(identity,'user-flow','Flow '+str(n)),leaf('task-'+str(n),identity,'Task '+str(n),'COMPLETED')])
            data['graph']['scopes'].append(scope(identity,'user-flow','Flow '+str(n)))
        data['graph']['edges']=[{'source':f'flow-{n}-wrapper','target':f'flow-{n+1}-wrapper'} for n in range(299)]
        observe()
        page.get_by_role('button',name='适应视图',exact=True).wait_for()
        page.wait_for_function("document.querySelector('vflow canvas') && document.querySelectorAll('.runtime-workflow').length<300")
        assert page.locator('.workflow-tree-row').count()<300
        (SCENE/'output/performance.json').write_text(json.dumps({'workflows':300,'renderedWorkflowCards':page.locator('.runtime-workflow').count(),'renderedTreeRows':page.locator('.workflow-tree-row').count()}))
        fit('large-graph')
        # Both verification and repair are reusable phases of the same loop.
        # All native iterations remain available in the execution tree.
        data['graph']={'root':'loop','scopes':[
            dict(scope('loop',None,'Refine 闭环'),loop_body='refine.py:round',
                 loop_until_key='workflows.refinementComplete',
                 progress=[{'phase':'refine','completed':2,'total':4,'percent':50,'score':.6}]),
            scope('original','loop','完整原站验证'), scope('round1','loop','单轮修复'),
            scope('verification1','loop','完整原站验证'),scope('round2','loop','单轮修复'),scope('verification2','loop','完整原站验证')],
            'nodes':[dict(child('original','loop','完整原站验证'),definition_key='verification.py:run',iteration=0),
                     dict(child('round1','loop','单轮修复'),definition_key='refine.py:round',iteration=1),
                     dict(child('verification1','loop','完整原站验证'),definition_key='verification.py:run',iteration=1),
                     dict(child('round2','loop','单轮修复'),definition_key='refine.py:round',iteration=2),
                     dict(child('verification2','loop','完整原站验证'),definition_key='verification.py:run',iteration=2),
                     leaf('execute','original','执行','COMPLETED'),
                     leaf('execute1','verification1','执行','COMPLETED'),leaf('execute2','verification2','执行','RUNNING'),
                     leaf('repair1','round1','修复','COMPLETED'),leaf('repair2','round2','修复','RUNNING')],
            'edges':[{'source':'original-wrapper','target':'round1-wrapper'},
                     {'source':'round1-wrapper','target':'verification1-wrapper'},
                     {'source':'verification1-wrapper','target':'round2-wrapper'},
                     {'source':'round2-wrapper','target':'verification2-wrapper'}]}
        observe()
        page.get_by_role('button',name='适应视图',exact=True).click()
        expect(page.locator('.runtime-workflow')).to_have_count(2)
        expect(page.locator('[data-control="condition"]')).to_contain_text('最多 4 轮')
        expect(page.locator('[data-control="condition"]')).to_contain_text('60%')
        expect(page.locator('.runtime-workflow[data-workflow-id="round2-wrapper"]')).to_contain_text('第 2 轮')
        expect(page.locator('.runtime-workflow[data-workflow-id="round1-wrapper"]')).to_have_count(0)
        expect(page.locator('.runtime-workflow[data-workflow-id="verification2-wrapper"]')).to_contain_text('第 2 轮')
        expect(page.locator('.runtime-workflow[data-workflow-id="original-wrapper"]')).to_have_count(0)
        expect(page.locator('.runtime-workflow[data-workflow-id="verification1-wrapper"]')).to_have_count(0)
        expect(page.locator('.workflow-execution-tree')).to_contain_text('单轮修复')
        fit('runtime-loop')
        assert [urlsplit(url).path for method,url in requests if method != 'GET'] == [
            '/api/workflows/'+run_id+'/branches/three/retry']
        assert not any('/events' in urlsplit(url).path for _,url in requests)
        (SCENE/'output/requests.json').write_text(json.dumps(requests,indent=2))
        (SCENE/'output/fullscreen.json').write_text(json.dumps(fullscreen_checks,indent=2))
    except BaseException:
        page.screenshot(path=str(SCENE/'output/failure.png'),full_page=True)
        (SCENE/'output/failure.html').write_text(page.content());raise
    finally:
        try:close()
        finally:finish_server(SCENE)
    print('[通过] 工作流微型图、进度、全屏、参数、虚拟化及已取消分支的模拟重试。',flush=True)


if __name__=='__main__':main()
