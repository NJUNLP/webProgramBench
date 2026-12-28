from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from exp_support import setup, command
from managed_docker_support import remember
from workspace_support import cli, describe
from wcs_recipe.yaml_io import dump_yaml


def main():
    describe(SCENE, '提交普通工具容器后销毁源实验，用 image ID 经 assemble/render/up 创建不同服务；验证根工具保留、挂载数据排除。')
    work = SCENE / 'output/manual'
    source, _ = setup(SCENE, work)
    command(SCENE, work, ['up', str(source)], 'source-up')
    command(SCENE, work, ['exec', str(source), 'tools/worker', '--', 'sh', '-c', 'set -e; mkdir -p /usr/local/bin; printf "#!/bin/sh\\necho committed-tool\\n" >/usr/local/bin/committed-tool; chmod +x /usr/local/bin/committed-tool; echo mounted >/state/mounted.txt'], 'install')
    submitted = command(SCENE, work, ['container', 'commit', str(source), 'tools/worker'], 'commit')['data']
    command(SCENE, work, ['destroy', str(source)], 'source-destroy')
    definition = work / 'inputs/restored.yaml'
    definition.write_text(dump_yaml({'projects': {'application': ['restored.compose.yaml']}, 'variables': {'restored_image': submitted['image_id']}}))
    assembled, destination = work / 'restored-assembled', work / 'restored'
    remember(work, destination)
    cli(SCENE, 'wcs_recipe.cli', ['assemble', str(definition), '-dest', str(assembled)], 'restored-assemble', cwd=work)
    rendered = cli(SCENE, 'wcs_resource_manager', ['compose', 'render', str(assembled), '-dest', str(destination)], 'restored-render', cwd=work)['data']
    command(SCENE, work, ['up', str(destination)], 'restored-up')
    checked = command(SCENE, work, ['exec', str(destination), 'application/restored', '--', 'sh', '-c', 'test ! -e /state/mounted.txt && committed-tool'], 'check')['data']
    assert Path(checked['stdout']).read_text() == 'committed-tool\n'
    status = command(SCENE, work, ['status', str(destination)], 'restored-status')['data']
    assert not status['drift'] and status['projects'][0]['services'][0]['state'] == 'running'
    assert rendered['destination'] != str(source)
    print('[通过] 源预留已释放，普通新批次仍能使用提交镜像；没有恢复专用 API。现场保留到 reset.py。')


if __name__ == '__main__':
    main()
