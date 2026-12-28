import ipaddress
import json
from pathlib import Path
import socket

from fastapi.testclient import TestClient
from wcs_cli import Settings
from wcs_dashboard import resource_map
from wcs_dashboard.app import create_app
from wcs_resource_manager.observed import DockerInventory

SCENE = Path(__file__).resolve().parent


def fixture():
    load = lambda name: json.loads((SCENE/'inputs'/name).read_text())
    inventory = load('inventory.json')
    observed = DockerInventory(**load('observed.json'))
    listeners = load('listeners.json')
    return inventory, observed, listeners


def example():
    inventory, observed, listeners = fixture()
    return {**resource_map.project(inventory, observed, listeners, inventory['policy']),
        'sources': {'ledger': True, 'docker': True, 'host': True}, 'errors': [], 'warnings': [],
        'experiments': [
            {'directory':'/fixtures/hours/generate','title':'Hours','purpose':'generate','note':''},
            {'directory':'/fixtures/fugu/generate','title':'Fugu','purpose':'generate','note':''},
            {'directory':'/fixtures/hours/adapt','title':'Hours','purpose':'adapt','note':'distant'}]}


def test_projection_keeps_full_networks_and_compact_ranges():
    data = example()
    assert len(data['pools']) == 2 and len(data['reservations']) == 8
    # Nested endpoint reservations are separate evidence, never another address count.
    address = int(ipaddress.ip_address('172.25.0.2'))
    assert sum(s['start'] <= address <= s['end'] for s in data['reservations'] if s['kind']=='ip') == 2
    # Empty Docker networks still occupy their entire subnet. Untagged objects count too.
    network = next(s for s in data['occupied'] if s['label']=='foreign-network')
    assert network['end'] - network['start'] + 1 == 32 and network['owners'] == []
    assert not any(s['label'] in ('stopped-container', 'ipv6-network') for s in data['occupied'])
    assert len(json.dumps(data)) < 10000


def test_host_listeners_observes_real_test_sockets_without_docker():
    with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
        tcp.bind(('127.0.0.1', 0)); tcp.listen()
        udp.bind(('127.0.0.1', 0))
        visible = resource_map.host_listeners()
        assert any(s['start']==tcp.getsockname()[1] and s['protocol']=='tcp' for s in visible)
        assert any(s['start']==udp.getsockname()[1] and s['protocol']=='udp' for s in visible)


def test_missing_sources_remain_explicit_and_do_not_initialize_a_ledger(tmp_path, monkeypatch):
    inventory, observed, listeners = fixture()
    inventory['batches'] = []
    monkeypatch.setattr(resource_map, 'registered_workspaces', lambda settings: inventory)
    monkeypatch.setattr(resource_map, 'host_listeners', lambda: listeners)
    def unavailable():
        raise RuntimeError('Engine unavailable')
    monkeypatch.setattr(resource_map, 'collect_docker_inventory', unavailable)
    settings = Settings(tmp_path, {})
    data = resource_map.snapshot(settings)
    assert data['sources'] == {'ledger':True,'docker':False,'host':True}
    assert data['errors'] == [{'source':'docker','message':'Engine unavailable'}]
    assert not (tmp_path/'ledger.sqlite3').exists()


def test_pool_policy_without_any_rendered_experiment(tmp_path, monkeypatch):
    monkeypatch.setattr(resource_map, 'registered_workspaces', lambda settings: {
        'batches':[], 'borrowings':[], 'resources':[], 'policy':None})
    monkeypatch.setattr(resource_map, 'collect_docker_inventory', lambda: DockerInventory({}, (), (), ()))
    monkeypatch.setattr(resource_map, 'host_listeners', lambda: [])
    data = resource_map.snapshot(Settings(tmp_path, {
        'WCS_RESOURCE_STATE_DIR':'state', 'WCS_RESOURCE_IPV4_POOLS':'10.0.0.0/8',
        'WCS_RESOURCE_HOST_PORT_RANGES':'20000-20999', 'WCS_RESOURCE_DEFAULT_SUBNET_PREFIX':'27'}))
    assert data['pools'][0]['end']-data['pools'][0]['start']+1 == 2**24
    assert not (tmp_path/'state').exists()


def test_http_read_only_view(tmp_path, monkeypatch):
    monkeypatch.setattr(resource_map, 'snapshot', lambda settings: example())
    with TestClient(create_app(tmp_path)) as client:
        reply = client.get('/api/resources/allocations').json()
    assert reply['exit_code'] == 0 and reply['result']['data']['sources']['docker']


def test_actual_only_experiments_keep_highlights_without_returning_model_settings(tmp_path, monkeypatch):
    inventory, observed, listeners = fixture()
    inventory['batches'] = [{'directory':'/fixtures/managed','reservation_state':'reserved'}]
    observed.networks[0]['workspace'] = '/fixtures/actual-only'
    monkeypatch.setattr(resource_map, 'registered_workspaces', lambda settings: inventory)
    monkeypatch.setattr(resource_map, 'collect_docker_inventory', lambda: observed)
    monkeypatch.setattr(resource_map, 'host_listeners', lambda: listeners)
    monkeypatch.setattr(resource_map.catalog, 'presentation', lambda *args: {
        'title':'Hours', 'purpose':'generate', 'note':'', 'providers':{'private':'test-value'},
        'variables':{'private':'test-value'}})
    data = resource_map.snapshot(Settings(tmp_path, {}))
    owners = {item['directory'] for item in data['experiments']}
    assert '/fixtures/managed' in owners and '/fixtures/actual-only' in owners
    assert all('providers' not in item and 'variables' not in item for item in data['experiments'])
