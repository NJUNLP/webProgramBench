from pathlib import Path
import json
import shutil
import sys
from urllib.parse import quote
from urllib.request import urlopen
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from support import start,browser,request,action,fixture,finish_server

SCENE=Path(__file__).resolve().parent

def main():
    print('[测试] 真实 BusyBox: 定义→组装→预留→启动，exec/copy、停止、释放阻塞、销毁；每次动作三格式共享一次执行。',flush=True)
    work,url=start(SCENE);source=fixture(SCENE,work)
    assembled=work/'workspace/fixture/assembled/generate';directory=work/'workspace/fixture/generate'
    shutil.copyfile(SCENE/'inputs/models.yaml',work/'experiments/models.yaml')
    other=directory.with_name('generate-second')
    (work/'rendered.json').write_text(json.dumps([str(directory),str(other)]))
    page,close=browser(SCENE)
    try:
        page.goto(url)
        page.get_by_role('link',name='创建实验',exact=True).click()
        page.get_by_role('button').filter(has=page.get_by_role('heading',name='示例网站',exact=True)).click()
        page.locator('.current-definitions .definition-card').click()
        page.get_by_role('button',name='下一步',exact=True).click()
        page.get_by_role('button',name='下一步',exact=True).click()
        page.get_by_role('checkbox',name='为这场实验配置模型').check()
        page.get_by_role('button',name='添加模型',exact=True).click()
        page.get_by_role('combobox',name='模型 1',exact=True).wait_for()
        page.screenshot(path=str(SCENE/'output/model-form.png'),full_page=True)
        page.get_by_role('button',name='下一步',exact=True).click()
        page.get_by_role('checkbox',name='同时启动实验环境').uncheck()
        page.get_by_role('button',name='创建实验',exact=True).click()
        page.wait_for_url('**/experiments/detail?*')
        assert page.locator('main textarea').count()==0
        created=next(op for op in request(url,'operations') if op['reply'] and op['reply']['result']['command']=='experiment.create')
        stages=created['reply']['result']['data']['stages']
        assert [v['label'] for v in stages]==['creation.check','creation.assemble','creation.render']
        from wcs_recipe.yaml_io import load_yaml
        definition=load_yaml(Path(created['reply']['result']['data']['source']))
        assert definition['models']==['test-model'] and 'providers' not in definition
        from wcs_dashboard.commands import human
        for stage in stages:
            package='wcs-resource-manager' if stage['result']['command'].startswith('compose.') else 'wcs-recipe'
            print(human(package,stage['result']),flush=True)
        (SCENE/'output/creation.json').write_text(json.dumps(created['reply'],ensure_ascii=False,indent=2))
        with urlopen(url+created['events_url']) as stream:
            rows=[json.loads(line[5:]) for line in stream if line.startswith(b'data:')]
        assert rows[-1]['data']['result']==created['reply']['result']
        (SCENE/'output/creation.events.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in rows))
        assert request(url,'experiments')['result']['data']['batches'][0]['reservation_state']=='reserved'
        assert not request(url,'experiments/status?directory='+quote(str(directory)))['result']['data']['projects'][0]['services'][0]['container_id']
        second=action(SCENE,url,'wcs-resource-manager',['compose','render',str(assembled),'-dest',str(other)],'second-render')
        assert second['result']['data']['projects'][0]['name']!=request(url,'experiments')['result']['data']['batches'][0]['projects'][0]['name']
        action(SCENE,url,'wcs-resource-manager',['compose','release',str(other)],'second-release')
        # Reload between stages: creation does not depend on in-memory wizard state.
        page.screenshot(path=str(SCENE/'output/reserved.png'),full_page=True)
        page.goto(url+'/experiments/detail?directory='+quote(str(directory)))
        compose=str(directory/'ground.compose.yaml')
        action(SCENE,url,'wcs-resource-manager',['compose','conflicts',compose],'non-conflicts')
        # External networks remain Docker observations; absent providers are not fabricated.
        missing=work/'missing-external.compose.yaml'
        missing.write_text('name: dashboard-missing-provider\nservices:\n  reader:\n    image: busybox:1.36\n    networks: [outside]\nnetworks:\n  outside:\n    external: true\n    name: dashboard-fixture-absent-network\n')
        external=action(SCENE,url,'wcs-resource-manager',['compose','conflicts',str(missing)],'missing-provider',3)
        assert external['result']['status']=='conflict'
        page.get_by_role('button',name='启动环境',exact=True).click()
        page.locator('.component-status').filter(has_text='运行中').wait_for()
        action(SCENE,url,'wcs-resource-manager',['compose','parse',str(directory/'ground.compose.yaml')],'parse')
        action(SCENE,url,'wcs-resource-manager',['compose','conflicts',str(directory/'ground.compose.yaml')],'conflicts',3)
        page.screenshot(path=str(SCENE/'output/running.png'),full_page=True)
        result=action(SCENE,url,'wcs-exp',['exec',str(directory),'ground/ground','--','sh','-c','printf "%s" "$1"; echo err >&2; echo once >> /workspace/count','sh','a value with spaces'],'exec')
        assert Path(result['result']['data']['stdout']).read_text()=='a value with spaces'
        assert (directory/'workspace/count').read_text()=='once\n'
        action(SCENE,url,'wcs-exp',['exec',str(directory),'ground/ground','--','sh','-c','exit 7'],'nonzero',1)
        (directory/'input.txt').write_text('round trip')
        action(SCENE,url,'wcs-exp',['copy','in',str(directory),'ground/ground','input.txt','/workspace/input.txt'],'copy-in')
        action(SCENE,url,'wcs-exp',['copy','out',str(directory),'ground/ground','/workspace/input.txt','returned.txt'],'copy-out')
        assert (directory/'returned.txt').read_text()=='round trip'
        print('[实时/断线] 在命令结束前读取 tick，关闭订阅后仅重连观察，业务计数保持一次。',flush=True)
        controlled=request(url,'actions',{'package':'wcs-exp','argv':['exec',str(directory),'ground/ground','--','sh','-c',
            'echo once >> /workspace/controlled.count; touch /workspace/controlled.started; echo tick; while [ ! -f /workspace/controlled.release ]; do sleep 0.05; done; echo end']})
        while not (directory/'workspace/controlled.started').exists():time.sleep(0.02)
        with urlopen(url+controlled['events_url']) as stream:
            for line in stream:
                if line.startswith(b'data:') and 'tick' in json.loads(line[5:]).get('data',{}).get('text',''):
                    break
        assert request(url,'operations/'+controlled['id'])['reply'] is None
        assert request(url,'context')['directory']==str(work)
        (directory/'workspace/controlled.release').touch()
        with urlopen(url+controlled['events_url']) as stream:
            replay=[json.loads(line[5:]) for line in stream if line.startswith(b'data:')]
        assert replay[-1]['data']['exit_code']==0
        assert (directory/'workspace/controlled.count').read_text()=='once\n'
        (SCENE/'output/reconnected.events.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in replay))
        action(SCENE,url,'wcs-exp',['stop',str(directory)],'stop')
        action(SCENE,url,'wcs-resource-manager',['compose','release',str(directory)],'release-blocked',3)
        action(SCENE,url,'wcs-exp',['destroy',str(directory)],'destroy')
        assert request(url,'experiments')['result']['data']['batches'][0]['reservation_state']=='released'
        assert (directory/'returned.txt').exists()
    finally:
        close();finish_server(SCENE)
    print('[通过] Docker 资源已由显式 destroy 释放；宿主产物保留到 reset.py。',flush=True)

if __name__=='__main__':main()
