from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from exp_support import setup, command
from workspace_support import describe


def main():
    describe(SCENE, '通用 BusyBox 容器 commit：保存可写层工具，挂载独立；运行和停止源均可提交。')
    work = SCENE / 'output/manual'
    source, _ = setup(SCENE, work)
    target = str(source)
    command(SCENE, work, ['up', target], 'up')
    command(SCENE, work, ['exec', target, 'tools/worker', '--', 'sh', '-c', 'set -e; mkdir -p /usr/local/bin; printf "#!/bin/sh\\necho committed-tool\\n" >/usr/local/bin/committed-tool; chmod +x /usr/local/bin/committed-tool; echo mounted >/state/mounted.txt'], 'install')
    running = command(SCENE, work, ['container', 'commit', target, 'tools/worker'], 'commit-running')['data']
    assert running['state'] == 'committed' and Path(running['record']).is_file()
    command(SCENE, work, ['stop', target], 'stop')
    named='wcs/infer-result/fixture/'+work.name
    stopped = command(SCENE, work, ['container', 'commit', target, 'tools/worker','--image',named], 'commit-stopped')['data']
    assert stopped['container_id'] == running['container_id']
    assert stopped['image']==named+':latest'
    command(SCENE, work, ['destroy', target], 'destroy')
    assert Path(stopped['record']).is_file()
    print('[通过] image ID 与原子成功记录已保存；源 destroy 保留镜像与记录。reset.py 清理本场景提交。')


if __name__ == '__main__':
    main()
