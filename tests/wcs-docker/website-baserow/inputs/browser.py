"""Real Chromium login via CDP; no DOM-dump-only success claim."""
import asyncio
import base64
import json
import subprocess
import time
import tempfile
from pathlib import Path
import httpx
import websockets

async def main():
    out=Path('/workspace/results');out.mkdir(exist_ok=True)
    with (out/'chrome.log').open('w') as log:
        proc=subprocess.Popen(['google-chrome','--headless','--no-sandbox','--disable-dev-shm-usage',
            '--no-proxy-server','--remote-debugging-port=9222','--user-data-dir='+tempfile.mkdtemp(prefix='baserow-cdp-'),'about:blank'],stdout=log,stderr=log)
        try:
            for _ in range(100):
                try:
                    tabs=httpx.get('http://127.0.0.1:9222/json',trust_env=False).json()
                    tabs=[t for t in tabs if t.get('type') == 'page' and t.get('url') == 'about:blank']
                    if tabs: break
                except Exception: pass
                await asyncio.sleep(.2)
            async with websockets.connect(tabs[0]['webSocketDebuggerUrl'],max_size=20_000_000) as ws:
                sequence=0
                events=[]
                async def call(method,params={}):
                    nonlocal sequence
                    sequence+=1; id=sequence
                    await ws.send(json.dumps(dict(id=id,method=method,params=params)))
                    while True:
                        message=json.loads(await ws.recv())
                        if message.get('method') in ('Runtime.exceptionThrown','Network.loadingFailed','Runtime.consoleAPICalled'):
                            events.append(message)
                        if message.get('id')==id:
                            assert 'error' not in message,message
                            return message.get('result',{})
                async def evaluate(expression):
                    result=await call('Runtime.evaluate',dict(expression=expression,returnByValue=True,awaitPromise=True))
                    assert 'exceptionDetails' not in result,result
                    return result.get('result',{}).get('value')
                async def diagnostic():
                    (out/'browser-diagnostic.json').write_text(json.dumps({'url':await evaluate('location.href'),'html':await evaluate('document.documentElement.outerHTML'),'events':events},indent=2))
                await call('Page.enable')
                await call('Emulation.setDeviceMetricsOverride',dict(width=1280,height=900,deviceScaleFactor=1,mobile=False))
                await call('Runtime.enable')
                await call('Network.enable')
                navigation=await call('Page.navigate',dict(url='http://website.test/login'))
                assert not navigation.get('errorText'), navigation
                for _ in range(150):
                    if await evaluate("!!document.querySelector('input[type=email]') && !!document.querySelector('input[type=password]')"): break
                    await asyncio.sleep(.2)
                else:
                    await diagnostic()
                    raise AssertionError(await evaluate('location.href')+' '+str(await evaluate('document.body.innerText')))
                await asyncio.sleep(1)
                await evaluate("""(() => {for (const [name,value] of [['email','owner@mail.test'],['password','Changed-website-456!']]) {const el=document.querySelector('input[type='+name+']'); el.value=value; el.dispatchEvent(new Event('input',{bubbles:true})); el.dispatchEvent(new Event('change',{bubbles:true}));} return true;})()""")
                await asyncio.sleep(.3)
                await evaluate("document.querySelector('form .auth__action button').click()")
                for _ in range(150):
                    url=await evaluate('location.href')
                    body=await evaluate("document.body.innerText")
                    if '/login' not in url and 'wcs-baserow-persistent' in body: break
                    await asyncio.sleep(.2)
                else:
                    await diagnostic()
                    raise AssertionError((url,body))
                saved=json.loads((out/'created.json').read_text())
                await call('Page.navigate',dict(url=f"http://website.test/database/{saved['application']}/table/{saved['table']}"))
                for _ in range(150):
                    visible=await evaluate("Array.from(document.querySelectorAll('.grid-view__cell')).some(x=>x.innerText.includes('wcs-baserow-persistent'))")
                    if visible:break
                    await asyncio.sleep(.2)
                else:
                    await diagnostic()
                    raise AssertionError('Persisted row not visible in table grid')
                await asyncio.sleep(.5)
                for _ in range(12):
                    active=await evaluate("!!document.querySelector('.guided-tour-step')")
                    if not active:break
                    await evaluate("(document.querySelector('.guided-tour-step__close') || document.querySelector('.guided-tour-step__foot button')).click()")
                    await asyncio.sleep(.3)
                assert not await evaluate("!!document.querySelector('.guided-tour-step')"), 'Native tour did not close'
                url=await evaluate('location.href')
                (out/'browser.html').write_text(await evaluate('document.documentElement.outerHTML'))
                shot=await call('Page.captureScreenshot',{'format':'png'})
                (out/'browser.png').write_bytes(base64.b64decode(shot['data']))
                (out/'browser.json').write_text(json.dumps({'real_browser_login':True,'persisted_table_visible':True,'url':url},indent=2))
                print((out/'browser.json').read_text())
        finally:
            proc.terminate()
            try: proc.wait(timeout=10)
            except subprocess.TimeoutExpired: proc.kill();proc.wait()

asyncio.run(main())
