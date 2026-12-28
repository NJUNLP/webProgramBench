"""Edit parameters in the same native canvas used for run observation."""

import json
from pathlib import Path
import shutil
import sys
from urllib.parse import quote, urlsplit

from playwright.sync_api import expect

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parent))
from support import start, browser, finish_server, request
from wcs_dashboard.catalog import tasks, walk


def main():
    print('[测试] 节点内编辑、原生参数归属和默认值、并行依赖预览、缩放/拖动保留值、确认与准确提交；不执行实际 workflow。', flush=True)
    work=SCENE/'output/work';(work/'workflows').mkdir(parents=True,exist_ok=True)
    shutil.copyfile(SCENE/'inputs/flows.py', work/'workflows/flows.py')
    _,url=start(SCENE)
    definition,=request(url,'catalog')['tasks']
    directory=str(work/'workspace/hours/generate')
    captured=[]
    page,close=browser(SCENE)
    page.emulate_media(color_scheme='dark')
    def reply(data):return {'exit_code':0,'result':{'status':'ok','data':data,'errors':[],'warnings':[]}}
    def route(route):
        path=urlsplit(route.request.url).path
        if path=='/api/experiments/presentation':
            route.fulfill(json={'title':'Hours','purpose':'generate','models':[{'value':'test/model-'+str(i),'label':'模型 '+str(i),'provider':'test'} for i in range(1,4)]})
        elif path=='/api/tasks/presentation':
            route.fulfill(json={'title':'Hours','experiments':{}})
        elif path=='/api/experiments/status':
            route.fulfill(json=reply({'projects':[{'group':'ground','services':[{'service':'ground'}]}]}))
        elif path=='/api/workflows' and route.request.method=='POST':
            captured.append(route.request.post_data_json)
            route.fulfill(json={'id':'node-parameters','source':'urn:test:parameters','events_url':'/api/operations/node-parameters/events'})
        elif path=='/api/operations/node-parameters/events':
            event={'specversion':'1.0','id':'done','source':'urn:test:parameters','type':'wcs.command.finished',
                   'data':reply({'run_id':'planned-run'})}
            route.fulfill(content_type='text/event-stream',body='data: '+json.dumps(event)+'\n\n')
        elif path=='/api/workflows/planned-run':
            route.fulfill(json=reply({'run_id':'planned-run','directory':captured[-1]['directory'],'state_type':'COMPLETED',
                'parameters':captured[-1]['parameters'],'entrypoint':definition['entrypoint'],
                'graph':{'nodes':[],'edges':[]}}))
        else:route.continue_()
    page.route('**/api/**',route)

    def focus(title,kind='工作流'):
        page.locator('.mat-mdc-select-panel').wait_for(state='hidden')
        page.get_by_role('combobox',name='定位节点',exact=True).click()
        page.get_by_role('option',name=title+' · '+kind,exact=True).click()
        page.locator('.mat-mdc-select-panel').wait_for(state='hidden')
        card=page.locator('.parameter-node').filter(has=page.get_by_role('heading',name=title,exact=True))
        card.wait_for()
        page.wait_for_function('''key => {
          const card=[...document.querySelectorAll('.parameter-node')].find(node=>node.dataset.nodeKey===key);
          if(!card)return false;
          const box=card.getBoundingClientRect(),viewport=document.querySelector('vflow').getBoundingClientRect();
          return box.x>=viewport.x-1&&box.right<=viewport.right+1;
        }''',arg=card.get_attribute('data-node-key'))
        box=card.bounding_box();viewport=page.locator('vflow').bounding_box()
        assert box['x']>=viewport['x']-1 and box['x']+box['width']<=viewport['x']+viewport['width']+1,(box,viewport)
        return card
    def fit(name):
        page.wait_for_function('''() => {const m=document.querySelector('main');return document.documentElement.scrollHeight<=innerHeight+1&&document.documentElement.scrollWidth<=innerWidth+1&&m.scrollHeight<=m.clientHeight+1;}''')
        page.screenshot(path=str(SCENE/'output'/f'{name}.png'),full_page=True)
    def focus_group(title):
        page.get_by_role('combobox', name='定位节点', exact=True).click()
        page.get_by_role('option', name=title+' · 工作流', exact=True).click()
        page.locator('.mat-mdc-select-panel').wait_for(state='hidden')
        header=page.locator('.workflow-group-header').filter(has=page.get_by_role('heading', name=title, exact=True))
        header.wait_for()
        return page.locator('.workflow-group[data-group-id="'+header.get_attribute('data-node-key')+'"]')
    try:
        page.goto(url+'/experiments/workflows/new?directory='+quote(directory))
        page.get_by_role('button',name='完整分析',exact=True).click()
        page.get_by_role('button',name='下一步',exact=True).click()
        page.locator('vflow').wait_for()
        expect(page.locator('.parameter-node')).to_have_count(3)
        page.wait_for_function('''() => {
          const view=document.querySelector('vflow').getBoundingClientRect();
          return [...document.querySelectorAll('.parameter-node')].every(node=>{
            const box=node.getBoundingClientRect();
            return box.x>=view.x-1&&box.y>=view.y-1&&box.right<=view.right+1&&box.bottom<=view.bottom+1;
          });
        }''')
        fit('overview-dark')
        ep=focus('接口分析')
        expect(ep.get_by_role('combobox',name='模型',exact=True)).to_contain_text('模型 1')
        expect(ep.get_by_role('combobox',name='服务',exact=True)).to_be_hidden()
        expect(ep.get_by_role('spinbutton',name='温度',exact=True)).to_be_hidden()
        ep.locator('details.advanced-options > summary').click()
        expect(ep.get_by_role('combobox',name='服务',exact=True)).to_contain_text('ground')
        expect(ep.locator('wcs-workflow-tasks .mini-task')).to_have_count(2)
        assert ep.locator('wcs-workflow-tasks path:not(.loop-back)').count()==1
        assert ep.locator('wcs-workflow-tasks .loop-back').count()==1
        expect(ep.locator('.loop-condition')).to_contain_text('各表均成功完成判断')
        ep.get_by_role('combobox',name='模型',exact=True).click()
        page.get_by_role('option',name='模型 2 · test',exact=True).click()
        page.locator('.mat-mdc-select-panel').wait_for(state='hidden')
        ep.get_by_role('combobox',name='模型',exact=True).click()
        page.keyboard.press('Escape')
        page.locator('.mat-mdc-select-panel').wait_for(state='hidden')
        ep.get_by_role('spinbutton',name='温度',exact=True).fill('0.3')
        expect(ep.get_by_role('spinbutton',name='并行数',exact=True)).to_have_value('3')
        expect(ep.get_by_role('combobox',name='目标编号',exact=True)).to_contain_text('自动 / 默认')
        control=ep.get_by_role('spinbutton',name='并行数',exact=True)
        before=ep.bounding_box();ep.evaluate('n=>n.__kept=true')
        control.fill('5')
        assert ep.evaluate('n=>n.__kept')
        after=ep.bounding_box()
        assert abs(before['x']-after['x'])<1 and abs(before['y']-after['y'])<1
        ep.get_by_role('combobox',name='目标编号',exact=True).click()
        page.get_by_role('option',name='自定义',exact=True).click()
        ep.get_by_role('textbox',name='目标编号',exact=True).fill('1, 3')
        header=ep.locator('.parameter-node-header h3').bounding_box()
        before_drag=ep.bounding_box()
        page.mouse.move(header['x']+10,header['y']+8);page.mouse.down()
        page.mouse.move(header['x']+70,header['y']+48,steps=5);page.mouse.up()
        moved=ep.bounding_box()
        assert moved['x']>before_drag['x']+20 and moved['y']>before_drag['y']+15,(before_drag,moved)
        expect(ep.get_by_role('spinbutton',name='并行数',exact=True)).to_have_value('5')
        fit('edit-endpoint')
        page.get_by_role('button',name='放大',exact=True).click()
        page.get_by_test_id('language-switch').click()
        page.locator('button[lang="en-US"]').click()
        expect(ep.get_by_role('spinbutton',name='并行数',exact=True)).to_have_value('5')
        page.get_by_test_id('language-switch').click()
        page.locator('button[lang="zh-CN"]').click()
        fr=focus('前端分析')
        expect(fr.get_by_role('spinbutton',name='并行数',exact=True)).to_have_value('4')
        expect(fr.get_by_role('combobox',name='模型',exact=True)).to_contain_text('模型 1')
        fr.get_by_role('combobox',name='模型',exact=True).click()
        page.get_by_role('option',name='模型 3 · test',exact=True).click()
        for width,height,theme in [(1440,1000,'dark'),(1024,768,'light'),(390,844,'dark')]:
            page.emulate_media(color_scheme=theme)
            page.set_viewport_size({'width':width,'height':height})
            ep=focus('接口分析')
            expect(ep.get_by_role('spinbutton',name='并行数',exact=True)).to_have_value('5')
            expect(ep.get_by_role('textbox',name='目标编号',exact=True)).to_have_value('1, 3')
            fit(f'node-{width}')
        page.set_viewport_size({'width':1440,'height':1000})
        page.get_by_role('button',name='适应视图',exact=True).click()
        page.get_by_role('button',name='下一步',exact=True).click()
        page.locator('.parameter-node-review').first.wait_for()
        assert not page.locator('wcs-parameters').count()
        ep=focus('接口分析');expect(ep).to_contain_text('5');expect(ep).to_contain_text('1, 3')
        expect(ep.locator('details.advanced-options')).to_have_js_property('open',False)
        ep.locator('details.advanced-options > summary').click()
        expect(ep.locator('details.advanced-options')).to_have_js_property('open',True)
        fit('confirm')
        assert not captured
        page.get_by_role('button',name='开始执行',exact=True).click()
        page.wait_for_url('**/experiments/workflows/runs/planned-run?*')
        assert len(captured)==1
        assert captured[0]['entrypoint']==definition['entrypoint'] and captured[0]['directory']==directory
        base={'model':'test/model-1','service':'ground/ground','workers':2,'indices':None,'temperature':0.7,'force':False}
        assert captured[0]['parameters']=={
            'endpoint':{**base,'model':'test/model-2','workers':5,'indices':[1,3],'temperature':0.3},
            'frontend':{**base,'model':'test/model-3','workers':4},
            'graph':base},captured
        (SCENE/'output/submission.json').write_text(json.dumps(captured[0],ensure_ascii=False,indent=2))

        # The real production root adds another level of native option models.
        # Exercise it through the same UI and intercepted submission, with each
        # stage still owning its values and no business execution.
        roots = tasks(SCENE.parents[2], "experiment")
        definition = next(item for item in roots if item['name'] == 'testsuite-generate')
        page.route('**/api/catalog*', lambda route: route.fulfill(json={'tasks': roots, 'recipes': [], 'credentials': []}))
        page.goto(url+'/experiments/workflows/new?directory='+quote(directory)+'&task='+quote(definition['key']))
        expect(page.get_by_role('button', name='完整 Testsuite 生成', exact=True)).to_be_visible()
        expect(page.get_by_role('button', name='完整推理', exact=True)).to_be_visible()
        page.get_by_role('button', name='下一步', exact=True).click()
        leaf_count=sum(node['kind']=='flow' and not any(child['kind']=='flow' for child in node.get('children',[])) for node in walk([definition]))
        expect(page.locator('.parameter-node')).to_have_count(leaf_count)
        expect(page.locator('.workflow-group')).not_to_have_count(0)
        assert page.locator('.parameter-node.in-group').evaluate_all("nodes=>nodes.every(node=>getComputedStyle(node).backgroundColor!=='rgba(0, 0, 0, 0)')")
        assert page.locator('.workflow-group-frame').evaluate_all("nodes=>nodes.every(node=>getComputedStyle(node).strokeDasharray==='none')")
        assert page.locator('.workflow-group-body').evaluate_all("nodes=>nodes.every(node=>getComputedStyle(node).fill==='none'&&getComputedStyle(node).strokeDasharray!=='none')")
        # Check actual SVG geometry: each workflow has a filled header/rim
        # and an unpainted opening in its body, including nested workflows.
        assert page.locator('.workflow-group').evaluate_all('''groups=>groups.every(group=>{
            const surface=group.querySelector('.workflow-group-surface'),body=group.querySelector('.workflow-group-body');
            const x=body.x.baseVal.value+body.width.baseVal.value/2,y=body.y.baseVal.value+body.height.baseVal.value/2;
            return getComputedStyle(surface).fill!=='none'&&surface.isPointInFill(new DOMPoint(x,24))&&!surface.isPointInFill(new DOMPoint(x,y));
        })''')
        page.wait_for_function('''() => [...document.querySelectorAll('.parameter-node.in-group')].every(card => {
            const group=[...document.querySelectorAll('.workflow-group')].find(node=>node.dataset.groupId===card.dataset.parentGroup);
            const frame=group.querySelector('.workflow-group-body').getBoundingClientRect(),box=card.getBoundingClientRect();
            return box.left>=frame.left-1&&box.right<=frame.right+1&&box.top>=frame.top-1&&box.bottom<=frame.bottom+1;
        })''')
        fit('pipeline-overview')
        exporter = focus('导出网站输入')
        exporter.locator('details.advanced-options > summary').click()
        expect(exporter.get_by_role('combobox',name='网站服务',exact=True)).to_contain_text('自动 / 默认')
        ep = focus('接口分析')
        expect(ep.get_by_role('spinbutton', name='同时分析的任务数', exact=True)).to_have_value('50')
        expect(ep.get_by_role('checkbox', name='重新生成已完成内容', exact=True)).to_be_visible()
        expect(ep.get_by_role('combobox', name='执行服务', exact=True)).to_be_hidden()
        ep.get_by_role('spinbutton', name='同时分析的任务数', exact=True).fill('7')
        ep.get_by_role('combobox', name='分析模型', exact=True).click()
        page.get_by_role('option', name='模型 2 · test', exact=True).click()
        group=focus_group('完整静态分析')
        ep=page.locator('.parameter-node').filter(has=page.get_by_role('heading',name='接口分析',exact=True))
        before=ep.bounding_box()
        header=group.locator('.workflow-group-header h3').bounding_box()
        page.mouse.move(header['x']+8,header['y']+5);page.mouse.down()
        page.mouse.move(header['x']+38,header['y']+25,steps=5);page.mouse.up()
        after=ep.bounding_box()
        assert abs(after['x']-before['x']-30)<2 and abs(after['y']-before['y']-20)<2,(before,after)
        expect(ep.get_by_role('spinbutton',name='同时分析的任务数',exact=True)).to_have_value('7')
        fr = focus('前端分析')
        expect(fr.get_by_role('spinbutton', name='同时分析的任务数', exact=True)).to_have_value('50')
        expect(fr.get_by_role('combobox', name='分析模型', exact=True)).to_contain_text('模型 1')
        fr.get_by_role('combobox', name='分析模型', exact=True).click()
        page.get_by_role('option', name='模型 3 · test', exact=True).click()
        graph = focus('资源与执行图分析')
        graph.get_by_role('combobox', name='分析模型', exact=True).click()
        page.get_by_role('option', name='模型 2 · test', exact=True).click()
        variables = focus('变量与绑定分析')
        expect(variables.get_by_role('combobox', name='分析模型', exact=True)).to_contain_text('模型 1')
        fit('pipeline-variables')
        graph = focus('资源与执行图分析')
        expect(graph.get_by_role('spinbutton', name='连续无变化轮数', exact=True)).to_be_hidden()
        graph.locator('details.advanced-options > summary').click()
        expect(graph.get_by_role('spinbutton', name='连续无变化轮数', exact=True)).to_have_value('3')
        graph.get_by_role('spinbutton', name='连续无变化轮数', exact=True).fill('4')
        normal = focus('生成普通 Testsuite')
        expect(normal.get_by_role('spinbutton', name='同时分析的任务数', exact=True)).to_have_value('50')
        normal.get_by_role('combobox', name='分析模型', exact=True).click()
        page.get_by_role('option', name='模型 3 · test', exact=True).click()
        authentication = focus('生成认证 Testsuite')
        expect(authentication.get_by_role('combobox', name='分析模型', exact=True)).to_contain_text('模型 1')
        resources = focus('生成资源测试数据')
        expect(resources.get_by_role('spinbutton', name='同时分析的任务数', exact=True)).to_have_value('50')
        fit('pipeline-gathering')
        refiner = focus('修复失败套件')
        expect(refiner.get_by_role('spinbutton', name='同时分析的任务数', exact=True)).to_have_value('50')
        refiner.get_by_role('combobox', name='分析模型', exact=True).click()
        page.get_by_role('option', name='模型 2 · test', exact=True).click()
        updated_data = focus('定向更新测试数据')
        expect(updated_data.get_by_role('combobox', name='分析模型', exact=True)).to_contain_text('模型 1')
        updated_data.get_by_role('combobox', name='分析模型', exact=True).click()
        page.get_by_role('option', name='模型 3 · test', exact=True).click()
        loop = focus_group('原站验证与 Refine 闭环')
        expect(page.locator('[data-control="condition"]')).to_contain_text('最多 4 轮')
        expect(page.locator('[data-control="exit"]')).to_contain_text('结束闭环')
        # Zoomed views virtualize off-screen nodes; the expanded loop body
        # remains in this same canvas rather than opening another scope.
        expect(loop.locator('.workflow-group-frame')).to_be_visible()
        expect(page.locator('.parameter-node.in-group')).not_to_have_count(0)
        fit('pipeline-refinement')
        page.get_by_test_id('language-switch').click();page.locator('button[lang="en-US"]').click()
        expect(page.locator('[data-control="condition"]')).to_contain_text('Stop the loop?')
        expect(page.locator('vflow')).to_contain_text('Refine again')
        page.get_by_test_id('language-switch').click();page.locator('button[lang="zh-CN"]').click()
        focus_group('Refine 单轮修复与数据更新')
        expect(page.get_by_role('heading', name='备份修复结果', exact=True)).to_be_visible()
        expect(page.get_by_role('heading', name='备份更新后的数据', exact=True)).to_be_visible()
        fit('pipeline-refinement-body')
        # Execution uses the second experiment model; analysis/generation stay
        # on their own native default. There is only one verification editor.
        page.get_by_role('combobox', name='定位节点', exact=True).click()
        expect(page.get_by_role('option').filter(has_text='在原站执行 Testsuite')).to_have_count(1)
        page.get_by_role('option').filter(has_text='在原站执行 Testsuite').click()
        page.locator('.mat-mdc-select-panel').wait_for(state='hidden')
        execution=page.locator('.parameter-node').filter(has=page.get_by_role('heading', name='在原站执行 Testsuite', exact=True))
        expect(execution).to_have_count(1)
        expect(execution.get_by_role('combobox', name='测试模型', exact=True)).to_contain_text('模型 2')
        execution.get_by_role('combobox', name='测试模型', exact=True).click()
        page.get_by_role('option',name='模型 3 · test',exact=True).click()
        ep = focus('接口分析')
        expect(ep.get_by_role('spinbutton', name='同时分析的任务数', exact=True)).to_have_value('7')
        page.get_by_role('button', name='下一步', exact=True).click()
        expect(focus('接口分析')).to_contain_text('7')
        assert len(captured) == 1
        page.get_by_role('button', name='开始执行', exact=True).click()
        page.wait_for_url('**/experiments/workflows/runs/planned-run?*')
        assert len(captured) == 2
        assert captured[-1]['parameters']['refine']['refinement']['model'] == 'test/model-2'
        assert captured[-1]['parameters']['refine']['resources']['model'] == 'test/model-3'
        assert captured[-1]['parameters']['refine']['verification_options']['execution']['model'] == 'test/model-3'
        values = captured[-1]['parameters']['generation_options']
        assert values['export']['service'] is None
        assert values['static']['endpoint']['model'] == 'test/model-2'
        assert values['static']['endpoint']['workers'] == 7
        assert values['static']['frontend']['model'] == 'test/model-3'
        assert values['static']['frontend']['workers'] == 50
        assert values['static']['topograph']['workers'] == 50
        assert values['static']['topograph']['model'] == 'test/model-1'
        assert values['dynamic']['graphs']['model'] == 'test/model-2'
        assert values['dynamic']['variables']['model'] == 'test/model-1'
        assert values['preparation']['endpoints_file'] == 'exports/endpoints.json'
        assert values['models']['service'] == 'ground/ground'
        assert values['dynamic']['graphs']['unchanged_rounds'] == 4
        assert values['gathering']['suites']['model'] == 'test/model-3'
        assert values['gathering']['authentication']['model'] == 'test/model-1'
        assert values['gathering']['resources']['workers'] == 50
        (SCENE/'output/pipeline-submission.json').write_text(json.dumps(captured[-1], ensure_ascii=False, indent=2))

        print('[测试] 并行生成的划分测试组卡片在不同的原生路径保存组数和高级选项。', flush=True)
        roots = tasks(SCENE.parents[2], 'task')
        definition = next(item for item in roots if item['name'] == 'multi-generate')
        recipe = 'testsuite/hours/generate.yaml'
        models = [{'value': 'test/model-1', 'label': '模型 1', 'provider': 'test'}]
        page.unroute('**/api/catalog*')
        page.route('**/api/catalog*', lambda route: route.fulfill(json={
            'tasks': roots, 'models': models, 'recipes': [
                {'recipe': recipe, 'title': 'Hours', 'purpose': 'generate', 'models': ['test/model-1']},
            ],
        }))
        task_dir = str(work/'workspace/tasks/hours-multi')
        page.goto(url+'/tasks/workflows/new?directory='+quote(task_dir)+'&task='+quote(definition['key']))
        page.get_by_role('button', name='下一步', exact=True).click()
        partition = focus('划分测试组')
        groups = partition.get_by_role('spinbutton', name='测试组数量', exact=True)
        expect(groups).to_have_value('2')
        groups.fill('5')
        partition.locator('details.advanced-options > summary').click()
        unchanged = partition.get_by_role('spinbutton', name='连续无变化轮数', exact=True)
        expect(unchanged).to_have_value('3')
        unchanged.fill('4')
        expect(groups).to_have_value('5')
        page.get_by_role('button', name='下一步', exact=True).click()
        partition = focus('划分测试组')
        expect(partition.locator('.parameter-node-review').first.locator('dd').first).to_have_text('5')
        page.get_by_role('button', name='开始执行', exact=True).click()
        page.wait_for_url('**/tasks/workflows/runs/planned-run?*')
        assert len(captured) == 3 and captured[-1]['directory'] == task_dir
        grouping = captured[-1]['parameters']['pipeline_options']['analysis_options']['grouping']
        assert grouping['groups'] == 5 and 'groups' not in grouping['options'], grouping
        assert grouping['options']['unchanged_rounds'] == 4, grouping
        (SCENE/'output/multi-pipeline-submission.json').write_text(json.dumps(captured[-1], ensure_ascii=False, indent=2))
        print('[通过] 正确提交 5 个测试组，保留独立的连续无变化轮数。', flush=True)
        from picker import exercise as check_picker
        check_picker(page,url,work)
        for old in ('failure.png','failure.html'):
            (SCENE/'output'/old).unlink(missing_ok=True)
        print('[通过] 单层与两层组合工作流：微型任务图、独立模型及同名参数、默认值、明暗/小屏视图；每次确认仅提交一次原生嵌套参数。',flush=True)
    except BaseException:
        page.screenshot(path=str(SCENE/'output/failure.png'),full_page=True)
        (SCENE/'output/failure.html').write_text(page.content())
        raise
    finally:
        try:close()
        finally:finish_server(SCENE)


if __name__=='__main__':main()
