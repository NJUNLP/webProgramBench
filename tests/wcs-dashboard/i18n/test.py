"""Runtime localization against the real built frontend; no Docker or flow actions."""
import json
from pathlib import Path
import shutil
import sys
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

from playwright.sync_api import expect

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from support import start, browser, request, finish_server
from test_i18n import test_resources_and_builtin_catalogs

SCENE = Path(__file__).resolve().parent


def main():
    print('[测试] zh_CN/en_US 资源、即时切换、状态/时间/任务名称、表单保留、刷新记忆及缺键回退。', flush=True)
    test_resources_and_builtin_catalogs()
    work = SCENE/'output/work'
    for area in ('experiments/example', 'workflows'):
        (work/area).mkdir(parents=True, exist_ok=True)
    for source, target in [('experiment.yaml', 'experiments/example/experiment.yaml'),
                           ('ground.compose.yaml', 'experiments/example/ground.compose.yaml'),
                           ('flows.py', 'workflows/flows.py')]:
        shutil.copyfile(SCENE/'inputs'/source, work/target)
    work, url = start(SCENE)
    page, close = browser(SCENE)
    requests = []
    page.on('request', lambda r: requests.append((r.method, r.url, r.resource_type)))
    page.add_init_script("""window.__streams=0; const Native=window.EventSource;
      window.EventSource=class extends Native {constructor(...args){super(...args);window.__streams++;}};
    """)
    directory = str(work/'workspace/hours/generate')
    def reply(data):
        return {'exit_code': 0, 'result': {'status': 'ok', 'data': data, 'errors': [], 'warnings': []}}
    batch = {'directory': directory, 'title': 'Hours', 'purpose': 'generate', 'note': '保留原始备注',
             'exists': True, 'reservation_state': 'reserved', 'expected_containers': 1, 'projects': []}
    presentation = {**batch, 'models': [{'value': 'demo/my-model', 'label': 'my-model', 'provider': 'demo'}]}
    run = {'run_id': 'example-run', 'directory': directory, 'entrypoint': str(work/'workflows/flows.py')+':endpoint',
           'state_type': 'RUNNING', 'created': '2026-10-26T01:23:00Z',
           'tasks': [{'task_run_id': 'step-1', 'name': 'endpoint-multi', 'state': 'Running', 'run_count': 2}]}
    mocks = {
        '/api/experiments': reply({'configured': True, 'batches': [batch], 'resources': [], 'borrowings': [], 'policy': {}}),
        '/api/resources/allocations': reply({'pools': [{'key':'10.210.0.0/24','kind':'ip','start':181534720,'end':181534975}], 'reservations':[], 'occupied':[], 'experiments':[], 'sources':{'ledger':True,'docker':True,'host':True}, 'errors':[]}),
        '/api/resources/actual': reply({'containers': [], 'networks': [], 'volumes': []}),
        '/api/resources/host': reply({'host': {'hostname': 'test-host', 'cpu': {'busy_percent': 20, 'logical_cores': 8},
            'memory': {'available_bytes': 1024**3, 'total_bytes': 2*1024**3, 'used_percent': 50},
            'filesystems': [{'mountpoint': '/', 'available_bytes': 1024**3, 'total_bytes': 2*1024**3, 'used_bytes': 1024**3, 'used_percent': 50}]}}),
        '/api/overview/workflows': reply({'runs': [run]}),
        '/api/workflows': reply({'runs':[run],'next_offset':None}),
        '/api/experiments/presentation': presentation,
        '/api/experiments/status': reply({'reservation_state': 'reserved', 'projects': [
            {'group': 'ground', 'services': [{'service': 'ground', 'container_id': 'fixture', 'state': 'running'}]}]}),
        '/api/workflows/example-run': reply(run),
        '/api/jobs': reply({'jobs': [], 'inspection': {'success': True}}),
    }
    run['graph']={'root':'example-run', 'scopes':[{'id':'example-run','kind':'flow','title_key':'catalog.endpoint.title','state_type':'RUNNING'}], 'nodes':[{'task_run_id':'step-1','scope_id':'example-run','kind':'task','name':'endpoint-multi','title_key':'stages.endpoint','run_count':2,'state_type':'RUNNING','progress':[{'iteration':2,'completed':1,'total':2,'percent':50}]}],'edges':[]}
    (SCENE/'output/api-fixtures.json').write_text(json.dumps(mocks, ensure_ascii=False, indent=2))
    def route_api(route):
        path = urlsplit(route.request.url).path
        if path.endswith('/events'):
            event = {'id': '1', 'source': 'urn:wcs:wcs-exp:workflow.events', 'type': 'wcs.command.finished',
                     'data': {'exit_code': 0, 'result': {'status': 'ok', 'data': {}}}}
            route.fulfill(content_type='text/event-stream', body='data: '+json.dumps(event)+'\n\n')
        elif path in mocks:
            route.fulfill(json=mocks[path])
        else:
            route.continue_()
    page.route('**/api/**', route_api)
    def language(target):
        page.evaluate('window.__marker = window.__marker || Math.random()')
        before = page.evaluate('({marker:window.__marker,streams:window.__streams,path:location.href})')
        docs = sum(r[2] == 'document' for r in requests)
        page.get_by_test_id('language-switch').click()
        page.get_by_role('menuitem', name={'en_US': 'English (US)', 'zh_CN': '简体中文'}[target]).click()
        expect(page.locator('html')).to_have_attribute('lang', target.replace('_', '-'))
        assert before == page.evaluate('({marker:window.__marker,streams:window.__streams,path:location.href})')
        assert docs == sum(r[2] == 'document' for r in requests)
    def navigate(name):
        page.get_by_role('navigation', name='Main navigation').get_by_role('link', name=name, exact=True).click()
    try:
        # The dictionaries are real static assets served by the packaged server.
        for locale in ('zh_CN', 'en_US'):
            with urlopen(url+'/i18n/'+locale+'.json') as response:
                data = json.load(response)
            assert data['nav']['overview'] == ('总览' if locale == 'zh_CN' else 'Overview')
        assert request(url, 'catalog')['tasks'][0]['title_key'] == 'catalog.endpoint.title'
        page.goto(url)
        expect(page.get_by_role('heading', name='总览', exact=True)).to_be_visible()
        page.screenshot(path=str(SCENE/'output/overview-zh_CN.png'), full_page=True)
        language('en_US')
        expect(page.get_by_role('heading', name='Overview', exact=True)).to_be_visible()
        expect(page.get_by_text('Logical cores: 8', exact=True)).to_be_visible()
        expect(page.get_by_text('Total runs: 1', exact=True)).to_be_visible()
        expect(page.get_by_text('Hours · Testsuite generation · 保留原始备注', exact=True)).to_be_visible()
        page.screenshot(path=str(SCENE/'output/overview-en_US.png'), full_page=True)
        print('[检查] 总览、参数化统计和用户备注已随语言正确展示。', flush=True)
        navigate('Resources')
        page.get_by_role('button', name='Experiment allocations', exact=True).click()
        language('zh_CN')
        expect(page.get_by_role('group', name='资源类型', exact=True)).to_be_visible()
        language('en_US')
        expect(page.get_by_role('group', name='Resource type', exact=True)).to_be_visible()
        navigate('Experiments')
        page.get_by_role('link', name='Create experiment', exact=True).click()
        page.locator('.choice-card').filter(has=page.get_by_role('heading', name='Hours', exact=True)).click()
        page.get_by_role('button', name='Next', exact=True).click()
        page.get_by_role('textbox', name='Note (optional)').fill('原始草稿 draft')
        language('zh_CN')
        expect(page.get_by_role('textbox', name='备注（可选）')).to_have_value('原始草稿 draft')
        language('en_US')
        expect(page.get_by_role('textbox', name='Note (optional)')).to_have_value('原始草稿 draft')
        page.get_by_role('button', name='Next', exact=True).click()
        page.get_by_role('checkbox', name='Configure models for this experiment').check()
        expect(page.get_by_role('textbox', name='Connection name')).to_have_value('demo')
        page.get_by_role('button', name='Add model variant').click()
        page.get_by_role('textbox', name='Model alias').last.fill('my-variant')
        language('zh_CN')
        expect(page.get_by_role('textbox', name='模型别名').last).to_have_value('my-variant')
        language('en_US')
        expect(page.get_by_role('textbox', name='Model alias').last).to_have_value('my-variant')
        page.screenshot(path=str(SCENE/'output/models-en_US.png'), full_page=True)
        print('[检查] 资源页标签、实验向导和模型草稿在切换后保留。', flush=True)
        page.goto(url+'/experiments/workflows?directory='+directory)
        submitted = page.locator('.workflow-run-row small').first
        en_date = submitted.inner_text()
        language('zh_CN')
        expect(page.get_by_text('运行中', exact=True)).to_be_visible()
        assert submitted.inner_text() != en_date
        language('en_US')
        expect(submitted).to_have_text(en_date)
        page.get_by_role('link', name='Run task', exact=True).click()
        expect(page.get_by_role('heading', name='Endpoint analysis', exact=True)).to_be_visible()
        expect(page.get_by_role('heading', name='自定义分析 · Custom', exact=True)).to_be_visible()
        page.get_by_role('button', name='Endpoint analysis', exact=True).click()
        page.get_by_role('button', name='Next', exact=True).click()
        page.get_by_role('spinbutton', name='Concurrent analysis tasks').fill('7')
        language('zh_CN')
        expect(page.get_by_role('spinbutton', name='同时分析的任务数')).to_have_value('7')
        language('en_US')
        expect(page.get_by_role('spinbutton', name='Concurrent analysis tasks')).to_have_value('7')
        print('[检查] 内置任务、字段与时间格式已翻译，自定义名称不变，任务参数草稿保留。', flush=True)
        # Deep links also read the persisted language. Switching does not resubscribe to SSE.
        page.goto(url+'/experiments/workflows/runs/example-run')
        expect(page.get_by_role('heading', name='Endpoint analysis Running')).to_be_visible()
        expect(page.get_by_text('Round 2', exact=True)).to_be_visible()
        page.get_by_role('button', name='Analysis jobs', exact=True).click()
        language('zh_CN')
        expect(page.get_by_role('heading', name='当前分析结果', exact=True)).to_be_visible()
        language('en_US')
        expect(page.get_by_role('heading', name='Current analysis results', exact=True)).to_be_visible()
        page.reload()
        expect(page.get_by_role('heading', name='Endpoint analysis Running')).to_be_visible()
        assert page.evaluate("localStorage.getItem('wcs-language')") == 'en_US'
        # Exercise ngx-translate's fallback, with a test-only missing translation.
        en = json.loads((SCENE.parents[2]/'packages/wcs-dashboard/web/public/i18n/en_US.json').read_text())
        del en['common']['refresh']
        (SCENE/'output/en_US.missing-key.json').write_text(json.dumps(en, ensure_ascii=False, indent=2))
        page.route('**/i18n/en_US.json*', lambda route: route.fulfill(json=en))
        page.goto(url+'/resources')
        expect(page.get_by_role('heading', name='Resources', exact=True)).to_be_visible()
        expect(page.get_by_role('button', name='刷新', exact=True)).to_be_visible()
        page.route('**/api/catalog', lambda route: route.fulfill(status=400, json={'detail': {'message_key': 'errors.recipeUnavailable'}}))
        page.goto(url+'/experiments/new')
        expect(page.get_by_role('status')).to_contain_text('The experiment definition is missing or invalid. Select another definition.')
        language('zh_CN')
        expect(page.get_by_role('status')).to_contain_text('实验定义已不存在或格式无效，请重新选择')
        assert not [r for r in requests if r[0] != 'GET'], requests
        language_requests = [urlsplit(r[1]) for r in requests if urlsplit(r[1]).path.startswith('/i18n/')]
        assert language_requests and all(parse_qs(r.query).get('enforceLoading') for r in language_requests)
        assert not (work/'state/ledger.sqlite3').exists()
        (SCENE/'output/requests.json').write_text(json.dumps(requests, indent=2))
    finally:
        try:
            close()
        finally:
            finish_server(SCENE)
    print('[通过] 中英文即时切换；草稿、路由、模型标识和事件订阅不变，无任何业务提交。reset.py 清理本场景。', flush=True)


if __name__ == '__main__':
    main()
