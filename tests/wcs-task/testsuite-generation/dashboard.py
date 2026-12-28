"""Accept the production nested form without submitting paid business work."""
from pathlib import Path
import json
import shutil
import sys
from urllib.parse import quote, urlsplit
from playwright.sync_api import expect

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1] / 'wcs-dashboard'))
from support import start, browser, finish_server
from wcs_task import Task


def main():
    print('[测试] Task 生成入口：选择网站、各阶段模型默认顺序、保留人工覆盖、嵌套参数准确提交和已有环境的冻结模型。', flush=True)
    work = SCENE / 'output/work'; (work / 'workflows').mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SCENE / 'inputs/dashboard_flow.py', work / 'workflows/entry.py')
    (work / 'experiments').mkdir(exist_ok=True)
    shutil.copyfile(SCENE / 'inputs/models.yaml', work / 'experiments/models.yaml')
    for site, models in [('fixture', ['alpha', 'beta']), ('other', ['beta', 'alpha'])]:
        path = work / f'experiments/testsuite/{site}/generate.yaml'; path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('metadata: {website: ' + site + ', purpose: generate, title: ' + site.title() + '}\nprojects: {ground: [compose.yaml]}\nmodels: ' + json.dumps(models) + '\n')
    task = Task.initialize(work / 'workspace/tasks/interface')
    _, url = start(SCENE)
    page, close = browser(SCENE)
    captured = []
    def route(route):
        path = urlsplit(route.request.url).path
        if path == '/api/workflows' and route.request.method == 'POST':
            captured.append(route.request.post_data_json)
            route.fulfill(json={'id': 'controlled', 'source': 'urn:test:task', 'events_url': '/api/operations/controlled/events'})
        elif path == '/api/operations/controlled/events':
            reply = {'exit_code': 0, 'result': {'status': 'ok', 'data': {}, 'errors': [], 'warnings': []}}
            event = {'id': 'finished', 'source': 'urn:test:task', 'type': 'wcs.command.finished', 'data': reply}
            route.fulfill(content_type='text/event-stream', body='data: ' + json.dumps(event) + '\n\n')
        else: route.continue_()
    page.route('**/api/**', route)
    def focus(title):
        page.get_by_role('combobox', name='定位节点', exact=True).click()
        page.get_by_role('option', name=title + ' · 工作流', exact=True).click()
        page.locator('.mat-mdc-select-panel').wait_for(state='hidden')
        return page.locator('.parameter-node').filter(has=page.get_by_role('heading', name=title, exact=True))
    def choose_recipe(title):
        env = focus('准备生成环境')
        env.get_by_role('combobox', name='网站生成环境', exact=True).click()
        page.get_by_role('option', name=title, exact=True).click()
    def open_editor():
        page.goto(url + '/tasks/workflows/new?directory=' + quote(str(task.directory)))
        page.get_by_role('button', name='Testsuite 生成任务', exact=True).click()
        page.get_by_role('button', name='下一步', exact=True).click()
        page.locator('vflow').wait_for()
    try:
        open_editor()
        expect(focus('准备生成环境').get_by_role('combobox', name='网站生成环境', exact=True)).to_have_text('Fixture')
        endpoint = focus('接口分析')
        expect(endpoint.get_by_role('combobox', name='分析模型', exact=True)).to_have_text('alpha · fixture')
        endpoint.get_by_role('combobox', name='分析模型', exact=True).click()
        page.get_by_role('option', name='beta · fixture', exact=True).click()
        choose_recipe('Other')
        expect(focus('前端分析').get_by_role('combobox', name='分析模型', exact=True)).to_have_text('beta · fixture')
        choose_recipe('Fixture')
        expect(focus('接口分析').get_by_role('combobox', name='分析模型', exact=True)).to_have_text('beta · fixture')
        expect(focus('前端分析').get_by_role('combobox', name='分析模型', exact=True)).to_have_text('alpha · fixture')
        page.screenshot(path=str(SCENE / 'output/task-generation-parameters.png'), full_page=True)
        page.get_by_role('button', name='下一步', exact=True).click()
        page.get_by_role('button', name='开始执行', exact=True).click()
        page.wait_for_function("() => document.querySelector('button[mat-flat-button]')?.disabled !== true")
        assert len(captured) == 1
        body = captured[0]; params = body['parameters']
        assert body['context'] == 'task' and body['directory'] == str(task.directory)
        assert params['environment']['recipe'] == 'experiments/testsuite/fixture/generate.yaml'
        assert params['pipeline']['generation_options']['static']['endpoint']['model'] == 'beta'
        assert params['pipeline']['generation_options']['static']['frontend']['model'] == 'alpha'
        assert params['pipeline']['generation_options']['static']['endpoint']['workers'] == 50
        assert params['pipeline']['refine']['verification_options']['execution']['model'] == 'beta'
        (SCENE / 'output/submission.json').write_text(json.dumps(body, ensure_ascii=False, indent=2))
        # The Task manifest is the real source; the linked rendered snapshot owns models.
        from wcs_recipe.yaml_io import dump_yaml
        target = work / 'workspace/fixture/existing'; target.mkdir(parents=True, exist_ok=True)
        (target / 'experiment.yaml').write_text(dump_yaml({'projects': {'ground': ['compose.yaml']},
            'metadata': {'website': 'fixture', 'purpose': 'generate'}, 'models': ['beta', 'alpha']}))
        (task.directory / 'task.yaml').write_text(dump_yaml({'experiments': {'generate': str(target)}}))
        open_editor()
        env = focus('准备生成环境')
        expect(env.get_by_role('combobox', name='网站生成环境', exact=True)).to_contain_text('已关联环境')
        expect(focus('接口分析').get_by_role('combobox', name='分析模型', exact=True)).to_have_text('beta · fixture')
        print('[通过] UI 只捕获一次提交，未运行真实 pipeline；原站验证默认第二模型，人工覆盖保留，冻结环境按自身模型填充。', flush=True)
    except BaseException:
        page.screenshot(path=str(SCENE / 'output/dashboard-failure.png'), full_page=True)
        raise
    finally:
        try: close()
        finally: finish_server(SCENE)


if __name__ == '__main__': main()
