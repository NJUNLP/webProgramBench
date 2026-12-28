from pathlib import Path
import os
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from support import start, browser, request, finish_server

SCENE=Path(__file__).resolve().parent

def main():
    print('[测试] 服务就绪、human/json/event 同次输出、Material 页面、主题、深链接与独立 cwd。',flush=True)
    work,url=start(SCENE)
    page,close=browser(SCENE)
    try:
        page.route('https://**/*',lambda route:route.abort())
        page.goto(url)
        page.get_by_role('heading',name='总览',exact=True).wait_for()
        assert request(url,'context')['directory']==str(work)
        assert request(url,'context')['identity']['uid']==os.getuid()
        page.keyboard.press('Tab')
        assert page.evaluate('document.activeElement.tagName') in ['A','BUTTON']
        page.get_by_role('button',name='切换主题').click()
        assert page.evaluate('document.documentElement.style.colorScheme')=='dark'
        page.screenshot(path=str(SCENE/'output/home-dark.png'),full_page=True)
        page.goto(url+'/experiments/new')
        page.get_by_role('heading',name='创建实验').wait_for()
        assert not (work/'state/ledger.sqlite3').exists()
        page.screenshot(path=str(SCENE/'output/create.png'),full_page=True)
    finally:
        close();finish_server(SCENE)
    print('[通过] 未创建容器或借贷。reset.py 复位本场景文件。',flush=True)

if __name__=='__main__':main()
