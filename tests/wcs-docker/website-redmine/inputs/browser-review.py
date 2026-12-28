"""Authenticated real-browser retained action and excluded navigation evidence."""
import asyncio
import base64
import json
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.request

import check
from websockets.asyncio.client import connect

OUT = Path('/workspace/browser-review')
OUT.mkdir(exist_ok=True)


async def main():
    profile = tempfile.TemporaryDirectory(prefix='redmine-review-', dir='/tmp')
    chrome = subprocess.Popen(['google-chrome', '--headless=new', '--no-sandbox', '--disable-gpu',
        '--disable-dev-shm-usage', '--no-first-run', '--no-proxy-server', '--remote-debugging-port=0',
        '--remote-debugging-address=127.0.0.1', '--user-data-dir=' + profile.name, 'about:blank'],
        stdout=(OUT / 'chrome.log').open('w'), stderr=subprocess.STDOUT)
    try:
        active = Path(profile.name) / 'DevToolsActivePort'
        for _ in range(120):
            if active.exists(): break
            await asyncio.sleep(.5)
        port = int(active.read_text().splitlines()[0])
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        tabs = json.load(opener.open(f'http://127.0.0.1:{port}/json/list'))
        page = next(t for t in tabs if t['type'] == 'page')
        events = []
        async with connect(page['webSocketDebuggerUrl'], max_size=20_000_000) as ws:
            seq = 0

            async def call(method, params=None):
                nonlocal seq
                seq += 1
                ident = seq
                await ws.send(json.dumps({'id': ident, 'method': method, 'params': params or {}}))
                while True:
                    reply = json.loads(await asyncio.wait_for(ws.recv(), 120))
                    if reply.get('method', '').startswith('Network.'):
                        events.append(reply)
                    if reply.get('id') == ident:
                        assert 'error' not in reply, reply
                        return reply.get('result', {})

            async def evaluate(js):
                result = await call('Runtime.evaluate', {'expression': js, 'awaitPromise': True, 'returnByValue': True})
                assert 'exceptionDetails' not in result, result
                return result.get('result', {}).get('value')

            async def ready(selector='body'):
                for _ in range(120):
                    await asyncio.sleep(.25)
                    if await evaluate(f'document.readyState === "complete" && !!document.querySelector({json.dumps(selector)})'):
                        return
                raise AssertionError('Browser never reached ' + selector)

            async def navigate(path, name):
                await call('Page.navigate', {'url': check.BASE + path})
                await ready()
                html = await evaluate('document.documentElement.outerHTML')
                (OUT / (name + '.html')).write_text(html)
                png = await call('Page.captureScreenshot', {'format': 'png'})
                (OUT / (name + '.png')).write_bytes(base64.b64decode(png['data']))
                return html

            await call('Page.enable')
            await call('Network.enable')
            await navigate('/login', 'login')
            await evaluate('document.querySelector("#username").value=' + json.dumps(check.ADMIN_LOGIN) + ';' +
                           'document.querySelector("#password").value=' + json.dumps(check.INITIAL_ADMIN_PASSWORD) + ';' +
                           'document.querySelector("#login-form form").requestSubmit(); true')
            for _ in range(120):
                await asyncio.sleep(.25)
                if await evaluate('!!document.querySelector(".user-login")'): break
            (OUT / 'after-login.html').write_text(await evaluate('document.documentElement.outerHTML'))
            assert await evaluate('document.querySelector(".user-login")?.textContent') == '@' + check.ADMIN_LOGIN, 'Native browser login failed'
            forbidden = ['/oauth/applications', '/oauth/authorized', '/webhooks', '/my/twofa']
            for path, name in [('/my/account', 'account'), ('/admin', 'admin')]:
                html = await navigate(path, name)
                hrefs = await evaluate('Array.from(document.querySelectorAll("a[href]")).map(a=>a.getAttribute("href"))')
                assert not any(any(bad in href for bad in forbidden) for href in hrefs), hrefs
            identifier = 'wcs-browser-' + str(int(time.time()))
            await navigate('/projects/new', 'new-project')
            await evaluate('document.querySelector("#project_name").value="WCS browser retained operation";' +
                           'document.querySelector("#project_identifier").value=' + json.dumps(identifier) + ';' +
                           'document.querySelector("#new_project").requestSubmit(); true')
            for _ in range(120):
                await asyncio.sleep(.25)
                url = await evaluate('location.href')
                if '/projects/' + identifier in url: break
            assert '/projects/' + identifier in url, url
            assert check.database_value('SELECT count(*) FROM projects WHERE identifier=%s', (identifier,)) == 1
            await navigate('/projects/' + identifier + '/settings', 'retained-project-settings')
            assert await evaluate('!!document.querySelector("#project_name")')
            blocked = []
            for path in ['/oauth/applications', '/webhooks', '/my/twofa/select_scheme']:
                start = len(events)
                html = await navigate(path, 'blocked-' + path.strip('/').replace('/', '-'))
                responses = [e['params']['response'] for e in events[start:] if e.get('method') == 'Network.responseReceived']
                response = next(r for r in responses if r['url'] == check.BASE + path)
                assert response['status'] == 403, response
                blocked.append({'path': path, 'status': response['status']})
            # Record browser request/response evidence, not cookies or headers.
            network = [{'type': e['method'], 'url': e['params'].get('response', e['params'].get('request', {})).get('url'),
                        'method': e['params'].get('request', {}).get('method'),
                        'status': e['params'].get('response', {}).get('status')}
                       for e in events if e['method'] in ('Network.requestWillBeSent', 'Network.responseReceived')]
            (OUT / 'network.json').write_text(json.dumps(network, indent=2))
            result = {'passed': True, 'authenticated_browser': True, 'hidden_entries': forbidden,
                      'blocked_navigation': blocked, 'retained_browser_operation': 'native project form POST and settings GET',
                      'project_identifier': identifier, 'database_record_verified': True}
            (OUT / 'verification.json').write_text(json.dumps(result, indent=2))
            print(json.dumps(result), flush=True)
    finally:
        chrome.terminate()
        try: chrome.wait(timeout=15)
        except subprocess.TimeoutExpired: chrome.kill(); chrome.wait()
        profile.cleanup()


if __name__ == '__main__':
    asyncio.run(main())
