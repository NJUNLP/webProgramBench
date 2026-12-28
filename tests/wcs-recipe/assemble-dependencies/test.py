"""Inspect and export cross-experiment references without any provider or daemon."""

import json
import os
from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import cli, describe


def main():
    describe(SCENE, '跨实验 dependencies、同名项目、本地转义与引用链；不连接 daemon 或提供方，不分配资源。')
    os.environ['DOCKER_HOST'] = 'unix:///nonexistent-wcs-dependencies-daemon.sock'
    source = SCENE / 'experiment.yaml'
    inspected = cli(SCENE, 'wcs_recipe.cli', ['inspect', str(source)], 'inspect', cwd=SCENE)
    result = cli(SCENE, 'wcs_recipe.cli', ['assemble', str(source), '-dest', str(SCENE / 'output/assembled')], 'assemble', cwd=SCENE)
    assert inspected['data']['projects']['sandbox']['compose'] == result['data']['projects']['sandbox']['compose']
    environment = result['data']['projects']['sandbox']['compose']['services']['worker']['environment']
    assert environment['LOCAL'] == 'local-value'
    assert environment['EXTERNAL'].startswith('{{ ref:judge/infra#')
    assert environment['CHAIN'].startswith('{{ ref:sandbox#')
    destination = SCENE / 'output/assembled'
    assert (destination / 'experiment.yaml').read_bytes() == source.read_bytes()
    assert json.loads((destination / 'dependencies.json').read_text()) == {'judge': str((SCENE / '../provider').resolve())}
    assert any(row.get('dependency') == 'judge' and row['deferred'] for row in result['data']['references'])
    print('[通过] 已知本地值已替换；跨实验值和引用链保留；规范依赖路径随产物导出。')


if __name__ == '__main__':
    main()
