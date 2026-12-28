"""Selected native restart preserves IDs, volumes and unrelated services."""
from pathlib import Path
import sys
SCENE=Path(__file__).resolve().parent
sys.path.insert(0,str(SCENE.parents[1]))
from exp_support import setup,command
from workspace_support import describe

if __name__=='__main__':
    describe(SCENE,'原生 restart：只重启选定服务；容器 ID 和卷数据保留；三种输出单次执行。')
    work=SCENE/'output/manual';directory,_=setup(SCENE,work)
    before=command(SCENE,work,['up',str(directory)],'up')['data']
    command(SCENE,work,['exec',str(directory),'zeta/worker','--','sh','-c','echo retained >/state/restart-marker'],'write')
    restarted=command(SCENE,work,['restart',str(directory),'zeta/worker'],'restart')['data']
    assert restarted['restarted']==['zeta/worker']
    after=command(SCENE,work,['status',str(directory)],'after')['data']
    assert [s['container_id'] for p in before['projects'] for s in p['services']]==[s['container_id'] for p in after['projects'] for s in p['services']]
    read=command(SCENE,work,['exec',str(directory),'zeta/worker','--','cat','/state/restart-marker'],'read')['data']
    assert Path(read['stdout']).read_text()=='retained\n'
    print('[现场保留] reset.py 释放本场景资源。')
