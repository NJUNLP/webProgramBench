"""Select files and directories using the native publish workflow schema."""
from pathlib import Path
import sys
from urllib.parse import quote,urlsplit

from playwright.sync_api import expect
from wcs_dashboard.catalog import tasks,walk

SCENE=Path(__file__).resolve().parent
sys.path.insert(0,str(SCENE.parent))
from support import start,browser,finish_server


def exercise(page,url,work):
    print('[测试] 发布参数的路径选择器：单击选择文件/目录、双击进入、确认、取消；不提交 workflow。',flush=True)
    directory=work/'workspace/picker/generate'
    relative='workspace/AutoTestSuite/DataGathering/output/test_runs/results-golden'
    run=directory/relative;run.mkdir(parents=True,exist_ok=True)
    (run/'execution_plan.json').write_text('[]')
    (run/'summary.json').write_text('{}')
    (directory/'note.txt').write_text('picker fixture')
    definition=next(item for item in walk(tasks(SCENE.parents[2])) if item.get('name')=='publish-testsuite')
    writes=[]
    def reply(data):return {'exit_code':0,'result':{'status':'ok','data':data,'errors':[],'warnings':[]}}
    def route(route):
        path=urlsplit(route.request.url).path
        if route.request.method!='GET':writes.append(path)
        if path=='/api/catalog':route.fulfill(json={'tasks':[definition],'recipes':[],'credentials':[]})
        elif path=='/api/experiments/presentation':route.fulfill(json={'title':'Fugu','purpose':'generate','models':[]})
        elif path=='/api/experiments/status':route.fulfill(json=reply({'projects':[{'group':'ground','services':[{'service':'ground'}]}]}))
        elif path=='/api/workflows/inputs':route.fulfill(json=reply({'infer':[],'testsuite':[]}))
        else:route.continue_()
    page.route('**/api/**',route)
    try:
        page.goto(url+'/experiments/workflows/new?directory='+quote(str(directory))+'&task='+quote(definition['key']))
        page.get_by_role('button',name='下一步',exact=True).click()
        card=page.locator('.parameter-node')
        card.locator('details.advanced-options > summary').click()
        control=card.locator('.file-field button')
        control.click()
        dialog=page.get_by_role('dialog')
        select=dialog.get_by_role('button',name='选择',exact=True)
        expect(select).to_be_disabled()
        folder=dialog.get_by_role('button',name='workspace',exact=True)
        folder.click()
        expect(folder).to_have_attribute('aria-pressed','true')
        expect(dialog.get_by_role('button',name='note.txt',exact=True)).to_be_visible()
        expect(select).to_be_enabled()
        select.click()
        expect(dialog).to_have_count(0)
        expect(control).to_contain_text('workspace')

        control.click()
        for name in relative.split('/')[:-1]:
            dialog.get_by_role('button',name=name,exact=True).dblclick()
        golden=dialog.get_by_role('button',name='results-golden',exact=True)
        golden.click()
        expect(golden).to_have_attribute('aria-pressed','true')
        expect(dialog.get_by_role('button',name='summary.json',exact=True)).to_have_count(0)
        page.screenshot(path=str(SCENE/'output/picker-folder.png'),full_page=True)
        select.click()
        expect(dialog).to_have_count(0)
        expect(control).to_contain_text('test_runs/results-golden')

        control.click()
        for name in relative.split('/'):
            dialog.get_by_role('button',name=name,exact=True).dblclick()
        file=dialog.get_by_role('button',name='execution_plan.json',exact=True)
        file.click()
        expect(file).to_have_attribute('aria-pressed','true')
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role('button',name='summary.json',exact=True)).to_be_visible()
        page.screenshot(path=str(SCENE/'output/picker-file.png'),full_page=True)
        select.click()
        expect(dialog).to_have_count(0)
        expect(control).to_contain_text('results-golden/execution_plan.json')

        control.click()
        dialog.get_by_role('button',name='workspace',exact=True).click()
        dialog.get_by_role('button',name='取消',exact=True).click()
        expect(dialog).to_have_count(0)
        expect(control).to_contain_text('results-golden/execution_plan.json')
        assert not writes,writes
        print('[通过] 文件和目录均可选择，双击目录正常浏览，取消保留原参数；没有启动发布或评测。',flush=True)
    finally:page.unroute('**/api/**',route)


if __name__=='__main__':
    work,url=start(SCENE)
    page,close=browser(SCENE)
    try:exercise(page,url,work)
    finally:
        try:close()
        finally:finish_server(SCENE)
