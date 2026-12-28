"""Native judge input widgets and immutable result navigation."""
from pathlib import Path
import json
import sys
from urllib.parse import parse_qs,quote,urlsplit
from playwright.sync_api import expect
SCENE=Path(__file__).resolve().parent
REPO=SCENE.parents[2]
sys.path.insert(0,str(SCENE.parent))
from support import start,browser,finish_server,request
from wcs_dashboard.catalog import tasks


def check_workbench(page, url, directory, reply):
    sent = []
    removed = []
    progress_reads = []
    capacity = {'limit': 49, 'reserved': 40}
    first = 'wcs/infer-result/hours/infer_first:latest'
    second = 'wcs/infer-result/hours/infer_second:latest'
    runner = 'wcs/judge-bundle/hours/20261214-120000:latest'
    runner_id = 'sha256:fixture'
    old_package, first_package, second_package = [
        {'package': experiment + '/' + identity,
         'identity': identity, 'experiment': experiment, 'published_at': timestamp}
        for experiment, identity, timestamp in (
            ('imported-1', 'old', '2026-12-10T11:30:00Z'),
            ('imported-1', 'first', '2026-12-13T11:30:00Z'),
            ('imported-2', 'second', '2026-12-14T11:30:00Z'),
        )
    ]
    rows = [
        {'id': 'running', 'target': 'infer', 'generation': 'hours-generate', 'state': 'RUNNING',
         'native_state': 'RUNNING', 'created': '2026-12-14T12:00:00Z',
         'source_model': 'Model A', 'harness': 'opencode', 'image': first,
         'groups': {'total': 5, 'completed': 2, 'failed': 0}},
        {'id': 'scored', 'target': 'golden', 'generation': 'hours-generate', 'state': 'COMPLETED',
         'native_state': 'COMPLETED', 'created': '2026-12-14T11:00:00Z',
         'groups': {'total': 5, 'completed': 5, 'failed': 0},
         'score': {'score': 0.75, 'perfect': 3, 'total': 4}, 'report': '/example/result.json'},
        {'id': 'waiting', 'target': 'infer', 'website': 'docspell', 'state': 'SCHEDULED',
         'native_state': 'RUNNING', 'created': '2026-12-14T10:00:00Z', 'source_model': 'Model B',
         'groups': {'total': 10, 'completed': 0, 'failed': 0}},
    ]

    def judging_api(route):
        request = route.request
        path = urlsplit(request.url).path
        if request.method == 'POST':
            sent.append(request.post_data_json)
            route.fulfill(status=202, json={'id': str(len(sent)), 'source': 'fixture',
                                           'events_url': '/api/judge-test-events/' + str(len(sent))})
        elif request.method == 'PUT':
            assert path.endswith('/capacity')
            assert request.post_data_json == {'directory': directory, 'limit': 50}
            capacity['limit'] = 50
            route.fulfill(json=capacity)
        elif request.method == 'DELETE':
            assert path.endswith('/running/groups')
            assert request.post_data_json == {'directory': directory, 'roles': ['group-1', 'group-2']}
            removed.extend(request.post_data_json['roles'])
            route.fulfill(json={'deleted': removed, 'errors': []})
        elif path.endswith('/groups'):
            progress_reads.append(path)
            progress = min(len(progress_reads), 2)
            groups = [
                {'role': 'group-1', 'state': 'RUNNING', 'progress': {'completed': progress, 'total': 8},
                 'score': {'score': 0.5, 'perfect': 1, 'total': 2}, 'provisional': True},
                {'role': 'group-2', 'state': 'COMPLETED', 'progress': {'completed': 8, 'total': 8},
                 'score': {'score': 0.0, 'perfect': 0, 'total': 5}},
                {'role': 'group-3', 'state': 'PENDING'},
            ]
            route.fulfill(json=reply({'can_delete': True, 'groups': [g for g in groups if g['role'] not in removed]}))
        elif path.endswith('/options'):
            route.fulfill(json=reply({
                'runners': [{'value': runner, 'label': 'hours/20261214-120000', 'website': 'hours',
                             'image_id': runner_id, 'reference': True, 'default_model': 'deepseek-direct'}],
                'models': [{'value': 'deepseek-direct', 'label': 'deepseek-direct', 'provider': 'ds'},
                           {'value': 'claude', 'label': 'claude', 'provider': 'anthropic'}],
                'images': [{'value': tag, 'label': label, 'website': website}
                           for tag, label, website in ((first, 'hours/A', 'hours'), (second, 'hours/B', 'hours'),
                                                       ('other', 'Another site', 'fugu'))],
            }))
        elif path.endswith('/publications'):
            query = parse_qs(urlsplit(request.url).query)
            assert query['runner_image'] == [runner] and query['runner_image_id'] == [runner_id]
            route.fulfill(json=reply([
                {'experiment': 'imported-1', 'versions': [first_package, old_package]},
                {'experiment': 'imported-2', 'versions': [second_package]},
            ]))
        else:
            route.fulfill(json=reply({'task': 'Hours judge', 'runs': rows, **capacity}))

    def submission_events(route):
        data = {'id': 'terminal', 'source': 'fixture', 'type': 'wcs.command.finished',
                'data': {'exit_code': 0, 'result': {'status': 'ok', 'data': {'run_id': 'fixture'}}}}
        route.fulfill(content_type='text/event-stream', body='data: ' + json.dumps(data) + '\n\n')

    page.route('**/api/tasks/judging**', judging_api)
    page.route('**/api/judge-test-events/*', submission_events)
    page.goto(url + '/tasks/judging?directory=' + quote(directory))
    expect(page.get_by_role('heading', name='评测工作台')).to_be_visible()
    expect(page.get_by_text('已占用 40 / 49 套环境')).to_be_visible()
    expect(page.get_by_text('需要 10 套环境')).to_be_visible()
    page.screenshot(path=str(SCENE/'output/judge-capacity.png'))
    page.get_by_role('spinbutton', name='并发环境数').fill('50')
    page.get_by_role('button', name='应用并发上限').click()
    expect(page.get_by_text('已占用 40 / 50 套环境')).to_be_visible()
    expect(page.get_by_text('完成 2 / 5 组')).to_be_visible()
    expect(page.get_by_text('75%')).to_be_visible()
    page.get_by_role('button', name='评测详情').first.click()
    side = page.get_by_role('complementary', name='评测详情')
    expect(side.get_by_role('link', name='查看评测流程')).to_have_attribute(
        'href', __import__('re').compile('/tasks/workflows/runs/running\\?directory='))
    expect(side.get_by_text('50%')).to_be_visible()
    expect(side.get_by_text('2 / 8', exact=True)).to_be_visible(timeout=7000)
    expect(side.get_by_text('0%', exact=True)).to_be_visible()
    page.screenshot(path=str(SCENE/'output/judge-workbench.png'))
    side.get_by_role('checkbox', name='选择 group-1', exact=True).check()
    side.get_by_role('checkbox', name='选择 group-2', exact=True).check()
    side.get_by_role('button', name='删除分组').click()
    page.get_by_role('dialog').get_by_role('button', name='删除分组').click()
    expect(side.get_by_text('group-1', exact=True)).to_have_count(0)
    expect(side.get_by_text('group-2', exact=True)).to_have_count(0)
    expect(side.get_by_text('group-3', exact=True)).to_be_visible()
    assert removed == ['group-1', 'group-2']
    side.get_by_role('button', name='关闭', exact=True).click()

    page.get_by_role('button', name='新建评测').click()
    page.get_by_role('combobox', name='评测 Runner 镜像').click()
    page.get_by_role('option', name='hours/20261214-120000').click()
    packages = page.get_by_role('region', name='Testsuite 发布包')
    images = page.get_by_role('region', name='推理结果镜像')
    newest = packages.get_by_role('checkbox', name=__import__('re').compile('2026-12-13'))
    expect(newest).to_be_checked()
    packages.get_by_role('checkbox', name=__import__('re').compile('2026-12-10')).check()
    expect(newest).not_to_be_checked()
    model = page.get_by_role('combobox', name='测试模型')
    expect(model).to_have_text('deepseek-direct · ds')
    model.click()
    page.get_by_role('option', name='claude · anthropic').click()
    expect(images.get_by_role('checkbox', name='Another site')).to_have_count(0)
    images.get_by_role('checkbox', name='全选推理镜像').check()
    expect(images.get_by_role('checkbox', name='hours/A')).to_be_checked()
    expect(images.get_by_role('checkbox', name='hours/B')).to_be_checked()
    page.screenshot(path=str(SCENE/'output/judge-workbench-picker.png'))
    page.get_by_role('checkbox', name='同时评测原站').check()
    page.get_by_role('button', name='下一步', exact=True).click()
    expect(page.get_by_role('listitem').filter(has_text='hours/B')).to_be_visible()
    expect(page.get_by_text('共 6 套环境，每个评测对象 2 套')).to_be_visible()
    page.screenshot(path=str(SCENE/'output/judge-workbench-review.png'))
    page.get_by_role('button', name='提交评测').click()
    expect(page.get_by_role('status').filter(has_text='已提交 3 项评测')).to_be_visible()
    selected_packages = [{key: item[key] for key in ('package', 'identity')} for item in (old_package, second_package)]
    assert sent == [{'directory': directory, 'runner_image': runner, 'runner_image_id': runner_id,
                     'publications': selected_packages,
                     'image': image, 'model': 'claude'} for image in (first, second, None)]
    page.set_viewport_size({'width': 390, 'height': 844})
    expect(page.get_by_role('heading', name='评测工作台')).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    page.get_by_role('button', name='评测详情').first.click()
    expect(side.get_by_text('group-3', exact=True)).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    page.screenshot(path=str(SCENE/'output/judge-workbench-mobile.png'))
    print('[通过] 评测工作台显示分组与评分，按网站过滤镜像，一次提交两个推理评测和一个原站评测。')


