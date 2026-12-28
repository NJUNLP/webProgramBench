"""Complete an emailed Redmine reset and both login checks in one real browser.

Only CDP navigation and native form clicks change credentials. The caller
obtains a newly delivered Mailu URL; no token POST or HTTP reset helper is used.
"""
import asyncio
import base64
import json
from pathlib import Path
import subprocess
import tempfile
import urllib.parse
import urllib.request

from websockets.asyncio.client import connect


async def _reset(link, login_name, old_password, new_password, output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    parsed = urllib.parse.urlparse(link)
    assert parsed.scheme == 'http' and parsed.netloc == 'website.test'
    assert parsed.path == '/account/lost_password' and urllib.parse.parse_qs(parsed.query).get('token')
    assert old_password != new_password
    base = 'http://website.test'
    events = []
    phase = 'emailed-link'
    profile = tempfile.TemporaryDirectory(prefix='redmine-reset-', dir='/tmp')
    log = (output / 'chrome.log').open('w')
    chrome = subprocess.Popen(['google-chrome', '--headless=new', '--no-sandbox', '--disable-gpu',
        '--disable-dev-shm-usage', '--no-first-run', '--no-proxy-server',
        '--remote-debugging-port=0', '--remote-debugging-address=127.0.0.1',
        '--user-data-dir=' + profile.name, 'about:blank'], stdout=log, stderr=subprocess.STDOUT)
    try:
        active = Path(profile.name) / 'DevToolsActivePort'
        for _ in range(120):
            if active.exists():
                break
            await asyncio.sleep(.5)
        port = int(active.read_text().splitlines()[0])
        http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with http.open(f'http://127.0.0.1:{port}/json/list') as response:
            tabs = json.load(response)
        page = next(tab for tab in tabs if tab['type'] == 'page')
        async with connect(page['webSocketDebuggerUrl'], max_size=20_000_000) as ws:
            sequence = 0

            async def call(method, params=None):
                nonlocal sequence
                sequence += 1
                ident = sequence
                await ws.send(json.dumps({'id': ident, 'method': method, 'params': params or {}}))
                while True:
                    reply = json.loads(await asyncio.wait_for(ws.recv(), 120))
                    event_type = reply.get('method')
                    params = reply.get('params', {})
                    if event_type == 'Network.requestWillBeSent':
                        request = params['request']
                        events.append({'phase': phase, 'event': 'request', 'request_id': params['requestId'],
                            'url': request['url'], 'method': request['method'],
                            # Field names prove the native form was submitted; never save passwords/cookies.
                            'post_field_names': sorted(urllib.parse.parse_qs(request.get('postData', ''), keep_blank_values=True)),
                            'redirect_status': params.get('redirectResponse', {}).get('status')})
                    elif event_type == 'Network.responseReceived':
                        response = params['response']
                        events.append({'phase': phase, 'event': 'response', 'request_id': params['requestId'],
                                       'url': response['url'], 'status': response['status']})
                    if reply.get('id') == ident:
                        if 'error' in reply:
                            raise RuntimeError(reply['error'])
                        return reply.get('result', {})

            async def evaluate(expression):
                result = await call('Runtime.evaluate', {'expression': expression, 'awaitPromise': True, 'returnByValue': True})
                if 'exceptionDetails' in result:
                    raise RuntimeError(result['exceptionDetails'])
                return result.get('result', {}).get('value')

            async def wait(expression):
                for _ in range(240):
                    await asyncio.sleep(.25)
                    try:
                        if await evaluate('document.readyState === "complete" && (' + expression + ')'):
                            return
                    except RuntimeError as error:
                        if 'context' not in str(error).lower():
                            raise
                raise AssertionError('Browser did not reach: ' + expression)

            async def evidence(name):
                (output / (name + '.html')).write_text(await evaluate('document.documentElement.outerHTML'))
                png = await call('Page.captureScreenshot', {'format': 'png'})
                (output / (name + '.png')).write_bytes(base64.b64decode(png['data']))

            async def fill_login(password):
                await evaluate('document.querySelector("#username").value=' + json.dumps(login_name) + ';' +
                               'document.querySelector("#password").value=' + json.dumps(password) + ';' +
                               'document.querySelector("#login-submit").click(); true')

            await call('Page.enable')
            await call('Network.enable')
            await call('Page.navigate', {'url': link})
            await wait('!!document.querySelector("#new_password") && !!document.querySelector("#new_password_confirmation")')
            await evidence('received-reset-form')
            phase = 'reset-submit'
            await evaluate('document.querySelector("#new_password").value=' + json.dumps(new_password) + ';' +
                           'document.querySelector("#new_password_confirmation").value=' + json.dumps(new_password) + ';' +
                           'document.querySelector("#new_password").form.querySelector("input[type=submit]").click(); true')
            await wait('location.pathname === "/login" && !!document.querySelector("#username")')
            await evidence('reset-complete-login')
            reset_posts = [row for row in events if row.get('phase') == 'reset-submit' and
                           row.get('method') == 'POST' and urllib.parse.urlparse(row['url']).path == '/account/lost_password']
            assert len(reset_posts) == 1, reset_posts
            assert {'authenticity_token', 'token', 'new_password', 'new_password_confirmation'} <= set(reset_posts[0]['post_field_names'])

            phase = 'old-password-login'
            await fill_login(old_password)
            await wait('location.pathname === "/login" && !!document.querySelector("#flash_error") && !document.querySelector(".user-login")')
            await evidence('old-password-rejected')
            assert any(row.get('phase') == phase and row.get('method') == 'POST' and
                       urllib.parse.urlparse(row['url']).path == '/login' for row in events)

            phase = 'new-password-login'
            await call('Network.clearBrowserCookies')
            await call('Page.navigate', {'url': base + '/login'})
            await wait('!!document.querySelector("#username")')
            await fill_login(new_password)
            await wait('document.querySelector(".user-login")?.textContent === ' + json.dumps('@' + login_name))
            await evidence('new-password-accepted')
            assert any(row.get('phase') == phase and row.get('method') == 'POST' and
                       urllib.parse.urlparse(row['url']).path == '/login' for row in events)
            result = {'passed': True, 'emailed_http_url': link, 'single_browser_profile': True,
                      'native_reset_form_post_count': len(reset_posts), 'http_reset_submission_used': False,
                      'old_password_rejected_in_browser': True, 'new_password_accepted_in_browser': True,
                      'authenticated_login': login_name, 'final_url': await evaluate('location.href')}
            (output / 'verification.json').write_text(json.dumps(result, indent=2) + '\n')
            return result
    finally:
        (output / 'network.json').write_text(json.dumps(events, indent=2) + '\n')
        chrome.terminate()
        try:
            chrome.wait(timeout=15)
        except subprocess.TimeoutExpired:
            chrome.kill()
            chrome.wait()
        log.close()
        profile.cleanup()


def reset_in_browser(link, login_name, old_password, new_password, output):
    return asyncio.run(_reset(link, login_name, old_password, new_password, output))
