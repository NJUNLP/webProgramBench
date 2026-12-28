"""Real Chrome, MCP-like headless session and a noVNC popup; no model calls."""

import json
from pathlib import Path
import sys
from urllib.parse import urlencode
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from support import REPO, start, fixture, action, browser, request
sys.path.insert(0, str(REPO / 'tests'))
from image_support import ensure_images
from wcs_dashboard.commands import human

SCENE = Path(__file__).resolve().parent


def observe(url, operation, label):
    with urlopen(url + operation['events_url']) as stream:
        events = [json.loads(line[5:]) for raw in stream
                  if (line := raw.decode().strip()).startswith('data:')]
    reply = request(url, 'operations/' + operation['id'])['reply']
    assert reply and reply['exit_code'] == 0, reply
    assert events[-1]['data']['result'] == reply['result']
    output = SCENE / 'output'
    (output / (label + '.json')).write_text(json.dumps(reply['result'], indent=2))
    (output / (label + '.events.jsonl')).write_text(''.join(json.dumps(e) + '\n' for e in events))
    text = human('wcs-exp', reply['result'])
    (output / (label + '.human.log')).write_text(text)
    print(text, flush=True)
    return json.loads(Path(reply['result']['data']['stdout']).read_text())


def main():
    print('[测试] 打开桌面自动启动有头 Chrome；只有 9223 的 MCP 浏览器不算桌面，重复点击复用，关闭后重开。', flush=True)
    ensure_images(SCENE, [(REPO / 'docker/ground/compose.build.yaml', 'ground'),
        (REPO / 'docker/shared/compose.build.yaml', 'vnc')], pulls=['busybox:1.36'])
    work, url = start(SCENE)
    source = fixture(SCENE, work)
    assembled, directory = work / 'assembled', work / 'workspace/fixture/generate'
    (work / 'rendered.json').write_text(json.dumps([str(directory)]))
    action(SCENE, url, 'wcs-recipe', ['assemble', source, '-dest', str(assembled)], 'assemble')
    action(SCENE, url, 'wcs-resource-manager', ['compose', 'render', str(assembled),
        '-dest', str(directory)], 'render')
    action(SCENE, url, 'wcs-exp', ['up', str(directory)], 'up')

    def execute(code, label):
        reply = action(SCENE, url, 'wcs-exp', ['exec', str(directory), 'desktop/ground',
            '--', 'python3', '-c', code], label)
        return Path(reply['result']['data']['stdout']).read_text()

    execute('''import os, pathlib, subprocess, time, json, urllib.request
pathlib.Path('/tmp/home').mkdir(exist_ok=True)
page=pathlib.Path('/tmp/desktop-site'); page.mkdir(exist_ok=True)
(page/'index.html').write_text('<h1>WCS desktop ready</h1>')
subprocess.Popen(['python3','-m','http.server','80','--directory',str(page)], stdin=subprocess.DEVNULL,
    stdout=open('/tmp/desktop-site.log','w'), stderr=subprocess.STDOUT, start_new_session=True)
p=subprocess.Popen(['google-chrome','--headless','--no-sandbox','--disable-dev-shm-usage',
    '--remote-debugging-port=9223','--user-data-dir=/tmp/fixture-mcp','about:blank'],
    stdin=subprocess.DEVNULL, stdout=open('/tmp/mcp-chrome.log','w'),stderr=subprocess.STDOUT,start_new_session=True)
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
while True:
    try:
        with opener.open('http://127.0.0.1:9223/json/version') as r: json.load(r)
        break
    except OSError:
        assert p.poll() is None; time.sleep(.1)
print(json.dumps({'mcp_pid':p.pid}))
''', 'mcp-only')
    page, close = browser(SCENE)
    try:
        page.goto(url + '/experiments/detail?' + urlencode({'directory': str(directory)}))
        button = page.get_by_role('button', name='打开桌面', exact=True)
        button.wait_for()

        def click(label):
            with page.expect_popup() as popup, page.expect_response(
                lambda r: r.url.endswith('/api/experiments/desktop') and r.request.method == 'POST') as response:
                button.click()
            record = observe(url, response.value.json(), label)
            desktop = popup.value
            desktop.wait_for_url('**/vnc.html?autoconnect=true&resize=scale')
            desktop.wait_for_function("document.querySelector('#noVNC_container')?.classList.contains('noVNC_connected') || document.documentElement.classList.contains('noVNC_connected')")
            desktop.locator('#noVNC_transition').wait_for(state='hidden')
            desktop.screenshot(path=str(SCENE / 'output' / (label + '.png')))
            desktop.close()
            return record

        first = click('desktop-start')
        assert first['state'] == 'started' and first['port'] == 9222
        second = click('desktop-reuse')
        assert second['state'] == 'existing' and second['pid'] == first['pid']
        execute(f'''import os,signal,time,pathlib,json,urllib.request
opener=urllib.request.build_opener(urllib.request.ProxyHandler({{}}))
with opener.open('http://127.0.0.1:9222/json/list') as r:
    pages=json.load(r)
assert len([p for p in pages if p['type']=='page'])==1, pages
os.kill({first['pid']},signal.SIGTERM)
while pathlib.Path('/proc/{first['pid']}/cmdline').exists():
    try:
        if not pathlib.Path('/proc/{first['pid']}/cmdline').read_bytes(): break
    except FileNotFoundError: break
    time.sleep(.1)
with opener.open('http://127.0.0.1:9223/json/version') as r: assert json.load(r)['Browser']
print('Desktop closed; MCP Chrome remains ready')
''', 'close-desktop')
        third = click('desktop-reopen')
        assert third['state'] == 'started' and third['pid'] != first['pid']
        print('[通过] 真实 noVNC 自动连接并显示 Chrome；复用与重新打开正确，MCP Chrome 未被干扰。', flush=True)
    finally:
        close()
    print('[清理] 独立 Dashboard、VNC 和 Chrome 保留至本场景 reset.py。', flush=True)


if __name__ == '__main__':
    main()
