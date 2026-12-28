"""Two independent normal experiments borrow one provider using real Docker."""

from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from managed_docker_support import setup, remember
from workspace_support import cli, describe
from wcs_recipe.yaml_io import dump_yaml, load_yaml


def exercise(work):
    source = setup(SCENE, work)
    provider = work / 'provider'
    remember(work, provider)
    cli(SCENE, 'wcs_recipe.cli', ['assemble', str(source), '-dest', str(work / 'provider-assembled')], 'provider-assemble', cwd=work)
    cli(SCENE, 'wcs_resource_manager', ['compose', 'render', str(work / 'provider-assembled'), '-dest', str(provider)], 'provider-render', cwd=work)
    consumers, addresses = [], []
    original = load_yaml(provider / 'infra.compose.yaml')
    for name in ['left', 'right']:
        definition = work / 'inputs' / (name + '.yaml')
        definition.write_text(dump_yaml({'dependencies': {'judge': str(provider)}, 'projects': {'sandbox': ['consumer.compose.yaml']}}))
        destination = work / name
        remember(work, destination)
        cli(SCENE, 'wcs_recipe.cli', ['assemble', str(definition), '-dest', str(work / (name + '-assembled'))], name + '-assemble', cwd=work)
        cli(SCENE, 'wcs_resource_manager', ['compose', 'render', str(work / (name + '-assembled')), '-dest', str(destination)], name + '-render', cwd=work)
        addresses.append(load_yaml(destination / 'sandbox.compose.yaml')['services']['resident']['networks']['hub']['ipv4_address'])
        consumers.append(destination)
    assert len(set(addresses)) == 2
    cli(SCENE, 'wcs_exp', ['up', str(consumers[0])], 'provider-not-up', expected=3, cwd=work)
    cli(SCENE, 'wcs_exp', ['reset', str(provider), 'infra'], 'reserved-consumer-reset-blocked', expected=3, cwd=work)
    cli(SCENE, 'wcs_exp', ['up', str(provider)], 'provider-up', cwd=work)
    initial = cli(SCENE, 'wcs_exp', ['status', str(provider)], 'provider-status', cwd=work)['data']['projects'][0]['services'][0]['container_id']
    for index, destination in enumerate(consumers):
        cli(SCENE, 'wcs_exp', ['up', str(destination)], f'consumer-{index}-up', cwd=work)
        status = cli(SCENE, 'wcs_exp', ['status', str(destination)], f'consumer-{index}-status', cwd=work)['data']
        assert status['dependencies'][0]['available']
        cli(SCENE, 'wcs_exp', ['exec', str(destination), 'sandbox/resident', '--', 'sh', '-c', 'echo "$PROVIDER_IP"'], f'consumer-{index}-exec', cwd=work)
    cli(SCENE, 'wcs_exp', ['destroy', str(provider)], 'provider-destroy-blocked', expected=3, cwd=work)
    for index, destination in enumerate(consumers):
        cli(SCENE, 'wcs_exp', ['destroy', str(destination)], f'consumer-{index}-destroy', cwd=work)
        status = cli(SCENE, 'wcs_exp', ['status', str(provider)], f'provider-preserved-{index}', cwd=work)['data']
        assert status['projects'][0]['services'][0]['container_id'] == initial
    assert load_yaml(provider / 'infra.compose.yaml') == original
    cli(SCENE, 'wcs_exp', ['destroy', str(provider)], 'provider-destroy', cwd=work)
    print('[通过] 两个消费者获得独立 IP；未启动也保护借贷；所有运行仅由普通 WCS 命令管理。')


if __name__ == '__main__':
    describe(SCENE, '真实 Docker：已预留提供方、两位消费者、外部依赖检查、状态及反向释放；不触碰其他实验。')
    exercise(SCENE / 'output/manual')