def check_inference_logs(page, url, directory):
    batch = {'id': 'batch', 'title': '', 'site': 'ckan', 'site_title': 'CKAN', 'created': '2026-12-14T11:00:00Z'}
    run = {'id': 'batch/trial-1', 'trial': 'trial-1', 'attempt': 'attempt', 'batch': batch,
           'model': 'claude-sonnet', 'harness': 'mini-swe-agent', 'state': 'failed', 'stage': 1,
           'repetition': 1, 'attempts': [], 'committable': True}
    cancelled = {**run, 'id': 'batch/trial-2', 'trial': 'trial-2', 'attempt': 'cancelled-attempt',
                 'model': 'deepseek-think', 'state': 'cancelled', 'deletable': True}
    rows = [run, cancelled]
    sessions = [{'id': 'mini-first', 'ordinal': 1}, {'id': 'mini-resume', 'ordinal': 2}]

    def api(route):
        address = urlsplit(route.request.url)
        if route.request.method == 'POST':
            assert address.path.endswith('/actions')
            assert route.request.post_data_json == {'directory': directory, 'action': 'delete', 'targets': [
                {'batch': 'batch', 'trial': 'trial-2', 'attempt': 'cancelled-attempt'},
            ]}
            rows.remove(cancelled)
            route.fulfill(json={'items': [{'batch': 'batch', 'trial': 'trial-2', 'deleted': True}]})
        elif address.path.endswith('/harness-logs'):
            query = parse_qs(address.query)
            session = query.get('session', ['mini-resume'])[0]
            earlier = 'end' in query
            content = ('Earlier task output' if earlier else 'Original validation'
                       if session == 'mini-first' else 'ContextWindowExceededError')
            route.fulfill(json={'sessions': sessions, 'session': session, 'content': content,
                                'older_end': None if earlier else 20, 'newer_end': 40 if earlier else None})
        elif address.path.endswith('/logs'):
            route.fulfill(json={'logs': [{'time': batch['created'], 'message': 'Workflow ended'}]})
        elif address.path.endswith('/options'):
            route.fulfill(json={'task': 'CKAN inference', 'recipes': [], 'models': [], 'harnesses': [], 'max_retries': 10})
        else:
            route.fulfill(json={'batches': [batch], 'runs': rows, 'limit': 2})

    page.route('**/api/tasks/inference**', api)
    page.goto(url + '/tasks/inference?directory=' + quote(directory))
    page.get_by_role('checkbox', name='选择 claude-sonnet 第 1 次推理').check()
    page.get_by_role('button', name='预览推理日志').click()
    expect(page.locator('.log-body pre')).to_contain_text('ContextWindowExceededError')
    expect(page.get_by_role('button', name='手动提交镜像')).to_be_visible()
    page.get_by_role('combobox', name='推理调用').click()
    page.get_by_role('option', name='第 1 次调用').click()
    expect(page.locator('.log-body pre')).to_contain_text('Original validation')
    page.get_by_role('button', name='查看更早的日志').click()
    expect(page.locator('.log-body pre')).to_contain_text('Earlier task output')
    expect(page.get_by_role('button', name='查看更新的日志')).to_be_enabled()
    page.screenshot(path=str(SCENE/'output/inference-log-preview.png'))
    page.get_by_role('button', name='工作流日志').click()
    expect(page.locator('.log-body pre')).to_contain_text('Workflow ended')
    expect(page.get_by_role('button', name='删除')).to_have_count(0)
    page.get_by_role('checkbox', name='选择 deepseek-think 第 1 次推理').check()
    page.get_by_role('button', name='删除').click()
    confirmation = page.get_by_role('dialog')
    expect(confirmation).to_contain_text('删除 1 项已取消推理')
    page.screenshot(path=str(SCENE/'output/inference-delete.png'), animations='disabled')
    confirmation.get_by_role('button', name='删除', exact=True).click()
    expect(page.get_by_text('已删除 1 项推理')).to_be_visible()
    expect(page.get_by_role('checkbox', name='选择 deepseek-think 第 1 次推理')).to_have_count(0)
    expect(page.get_by_role('checkbox', name='选择 claude-sonnet 第 1 次推理')).to_be_visible()
    page.unroute('**/api/tasks/inference**', api)



