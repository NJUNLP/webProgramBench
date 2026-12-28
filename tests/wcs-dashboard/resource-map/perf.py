"""Optional read-only browser scroll measurements; no experimental resources."""
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from support import start, browser, finish_server
from test_projection import example

SCENE=Path(__file__).resolve().parent


def main():
    label=sys.argv[1] if len(sys.argv)>1 else 'current'
    print('[测量] 连续逐帧滚轮输入、帧间隔和矩阵节点替换：'+label,flush=True)
    _,url=start(SCENE);page,close=browser(SCENE)
    data=example()
    def reply(value):return {'exit_code':0,'result':{'status':'ok','data':value,'errors':[],'warnings':[]}}
    def route(route):
        path=urlsplit(route.request.url).path
        if path=='/api/resources/allocations':route.fulfill(json=reply(data))
        elif path in ('/api/resources/host','/api/resources/actual','/api/experiments'):route.fulfill(json=reply({'batches':[],'containers':[],'host':{'filesystems':[]}}))
        else:route.continue_()
    page.route('**/api/**',route)
    results=[]
    try:
        for size,dense in [({'width':1440,'height':1000},False),({'width':2560,'height':1440},True)]:
            if dense:
                base=data['pools'][0]['start']
                for i in range(1000):
                    span={'kind':'ip','start':base+i*64,'end':base+i*64+15,'owners':['/fixtures/hours/generate'],'label':str(i),'source':'ledger'}
                    data['reservations'].append(span)
                    if i%2:data['occupied'].append({**span,'source':'docker'})
            page.set_viewport_size(size)
            page.goto(url+'/resources')
            page.get_by_role('button',name='实验分配',exact=True).click()
            page.locator('.matrix-cell').first.wait_for()
            page.wait_for_function("!document.querySelector('canvas.matrix-canvas') || Number(document.querySelector('canvas.matrix-canvas').dataset.cells)>0")
            # Match the board dimensions before collecting frame samples.
            page.wait_for_function("document.querySelector('.matrix-grid').getBoundingClientRect().height<=document.querySelector('.matrix-board').getBoundingClientRect().height+1")
            record=page.evaluate((SCENE/'inputs/scroll-performance.js').read_text(),{'steps':12})
            record.update(viewport=size,dense=dense)
            results.append(record)
            print(json.dumps(record),flush=True)
        (SCENE/'output'/('performance-'+label+'.json')).write_text(json.dumps(results,indent=2))
    finally:
        try:close()
        finally:finish_server(SCENE)


if __name__=='__main__':main()
