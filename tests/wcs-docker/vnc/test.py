"""Real remote-display scene. Keeps the desktop until reset.py is invoked."""

from contextlib import closing
import json
from pathlib import Path
import sys
import urllib.request

import docker

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import SCENE, OUTPUT, WORK, save, setup, prepare, cli, exp, execute, container, logs


def script(directory, service, mode, marker):
    return execute(directory, service, ['node', '/workspace/check.mjs', mode, marker],
                   f'{directory.name}-{service.replace("/", "-")}-{mode}-{marker}')


def inspect_scene(directory, rendered):
    with closing(docker.from_env(timeout=None)) as client:
        display = container(client, rendered, 'display', 'vnc')
        ground = container(client, rendered, 'clients', 'ground')
        peer = container(client, rendered, 'clients', 'peer')
        attrs = display.attrs
        assert attrs['State']['Running']
        assert attrs['Config']['Image'] == client.images.get('wcs/vnc:0.1.0').id
        assert not display.image.attrs['Config'].get('Volumes')
        bindings = attrs['NetworkSettings']['Ports']
        assert set(k for k, v in bindings.items() if v) == {'6080/tcp'}
        binding, = bindings['6080/tcp']
        assert binding['HostIp'] == '127.0.0.1'
        networks = attrs['NetworkSettings']['Networks']
        assert len(networks) == 1
        network = next(iter(networks))
        for c in (display, ground, peer):
            assert c.attrs['HostConfig']['PidMode'] == ''
            assert c.attrs['HostConfig']['IpcMode'] == 'private'
            assert not any(m['Destination'] in ('/tmp/.X11-unix', '/var/run/docker.sock') for m in c.attrs['Mounts'])
            endpoint = c.attrs['NetworkSettings']['Networks'][network]
            assert endpoint['IPAddress'] == endpoint['IPAMConfig']['IPv4Address']
        for c in (ground, peer):
            assert 'DISPLAY=vnc:0' in c.attrs['Config']['Env']
        url = f'http://127.0.0.1:{binding["HostPort"]}/vnc.html?autoconnect=true&resize=scale'
        # The native readiness check waits without adding a WCS startup deadline.
        ready = display.exec_run(['sh', '-c', 'until xdpyinfo -display :0 >/dev/null 2>&1; do sleep .1; done'])
        assert ready.exit_code == 0
        with urllib.request.urlopen(url) as response:
            assert b'noVNC' in response.read()
        result = {'container': display.id, 'network': network, 'port': binding['HostPort'], 'url': url,
                  'display_image': display.image.id, 'display_started_at': attrs['State']['StartedAt']}
        save(f'{directory.name}-docker.json', {c.name: c.attrs for c in (display, ground, peer)})
        return result


def export(directory, service, label):
    destination = OUTPUT / 'evidence' / directory.name / service.split('/')[-1]
    destination.mkdir(parents=True, exist_ok=True)
    exp(['copy', 'out', str(directory), service, '/workspace/results/.', str(destination)], label)
    return destination


