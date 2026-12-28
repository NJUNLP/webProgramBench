"""Real Task UI path plus viewport and localization acceptance; no paid LLM."""
import json
from pathlib import Path
import sys
import time
from urllib.parse import quote, urlsplit

from playwright.sync_api import expect

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parent))
sys.path.insert(0, str(SCENE.parents[1]))
from support import start, browser, request, action, fixture, finish_server
from task_support import start_worker
from wcs_task import Task
from wcs_dashboard.commands import human



def show_task_commands(work):
    """Render retained API results; never execute commands a second time."""
    for path in sorted((work / 'workspace/.dashboard/operations').glob('*/request.json')):
        command = json.loads(path.read_text())
        if command['package'] != 'wcs-task':
            continue
        reply = json.loads(path.with_name('result.json').read_text())
        events = [json.loads(line) for line in path.with_name('events.jsonl').read_text().splitlines()]
        assert events[-1]['data'] == {'exit_code': reply['exit_code'], 'result': reply['result']}
        rendered = human('wcs-task', reply['result'])
        print(rendered, flush=True)
        (SCENE / 'output' / (path.parent.name + '.human.log')).write_text(rendered)


def main():
    print('[测试] Task 创建、关联、执行、重跑、批量停止和销毁；桌面/平板/手机布局。', flush=True)
    work, url = start(SCENE)
    source = fixture(SCENE, work)
    directory = work / 'workspace/fixture/generate'
    (work / 'rendered.json').write_text(json.dumps([str(directory)]))
    action(SCENE, url, 'wcs-recipe', ['assemble', source, '-dest', str(work / 'assembled')], 'assemble')
    action(SCENE, url, 'wcs-resource-manager', ['compose', 'render', str(work / 'assembled'), '-dest', str(directory)], 'render')
    action(SCENE, url, 'wcs-exp', ['up', str(directory)], 'up')
    container = request(url, 'experiments/status?directory=' + quote(str(directory)))['result']['data']['projects'][0]['services'][0]['container_id']
    # Use a scene-owned API/worker; preserve the resource settings configured above.
    (work / '.env').write_text('\n'.join(line for line in (work / '.env').read_text().splitlines() if not line.startswith('PREFECT_API_URL=')) + '\n')
    start_worker(work)
    (work / 'worker.json').rename(work / 'worker-process.json')
    (work / 'prefect-owned.json').write_text('{}')
    page, close = browser(SCENE)
    def fit(name):
        page.wait_for_function('''() => {
          const main = document.querySelector('main');
          return document.documentElement.scrollHeight <= innerHeight + 1 && document.documentElement.scrollWidth <= innerWidth + 1 && main.scrollHeight <= main.clientHeight + 1;
        }''')
        page.screenshot(path=str(SCENE / 'output' / (name + '.png')), full_page=True, animations='disabled')
    def create_task(name):
        page.goto(url + '/tasks/new')
        page.get_by_role('textbox', name='Task 名称', exact=True).fill(name)
        page.get_by_role('button', name='下一步', exact=True).click()
        page.get_by_role('button', name='创建 Task', exact=True).click()
        page.wait_for_url('**/tasks/detail?*')
    def finish_run():
        page.wait_for_url('**/tasks/workflows/runs/*')
        identity = urlsplit(page.url).path.rsplit('/', 1)[1]
        while True:
            result = request(url, 'workflows/' + identity)
            state = result['result'].get('data', {}).get('state_type')
            if state in ('COMPLETED', 'FAILED', 'CRASHED', 'CANCELLED'): break
            time.sleep(.1)
        assert state == 'COMPLETED', result
        (SCENE / 'output' / (identity + '.json')).write_text(json.dumps(result, ensure_ascii=False, indent=2))
        return identity
    def check_batch(submission, count_key, label):
        operation = submission.value.json()
        evidence = work / 'workspace/.dashboard/operations' / operation['id']
        reply = json.loads((evidence / 'result.json').read_text())
        events = [json.loads(line) for line in (evidence / 'events.jsonl').read_text().splitlines()]
        assert events[-1]['data'] == reply
        assert reply['result']['status'] == 'ok'
        assert reply['result']['data']['total'] == reply['result']['data'][count_key] == 2
        lines = []
        for experiment in reply['result']['data']['experiments']:
            rendered = human('wcs-exp', experiment['result'])
            print(rendered, flush=True)
            lines.append(rendered)
        (SCENE / 'output' / (label + '.human.log')).write_text(''.join(lines))
    try:
        create_task('Hours 并行生成')
        task = work / 'workspace/tasks/Hours 并行生成'
        expect(page.get_by_role('heading', name='Hours 并行生成', exact=True)).to_be_visible()
        page.get_by_role('button', name='关联已有实验', exact=True).first.click()
        page.locator('.task-experiment-card').get_by_role('button', name='选择', exact=True).click()
        page.get_by_role('textbox', name='实验用途名称', exact=True).fill('analysis')
        page.get_by_role('button', name='确认关联', exact=True).click()
        expect(page.locator('.task-experiment-card')).to_contain_text('analysis')
        assert Task.open(task).experiment('analysis') == directory
        fit('linked-desktop')
        page.get_by_role('link', name='运行任务', exact=True).click()
        expect(page.get_by_role('heading', name='仅实验可见', exact=True)).to_have_count(0)
        page.get_by_role('button').filter(has=page.get_by_role('heading', name='Task 环境检查', exact=True)).click()
        page.get_by_role('button', name='下一步', exact=True).click()
        expect(page.get_by_role('combobox', name='关联实验', exact=True)).to_have_text('analysis')
        expect(page.get_by_role('textbox', name='检查说明', exact=True)).to_have_value('ready')
        page.get_by_role('textbox', name='检查说明', exact=True).fill('from-dashboard')
        fit('parameters-desktop')
        page.get_by_role('button', name='下一步', exact=True).click()
        page.get_by_role('button', name='开始执行', exact=True).click()
        first = finish_run()
        assert json.loads((task / 'receipt.json').read_text())['message'] == 'from-dashboard'
        # A repeat run retains the same association and container.
        page.get_by_role('button', name='再次执行', exact=True).click()
        page.get_by_role('button', name='下一步', exact=True).click()
        expect(page.get_by_role('textbox', name='检查说明', exact=True)).to_have_value('from-dashboard')
        page.get_by_role('button', name='下一步', exact=True).click()
        page.get_by_role('button', name='开始执行', exact=True).click()
        second = finish_run()
        assert second != first and (directory / 'workspace/count').read_text() == 'checked\nchecked\n'
        assert request(url, 'experiments/status?directory=' + quote(str(directory)))['result']['data']['projects'][0]['services'][0]['container_id'] == container
        page.get_by_role('button', name='容器命令', exact=True).click()
        expect(page.locator('.workflow-jobs-table')).to_contain_text('ground/ground')
        fit('execution-evidence')
        # Discovery, pagination and navigation use real manifests, without executing them.
        for index in range(48): Task.initialize(work / 'workspace/tasks' / f'Fixture Task {index:02}')
        for width, height in [(1440, 1000), (1024, 768), (390, 844)]:
            page.set_viewport_size({'width': width, 'height': height})
            page.goto(url + '/tasks')
            expect(page.locator('.task-card').first).to_be_visible()
            fit(f'list-{width}')
            assert page.locator('.task-card').count() < 49
            first_link = page.locator('.task-card').first.get_attribute('href')
            page.get_by_role('button', name='下一页', exact=True).click()
            expect(page.locator('.task-card').first).not_to_have_attribute('href', first_link)
            page.get_by_role('textbox', name='搜索 Task', exact=True).fill('Hours')
            expect(page.locator('.task-card')).to_have_count(1)
            page.locator('.task-card').click()
            expect(page.locator('.task-experiment-card')).to_contain_text('Task fixture')
            fit(f'detail-{width}')
            page.get_by_role('button', name='关联已有实验', exact=True).click()
            expect(page.locator('.task-experiment-card')).to_be_visible()
            fit(f'bind-{width}')
            page.get_by_role('button', name='取消', exact=True).click()
        page.goto(url + '/tasks/workflows?directory=' + quote(str(task)))
        expect(page.locator('.workflow-run-row').first).to_be_visible()
        fit('history-mobile')
        assert page.locator('.workflow-run-row').count() <= 2
        page.goto(url + '/tasks/detail?directory=' + quote(str(task)))
        page.get_by_role('button', name='文件与产物', exact=True).click()
        expect(page.get_by_role('button', name='task.yaml', exact=True)).to_be_visible()
        fit('files-mobile')
        print('[测试] 批量停止后重新准备恢复原实验；批量销毁后目录保留，重新准备报告借贷已释放。', flush=True)
        other = work / 'workspace/fixture/other'
        (work / 'rendered.json').write_text(json.dumps([str(directory), str(other)]))
        action(SCENE, url, 'wcs-resource-manager', ['compose', 'render', str(work / 'assembled'), '-dest', str(other)], 'render-other')
        action(SCENE, url, 'wcs-exp', ['up', str(other)], 'up-other')
        other_status = request(url, 'experiments/status?directory=' + quote(str(other)))
        other_container = other_status['result']['data']['projects'][0]['services'][0]['container_id']
        for role, target in [('group-1', directory), ('group-2', other)]:
            action(SCENE, url, 'wcs-task', ['experiment', 'bind', str(task), role, str(target)], 'bind-' + role)
        manifest = (task / 'task.yaml').read_bytes()
        snapshots = {(target / 'experiment.yaml'): (target / 'experiment.yaml').read_bytes()
                     for target in (directory, other)}
        page.goto(url + '/tasks/detail?directory=' + quote(str(task)))
        destroy = page.get_by_role('button', name='销毁所有实验', exact=True)
        destroy.click()
        confirmation = page.get_by_role('dialog', name='销毁所有实验')
        expect(confirmation).to_contain_text('2 个关联实验')
        expect(confirmation.get_by_role('button', name='取消', exact=True)).to_be_focused()
        fit('destroy-confirm-mobile')
        confirmation.get_by_role('button', name='取消', exact=True).click()
        page.set_viewport_size({'width':1440, 'height':1000})
        page.get_by_role('textbox', name='搜索实验', exact=True).fill('group-2')
        expect(page.locator('.task-experiment-card')).to_have_count(1)
        fit('batch-actions-desktop')
        with page.expect_response(lambda response: response.url.endswith('/api/tasks/experiments/stop')) as submission:
            page.get_by_role('button', name='停止所有实验', exact=True).click()
        expect(page.get_by_role('status').filter(has_text='已停止 2 / 2 个实验')).to_be_visible(timeout=60000)
        expect(page.locator('.task-experiment-card')).to_contain_text('已停止')
        check_batch(submission, 'stopped', 'stop-all')
        fit('stop-result-desktop')
        for role, target, expected_container in [('analysis', directory, container),
                                                  ('group-2', other, other_container)]:
            status = request(url, 'experiments/status?directory=' + quote(str(target)))['result']['data']
            service = status['projects'][0]['services'][0]
            assert status['reservation_state'] == 'reserved'
            assert service['state'] == 'exited' and service['container_id'] == expected_container
            prepare = ['experiment', 'prepare', str(task), role, source]
            resumed = action(SCENE, url, 'wcs-task', prepare, 'resume-' + role)
            assert resumed['result']['data']['reused']
            status = request(url, 'experiments/status?directory=' + quote(str(target)))['result']['data']
            service = status['projects'][0]['services'][0]
            assert service['state'] == 'running' and service['container_id'] == expected_container

        destroy.click()
        fit('destroy-confirm-desktop')
        with page.expect_response(lambda response: response.url.endswith('/api/tasks/experiments/destroy')) as submission:
            confirmation.get_by_role('button', name='确认销毁', exact=True).click()
        expect(page.get_by_role('status').filter(has_text='已释放 2 / 2 个实验')).to_be_visible(timeout=60000)
        expect(page.locator('.task-experiment-card')).to_contain_text('已释放')
        check_batch(submission, 'destroyed', 'destroy-all')
        assert (task / 'task.yaml').read_bytes() == manifest
        assert (directory / 'workspace/count').read_text() == 'checked\nchecked\n'
        for path, contents in snapshots.items():
            assert path.read_bytes() == contents
        fit('destroy-result-desktop')
        prepare = ['experiment', 'prepare', str(task), 'analysis', source]
        released = action(SCENE, url, 'wcs-task', prepare, 'resume-destroyed', expected=1)
        assert released['result']['errors'][0]['code'] == 'invalid_reservation_state'
        page.set_viewport_size({'width':390, 'height':844})
        # Language changes retain an unsaved draft.
        page.goto(url + '/tasks/new')
        page.get_by_role('textbox', name='Task 名称', exact=True).fill('unsaved draft')
        page.get_by_test_id('language-switch').click()
        page.get_by_role('menuitem', name='English (US)').click()
        expect(page.get_by_role('textbox', name='Task name', exact=True)).to_have_value('unsaved draft')
        fit('draft-english-mobile')
        page.route('**/api/tasks', lambda route: route.fulfill(json={'available': False, 'items': []}))
        page.goto(url + '/tasks')
        expect(page.get_by_role('heading', name='Task module is not installed', exact=True)).to_be_visible()
        fit('optional-module-mobile')
        show_task_commands(work)
        print('[通过] 重跑和停止后复用原容器，批量销毁保留实验目录及产物。输出和截图留在 output，执行 reset.py 释放本场景。', flush=True)
    except BaseException:
        page.screenshot(path=str(SCENE / 'output/failure.png'), full_page=True)
        raise
    finally:
        try: close()
        finally: finish_server(SCENE)


if __name__ == '__main__': main()
