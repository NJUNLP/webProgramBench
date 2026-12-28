"""Scene mechanics; every artifact and runtime record stays inside its scene."""

import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from urllib.request import Request, urlopen

import psutil
from wcs_dashboard.commands import human

REPO = Path(__file__).resolve().parents[2]


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def request(url, path, body=None, method=None):
    data = None if body is None else json.dumps(body).encode()
    with urlopen(Request(url + '/api/' + path, data=data, method=method,
        headers={'Content-Type': 'application/json'})) as response:
        return json.load(response)


def remember(process, path):
    path.write_text(json.dumps({'pid': process.pid, 'created': psutil.Process(process.pid).create_time()}))


def stop(path):
    if not path.exists():
        return
    record = json.loads(path.read_text())
    try:
        process = psutil.Process(record['pid'])
        if process.create_time() != record['created']:
            raise AssertionError('PID ownership changed')
        if process.status() != psutil.STATUS_ZOMBIE:
            process.send_signal(signal.SIGINT)
            while process.is_running() and process.status() != psutil.STATUS_ZOMBIE:
                time.sleep(0.05)
    except psutil.NoSuchProcess:
        pass
    path.unlink()


def dashboard_command(scene, work, argv, label, expected=0):
    """Run lifecycle commands once, retaining all three output representations."""
    out = Path(scene) / 'output'
    out.mkdir(parents=True, exist_ok=True)
    print('[命令] wcs-dashboard', *argv, flush=True)
    result = subprocess.run([sys.executable, '-m', 'wcs_dashboard', *argv,
        '-o', 'human', '-o', 'json='+str(out/(label+'.json')),
        '-o', 'event='+str(out/(label+'.events.jsonl'))],
        cwd=work, capture_output=True, text=True)
    (out/(label+'.human.log')).write_text(result.stdout + result.stderr)
    print(result.stdout + result.stderr, end='', flush=True)
    if expected is not None:
        assert result.returncode == expected, result.stdout + result.stderr
    payload = json.loads((out/(label+'.json')).read_text())
    events = [json.loads(line) for line in (out/(label+'.events.jsonl')).read_text().splitlines()]
    assert events[0]['type'] == 'wcs.command.started'
    assert events[-1]['data'] == {'exit_code': result.returncode, 'result': payload}
    if argv[0] == 'serve' and result.returncode == 0:
        assert any(event['data'].get('phase') == 'ready' for event in events[:-1])
        assert psutil.pid_exists(payload['data']['pid']), 'Detached server must survive CLI exit'
    return payload


def start(scene):
    scene = Path(scene)
    work = scene / 'output/work'
    work.mkdir(parents=True, exist_ok=True)
    assets = REPO / 'packages/wcs-dashboard/src/wcs_dashboard/static/browser/index.html'
    web = REPO / 'packages/wcs-dashboard/web'
    sources = [p for root in ('src', 'public') for p in (web/root).rglob('*') if p.is_file()]
    sources += [web/name for name in ('package-lock.json', 'angular.json')]
    if not assets.exists() or max(p.stat().st_mtime for p in sources) > assets.stat().st_mtime:
        if not (web / 'node_modules').exists():
            subprocess.run(['npm', 'ci'], cwd=web, check=True)
        with (scene / 'output/frontend-build.log').open('w') as log:
            subprocess.run(['npm', 'run', 'build'], cwd=web, stdout=log, stderr=subprocess.STDOUT, check=True)
    if not (work / '.env').exists():
        (work / '.env').write_text('WCS_RESOURCE_STATE_DIR=state\nPREFECT_API_URL=http://127.0.0.1:'+str(free_port())+'/api\n')
    result = dashboard_command(scene, work, ['serve', '--port', '0'], 'server')
    record = result['data']
    (work/'dashboard-process.json').write_text(json.dumps({'pid': record['pid'], 'created': record['created']}))
    url = record['url']
    print(f'[场景] {scene.name}: {url}; cwd={work}', flush=True)
    (work / 'dashboard-url.json').write_text(json.dumps(url))
    return work, url


def finish_server(scene):
    scene = Path(scene)
    stop_dashboard(scene)


def stop_dashboard(scene):
    scene = Path(scene)
    work = scene/'output/work'
    path = work/'dashboard-process.json'
    if not path.exists():
        # Recover an interrupted test after serve returned but before remember.
        path = work/'workspace/.dashboard/server.json'
    if not path.exists():
        return
    record = json.loads(path.read_text())
    try:
        process = psutil.Process(record['pid'])
        if process.create_time() != record['created']:
            raise AssertionError('PID ownership changed')
    except psutil.NoSuchProcess:
        process = None
    result = dashboard_command(scene, work, ['down'], 'down')
    assert not result['data']['running']
    if process is not None:
        process.wait()
    path.unlink(missing_ok=True)


