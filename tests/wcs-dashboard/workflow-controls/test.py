"""Visual and transition regression with real Python parameter discovery."""

import json
import re
from pathlib import Path
import shutil
import sys
from urllib.parse import parse_qs, quote, urlsplit

from playwright.sync_api import expect

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parent))
from support import start, browser, finish_server, request


def main():
    print('[测试] Material 原生图标居中、Prefect 参数 schema 动态表单、明暗主题和运行记录切换期间逐帧无溢出。', flush=True)
    work = SCENE/'output/work'
    (work/'workflows').mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SCENE/'inputs/flows.py', work/'workflows/flows.py')
    _, url = start(SCENE)
    root, = request(url, 'catalog')['tasks']
    fields = {field['key']: field for field in root['fields']}
    assert fields['workers']['type'] == 'integer' and fields['workers']['label'] == '并行数'
    assert fields['action']['enum'] == ['run', 'build']
    assert fields['model']['required'] and fields['temperature']['default'] == 0.7
    assert fields['indices']['item_type'] == 'integer' and 'directory' not in fields
    directory = str(work/'workspace/hours/generate')
    page, close = browser(SCENE)
    page.emulate_media(color_scheme='dark')
    held = []
    hold_next = False
    requests = []
    page.on('request', lambda r: requests.append((r.method, r.url)))

    def reply(data):
        return {'exit_code': 0, 'result': {'status': 'ok', 'data': data, 'errors': [], 'warnings': []}}

    def runs(query, prefix='run'):
        size = int(query['limit'][0]); offset = int(query['offset'][0])
        return {'runs': [{'run_id': f'{prefix}-{i}', 'entrypoint': root['entrypoint'],
                          'directory': directory, 'state_type': 'COMPLETED',
                          'created': '2026-10-26T10:00:00Z'} for i in range(offset, min(32, offset+size))],
                'next_offset': offset+size if offset+size < 32 else None}

    def route(route):
        nonlocal hold_next
        path = urlsplit(route.request.url).path
        query = parse_qs(urlsplit(route.request.url).query)
        if path == '/api/experiments/presentation':
            route.fulfill(json={'title': 'Hours', 'purpose': 'generate', 'models': [
                {'label': '测试模型', 'value': 'test/model', 'provider': 'test'}]})
        elif path == '/api/experiments/status':
            route.fulfill(json=reply({'projects': [{'group': 'ground', 'services': [{'service': 'ground'}]}]}))
        elif path == '/api/workflows':
            if hold_next:
                hold_next = False
                held.append((route, query))
            else:
                route.fulfill(json=reply(runs(query)))
        elif path == '/api/infrastructure/server':
            route.fulfill(json=reply({'api_healthy': False, 'process_state': 'stopped'}))
        elif path == '/api/infrastructure':
            route.fulfill(json=reply({'pools': []}))
        else:
            route.continue_()

    page.route('**/api/**', route)
    # RAF precedes ResizeObserver. Sample in the following task, after the
    # layout observers have reconciled the frame that the browser paints.
    page.add_init_script('''window.__historyFrames=[];
      function observe(){setTimeout(()=>{
        const list=document.querySelector('.workflow-run-list');
        if(list){
          const box=list.getBoundingClientRect();
          const footer=document.querySelector('.workflow-pagination').getBoundingClientRect();
          const rows=Array.from(document.querySelectorAll('.workflow-run-row'));
          const last=rows.at(-1)?.getBoundingClientRect();
          window.__historyFrames.push({rows:rows.length,available:box.height,
            overflow:!!last&&(last.bottom>box.bottom+1||last.bottom>footer.top+1)});
        }
        requestAnimationFrame(observe);
      },0);}requestAnimationFrame(observe);''')

    def aligned():
        result = page.locator('button[mat-icon-button], a[mat-icon-button]').evaluate_all('''buttons => buttons.filter(b=>b.offsetWidth).map(b=>{
          const i=b.querySelector('mat-icon'),r=b.getBoundingClientRect(),s=i?.getBoundingClientRect();
          return {label:b.getAttribute('aria-label'),icon:i?.textContent.trim(),
            dx:s?s.x+s.width/2-r.x-r.width/2:null,dy:s?s.y+s.height/2-r.y-r.height/2:null};})''')
        assert result and all(item['dx'] is not None and abs(item['dx']) < 1 and abs(item['dy']) < 1 for item in result), result
        return result

    def history():
        page.goto(url+'/experiments/workflows?directory='+quote(directory))
        expect(page.locator('.workflow-run-row').first).to_be_visible()

    try:
        geometry = []
        for theme in ('dark', 'light'):
            page.emulate_media(color_scheme=theme)
            page.goto(url+'/experiments/workflows/new?directory='+quote(directory))
            page.get_by_role('button', name='参数与布局验证', exact=True).click()
            page.evaluate('document.fonts.ready')
            geometry.extend(aligned())
            assert page.locator('wcs-icon, mat-icon svg').count() == 0
            page.screenshot(path=str(SCENE/'output'/f'tree-{theme}.png'), full_page=True)
            page.get_by_role('button', name='下一步', exact=True).click()
            page.get_by_role('combobox',name='定位节点',exact=True).click()
            page.get_by_role('option',name='参数与布局验证 · 工作流',exact=True).click()
            page.locator('.mat-mdc-select-panel').wait_for(state='hidden')
            expect(page.get_by_role('combobox', name='模型', exact=True)).to_be_visible()
            expect(page.get_by_role('spinbutton', name='并行数', exact=True)).to_be_visible()
            expect(page.get_by_role('spinbutton', name='温度', exact=True)).to_have_value('0.7')
            page.get_by_role('combobox', name='执行方式', exact=True).click()
            page.get_by_role('option', name='build', exact=True).click()
            expect(page.get_by_role('combobox', name='执行服务', exact=True)).to_be_visible()
            expect(page.get_by_role('textbox', name='工作区', exact=True)).to_have_value('AutoTestSuite')
            expect(page.get_by_role('combobox', name='目标序号', exact=True)).to_contain_text('自动 / 默认')
            expect(page.get_by_role('checkbox', name='重新执行', exact=True)).not_to_be_checked()
            labels = page.locator('wcs-parameters mat-form-field mat-label')
            assert labels.count() == 8
            for label in labels.all():
                assert label.is_visible() and label.bounding_box()['width'] > 0
            page.screenshot(path=str(SCENE/'output'/f'parameters-{theme}.png'), full_page=True)

        history()
        geometry.extend(aligned())
        page.screenshot(path=str(SCENE/'output/history-light.png'), full_page=True)
        # A previous, larger page arrives after the viewport has shrunk.
        hold_next = True
        page.get_by_role('button', name='刷新', exact=True).click()
        page.wait_for_function('true')
        while not held:page.wait_for_timeout(10)
        old, query = held.pop()
        page.set_viewport_size({'width':390, 'height':844})
        expect(page.locator('.workflow-run-row')).not_to_have_count(int(query['limit'][0]))
        old.fulfill(json=reply(runs(query, 'stale')))
        page.wait_for_timeout(150)
        assert not page.locator('.workflow-run-row[href*="stale"]').count()
        # Older pagination responses must not replace a newer page selection.
        hold_next = True
        page.get_by_role('button', name='下一页', exact=True).click()
        while not held:page.wait_for_timeout(10)
        old, query = held.pop()
        page.get_by_role('button', name='上一页', exact=True).click()
        expect(page.locator('.workflow-run-row').first).to_have_attribute('href', re.compile('/run-0\\?'))
        old.fulfill(json=reply(runs(query, 'stale-page')))
        page.wait_for_timeout(150)
        assert not page.locator('.workflow-run-row[href*="stale-page"]').count()
        # Re-enter via SPA links and recreate the history tab at several sizes.
        for width, height in [(1440,1000), (1024,768), (390,844)]:
            page.set_viewport_size({'width':width, 'height':height})
            page.get_by_role('link', name='运行任务', exact=True).click()
            page.get_by_role('link', name='Hours · 工作流', exact=True).click()
            expect(page.locator('.workflow-run-row').first).to_be_visible()
            page.get_by_role('button', name='工作流服务', exact=True).click()
            page.get_by_role('button', name='运行记录', exact=True).click()
            expect(page.locator('.workflow-run-row').first).to_be_visible()
            geometry.extend(aligned())
            page.screenshot(path=str(SCENE/'output'/f'history-{width}.png'), full_page=True)
        frames = page.evaluate('window.__historyFrames')
        (SCENE/'output/geometry.json').write_text(json.dumps(geometry, ensure_ascii=False, indent=2))
        (SCENE/'output/history-frames.json').write_text(json.dumps(frames, indent=2))
        assert frames and not any(frame['overflow'] for frame in frames), [f for f in frames if f['overflow']]
        assert all(method == 'GET' for method, _ in requests)
        print(f'[通过] {len(geometry)} 个按钮中心、明暗主题全部标签、原生枚举及 {len(frames)} 帧运行记录布局；没有业务提交。', flush=True)
    except BaseException:
        page.screenshot(path=str(SCENE/'output/failure.png'), full_page=True)
        (SCENE/'output/failure.html').write_text(page.content())
        raise
    finally:
        for route, query in held:route.fulfill(json=reply(runs(query)))
        try:close()
        finally:finish_server(SCENE)


if __name__ == '__main__':
    main()
