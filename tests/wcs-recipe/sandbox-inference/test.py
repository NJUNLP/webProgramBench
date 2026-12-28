"""Validate the delivered-image inference preset without starting an experiment."""

import importlib.util
import io
import json
from pathlib import Path
import sys
import tarfile
from uuid import uuid4

import docker
from wcs_recipe.yaml_io import load_yaml, dump_yaml

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
sys.path.insert(0, str(REPO / 'tests'))
from workspace_support import cli, describe


def main():
    describe(SCENE, '推理片段的组装与双批资源渲染；验证 agent 专用透明代理、Hub DNS/SMTP、密钥可见范围和卷隔离。不启动实验容器或调用模型。')
    work = SCENE / 'output/work'
    if work.exists():
        raise RuntimeError('Run this scene reset.py before retesting')
    work.mkdir(parents=True)
    (work / '.env').write_text(
        'WCS_RESOURCE_STATE_DIR=./state\nWCS_RESOURCE_IPV4_POOLS=10.252.128.0/20\n'
        'WCS_RESOURCE_HOST_PORT_RANGES=52300-52315\nWCS_RESOURCE_DEFAULT_SUBNET_PREFIX=28\n'
        'WCS_PROXY_URL=http://proxy.example.invalid:7897\n')
    source = REPO / 'experiments/infer/ckan/infer.yaml'
    recipe = load_yaml(source)
    for files in recipe['projects'].values():
        files[:] = [str((source.parent / file).resolve()) for file in files]
    definition = work / 'infer.yaml'
    definition.write_text(dump_yaml(recipe))
    cli(SCENE, 'wcs_recipe.cli', ['inspect', str(definition)], 'inspect', cwd=work)
    assembled = work / 'assembled'
    cli(SCENE, 'wcs_recipe.cli', ['assemble', str(definition), '-dest', str(assembled)], 'assemble', cwd=work)
    batches = []
    for label in ('a', 'b'):
        destination = work / ('rendered-' + label)
        reply = cli(SCENE, 'wcs_resource_manager', ['compose', 'render', str(assembled), '-dest', str(destination)], 'render-' + label, cwd=work)
        assert reply['data']['reservation_state'] == 'reserved'
        batches.append({name: load_yaml(destination / (name + '.compose.yaml'))
                        for name in ('infra', 'mail', 'website', 'sandbox', 'display')})
    first, second = batches
    sandbox = first['sandbox']
    agent, proxy, postgres = (sandbox['services'][name] for name in ('agent', 'proxy', 'postgres'))
    assert agent['network_mode'] == 'service:proxy' and not agent.get('networks') and not agent.get('dns')
    assert set(proxy['networks']) == {'hub', 'private'}
    assert set(postgres['networks']) == {'private'}
    assert sandbox['networks']['private']['internal']
    assert proxy['networks']['hub'].get('gw_priority') == 1
    dns = first['infra']['services']['coredns']['networks']['hub']['ipv4_address']
    mail = first['mail']['services']['mail']['networks']['hub']['ipv4_address']
    website = first['website']['services']['target']['networks']['hub']['ipv4_address']
    assert first['infra']['services']['coredns']['environment']['WEBSITE_IPV4'] == website
    assert first['infra']['services']['coredns']['environment']['MAIL_IPV4'] == mail
    assert proxy['dns'] == [dns]
    for model in first.values():
        for name, service in model['services'].items():
            assert not service.get('ports') or (model is first['display'] and name == 'vnc')
            if model is not sandbox:
                assert not service.get('network_mode')
                assert 'NET_ADMIN' not in service.get('cap_add', [])
    for service in sandbox['services'].values():
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'ALL_PROXY', 'all_proxy'):
            assert service['environment'][key] == ''
    assert 'proxy.example.invalid:7897' in first['website']['services']['target']['environment']['HTTP_PROXY']
    expected_seeds = {
        'agent': {'model.json', 'database-password', 'proxy-ca.crt'},
        'postgres': {'administrator-password', 'database-password'},
        'proxy': {'proxy-ca.key', 'proxy-ca.crt'},
    }
    for name, service in sandbox['services'].items():
        assert not service.get('secrets')
        mounts = {Path(v['target']).name for v in service['volumes'] if v['target'].startswith('/opt/wcs/defaults/')}
        assert mounts == expected_seeds[name]
        assert all(v.get('read_only') for v in service['volumes'] if v['type'] == 'bind')
        assert not any(v['target'].startswith('/run/secrets/') for v in service['volumes'])
    assert not any(v['target'] in ('/workspace', '/results') for v in agent['volumes'])
    for model in (first['sandbox'], second['sandbox']):
        mounts = [v for v in model['services']['agent']['volumes'] if v['target'] == '/checkpoints']
        assert len(mounts) == 1 and mounts[0]['type'] == 'volume'
        assert mounts[0]['source'] == 'checkpoints' and not mounts[0].get('read_only')
        assert not model['volumes']['checkpoints'].get('external')
    assert agent['environment']['DISPLAY'] == 'vnc:0'
    assert not any(key.endswith('_file') for key in recipe.get('variables', {}))
    assert recipe['database_password'] == 'example-agent-password'
    providers = load_yaml(REPO / 'experiments/models.yaml')['providers']
    model_names = {name for provider in providers.values() for name in provider['models']}
    assert recipe['models'] and set(recipe['models']) <= model_names
    assert not sandbox.get('secrets')
    assert not any('/source' in str(v.get('target')) or 'docker.sock' in str(v) for v in agent['volumes'])
    assert 'ALL' in agent['cap_drop'] and 'NET_ADMIN' not in agent['cap_add']
    assert set(proxy['cap_add']) >= {'NET_ADMIN', 'SETUID', 'SETGID'}
    covered = {v['target'] for v in proxy.get('volumes', [])}
    covered.update(item.split(':', 1)[0] for item in proxy['tmpfs'])
    assert '/home/mitmproxy/.mitmproxy' in covered
    assert {s['name'] for s in first['sandbox']['volumes'].values()}.isdisjoint(
        {s['name'] for s in second['sandbox']['volumes'].values()})
    assert first['sandbox']['networks']['private']['ipam']['config'][0]['subnet'] != second['sandbox']['networks']['private']['ipam']['config'][0]['subnet']
    spec = importlib.util.spec_from_file_location('sandbox_proxy_adapter', REPO / 'experiments/infer/shared/proxy/start-proxy.py')
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    descriptor = adapter.descriptor(proxy['environment'])
    assert descriptor['transparentPolicy'] == {
        'dnsAddress': dns, 'interceptPorts': [80, 443],
        'allowedDestinations': [
            {'ipv4': postgres['networks']['private']['ipv4_address'], 'port': 5432},
            {'ipv4': mail, 'port': 25},
            {'ipv4': first['display']['services']['vnc']['networks']['hub']['ipv4_address'], 'port': 6000},
        ],
    }
    # Inspect the delivered helper in a never-started container, then remove it
    # and its image-declared anonymous volume. Never install rules on the host.
    client = docker.from_env()
    container = client.containers.create(proxy['image'], entrypoint=['/bin/true'],
        command=[], network_mode='none', name='wcs-preset-inspect-' + uuid4().hex[:10])
    try:
        chunks, _ = container.get_archive('/opt/hivekit/runtime/proxy/transparent-rules.py')
        with tarfile.open(fileobj=io.BytesIO(b''.join(chunks))) as archive:
            native = archive.extractfile(next(item for item in archive if item.isfile())).read()
        path = SCENE / 'output/image-transparent-rules.py'
        path.write_bytes(native)
        spec = importlib.util.spec_from_file_location('native_sandbox_rules', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        rules = module.render_rules(descriptor)
        (SCENE / 'output/transparent-rules.nft').write_text(rules)
        assert f'ip daddr {dns} udp dport 53 accept' in rules
        assert f'ip daddr {dns} tcp dport 53 accept' in rules
        assert f'ip daddr {mail} tcp dport 25 accept' in rules
        assert 'meta skuid != 65532' in rules and 'redirect to :8080' in rules
    finally:
        container.remove(v=True)
        client.close()
    print('[通过] 双批渲染成功；agent 共用 proxy 端点；target/Mailu/CoreDNS 保持独立；原生规则只供 sandbox 命名空间使用。', flush=True)
    print('[说明] 使用公开初始化模板；本场景未启动实验或验证实际转发。reset.py 释放本场景借贷。', flush=True)


if __name__ == '__main__':
    main()
