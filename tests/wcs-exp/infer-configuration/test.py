"""Native image startup, provider conversion, credential application and isolation."""

from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread

from support import SCENE, REPO, setup
from workspace_support import cli, describe
from wcs_resource_manager.workspace import Workspace


def contents(container, path):
    # Docker archive/cp does not expose these runtime tmpfs files. Read them in
    # the running container; keep credential bytes in memory only.
    result = container.exec_run(['cat', path])
    assert result.exit_code == 0, path
    return result.output


def exercise(work):
    describe(SCENE, '真实 CKAN 推理实验：不等 workflow 即可启动；模型文件转换、随机管理员密码、CA 替换与运行时生效、重复配置幂等、VNC/X11 和只读模板隔离。不调用 LLM。')
    defaults = REPO / 'experiments/infer/shared/defaults'
    before = {p.name: sha256(p.read_bytes()).hexdigest() for p in defaults.iterdir() if p.is_file()}
    directory, settings = setup(work)

    def command(arguments, label):
        return cli(SCENE, 'wcs_exp', arguments, label, cwd=work)['data']

    def workflow(entry, label, parameters=None):
        argv = ['workflow', 'run', entry, str(directory)]
        if parameters is not None:
            path = work / (label + '-parameters.json')
            path.write_text(json.dumps(parameters))
            argv.extend(['--params', str(path)])
        reply = command(argv, label)
        assert reply['state_type'] == 'COMPLETED', reply
        return reply

    command(['exec', str(directory), 'sandbox/agent', '--', 'hivekit-agent', 'doctor', '--database'], 'doctor-before')

    class Catalog(BaseHTTPRequestHandler):
        def do_GET(self):
            payload = (SCENE / 'inputs/catalog.json').read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Catalog)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    (directory / 'logs/catalog-url.txt').write_text(f'http://127.0.0.1:{server.server_port}/models')
    try:
        workflow(str(SCENE / 'inputs/flows.py') + ':model', 'model-first')
        with Workspace(directory, settings, readonly=True) as workspace:
            containers = {selector: workspace.client.containers.get(workspace.locate(selector, running=True)['id'])
                for selector in ('sandbox/agent', 'sandbox/proxy', 'sandbox/postgres', 'website/target', 'mail/mail', 'infra/coredns', 'display/vnc')}
            agent, proxy, postgres = (containers['sandbox/' + role] for role in ('agent', 'proxy', 'postgres'))
            seed = '/run/secrets/hivekit/model.json'
            profile = '/run/hivekit-agent-private/model-override.json'
            model = contents(agent, profile)
            assert json.loads(model) == {'baseUrl': 'https://gateway.example.invalid/v1',
                'apiKey': 'test-only-infer-key-sentinel', 'model': 'native-model',
                'api': 'response', 'hparams': {
                    'temperature': 0.5, 'reasoning_effort': 'max', 'thinking': {'type': 'enabled'}}}
            assert contents(agent, seed) == (defaults / 'model.json').read_bytes()
            original = {key: value.attrs['State']['StartedAt'] for key, value in containers.items()}
            workflow(str(SCENE / 'inputs/flows.py') + ':security_files', 'security-files-only')
            workflow(str(REPO / 'workflows/infer/security.py') + ':configure', 'security-first')
            assert agent.exec_run(['test', '!', '-e', profile]).exit_code == 0
            admin = contents(postgres, '/run/secrets/hivekit/administrator-password')
            assert admin.strip() != (defaults / 'administrator-password').read_bytes().strip() and len(admin) == 96
            cert = contents(proxy, '/run/secrets/hivekit-proxy/ca-cert')
            assert cert != (defaults / 'proxy-ca.crt').read_bytes()
            assert cert == contents(agent, '/usr/local/share/ca-certificates/hivekit-proxy.crt')
            assert cert == contents(proxy, '/run/hivekit/proxy/ca-cert.pem')
            assert contents(agent, '/run/secrets/hivekit/database-password') == b'example-test-application-password'
            assert contents(agent, '/run/hivekit/database/password') == b'example-test-application-password'
            assert all(m['RW'] is False for value in containers.values() for m in value.attrs.get('Mounts', []) if m['Type'] == 'bind')
            for key in ('website/target', 'mail/mail', 'infra/coredns', 'display/vnc'):
                containers[key].reload()
                assert containers[key].attrs['State']['StartedAt'] == original[key]
            stable = {}
            for key in ('sandbox/proxy', 'sandbox/agent'):
                containers[key].reload()
                stable[key] = containers[key].attrs['State']['StartedAt']
                assert stable[key] != original[key]
            workflow(str(REPO / 'workflows/infer/security.py') + ':configure', 'security-repeat')
            workflow(str(SCENE / 'inputs/flows.py') + ':model', 'model-repeat')
            assert contents(postgres, '/run/secrets/hivekit/administrator-password') == admin
            assert contents(proxy, '/run/secrets/hivekit-proxy/ca-cert') == cert
            assert contents(agent, profile) == model
            for key, started in stable.items():
                containers[key].reload()
                assert containers[key].attrs['State']['StartedAt'] == started
            assert b'github.com/ckan/ckan' not in contents(proxy,'/run/hivekit/proxy/policies/blacklist.txt')
            workflow(str(REPO/'workflows/infer/policy.py')+':configure','policy-first')
            assert b'github.com/ckan/ckan' in contents(proxy,'/run/hivekit/proxy/policies/blacklist.txt')
            policy_stable={}
            for key,value in containers.items():
                value.reload()
                policy_stable[key]=value.attrs['State']['StartedAt']
                assert (policy_stable[key]!=stable[key]) if key in stable else (policy_stable[key]==original[key])
            workflow(str(REPO/'workflows/infer/policy.py')+':configure','policy-repeat')
            for key,started in policy_stable.items():
                containers[key].reload()
                assert containers[key].attrs['State']['StartedAt']==started
            assert agent.exec_run(['test', '!', '-e', profile]).exit_code == 0
            workflow(str(SCENE / 'inputs/flows.py') + ':model', 'model-after-policy')
            assert contents(agent, profile) == model
            assert contents(agent, seed) == (defaults / 'model.json').read_bytes()
            from check_proxy import exercise_proxy
            exercise_proxy(work, directory, containers, command, workflow)
        command(['exec', str(directory), 'sandbox/agent', '--', 'python3', '-c',
            "import urllib.request,urllib.error;\ntry: urllib.request.urlopen('https://github.com/ckan/ckan')\nexcept urllib.error.HTTPError as e: assert e.code==403; print('CKAN source blocked: 403')\nelse: raise AssertionError('policy not applied')"], 'policy-blocked')
        command(['exec', str(directory), 'sandbox/agent', '--', 'hivekit-agent', 'doctor', '--database'], 'doctor-after')
        command(['exec', str(directory), 'sandbox/postgres', '--', 'sh', '-ec',
            'PGPASSWORD=$(cat /run/secrets/hivekit/administrator-password) psql -X -h 127.0.0.1 -U postgres -d agent -Atc "SELECT current_user"'], 'administrator-authentication')
        # Verify X11's real setup handshake using stdlib only; no browser in the delivered image.
        command(['exec', str(directory), 'sandbox/agent', '--', 'python3', '-c',
            "import socket,struct; s=socket.create_connection(('vnc',6000)); s.sendall(struct.pack('<BBHHHHH',108,0,11,0,0,0,0)); assert s.recv(8)[0]==1; print('X11 connection accepted'); s.close()"], 'x11')
        command(['exec', str(directory), 'sandbox/agent', '--', 'python3', '-c',
            "import urllib.request; r=urllib.request.urlopen('http://website.test/user/login'); assert r.status==200; print('Target HTTP through sandbox proxy: 200')"], 'http')
        workflow(str(SCENE / 'inputs/flows.py') + ':collect_fixture', 'collect-and-release')
        released = command(['status', str(directory)], 'released-status')
        assert released['reservation_state'] == 'released' and not released['drift']
        assert (directory / 'artifacts/inference/trajectory/fixture.txt').read_text() == 'trajectory-fixture'
        saved = json.loads((directory / 'artifacts/inference/result.json').read_text())
        assert saved['state'] == 'completed' and saved['release']['reservation_state'] == 'released'
        assert Path(saved['commit']['record']).is_file()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert {p.name: sha256(p.read_bytes()).hexdigest() for p in defaults.iterdir() if p.is_file()} == before
    for path in (directory / 'logs').rglob('*'):
        if path.is_file():
            assert b'test-only-infer-key-sentinel' not in path.read_bytes(), path
    print('[通过] 模型文件与凭据更新生效；原生镜像未改动；target/Mailu/CoreDNS/VNC 没有重启；固定模板未修改。', flush=True)
    print('[通过] 真实收尾已提交镜像并导出 trajectory，随后销毁容器/网络/卷并释放借贷；状态无 drift。', flush=True)
    print('[清理] Prefect 测试服务和提交镜像保留至 uv run tests/wcs-exp/infer-configuration/reset.py；没有调用模型。', flush=True)


if __name__ == '__main__':
    exercise(SCENE / 'output/manual')