def check_inference_presets(page, url, directory):
    presets = []
    submissions = []
    recipe = {'recipe': 'experiments/infer/ckan/infer.yaml', 'title': 'CKAN', 'models': ['first']}

    def api(route):
        request = route.request
        endpoint = urlsplit(request.url).path
        if request.method == 'PUT' and endpoint.endswith('/presets'):
            preset = {**request.post_data_json['preset'], 'id': 'baseline'}
            presets[:] = [preset]
            route.fulfill(json=preset)
        elif request.method == 'POST' and endpoint.endswith('/batches'):
            submissions.append(request.post_data_json)
            route.fulfill(status=202, json={'id': 'batch', 'source': 'fixture', 'events_url': '/api/infer-test-events'})
        elif endpoint.endswith('/options'):
            route.fulfill(json={'task': 'CKAN inference', 'recipes': [recipe], 'presets': presets,
                                'models': [{'value': 'first', 'label': 'First', 'provider': 'test'},
                                           {'value': 'second', 'label': 'Second', 'provider': 'test'}],
                                'harnesses': ['mini-swe-agent', 'opencode', 'pi'], 'max_retries': 10})
        else:
            route.fulfill(json={'batches': [], 'runs': [], 'limit': 2})

    def events(route):
        event = {'id': 'terminal', 'source': 'fixture', 'type': 'wcs.command.finished',
                 'data': {'exit_code': 0, 'result': {'status': 'ok', 'data': {'run_id': 'trial'}}}}
        route.fulfill(content_type='text/event-stream', body='data: ' + json.dumps(event) + '\n\n')

    page.route('**/api/tasks/inference**', api)
    page.route('**/api/infer-test-events', events)
    page.goto(url + '/tasks/inference?directory=' + quote(directory))
    page.get_by_role('button', name='新建批次').click()
    dialog = page.get_by_role('dialog')
    editor = dialog.get_by_role('region', name='模型组合预设')
    active = dialog.get_by_role('region', name='本批次启用的预设')
    expect(editor.get_by_role('combobox', name='模型', exact=True)).to_have_text('First · test')
    expect(dialog.get_by_role('checkbox', name='给予 endpoints')).to_be_checked()
    database = dialog.get_by_role('checkbox', name='给予 database contracts')
    expect(database).to_be_checked()
    live_reference = dialog.get_by_role('checkbox', name='给予 live reference')
    expect(live_reference).to_be_checked()
    editor.get_by_role('textbox', name='预设名称').fill('双模型基线')
    editor.get_by_role('button', name='添加模型').click()
    editor.get_by_role('combobox', name='模型', exact=True).nth(1).click()
    page.get_by_role('option', name='Second · test').click()
    editor.get_by_role('spinbutton', name='次数', exact=True).nth(1).fill('2')
    editor.get_by_role('button', name='保存并启用').click()
    expect(active.get_by_text('双模型基线', exact=True)).to_be_visible()
    editor.get_by_role('button', name='启用预设', exact=True).click()
    expect(active.get_by_role('combobox', name='Harness')).to_have_count(2)
    active.get_by_role('combobox', name='Harness').nth(1).click()
    page.get_by_role('option', name='pi').click()
    database.uncheck()
    live_reference.uncheck()
    assert editor.bounding_box()['x'] < active.bounding_box()['x']
    page.screenshot(path=str(SCENE/'output/inference-presets.png'), animations='disabled')
    dialog.get_by_role('button', name='确认批次').click()
    expect(dialog.get_by_role('checkbox', name='给予 database contracts')).not_to_be_checked()
    expect(dialog.get_by_role('checkbox', name='给予 live reference')).not_to_be_checked()
    dialog.get_by_role('button', name='提交 6 项').click()
    expect(dialog).not_to_be_visible()
    assert len(submissions) == 1
    assert submissions[0] == {
        'directory': directory, 'recipe': recipe['recipe'], 'name': '',
        'combinations': [
            {'model': model, 'repetitions': runs, 'harness': harness}
            for harness in ('mini-swe-agent', 'pi') for model, runs in (('first', 1), ('second', 2))
        ],
        'include_endpoints': True, 'include_database_contracts': False,
        'include_live_reference': False,
        'timeout_seconds': 21600, 'max_retries': 10,
    }
    page.reload()
    page.set_viewport_size({'width': 390, 'height': 844})
    page.get_by_role('button', name='新建批次').click()
    expect(live_reference).to_be_checked()
    expect(editor.get_by_role('textbox', name='预设名称')).to_have_value('双模型基线')
    expect(active.get_by_text('从左侧启用模型预设')).to_have_count(1)
    assert editor.bounding_box()['y'] < active.bounding_box()['y']
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    page.screenshot(path=str(SCENE/'output/inference-presets-mobile.png'), animations='disabled')
    dialog.get_by_role('button', name='取消', exact=True).click()
    page.set_viewport_size({'width': 1440, 'height': 1000})
    page.unroute('**/api/tasks/inference**', api)
    page.unroute('**/api/infer-test-events', events)
    print('[通过] 模型预设可重新加载，同一预设使用不同 Harness，且消融选项随批次提交。', flush=True)


