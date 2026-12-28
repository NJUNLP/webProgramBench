"""Real CLI, Docker, HTTP streaming and Angular container-file previews."""
import base64
import json
from pathlib import Path
import sys
from urllib.parse import quote, urlencode
from urllib.request import urlopen
from playwright.sync_api import expect

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parent))
from support import start, fixture, action, browser, request


def main():
    print('[测试] 真实容器文件源、目录导航、Unicode 文本、Markdown/相对图像、下载、tmpfs 日志跟随和关闭订阅；界面使用 Material 控件，不调用模型。', flush=True)
    work, url = start(SCENE)
    source = fixture(SCENE, work)
    directory = work / 'workspace/fixture/generate'
    action(SCENE, url, 'wcs-recipe', ['assemble', source, '-dest', str(work / 'assembled')], 'assemble')
    action(SCENE, url, 'wcs-resource-manager', ['compose', 'render', str(work / 'assembled'), '-dest', str(directory)], 'render')
    (work / 'rendered.json').write_text(json.dumps([str(directory)]))
    action(SCENE, url, 'wcs-exp', ['up', str(directory)], 'up')
    def exec_(script, label):
        return action(SCENE, url, 'wcs-exp', ['exec', str(directory), 'tools/worker', '--', 'sh', '-c', script], label)
    assets = work / 'assets'; assets.mkdir()
    (assets / '中文 文档.txt').write_text('容器文本预览\n')
    (assets / 'README.md').write_text('# Container report\n\n![pixel](pixel.png)\n\n[中文文件](中文%20文档.txt)\n')
    image = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=')
    (assets / 'pixel.png').write_bytes(image)
    exec_('mkdir -p /workspace/files; printf "initial-log\\n" > /scratch/live.log', 'prepare')
    action(SCENE, url, 'wcs-exp', ['copy', 'in', str(directory), 'tools/worker', str(assets) + '/.', '/workspace/files'], 'copy')
    query = {'directory': str(directory), 'service': 'tools/worker', 'path': '/workspace/files/pixel.png'}
    assert urlopen(url + '/api/download?' + urlencode(query)).read() == image
    page, close = browser(SCENE)
    responses = []
    page.on('response', lambda response: responses.append(response.url) if '/api/files/follow?' in response.url else None)
    try:
        page.goto(url + '/experiments/detail?directory=' + quote(str(directory)))
        page.get_by_role('button', name='文件', exact=True).click()
        source_select = page.get_by_role('combobox', name='文件来源', exact=True)
        source_select.click(); page.get_by_role('option', name='tools/worker', exact=True).click()
        def select(name):
            page.locator('.file-list').get_by_role('button', name=name, exact=True).click()
        select('workspace'); select('files'); select('中文 文档.txt')
        expect(page.locator('.cm-content')).to_contain_text('容器文本预览')
        expect(page.get_by_role('navigation', name='当前目录').get_by_role('button')).to_have_text(['/', 'workspace', 'files'])
        select('README.md')
        expect(page.locator('wcs-markdown-preview').get_by_role('heading', name='Container report')).to_be_visible()
        page.wait_for_function("document.querySelector('wcs-markdown-preview img')?.naturalWidth===1")
        page.get_by_role('link', name='中文文件', exact=True).click()
        expect(page.locator('.cm-content')).to_contain_text('容器文本预览')
        select('pixel.png')
        page.wait_for_function("document.querySelector('wcs-image-preview img')?.naturalWidth===1")
        page.screenshot(path=str(SCENE / 'output/container-image.png'), full_page=True)
        page.get_by_role('navigation', name='当前目录').get_by_role('button', name='/', exact=True).click()
        select('scratch'); select('live.log')
        page.get_by_role('button', name='跟随末尾', exact=True).click()
        expect(page.locator('.cm-content')).to_contain_text('initial-log')
        exec_('printf "updated-log\\n" >> /scratch/live.log', 'append')
        expect(page.locator('.cm-content')).to_contain_text('updated-log')
        assert len(responses) == 1
        page.screenshot(path=str(SCENE / 'output/container-log.png'), full_page=True)
        page.get_by_role('button', name='概况', exact=True).click()
        page.get_by_role('button', name='文件', exact=True).click()
        expect(page.get_by_role('button', name='跟随末尾', exact=True)).to_be_visible()
        assert len(responses) == 1, 'Returning to files must not restart the observer'
        source_select.click(); page.get_by_role('option', name='实验目录', exact=True).click()
        expect(page.locator('.file-list').get_by_role('button', name='experiment.yaml', exact=True)).to_be_visible()
        status = request(url, 'experiments/status?' + urlencode({'directory': str(directory)}))
        assert status['result']['data']['projects'][0]['services'][0]['state'] == 'running'
        print('[通过] 容器内文本、Markdown、相对图片与原样下载正确；tmpfs 日志增量实时更新，切换分区停止订阅，容器主进程仍运行。', flush=True)
    finally:
        close()
    print('[清理] 本场景 Dashboard 和 BusyBox 保留至 reset.py，未改动正式实验。', flush=True)


if __name__ == '__main__':
    main()
