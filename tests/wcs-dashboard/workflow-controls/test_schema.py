from pathlib import Path
import shutil

from fastapi.testclient import TestClient
from wcs_dashboard.app import create_app
from wcs_dashboard.catalog import tasks, walk


def test_native_parameter_registration_reaches_the_dashboard(tmp_path):
    (tmp_path/'workflows').mkdir()
    shutil.copyfile(Path(__file__).parent/'inputs/flows.py', tmp_path/'workflows/flows.py')
    with TestClient(create_app(tmp_path)) as client:
        root, = client.get('/api/catalog').json()['tasks']
    fields = {item['key']: item for item in root['fields']}
    assert set(fields) == {'model', 'workers', 'temperature', 'action', 'service', 'pipeline', 'indices', 'schema_file', 'force'}
    assert fields['model']['label'] == '模型' and fields['model']['required']
    assert fields['workers']['label'] == '并行数' and fields['workers']['type'] == 'integer'
    assert fields['temperature']['default'] == 0.7
    assert fields['action']['enum'] == ['run', 'build'] and fields['action']['default'] == 'run'
    assert fields['service']['widget'] == 'service' and fields['service']['advanced']
    assert fields['indices']['type'] == 'array' and fields['indices']['item_type'] == 'integer'
    assert fields['schema_file']['widget'] == 'file'
    assert fields['force']['type'] == 'boolean' and fields['force']['default'] is False
    child, = root['children']
    assert child['kind'] == 'task' and 'fields' not in child


def test_all_builtin_workflow_entrypoints_have_labeled_parameters():
    repo = Path(__file__).resolve().parents[3]
    roots = tasks(repo, 'experiment')
    assert {root['name'] for root in roots} == {
        'testsuite-generate', 'infer-pipeline', 'judge-pipeline', 'testsuite-restore-checkpoint',
    }
    flows = [node for node in walk(roots) if node['kind'] == 'flow']
    for flow in flows:
        assert isinstance(flow['fields'], list), flow['entrypoint']
        for field in flow['fields']:
            assert field.get('label_key') or field.get('label'), (flow['entrypoint'], field['key'])
    topology = next(flow for flow in flows if flow['name'] == 'testsuite-topograph')
    fields = {item['key']: item for item in topology['fields'][0]['fields']}
    assert fields['model']['label_key'] == 'fields.model' and not fields['model']['required']
    assert fields['workers']['label_key'] == 'fields.workers'