def main():
    print('[测试] 在工作台选择 Runner 镜像与组包，并核对推理产物和评测记录的展示。',flush=True)
    _,url=start(SCENE)
    definition=next(item for item in tasks(REPO) if item['name']=='judge-pipeline')
    directory=str(SCENE/'output/work/workspace/hours/judge')
    page,close=browser(SCENE);page.emulate_media(color_scheme='dark')
    mutations=[]
    def reply(data):return {'exit_code':0,'result':{'status':'ok','data':data,'errors':[],'warnings':[]}}
    def route(route):
        path=urlsplit(route.request.url).path
        if route.request.method!='GET':mutations.append(path)
        if path=='/api/catalog':route.fulfill(json={'tasks':[definition],'recipes':[],'credentials':[]})
        elif path=='/api/experiments/presentation':route.fulfill(json={'title':'Hours','purpose':'judge','models':[{'value':'test/analysis','label':'Analysis','provider':'test'},{'value':'test/execution','label':'Execution','provider':'test'}]})
        elif path=='/api/experiments/status':route.fulfill(json=reply({'projects':[{'group':'runner','services':[{'service':'runner','state':'running'}]}],
            'dependencies':[{'alias':'judge-base','directory':'/explicit/provider','reservation_state':'reserved'}],
            'consumers':[{'workspace':'/explicit/peer-restore'}]}))
        elif path=='/api/resources/actual':route.fulfill(json=reply({'containers':[]}))
        elif path=='/api/experiments/artifacts':route.fulfill(json=reply({'commits':[], 'evaluations':[
            {'flow_run_id':'good-low','created_at':'2026-11-02T00:00:00Z','state':'completed','source_model':'model-low',
             'rendered':'/explicit/peer-restore','infer_directory':'/explicit/infer-one',
             'score':{'task_score':{'score':0.2}}},
            {'flow_run_id':'failure','created_at':'2026-11-02T01:00:00Z','state':'failed','source_model':'model-failed',
             'rendered':'/explicit/failed-restore','infer_directory':'/explicit/infer-two'}]}))
        elif path=='/api/workflows/inputs':route.fulfill(json=reply({'infer':[{'value':'/explicit/infer-one','label':'Hours · model-one'},{'value':'/explicit/infer-two','label':'Hours · model-two'}]}))
        else:route.continue_()
    page.route('**/api/**',route)
    try:
        page.goto(url+'/experiments/workflows/new?directory='+quote(directory))
        page.get_by_role('button',name='完整评测',exact=True).click()
        page.get_by_role('button',name='下一步',exact=True).click()
        page.locator('vflow').wait_for()
        def focus(title):
            page.get_by_role('combobox',name='定位节点',exact=True).click()
            page.get_by_role('option',name=title+' · 工作流',exact=True).click()
            page.locator('.mat-mdc-select-panel').wait_for(state='hidden')
            card=page.locator('.parameter-node').filter(has=page.get_by_role('heading',name=title,exact=True))
            return card
        restore=focus('恢复推理产物')
        infer=restore.get_by_role('combobox',name='推理产物',exact=True)
        expect(infer).to_be_visible()
        assert infer.locator('xpath=ancestor::details').count()==0
        expect(infer).to_contain_text('model-one')
        infer.click();page.get_by_role('option',name='Hours · model-two',exact=True).click()
        page.locator('.mat-mdc-select-panel').wait_for(state='hidden')
        page.wait_for_timeout(300)
        page.screenshot(path=str(SCENE/'output/judge-parameters.png'),full_page=True)
        page.goto(url+'/experiments/detail?directory='+quote(directory))
        page.get_by_role('button',name='产物与依赖',exact=True).click()
        expect(page.get_by_role('heading',name='model-failed',exact=True)).to_be_visible()
        expect(page.locator('.evidence-panel .badge').filter(has_text='失败')).to_be_visible()
        page.get_by_role('combobox',name='评测记录',exact=True).click()
        page.get_by_role('option').filter(has_text='model-low').click()
        expect(page.locator('.evidence-panel .badge').filter(has_text='已完成')).to_be_visible()
        expect(page.locator('.evidence-panel')).to_contain_text('20%')
        expect(page.get_by_role('link',name='judge-base',exact=True)).to_have_attribute('href',__import__('re').compile('directory=%2Fexplicit%2Fprovider'))
        runtime=page.get_by_role('link',name='打开恢复实验',exact=True)
        assert runtime.count()==2
        expect(runtime.first).to_have_attribute('href',__import__('re').compile('directory=%2Fexplicit%2Fpeer-restore'))
        page.screenshot(path=str(SCENE/'output/judge-results.png'),full_page=True)
        assert not mutations,mutations
        print('[通过] 可切换推理产物，低分与失败分开显示，浏览不重跑业务。')
        check_inference_logs(page, url, str(SCENE/'output/work/workspace/tasks/infer'))
        check_inference_presets(page, url, str(SCENE/'output/work/workspace/tasks/infer'))
        check_workbench(page, url, str(SCENE/'output/work/workspace/tasks/hours-judge'), reply)
    finally:close();finish_server(SCENE)

if __name__=='__main__':main()
