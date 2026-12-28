"""Use the delivered mitmproxy's own flow/connection types without network I/O."""
import importlib.util
from mitmproxy import connection, http

spec = importlib.util.spec_from_file_location('wcs_filter_probe', '/opt/wcs/filter.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
addon = module.WorkspaceUpstream({'url': 'http://test:fixture@127.0.0.1:7897',
    'bypass': ['.test', '10.1.0.2']})

def flow(url, address):
    result = http.HTTPFlow(connection.Client(peername=('127.0.0.1', 10000), sockname=('127.0.0.1', 8080)),
        connection.Server(address=(address, 443)))
    result.request = http.Request.make('GET', url)
    return result

remote = flow('https://example.com/probe', '93.184.215.14')
addon.request(remote)
assert remote.server_conn.via == ('http', ('127.0.0.1', 7897))
assert remote.request.url == 'https://example.com/probe'
assert 'Proxy-Authorization' not in remote.request.headers
direct = flow('https://website.test/probe', '10.1.0.2')
addon.request(direct)
assert direct.server_conn.via is None
remote.server_conn.state = connection.ConnectionState.OPEN
remote.request = http.Request.make('GET', 'https://website.test/probe')
addon.request(remote)
assert remote.server_conn.via is None and not remote.server_conn.connected
addon.http_connect_upstream(remote)
assert remote.request.headers['Proxy-Authorization'] == 'Basic dGVzdDpmaXh0dXJl'
print('Native HTTPS flow routing, connection reuse, local bypass and CONNECT-only authentication OK')