def main():
    print('[测试] 共享 VNC：跨 project X11、有头 Chrome、真实 noVNC 帧、键鼠输入、重连、双实验隔离及无 VNC 的 headless 组合。', flush=True)
    print('[生命周期] 常驻容器保留至 reset；本场景不调用付费模型、不迁移真实网站或 AutoTestSuite。', flush=True)
    setup()
    try:
        alpha, alpha_model = prepare('alpha')
        print('[场景] 主显示进程失败应令容器失败；由原实验 up 恢复，保留资源身份。', flush=True)
        with closing(docker.from_env(timeout=None)) as client:
            display = container(client, alpha_model, 'display', 'vnc')
            display.exec_run(['python3', '-c',
                'import os,signal,pathlib; '
                'pids=[int(p.name) for p in pathlib.Path("/proc").iterdir() if p.name.isdigit() '
                'and (p/"comm").read_text().strip()=="Xtigervnc"]; '
                'assert len(pids)==1; os.kill(pids[0],signal.SIGTERM)'])
            failure = display.wait()
            assert failure['StatusCode'] != 0
            (OUTPUT / 'display-failure.log').write_bytes(display.logs())
            save('display-failure.json', failure)
        exp(['up', str(alpha)], 'alpha-recover-display')
        alpha_info = inspect_scene(alpha, alpha_model)
        execute(alpha, 'display/vnc', ['sh', '-c',
            'test ! -x /usr/local/bin/google-chrome && test ! -d /opt/ground && '
            'dpkg-query -W tigervnc-standalone-server openbox websockify && cat /opt/noVNC/VERSION'], 'display-versions')
        with closing(docker.from_env(timeout=None)) as client:
            image = client.images.get('wcs/vnc:0.1.0')
            save('image.json', {'id': image.id, 'size': image.attrs['Size'], 'config': image.attrs['Config']})
            print(f'[镜像] VNC {image.attrs["Size"] / 1_000_000:.1f} MB（Docker inspect 未压缩大小）。', flush=True)
        beta, beta_model = prepare('beta')
        beta_info = inspect_scene(beta, beta_model)
        assert alpha_info['container'] != beta_info['container']
        assert alpha_info['network'] != beta_info['network']
        assert alpha_info['port'] != beta_info['port']
        assert alpha_info['display_image'] == beta_info['display_image']

        print('[场景] 两场实验同时使用同一镜像，页面颜色和标记不同；从 noVNC 操作各自的 Chrome。', flush=True)
        for directory, model, marker in ((alpha, alpha_model, 'alpha'), (beta, beta_model, 'beta')):
            for service in ('clients/ground', 'clients/peer'):
                exp(['copy', 'in', str(directory), service, str(SCENE / 'inputs/workspace') + '/.', '/workspace'],
                    f'{marker}-copy-{service.split("/")[-1]}')
            script(directory, 'clients/ground', 'start', marker)
            script(directory, 'clients/ground', 'interact', marker)
            with closing(docker.from_env(timeout=None)) as client:
                processes = container(client, model, 'clients', 'ground').top()
                assert 'chrome-linux64/chrome' in json.dumps(processes)
                display_processes = container(client, model, 'display', 'vnc').top()
                assert 'chrome-linux64/chrome' not in json.dumps(display_processes)
                save(f'{marker}-processes.json', {'client': processes, 'display': display_processes})
            project = next(p['name'] for p in model['projects'] if p['group'] == 'display')
            cli('wcs_resource_manager', ['compose', 'actual', project], f'{marker}-actual')

        print('[场景] 第二执行容器接入同一桌面；关闭浏览器后再启动窗口，查看者重连不改变显示资源。', flush=True)
        script(alpha, 'clients/peer', 'start', 'alpha-peer')
        script(alpha, 'clients/peer', 'interact', 'alpha-peer')
        export(alpha, 'clients/peer', 'alpha-peer-evidence')
        script(alpha, 'clients/peer', 'close', 'alpha-peer')
        script(alpha, 'clients/ground', 'close', 'alpha')
        assert inspect_scene(alpha, alpha_model) == alpha_info
        script(alpha, 'clients/ground', 'start', 'alpha-next')
        script(alpha, 'clients/ground', 'interact', 'alpha-next')
        assert inspect_scene(alpha, alpha_model) == alpha_info

        print('[场景] 未选择显示片段的 recipe 继续运行 headless Chrome，不产生 VNC 服务和 Web 端口。', flush=True)
        headless, headless_model = prepare('headless', 'headless.yaml')
        for project in headless_model['projects']:
            text = Path(project['file']).read_text()
            assert '6080' not in text and 'DISPLAY' not in text and 'wcs/vnc' not in text
        exp(['copy', 'in', str(headless), 'client/ground', str(SCENE / 'inputs/workspace') + '/.', '/workspace'], 'headless-copy')
        script(headless, 'client/ground', 'headless', 'headless')
        with closing(docker.from_env(timeout=None)) as client:
            c = container(client, headless_model, 'client', 'ground')
            assert not any(c.attrs['NetworkSettings']['Ports'].values())
        export(headless, 'client/ground', 'headless-evidence')
        alpha_evidence = export(alpha, 'clients/ground', 'alpha-ground-evidence')
        beta_evidence = export(beta, 'clients/ground', 'beta-ground-evidence')
        a = json.loads((alpha_evidence / 'alpha-interaction.json').read_text())
        b = json.loads((beta_evidence / 'beta-interaction.json').read_text())
        assert a['after']['sample'] != b['after']['sample']
        assert a['dom']['title'] == 'WCS alpha' and b['dom']['title'] == 'WCS beta'
        for directory in (alpha, beta, headless):
            state = exp(['status', str(directory)], f'{directory.name}-final-status')
            assert all(s['state'] == 'running' for p in state['projects'] for s in p['services'])
        save('verification.json', {'passed': True, 'alpha': alpha_info, 'beta': beta_info,
             'input': [a['dom'], b['dom']], 'isolation': True, 'headless': True,
             'lifecycle': 'running-until-reset'})
        print(f'\n[通过] 跨容器真实画面/输入、重连、双实验隔离和 headless 均已验证。\n'
              f'[人工查看] alpha: {alpha_info["url"]}\n[人工查看] beta: {beta_info["url"]}\n'
              f'[证据] {OUTPUT / "evidence"}\n[释放] uv run {SCENE / "reset.py"}', flush=True)
    finally:
        logs()


if __name__ == '__main__':
    main()
