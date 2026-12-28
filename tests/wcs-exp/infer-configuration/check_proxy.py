"""A host-local upstream proves routing without contacting any external origin."""
from http.client import parse_headers
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread


def exercise_proxy(work, directory, containers, command, workflow):
    calls = []

    class Proxy(BaseHTTPRequestHandler):
        def do_CONNECT(self):
            calls.append(self.path)
            assert self.headers['Proxy-Authorization'] == 'Basic dGVzdDpmaXh0dXJl'
            self.send_response(200)
            self.end_headers()
            request = self.rfile.readline()
            headers = parse_headers(self.rfile)
            expected_host = '198.51.100.42' if self.path.endswith(':80') else self.path
            assert request.startswith(b'GET /probe ') and headers['Host'] == expected_host
            assert 'Proxy-Authorization' not in headers
            body = b'workspace-upstream-fixture'
            self.connection.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: ' + str(len(body)).encode() +
                b'\r\nConnection: close\r\n\r\n' + body)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(('0.0.0.0', 0), Proxy)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    gateway = next(v['Gateway'] for v in containers['sandbox/proxy'].attrs['NetworkSettings']['Networks'].values() if v['Gateway'])
    env = Path(work) / '.env'
    before = env.read_text()
    entry = str(Path(__file__).resolve().parents[3] / 'workflows/infer/security.py') + ':configure'
    def starts():
        for container in containers.values():
            container.reload()
        return {name: container.attrs['State']['StartedAt'] for name, container in containers.items()}
    try:
        command(['copy', 'in', str(directory), 'sandbox/proxy',
            str(Path(__file__).with_name('inputs') / 'proxy_probe.py'), '/tmp/wcs-proxy-probe.py'], 'proxy-probe-copy')
        command(['exec', str(directory), 'sandbox/proxy', '--', 'python3', '/tmp/wcs-proxy-probe.py'], 'proxy-native-api')
        env.write_text(before + f'\nWCS_PROXY_URL=http://test:fixture@{gateway}:{server.server_port}\n')
        workflow(entry, 'proxy-enable')
        stable = starts()
        ports = (80, 8080, 8081)
        for port in ports:
            destination = '198.51.100.42' if port == 80 else f'198.51.100.42:{port}'
            probe = (
                'import urllib.request; '
                f"response = urllib.request.urlopen('http://{destination}/probe', timeout=5); "
                "assert response.read() == b'workspace-upstream-fixture'; "
                f"print('External HTTP on port {port} traversed configured upstream')"
            )
            command(['exec', str(directory), 'sandbox/agent', '--', 'python3', '-c', probe],
                f'proxy-external-{port}')
        expected_calls = [f'198.51.100.42:{port}' for port in ports]
        assert calls == expected_calls
        command(['exec', str(directory), 'sandbox/agent', '--', 'python3', '-c',
            "import urllib.request; assert urllib.request.urlopen('http://website.test/user/login').status==200; print('Website stays direct')"], 'proxy-internal')
        command(['exec', str(directory), 'sandbox/agent', '--', 'python3', '-c',
            "import urllib.request,urllib.error;\ntry: urllib.request.urlopen('https://github.com/ckan/ckan')\nexcept urllib.error.HTTPError as e: assert e.code==403; print('Blacklist still enforced')\nelse: raise AssertionError('Source allowed')"], 'proxy-blacklist')
        assert calls == expected_calls, 'Internal and blocked requests must not reach upstream'
        workflow(entry, 'proxy-repeat')
        assert starts() == stable
        workflow(entry, 'proxy-disable', {'use_workspace_proxy': False})
        disabled = starts()
        for name in containers:
            assert (disabled[name] != stable[name]) == (name in ('sandbox/proxy', 'sandbox/agent'))
        result = containers['sandbox/proxy'].exec_run(['cat', '/run/hivekit/proxy/wcs-upstream.json'])
        assert result.exit_code == 0 and not json.loads(result.output)['url']
        workflow(entry, 'proxy-disabled-repeat', {'use_workspace_proxy': False})
        assert starts() == disabled
        (Path(work) / 'upstream-result.json').write_text(json.dumps({'connect': calls, 'idempotent': True, 'internal_direct': True}))
        print('[通过] 安全 workflow 启用/关闭上游；真实 CONNECT 与认证生效，原站直连、源码黑名单有效，重复配置不重启，其他项目不重启。', flush=True)
    finally:
        env.write_text(before)
        server.shutdown()
        server.server_close()
        thread.join()
