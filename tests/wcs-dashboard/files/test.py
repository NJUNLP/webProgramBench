"""Real file API and Angular previews; experiment observations are fixed, no Docker writes."""
import base64
import json
from pathlib import Path
import shutil
import sys
from urllib.parse import quote, urlsplit
from urllib.request import urlopen

from playwright.sync_api import expect

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parent))
from support import start, browser, finish_server


def main():
    print('[测试] 滚动目录、可点击路径、..、只读代码高亮、Markdown/相对链接、图片与 HTML；使用真实文件 API，不启动实验。', flush=True)
    work, url = start(SCENE)
    directory = work/'workspace/fixture/generate'
    shutil.copytree(SCENE/'inputs/tree', directory, dirs_exist_ok=True)
    (directory/'reports/analysis').mkdir(parents=True, exist_ok=True)
    (directory/'README.md').write_text("""# Hours report

| Stage | Status |
| --- | --- |
| Endpoint | Complete |

![Chart](assets/chart.svg)

[Details](reports/analysis/notes.md) · [Reports folder](reports/analysis/)

<script>document.body.dataset.markdownEscape = 'yes'</script>
""")
    (directory/'reports/analysis/notes.md').write_text('# Endpoint details\n\n[Back to report](../../README.md)\n')
    for n in range(160):
        (directory/f'result-{n:03}.txt').write_text(f'Result {n}\n')
    (directory/'long.log').write_text(''.join(f'line {n}: analysis progress\n' for n in range(4000))+'FINAL-MARKER\n')
    (directory/'assets/pixel.png').write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII='))
    unicode_dir = directory/'reports/分析 2026'
    unicode_dir.mkdir(exist_ok=True)
    (unicode_dir/'数据.json').write_text('{"结果":"通过"}')
    page, close = browser(SCENE)
    requests = []
    page.on('request', lambda r: requests.append((r.method, r.url)))
    def reply(value):
        return {'exit_code':0,'result':{'status':'ok','data':value,'warnings':[],'errors':[]}}
    def observe(route):
        path = urlsplit(route.request.url).path
        if path == '/api/experiments/presentation':
            route.fulfill(json={'directory':str(directory),'website':'fixture','title':'Hours','purpose':'generate','providers':{},'models':[],'variables':{}})
        elif path == '/api/experiments/status':
            route.fulfill(json=reply({'reservation_state':'reserved','projects':[]}))
        elif path == '/api/resources/actual':
            route.fulfill(json=reply({'containers':[]}))
        else:
            route.continue_()
    page.route('**/api/**', observe)
    def fit(name):
        page.wait_for_function('''() => {
          const main=document.querySelector('main');
          return document.documentElement.scrollHeight<=innerHeight+1 && document.documentElement.scrollWidth<=innerWidth+1 && main.scrollHeight<=main.clientHeight+1;
        }''')
        sizes=page.evaluate('''() => [...document.querySelectorAll('main,.files-panel,.file-layout,.file-content')].filter(n=>n.getClientRects().length).map(n=>({name:n.className,height:n.clientHeight,scroll:n.scrollHeight,width:n.clientWidth,scrollWidth:n.scrollWidth}))''')
        assert all(s['scroll']<=s['height']+1 and s['scrollWidth']<=s['width']+1 for s in sizes),sizes
        (SCENE/'output'/f'{name}.layout.json').write_text(json.dumps(sizes,indent=2))
        page.screenshot(path=str(SCENE/'output'/f'{name}.png'),full_page=True,animations='disabled')
    def select(name):
        back=page.get_by_role('button',name='返回文件列表',exact=True)
        if back.is_visible(): back.click()
        page.locator('.file-list').get_by_role('button',name=name,exact=True).click()
    def root():
        page.get_by_role('navigation',name='当前目录',exact=True).get_by_role('button',name='generate',exact=True).click()
        expect(page.get_by_role('navigation',name='当前目录',exact=True).get_by_role('button')).to_have_count(1)
        expect(page.locator('.file-list')).to_be_visible()
    try:
        for width,height in [(1440,1000),(1024,768),(390,844)]:
            page.set_viewport_size({'width':width,'height':height})
            page.goto(url+'/experiments/detail?directory='+quote(str(directory)))
            page.get_by_role('button',name='文件',exact=True).click()
            expect(page.locator('.file-list > button')).to_have_count(168)
            assert page.locator('wcs-files wcs-pager').count()==0
            assert not page.get_by_role('button',name='上一级',exact=True).count()
            listing=page.locator('.file-list')
            listing.hover();page.mouse.wheel(0,600)
            page.wait_for_function("document.querySelector('.file-list').scrollTop>0")
            assert listing.evaluate('n=>n.scrollHeight>n.clientHeight')
            assert page.locator('main').evaluate('n=>n.scrollTop')==0
            fit(f'listing-{width}')
            select('reports');select('analysis')
            expect(listing.locator('button').first.get_by_text('..', exact=True)).to_be_visible()
            breadcrumbs=page.get_by_role('navigation',name='当前目录',exact=True)
            expect(breadcrumbs.get_by_role('button')).to_have_text(['generate','reports','analysis'])
            fit(f'breadcrumbs-{width}')
            page.get_by_role('button',name='上一级',exact=True).click()
            expect(breadcrumbs.get_by_role('button')).to_have_text(['generate','reports'])
            select('分析 2026');select('数据.json')
            expect(page.locator('.cm-content')).to_contain_text('通过')
            root()
            select('pipeline.py')
            expect(page.locator('.cm-content .tok-keyword').first).to_be_visible()
            source=page.locator('.cm-content')
            assert source.evaluate('n=>!n.isContentEditable')
            before=source.inner_text();source.click();page.keyboard.type('NO-EDIT')
            assert source.inner_text()==before
            fit(f'source-{width}')
            select('config.yaml')
            expect(page.locator('.cm-content [class*="tok-"]').first).to_be_visible()
            select('config.json')
            expect(page.locator('.cm-content')).to_contain_text('temperature')
            assert page.locator('.cm-line').count()>1
            page.get_by_role('checkbox',name='原文',exact=True).check()
            expect(page.locator('.cm-line').first).to_have_text((directory/'config.json').read_text().strip())
            assert json.loads(urlopen(url+'/api/download?path='+quote(str(directory/'config.json'))).read())['enabled']
            select('README.md')
            markdown=page.locator('wcs-markdown-preview')
            expect(markdown.get_by_role('heading',name='Hours report')).to_be_visible()
            expect(markdown.locator('table')).to_be_visible()
            page.wait_for_function("document.querySelector('wcs-markdown-preview img').complete && document.querySelector('wcs-markdown-preview img').naturalWidth>0")
            assert page.locator('body').get_attribute('data-markdown-escape') is None
            fit(f'markdown-{width}')
            page.get_by_role('button',name='源文件',exact=True).click()
            expect(page.locator('.cm-content')).to_contain_text('# Hours')
            page.get_by_role('button',name='预览',exact=True).click()
            markdown.get_by_role('link',name='Details').click()
            expect(markdown.get_by_role('heading',name='Endpoint details')).to_be_visible()
            expect(breadcrumbs.get_by_role('button')).to_have_text(['generate','reports','analysis'])
            markdown.get_by_role('link',name='Back to report',exact=True).click()
            expect(markdown.get_by_role('heading',name='Hours report')).to_be_visible()
            markdown.get_by_role('link',name='Reports folder',exact=True).click()
            expect(breadcrumbs.get_by_role('button')).to_have_text(['generate','reports','analysis'])
            root();select('assets');select('chart.svg')
            image=page.locator('wcs-image-preview img')
            expect(image).to_be_visible()
            page.wait_for_function("document.querySelector('wcs-image-preview img').naturalWidth===1800")
            fit(f'image-fit-{width}')
            page.get_by_role('button',name='原始尺寸',exact=True).click()
            assert page.locator('.image-stage').evaluate('n=>n.scrollWidth>n.clientWidth')
            fit(f'image-actual-{width}')
            select('pixel.png');expect(page.locator('wcs-image-preview img')).to_be_visible()
            page.wait_for_function("document.querySelector('wcs-image-preview img').naturalWidth===1")
            root();select('graph.html')
            expect(page.locator('.cm-content')).to_contain_text('<!doctype html>')
            page.get_by_role('button',name='预览 HTML',exact=True).click()
            frame=page.frame_locator('iframe[title="Artifact preview"]')
            expect(frame.get_by_role('heading',name='Analysis graph')).to_be_visible()
            assert frame.locator('body').get_attribute('data-isolated')=='yes'
            assert page.locator('body').get_attribute('data-artifact-escape') is None
            select('long.log')
            expect(page.get_by_role('button',name='加载更多',exact=True)).to_be_visible()
            page.get_by_role('button',name='加载更多',exact=True).click()
            expect(page.get_by_role('button',name='加载更多',exact=True)).not_to_be_visible()
            page.locator('.cm-scroller').evaluate('n=>n.scrollTop=n.scrollHeight')
            expect(page.locator('.cm-content')).to_contain_text('FINAL-MARKER')
            # Language and theme switches retain the currently displayed artifact.
            page.get_by_test_id('language-switch').click();page.get_by_role('menuitem',name='English (US)').click()
            expect(page.get_by_role('navigation',name='Current directory',exact=True)).to_be_visible()
            expect(page.locator('.file-preview-toolbar b')).to_have_text('long.log')
            page.get_by_test_id('language-switch').click();page.get_by_role('menuitem',name='简体中文').click()
            print(f'[检查] {width}×{height}：列表独立滚动，路径/上级目录、文本、Markdown、图片及 HTML 交互正常。',flush=True)
        page.set_viewport_size({'width':1440,'height':1000})
        root();select('pipeline.py')
        page.get_by_role('button',name='切换主题',exact=True).click()
        page.wait_for_function("document.documentElement.style.colorScheme==='dark'")
        expect(page.locator('.cm-content .tok-keyword').first).to_be_visible()
        fit('source-dark')
        select('README.md')
        expect(page.locator('wcs-markdown-preview').get_by_role('heading',name='Hours report')).to_be_visible()
        fit('markdown-dark')
        page.get_by_role('button',name='切换主题',exact=True).click()
        assert all(method=='GET' for method,_ in requests),requests
        assert not any(urlsplit(url).path.endswith('/assets/chart.svg') for _,url in requests),requests
        (SCENE/'output/requests.json').write_text(json.dumps(requests,ensure_ascii=False,indent=2))
    except BaseException:
        page.screenshot(path=str(SCENE/'output/failure.png'),full_page=True)
        (SCENE/'output/failure.html').write_text(page.content())
        raise
    finally:
        try:close()
        finally:finish_server(SCENE)
    print('[通过] 真实文件预览与导航通过；截图、trace 和请求记录在 output；reset.py 清理本场景。',flush=True)


if __name__=='__main__':main()
