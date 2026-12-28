"""Exercise bounded SPA layouts with many items; all business calls are mocked."""
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit, parse_qs

from playwright.sync_api import expect

SCENE=Path(__file__).resolve().parent
sys.path.insert(0,str(SCENE.parent));sys.path.insert(0,str(SCENE/'inputs'))
from support import start,browser,finish_server
from fixture import DIRECTORY,catalog,batches,presentation,status,actual,entries,text


def main():
    print('[测试] 按网站分组选择实验，历史 definitions 默认折叠；检查桌面/平板/手机分页、草稿及语言切换，不启动实验。',flush=True)
    _,url=start(SCENE);page,close=browser(SCENE)
    requests=[];writes=[]
    page.on('request',lambda r:requests.append((r.method,r.url)))
    def reply(value):return {'exit_code':0,'result':{'status':'ok','data':value,'errors':[],'warnings':[]}}
    def route(route):
        request=route.request;path=urlsplit(request.url).path;query=parse_qs(urlsplit(request.url).query)
        if request.method=='POST':
            writes.append({'path':path,'body':request.post_data_json})
            route.fulfill(json={'id':'layout-operation','source':'urn:test:layout','events_url':'/api/operations/layout-operation/events'})
        elif path.endswith('/layout-operation/events'):
            result=reply({'directory':DIRECTORY,'rendered':True})
            event={'id':'1','source':'urn:test:layout','type':'wcs.command.finished','data':result}
            route.fulfill(content_type='text/event-stream',body='data: '+json.dumps(event)+'\n\n')
        elif path=='/api/catalog':route.fulfill(json=catalog())
        elif path=='/api/experiments':route.fulfill(json=reply({'batches':batches()}))
        elif path=='/api/experiments/presentation':route.fulfill(json=presentation())
        elif path=='/api/experiments/status':route.fulfill(json=reply(status()))
        elif path=='/api/resources/actual':route.fulfill(json=reply(actual()))
        elif path=='/api/files':route.fulfill(json={'entries':entries(query.get('directory',[DIRECTORY])[0])})
        elif path=='/api/text':route.fulfill(json=text(query['path'][0]))
        elif path=='/api/artifact':route.fulfill(content_type='text/html',body=text('report.html')['content'])
        else:route.continue_()
    page.route('**/api/**',route)
    def fit(name):
        page.locator('.mat-mdc-select-panel').wait_for(state='hidden')
        # ResizeObserver updates viewport capacities on the next render.
        page.wait_for_function('''() => {
          const main=document.querySelector('main');
          return document.documentElement.scrollHeight<=innerHeight+1 && document.documentElement.scrollWidth<=innerWidth+1 && main.scrollHeight<=main.clientHeight+1;
        }''')
        nodes=page.evaluate('''() => [...document.querySelectorAll('main, .wizard-content, .wizard-body, .provider-pane, .maintenance-body, .file-content, .files-panel, .environment-panel, .configuration-panel')].filter(n=>n.getClientRects().length).map(n=>({name:n.className||n.tagName,height:n.clientHeight,scroll:n.scrollHeight,width:n.clientWidth,scrollWidth:n.scrollWidth}))''')
        (SCENE/'output'/(name+'.layout.json')).write_text(json.dumps(nodes,indent=2))
        assert all(n['scroll']<=n['height']+1 and n['scrollWidth']<=n['width']+1 for n in nodes),nodes
        page.screenshot(path=str(SCENE/'output'/(name+'.png')),full_page=True,animations='disabled')
    try:
        for width,height in [(1440,1000),(1024,768),(390,844)]:
            page.set_viewport_size({'width':width,'height':height})
            page.goto(url+'/experiments')
            expect(page.locator('.experiment-card').first).to_be_visible()
            expect(page.locator('.experiment-card').first).to_contain_text('运行中')
            fit(f'list-{width}')
            assert page.locator('.experiment-card').count()<80
            first=page.locator('.experiment-card').first.get_attribute('href')
            page.get_by_role('button',name='下一页',exact=True).click()
            expect(page.locator('.experiment-card').first).not_to_have_attribute('href',first)
            page.get_by_role('textbox',name='搜索实验',exact=True).fill('revision-79')
            expect(page.locator('.experiment-card')).to_have_count(1)
            page.get_by_role('link',name='创建实验',exact=True).click()
            expect(page.get_by_role('heading',name='选择网站',exact=True)).to_be_visible()
            fit(f'website-{width}')
            assert page.locator('.website-choices .choice-card').count()<50
            page.get_by_role('textbox',name='搜索网站',exact=True).fill('hours')
            expect(page.locator('.website-choices .choice-card')).to_have_count(1)
            page.locator('.choice-card').filter(has=page.get_by_role('heading',name='Hours',exact=True)).click()
            expect(page.get_by_role('heading',name='选择实验配置',exact=True)).to_be_visible()
            expect(page.get_by_role('button',name='下一步',exact=True)).to_be_disabled()
            expect(page.locator('.definition-history-toggle')).to_have_attribute('aria-expanded','false')
            expect(page.locator('#previous-definitions')).to_have_count(0)
            fit(f'definitions-{width}')
            page.locator('.definition-history-toggle').click()
            expect(page.locator('.current-definitions')).to_have_count(0)
            expect(page.locator('#previous-definitions .definition-card').first).to_be_visible()
            first_previous=page.locator('#previous-definitions .definition-card').first.get_attribute('title')
            page.locator('#previous-definitions').get_by_role('button',name='下一页',exact=True).click()
            expect(page.locator('#previous-definitions .definition-card').first).not_to_have_attribute('title',first_previous)
            fit(f'history-{width}')
            page.locator('.definition-history-toggle').click()
            page.locator('.current-definitions .definition-card').filter(has=page.get_by_role('heading',name='Testsuite 生成',exact=True)).click()
            # Returning to the website list retains its search and the selected configuration.
            page.get_by_role('button',name='返回所有网站',exact=True).click()
            expect(page.get_by_role('textbox',name='搜索网站',exact=True)).to_have_value('hours')
            page.locator('.website-choices .choice-card').click()
            expect(page.locator('.definition-card.selected')).to_contain_text('Testsuite 生成')
            page.get_by_role('button',name='下一步',exact=True).click()
            page.get_by_role('textbox',name='备注（可选）').fill('layout-draft')
            fit(f'purpose-{width}')
            page.get_by_role('button',name='下一步',exact=True).click()
            page.get_by_role('combobox',name='模型 1',exact=True).click()
            page.get_by_role('option',name='model-0-2 · provider-0',exact=True).click()
            fit(f'model-{width}')
            page.locator('.model-selection-row').first.get_by_role('button',name='下移模型',exact=True).click()
            expect(page.get_by_role('combobox',name='模型 1',exact=True)).to_have_text('model-0-1 · provider-0')
            page.locator('.model-selection-row').nth(1).get_by_role('button',name='上移模型',exact=True).click()
            expect(page.get_by_role('combobox',name='模型 1',exact=True)).to_have_text('model-0-2 · provider-0')
            page.get_by_role('button',name='下一步',exact=True).click()
            fit(f'review-{width}')
            # No launch occurs while navigating the wizard.
            assert not writes,writes
            page.goto(url+'/experiments/detail?directory='+DIRECTORY)
            expect(page.get_by_role('heading',name='环境服务')).to_be_visible()
            fit(f'overview-{width}')
            page.get_by_role('combobox',name='服务组件',exact=True).click()
            page.get_by_role('option').filter(has_text='网站').click()
            expect(page.locator('.mat-mdc-select-panel')).to_have_count(0)
            migration = page.locator('.service-item').filter(has_text='migration')
            expect(migration).to_contain_text('已完成')
            expect(migration.locator('.badge')).to_have_attribute('data-tone','completed')
            if width<=800:
                page.get_by_role('button',name='实验配置',exact=True).click()
                fit(f'configuration-{width}')
                expect(page.get_by_role('combobox',name='查看模型',exact=True)).to_be_visible()
                page.get_by_role('button',name='实验配置',exact=True).click()
            page.get_by_role('combobox',name='服务组件',exact=True).click()
            page.get_by_role('option',name='邮件服务 · 运行中').click()
            expect(page.locator('.service-item').first).to_be_visible()
            fit(f'mail-{width}')
            assert page.locator('.service-item').count()<=18
            page.get_by_role('button',name='文件',exact=True).click()
            expect(page.get_by_role('heading',name='文件与产物')).to_be_visible()
            fit(f'files-empty-{width}')
            page.get_by_role('button',name='config.json',exact=True).click()
            expect(page.locator('.file-content .cm-content')).to_contain_text('models')
            fit(f'files-json-{width}')
            if width<=800: page.get_by_role('button',name='返回文件列表',exact=True).click()
            page.get_by_role('button',name='report.html',exact=True).click()
            page.get_by_role('button',name='预览 HTML',exact=True).click()
            expect(page.get_by_title('Artifact preview')).to_be_visible()
            fit(f'files-html-{width}')
            page.get_by_role('button',name='源文件',exact=True).click()
            expect(page.locator('.file-content .cm-content')).to_contain_text('<h1>')
            page.get_by_role('button',name='维护',exact=True).click()
            page.get_by_role('textbox',name='命令',exact=True).fill('printf "a value with spaces"')
            fit(f'exec-{width}')
            page.get_by_role('button',name='复制文件',exact=True).click()
            page.get_by_role('textbox',name='实验内文件或宿主路径').fill('reports/my result.json')
            page.get_by_role('textbox',name='容器内文件或目录').fill('/workspace/my result.json')
            fit(f'copy-{width}')
            page.get_by_role('button',name='清理环境',exact=True).click()
            fit(f'cleanup-{width}')
            page.get_by_role('button',name='执行命令',exact=True).click()
            expect(page.get_by_role('textbox',name='命令',exact=True)).to_have_value('printf "a value with spaces"')
            page.get_by_role('button',name='复制文件',exact=True).click()
            expect(page.get_by_role('textbox',name='实验内文件或宿主路径')).to_have_value('reports/my result.json')
            page.get_by_role('button',name='文件',exact=True).click()
            expect(page.locator('.file-content .cm-content')).to_contain_text('<h1>')
            assert not writes,writes
            print(f'[检查] {width}×{height} 列表、向导、组件、文件和维护布局及草稿。',flush=True)
        page.goto(url+'/experiments/new')
        page.get_by_role('textbox',name='搜索网站',exact=True).fill('site-49')
        expect(page.locator('.website-choices .choice-card')).to_have_count(1)
        page.locator('.website-choices .choice-card').click()
        expect(page.locator('.current-definitions')).to_have_count(0)
        expect(page.locator('.definition-history-toggle')).to_have_attribute('aria-expanded','false')
        expect(page.get_by_role('button',name='下一步',exact=True)).to_be_disabled()
        page.locator('.definition-history-toggle').click()
        page.locator('#previous-definitions .definition-card').click()
        expect(page.get_by_role('button',name='下一步',exact=True)).to_be_enabled()
        fit('history-only-mobile')
        # Language switching retains an in-progress model form.
        page.goto(url+'/experiments/new?copy='+DIRECTORY)
        page.get_by_role('button',name='下一步',exact=True).click();page.get_by_role('button',name='下一步',exact=True).click()
        page.get_by_role('combobox',name='模型 1',exact=True).click()
        page.get_by_role('option',name='model-0-2 · provider-0',exact=True).click()
        page.get_by_test_id('language-switch').click();page.get_by_role('menuitem',name='English (US)').click()
        expect(page.get_by_role('combobox',name='Model 1',exact=True)).to_have_text('model-0-2 · provider-0')
        fit('model-english-mobile')
        page.get_by_role('button',name='Next',exact=True).click()
        page.get_by_role('checkbox',name='Start the experiment environment').uncheck()
        page.get_by_role('button',name='Create experiment',exact=True).click()
        page.wait_for_url('**/experiments/detail?*')
        expect(page.get_by_role('heading',name='Environment services',exact=True)).to_be_visible()
        fit('created-detail-with-console')
        assert len(writes)==1 and writes[0]['path']=='/api/experiments/create',writes
        body=writes[0]['body']
        assert body['start'] is False and body['from_directory']==DIRECTORY
        assert body['variables']=={'custom':'preserved'}
        assert body['models']==['model-0-2','model-0-1'] and 'providers' not in body
        (SCENE/'output/submission.json').write_text(json.dumps(writes,indent=2))
        (SCENE/'output/requests.json').write_text(json.dumps(requests,indent=2))
    except BaseException:
        (SCENE/'output/failure-elements.json').write_text(json.dumps(page.locator('main').evaluate("root=>[...root.querySelectorAll('*')].filter(n=>n.getClientRects().length).map(n=>({name:n.tagName+'.'+n.className,rect:n.getBoundingClientRect().toJSON()}))"),indent=2))
        page.screenshot(path=str(SCENE/'output/failure.png'),full_page=True)
        page.locator('main').evaluate("n=>n.style.overflow='visible'")
        page.screenshot(path=str(SCENE/'output/failure-content.png'),full_page=True)
        raise
    finally:
        try:close()
        finally:finish_server(SCENE)
    print('[通过] 布局检查通过；唯一一次提交由测试模拟 API 捕获，未执行业务操作；reset.py 清理本场景文件。',flush=True)


if __name__=='__main__':main()