def action(scene, url, package, argv, label, expected=0):
    print('[动作]',package,*argv,flush=True)
    operation=request(url,'actions',{'package':package,'argv':argv})
    events=[]
    with urlopen(url+operation['events_url']) as stream:
        for line in stream:
            if line.startswith(b'data:'):
                events.append(json.loads(line[5:]))
    reply=request(url,'operations/'+operation['id'])['reply']
    assert reply is not None
    assert reply['exit_code']==expected, reply
    assert events[-1]['data']['result']==reply['result'], events[-1]
    out=Path(scene)/'output'; (out/(label+'.json')).write_text(json.dumps(reply['result'],ensure_ascii=False,indent=2))
    (out/(label+'.events.jsonl')).write_text(''.join(json.dumps(e,ensure_ascii=False)+'\n' for e in events))
    rendered=human(package,reply['result']); print(rendered,flush=True)
    (out/(label+'.human.log')).write_text(rendered)
    return reply


def fixture(scene, work):
    """One resident service with a private subnet, named volume and workspace bind."""
    import docker
    import ipaddress
    connection=docker.from_env()
    networks=[ipaddress.ip_network(c['Subnet']) for n in connection.networks.list()
              for c in n.attrs.get('IPAM',{}).get('Config') or [] if c.get('Subnet')]
    pool=next(ipaddress.ip_network(f'10.{i}.0.0/16') for i in range(210,240)
              if not any(ipaddress.ip_network(f'10.{i}.0.0/16').overlaps(n) for n in networks if n.version==4))
    connection.images.get('busybox:1.36')
    connection.close()
    with (work/'.env').open('a') as env:
        env.write(f'WCS_RESOURCE_IPV4_POOLS={pool}\nWCS_RESOURCE_HOST_PORT_RANGES=40000-49999\nWCS_RESOURCE_DEFAULT_SUBNET_PREFIX=29\n')
    inputs=Path(scene)/'inputs'
    target=work/'experiments/fixture';target.mkdir(parents=True,exist_ok=True)
    import shutil
    for path in inputs.glob('*.yaml'):
        shutil.copyfile(path,target/path.name)
    from wcs_recipe.yaml_io import dump_yaml, load_yaml
    definition = target/'experiment.yaml'
    value = load_yaml(definition)
    metadata = value.setdefault('metadata', {})
    for key, text in {'website':'fixture', 'title':'示例网站',
                      'description':'常驻 BusyBox 测试环境', 'purpose':'generate'}.items():
        metadata.setdefault(key, text)
    definition.write_text(dump_yaml(value))
    workflows=work/'workflows';workflows.mkdir(exist_ok=True)
    if (inputs/'flows.py').exists():
        shutil.copyfile(inputs/'flows.py',workflows/'flows.py')
    return 'experiments/fixture/experiment.yaml'


def browser(scene):
    from playwright.sync_api import sync_playwright
    engine=sync_playwright().start()
    instance=engine.chromium.launch(args=['--no-sandbox','--disable-dev-shm-usage'])
    context=instance.new_context(viewport={'width':1440,'height':1000})
    context.tracing.start(screenshots=True,snapshots=True,sources=True)
    page=context.new_page()
    errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
    def close():
        context.tracing.stop(path=str(Path(scene)/'output/browser-trace.zip'))
        instance.close();engine.stop()
        assert not errors,errors
    return page,close


def reset(scene):
    import shutil
    scene=Path(scene);work=scene/'output/work'
    if work.exists():
        stop_dashboard(scene)
        if (work/'rendered.json').exists():
            for directory in json.loads((work/'rendered.json').read_text()):
                shared=Path(directory)/'workspace'
                if (shared/'hold.started').exists():
                    (shared/'hold.release').touch()
        stop(work/'worker-process.json')
        if (work/'rendered.json').exists():
            from wcs_cli import load_settings
            from wcs_exp.operations import destroy
            from wcs_resource_manager.ledger import ResourceError
            for directory in json.loads((work/'rendered.json').read_text()):
                try:
                    destroy(directory,load_settings(work))
                except ResourceError as exc:
                    if exc.code != 'reservation_not_found':
                        raise
        if (work/'prefect-owned.json').exists():
            from wcs_cli import load_settings
            from wcs_exp.prefect_server import stop as stop_server
            stop_server(load_settings(work))
    if (scene/'output').exists():
        shutil.rmtree(scene/'output')
    print('[复位]',scene.name,'仅清理本场景资源',flush=True)
