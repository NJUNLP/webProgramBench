"""Real Angular UI, fixed read-only observations; no experimental resources changed."""
import ipaddress
import json
from pathlib import Path
import sys
import subprocess
from urllib.parse import urlsplit

from playwright.sync_api import expect
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from support import start, browser, finish_server
from test_projection import example

SCENE = Path(__file__).resolve().parent


def main():
    print('[测试] 资源矩阵四种状态、Docker 完整网段、TCP/UDP、实验高亮、窗口自适应、分页及滚轮；不启动实验。', flush=True)
    indexed = subprocess.run(['node',str(SCENE/'inputs/check-index.mjs')],capture_output=True,text=True,check=True)
    print('[检查] 状态区间、重叠、未知来源和大地址池：'+indexed.stdout.strip(),flush=True)
    _, url = start(SCENE)
    page, close = browser(SCENE)
    data = example()
    reply = lambda value: {'exit_code':0,'result':{'status':'ok','data':value,'warnings':[],'errors':[]}}
    (SCENE/'output/snapshot.json').write_text(json.dumps(data, ensure_ascii=False, indent=2))
    requests = []
    page.on('request', lambda r: requests.append((r.method, r.url)))
    def route(route):
        path = urlsplit(route.request.url).path
        if path == '/api/resources/allocations':
            route.fulfill(json=reply(data))
        elif path in ('/api/resources/actual', '/api/resources/host', '/api/experiments'):
            route.fulfill(json=reply({'batches':[], 'containers':[], 'host': {'filesystems':[]}}))
        else:
            route.continue_()
    page.route('**/api/**', route)
    def cell(value):
        number = int(ipaddress.ip_address(value)) if isinstance(value,str) else value
        # A single accessible button follows the Canvas hit, rather than one DOM node per address.
        page.wait_for_function("""value => {
          const c=document.querySelector('.matrix-canvas');
          return c && Number(c.dataset.start)<=value && value<=Number(c.dataset.end);
        }""", arg=number)
        position = page.locator('.matrix-canvas').evaluate("""(canvas,value)=>{
          const d=canvas.dataset,r=canvas.getBoundingClientRect(),slot=value-Number(d.start),pitch=Number(d.square)+3;
          return {x:(slot%Number(d.columns))*pitch+Number(d.square)/2,
            y:Math.floor(slot/Number(d.columns))*pitch+Number(d.square)/2};
        }""", number)
        page.locator('.matrix-grid').hover(position=position)
        button=page.locator('.matrix-cell')
        expect(button).to_have_attribute('data-value',str(number))
        return button
    def fits():
        measured = page.evaluate('''() => {
          const main=document.querySelector('main'), board=document.querySelector('.matrix-board'), grid=document.querySelector('.matrix-grid');
          return {body:[document.documentElement.scrollHeight,innerHeight,document.documentElement.scrollWidth,innerWidth],main:[main.scrollHeight,main.clientHeight],grid:[grid.getBoundingClientRect().height,board.getBoundingClientRect().height]};
        }''')
        (SCENE/f'output/layout-{int(page.viewport_size["width"])}.json').write_text(json.dumps(measured))
        assert measured['body'][0] <= measured['body'][1] + 1, measured
        assert measured['body'][2] <= measured['body'][3] + 1, measured
        assert measured['main'][0] <= measured['main'][1] + 1, measured
        assert measured['grid'][0] <= measured['grid'][1] + 1, measured
    try:
        page.goto(url+'/resources')
        page.get_by_role('button',name='实验分配',exact=True).click()
        expect(page.get_by_role('grid', name='资源分配矩阵')).to_be_visible()
        for address, state in [('172.25.0.0','occupied'),('172.25.0.32','reserved'),('172.25.0.64','unmanaged'),('172.25.0.96','free')]:
            expect(cell(address)).to_have_attribute('data-state',state)
            pixel = page.locator('.matrix-canvas').evaluate("""(canvas, state) => {
              const d=canvas.dataset,slot=Number(document.querySelector('.matrix-cell').dataset.value)-Number(d.start),pitch=Number(d.square)+3,ratio=devicePixelRatio;
              const x=((slot%Number(d.columns))*pitch+Number(d.square)/2)*ratio,y=(Math.floor(slot/Number(d.columns))*pitch+Number(d.square)/2)*ratio;
              const actual=[...canvas.getContext('2d').getImageData(Math.floor(x),Math.floor(y),1,1).data];
              const probe=document.createElement('canvas'),ctx=probe.getContext('2d');
              ctx.fillStyle=getComputedStyle(document.querySelector('.swatch[data-state="'+state+'"]')).backgroundColor;ctx.fillRect(0,0,1,1);
              return {actual,expected:[...ctx.getImageData(0,0,1,1).data]};
            }""", state)
            assert pixel['actual']==pixel['expected'], pixel
        colors = page.locator('.swatch').evaluate_all('(nodes)=>[...new Set(nodes.map(n=>getComputedStyle(n).backgroundColor))]')
        assert len(colors) == 4, colors
        assert page.get_by_role('gridcell').count() == 1
        assert int(page.locator('.matrix-canvas').get_attribute('data-cells')) > 1
        fits()
        page.screenshot(path=str(SCENE/'output/ip-overview.png'),full_page=True)
        # Native wheel input, fine touchpad deltas, browser units and page boundaries.
        board = page.locator('.matrix-board')
        number = page.get_by_role('spinbutton', name='页码', exact=True)
        board.hover()
        scroll_before = page.evaluate('({body:document.scrollingElement.scrollTop,main:document.querySelector("main").scrollTop})')
        page.mouse.wheel(0, 100)
        expect(number).to_have_value('2')
        page.mouse.wheel(0, -100)
        expect(number).to_have_value('1')
        def wheel(dy, mode=0, **extra):
            return board.evaluate("""(element, options) => {
                const event=new WheelEvent('wheel',{bubbles:true,cancelable:true,...options});
                element.dispatchEvent(event); return event.defaultPrevented;
            }""", {'deltaY':dy, 'deltaMode':mode, **extra})
        for _ in range(3):
            assert wheel(25)
            expect(number).to_have_value('1')
        assert wheel(25)
        expect(number).to_have_value('2')
        assert wheel(-3, 1)
        expect(number).to_have_value('1')
        assert wheel(1, 2)
        expect(number).to_have_value('2')
        # Reversing direction starts a fresh gesture instead of consuming old momentum.
        assert wheel(50)
        assert wheel(-100)
        expect(number).to_have_value('1')
        assert not wheel(100, ctrlKey=True)
        assert not wheel(0, deltaX=100)
        assert not wheel(25, deltaX=100)
        expect(number).to_have_value('1')
        assert wheel(-100)
        expect(number).to_have_value('1')
        last = number.get_attribute('max')
        assert wheel(1000000)
        expect(number).to_have_value(last)
        assert wheel(100)
        expect(number).to_have_value(last)
        assert wheel(-1000000)
        expect(number).to_have_value('1')
        # Partial gestures are cleared when leaving the matrix or changing pages manually.
        assert wheel(50)
        board.dispatch_event('mouseleave')
        assert wheel(50)
        expect(number).to_have_value('1')
        number.fill('2')
        expect(number).to_have_value('2')
        assert wheel(50)
        expect(number).to_have_value('2')
        number.fill('1')
        expect(number).to_have_value('1')
        page.locator('.page-title').hover()
        page.mouse.wheel(0, 100)
        expect(number).to_have_value('1')
        assert scroll_before == page.evaluate('({body:document.scrollingElement.scrollTop,main:document.querySelector("main").scrollTop})')
        print('[检查] 滚轮上下翻页、触控板累计、行/页单位、首尾边界及缩放/横向手势正确。', flush=True)
        performance = page.evaluate((SCENE/'inputs/scroll-performance.js').read_text(), {'steps':4})
        assert performance['added'] == performance['removed'] == 0, performance
        assert performance['final'] == 5 and performance['paintedPage'] == 5, performance
        assert performance['domCells'] == 1 and performance['cells'] > 1, performance
        (SCENE/'output/performance-regression.json').write_text(json.dumps(performance,indent=2))
        number.fill('1')
        expect(number).to_have_value('1')
        burst = page.evaluate("""async () => {
            const board=document.querySelector('.matrix-board'),canvas=board.querySelector('canvas'),ctx=canvas.getContext('2d');
            let paints=0; const clear=ctx.clearRect;
            ctx.clearRect=function(...args){paints++; return clear.apply(this,args);};
            for(let i=0;i<100;i++)board.dispatchEvent(new WheelEvent('wheel',{deltaY:10,bubbles:true,cancelable:true}));
            await new Promise(requestAnimationFrame);await new Promise(requestAnimationFrame);
            ctx.clearRect=clear;
            return {paints,page:Number(document.querySelector('.page-number input').value),start:Number(canvas.dataset.start)};
        }""")
        assert burst['page'] == 11 and burst['paints'] <= 2, burst
        (SCENE/'output/performance-burst.json').write_text(json.dumps(burst,indent=2))
        number.fill('1')
        expect(number).to_have_value('1')
        print('[检查] 连续翻页后页码与实际画面一致，方块 DOM 数保持 1，无节点替换。', flush=True)
        cell('172.25.0.64').click()
        expect(page.get_by_text('foreign-network',exact=True)).to_be_visible()
        page.get_by_role('combobox',name='高亮实验').click()
        page.get_by_role('option',name='Hours · Testsuite 生成',exact=True).click()
        expect(cell('172.25.0.0')).to_have_class('matrix-cell highlighted chosen')
        expect(cell('172.25.0.64')).to_have_class('matrix-cell dimmed')
        page.screenshot(path=str(SCENE/'output/ip-desktop.png'),full_page=True)
        page.get_by_role('combobox',name='高亮实验').click()
        page.get_by_role('option',name='Hours · 网站适配 · distant',exact=True).click()
        expect(cell('172.25.240.0')).to_have_class('matrix-cell highlighted chosen')
        page.get_by_role('button',name='下一页',exact=True).click()
        page.wait_for_function('value => Number(document.querySelector(".matrix-canvas").dataset.start)>value',arg=int(ipaddress.ip_address('172.25.240.0')))
        page.get_by_role('combobox',name='高亮实验').click()
        page.get_by_role('option',name='全部实验',exact=True).click()
        page.get_by_role('button',name='宿主端口',exact=True).click()
        for value, state in [(20000,'occupied'),(20001,'reserved'),(20002,'unmanaged'),(20003,'free'),(20005,'unmanaged'),(20006,'free')]:
            expect(cell(value)).to_have_attribute('data-state',state)
        cell(20000).click()
        expect(page.locator('.evidence-grid').get_by_text('127.0.0.1，hours-vnc · 127.0.0.1', exact=True)).to_be_visible()
        first = page.locator('.matrix-cell').first
        first.focus(); page.keyboard.press('ArrowRight')
        expect(page.locator('.matrix-cell')).to_have_attribute('data-value','20001')
        assert page.evaluate('document.activeElement.dataset.value') == '20001'
        page.screenshot(path=str(SCENE/'output/ports-desktop.png'),full_page=True)
        page.get_by_role('combobox',name='协议').click()
        page.get_by_role('option',name='UDP',exact=True).click()
        expect(cell(20000)).to_have_attribute('data-state','free')
        expect(cell(20004)).to_have_attribute('data-state','occupied')
        page.get_by_test_id('language-switch').click()
        page.get_by_role('menuitem',name='English (US)').click()
        expect(page.get_by_role('grid',name='Resource allocation matrix')).to_be_visible()
        expect(cell(20004)).to_have_attribute('aria-label','20004 · Allocated · Occupied')
        print('[检查] 四种颜色、单 IP、完整网段、协议隔离、实验高亮、键盘和分页正确。', flush=True)
        page.get_by_role('button',name='Change theme',exact=True).click()
        page.screenshot(path=str(SCENE/'output/ports-dark.png'),full_page=True)
        page.get_by_role('button',name='Change theme',exact=True).click()
        for width, height in ((1280,800),(1024,768),(390,844)):
            page.set_viewport_size({'width':width,'height':height})
            # Wait for ResizeObserver and Angular's zoneless render, not fixed sleeps.
            page.wait_for_function('''() => {const b=document.querySelector('.matrix-board'),g=document.querySelector('.matrix-grid');return g.getBoundingClientRect().height <= b.getBoundingClientRect().height+1;}''')
            fits()
            page.screenshot(path=str(SCENE/f'output/ports-{width}.png'),full_page=True)
        data['sources']['docker'] = False
        data['occupied'] = []
        data['errors'] = [{'source':'docker','message':'Fixture Engine unavailable'}]
        page.get_by_role('button',name='Refresh',exact=True).click()
        expect(page.get_by_role('status')).to_contain_text('Some sources are unavailable')
        expect(cell(20000)).to_have_attribute('data-state','unknown')
        assert not [r for r in requests if r[0] != 'GET'], requests
        print('[检查] 桌面和手机无整页/矩阵滚动条；查询失败显示未知，不冒充空闲。', flush=True)
    except BaseException:
        page.screenshot(path=str(SCENE/'output/failure.png'), full_page=True)
        raise
    finally:
        try:
            close()
        finally:
            finish_server(SCENE)
    print('[通过] 截图和观测保存在 output；reset.py 清理本场景。', flush=True)


if __name__ == '__main__':
    main()
