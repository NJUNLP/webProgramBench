from pathlib import Path
import json
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from support import start,browser,request,action,fixture,finish_server

SCENE=Path(__file__).resolve().parent

def main():
    print('[测试] 首页资源/实验/workflow 顺序，CLI 既有预留发现，缺数据库不初始化，Prefect 离线独立降级。',flush=True)
    work,url=start(SCENE);source=fixture(SCENE,work)
    assert request(url,'experiments')['result']['data']['batches']==[]
    assert not (work/'state/ledger.sqlite3').exists()
    assembled=work/'workspace/fixture/assembled/generate';directory=work/'workspace/fixture/from-cli'
    (work/'rendered.json').write_text(json.dumps([str(directory)]))
    for module,args,label in [('wcs_recipe',['assemble',source,'-dest',str(assembled)],'cli-assemble'),('wcs_resource_manager',['compose','render',str(assembled),'-dest',str(directory)],'cli-render')]:
        out=SCENE/'output'
        result=subprocess.run([sys.executable,'-m',module+'.cli',*args,'-o','human','-o','json='+str(out/(label+'.json')),'-o','event='+str(out/(label+'.events.jsonl'))],cwd=work,text=True,capture_output=True)
        print(result.stdout,flush=True);assert result.returncode==0,result.stderr
    page,close=browser(SCENE)
    try:
        page.goto(url);page.get_by_role('heading',name='总览',exact=True).wait_for()
        blocks=page.locator('section[data-testid]').evaluate_all('(nodes)=>nodes.map(n=>n.dataset.testid)')
        assert blocks==['resource-overview','experiment-overview','workflow-overview']
        page.get_by_role('link',name='1 当前实验',exact=False).wait_for()
        page.get_by_role('heading',name='工作流服务未连接',exact=True).wait_for()
        assert page.locator('main pre').count()==0
        assert str(work) not in page.locator('main').inner_text()
        page.get_by_role('link',name='查看实验',exact=False).click()
        page.get_by_role('heading',name='示例网站',exact=True).wait_for()
        assert page.locator('.experiment-card').count()==1
        page.screenshot(path=str(SCENE/'output/overview.png'),full_page=True)
        inventory=request(url,'experiments')['result']['data'];assert len(inventory['resources'])>0
        assert not request(url,'experiments/status?directory='+str(directory))['result']['data']['projects'][0]['services'][0]['container_id']
        before=(work/'state/ledger.sqlite3').read_bytes()
        request(url,'experiments')
        assert before==(work/'state/ledger.sqlite3').read_bytes()
        action(SCENE,url,'wcs-resource-manager',['compose','release',str(directory)],'release')
    finally:
        close();finish_server(SCENE)
    print('[通过] CLI 预留与 Docker 现场分开显示。reset.py 只清理本场景。',flush=True)

if __name__=='__main__':main()
