from pathlib import Path
from types import SimpleNamespace

from wcs_cli import Settings
from wcs_cli.events import event_scope
from wcs_dashboard import catalog
from wcs_exp.results import document
from wcs_recipe.yaml_io import dump_yaml, load_yaml


def fixture(root):
    folder = root / 'experiments'
    folder.mkdir()
    (folder / 'recipe.yaml').write_text('projects: {main: [fragment.yaml]}\ncustom: {keep: true}\nmetadata: {website: example, purpose: generate, title: 示例网站, description: 测试}\n')
    (folder / 'fragment.yaml').write_text('services: {worker: {image: busybox:1.36}}\n')


def test_recipe_discovery_uses_shared_format_parser_without_docker(tmp_path, monkeypatch):
    from wcs_recipe import assembly
    fixture(tmp_path)
    folder = tmp_path / 'experiments/nested'
    folder.mkdir()
    (folder / 'infer.yml').write_text('projects: {sandbox: [not-installed.compose.yaml]}\nmetadata: {website: example, purpose: infer, harness: mini-swe-agent}\n')
    for name, value in {
        'compose.yaml': 'services: {worker: {image: busybox:1.36}}',
        'notes.yml': '- informational\n- document',
        'broken.yaml': 'projects: [',
        'wrong.yaml': 'projects: {main: fragment.yaml}',
        'empty.yaml': 'projects: {}',
        'variables.yaml': 'projects: {main: [fragment.yaml]}\nvariables: []',
    }.items():
        (folder / name).write_text(value)
    monkeypatch.setattr(assembly, 'compose_config', lambda *a, **k: (_ for _ in ()).throw(AssertionError('must not invoke Docker')))
    found = catalog.recipes(tmp_path)
    assert {item['recipe'] for item in found} == {'recipe.yaml', 'nested/infer.yml'}
    assert {(item['website'], item['purpose']) for item in found} == {('example', 'generate'), ('example', 'infer')}
    assert next(item for item in found if item['purpose'] == 'infer')['projects'] == ['sandbox']
    (folder / 'minimal.YAML').write_text('projects: {arbitrary: [anything.yaml]}')
    assert 'nested/minimal.YAML' in {item['recipe'] for item in catalog.recipes(tmp_path)}
    (folder / 'infer.yml').write_text('services: {}')
    assert 'nested/infer.yml' not in {item['recipe'] for item in catalog.recipes(tmp_path)}
    (folder / 'minimal.YAML').unlink()
    assert [item['recipe'] for item in catalog.recipes(tmp_path)] == ['recipe.yaml']


def test_builtin_ground_and_infer_recipes_are_discovered_without_registry():
    repo = Path(__file__).resolve().parents[3]
    found = {item['recipe']: item for item in catalog.recipes(repo)}
    for manifest in (repo / 'images/website').glob('*.json'):
        site = manifest.stem
        assert found[f'testsuite/{site}/generate.yaml']['purpose'] == 'generate'
        infer = found[f'infer/{site}/infer.yaml']
        assert infer['purpose'] == 'infer'
        assert 'sandbox' in infer['projects']
    assert not (repo / 'experiments/catalog.yaml').exists()



def test_task_forms_discover_native_flows_and_do_not_execute_bodies(tmp_path):
    folder=tmp_path/'workflows';folder.mkdir()
    marker=tmp_path/'unwanted'
    (folder/'safe.py').write_text(f"from prefect import flow\nfrom pathlib import Path\nfrom typing import Annotated\nfrom wcs_exp.workflow_metadata import display, parameter\n@display(top_level=True, title='分析')\n@flow\ndef run(directory: str, workers: Annotated[int, parameter(label='并行数')] = 7, enabled: bool = False): Path({str(marker)!r}).touch()\n")
    (folder/'helper.py').write_text('def helper(): pass\n')
    task,=catalog.tasks(tmp_path)
    fields={f['key']:f for f in task['fields']}
    assert task['key']=='safe.py:run' and task['title']=='分析'
    assert 'directory' not in fields
    assert fields['workers']['default']==7 and fields['workers']['type']=='integer' and fields['workers']['label']=='并行数'
    assert fields['enabled']['default'] is False and fields['enabled']['type']=='boolean'
    assert not marker.exists()


def test_only_marked_roots_discovered_and_children_keep_native_metadata(tmp_path):
    folder = tmp_path/'workflows'; folder.mkdir()
    (folder/'flows.py').write_text('''from prefect import flow, task
from typing import Annotated
from wcs_exp.workflow_metadata import display, parameter

@display(title="Fetch source")
@task(name="fetch")
def fetch(): raise AssertionError("discovery must not run tasks")

@display(title="Analyze", children=(fetch,))
@flow
def analyze(directory: str, workers: Annotated[int, parameter(label="Workers")] = 4):
    raise AssertionError("discovery must not run subflows")

@display(top_level=True, title="Pipeline", children=(analyze,))
@flow
def pipeline(directory: str): raise AssertionError("discovery must not run roots")

@flow
def internal(directory: str): pass
''')
    root, = catalog.tasks(tmp_path)
    assert root['key'] == 'flows.py:pipeline' and root['top_level']
    child, = root['children']
    assert child['key'] == 'flows.py:analyze' and not child['top_level']
    leaf, = child['children']
    assert leaf['kind'] == 'task' and leaf['task_key'] and leaf['title'] == 'Fetch source'
    assert 'entrypoint' not in leaf
    assert child['fields'][0]['label'] == 'Workers' and child['fields'][0]['default'] == 4
    assert list(catalog.walk([root])) == [root, child, leaf]


def test_display_identity_uses_metadata_not_directory_name(tmp_path):
    fixture(tmp_path)
    directory=tmp_path/'infer_other-model_random';directory.mkdir()
    (directory/'experiment.yaml').write_text('metadata: {website: example, purpose: adapt, note: 人工检查}\n')
    data=catalog.presentation(tmp_path,directory)
    assert data['title']=='示例网站' and data['purpose']=='adapt'
    assert data['purpose']=='adapt' and data['note']=='人工检查'


def test_inferred_recipe_prefers_current_definition_but_preserves_explicit_history(tmp_path):
    fixture(tmp_path)
    history = tmp_path / 'experiments/definitions'
    history.mkdir()
    (history / 'old.yaml').write_text(
        'projects: {main: [../fragment.yaml]}\nmodels: [old]\n'
        'metadata: {website: example, purpose: generate}\n'
    )
    directory = tmp_path / 'workspace/analysis'
    directory.mkdir(parents=True)
    snapshot = directory / 'experiment.yaml'
    definition = {
        'metadata': {'website': 'example', 'purpose': 'generate'},
        'models': ['current'],
    }
    snapshot.write_text(dump_yaml(definition))

    data = catalog.presentation(tmp_path, directory, include_models=False)
    assert data['recipe'] == 'recipe.yaml'
    assert data['model_refs'] == ['current']

    definition['metadata']['recipe'] = 'definitions/old.yaml'
    snapshot.write_text(dump_yaml(definition))
    assert catalog.presentation(tmp_path, directory, include_models=False)['recipe'] == 'definitions/old.yaml'


def test_creation_delegates_once_and_forwards_nested_events_without_recursion(tmp_path,monkeypatch):
    fixture(tmp_path);calls=[]
    settings=Settings(tmp_path,{})
    def prepare(package,argv,cwd,*,settings):
        calls.append((package,argv,settings))
        def run(observer):
            with event_scope('urn:test:'+argv[0],observer) as publisher:
                publisher.emit('wcs.command.started',{})
                result=document(argv[0],'ok',{})
                publisher.emit('wcs.command.finished',{'exit_code':0,'result':result})
            return {'exit_code':0,'result':result}
        return SimpleNamespace(run=run)
    monkeypatch.setattr(catalog,'prepare',prepare)
    action=catalog.Creation({'recipe':'recipe.yaml','purpose':'generate','note':'','start':False},settings)
    events=[];reply=action.run(events.append)
    assert reply['exit_code']==0 and len(calls)==3
    assert all(call[2] is settings for call in calls)
    assert [c[1][0] for c in calls]==['inspect','assemble','compose']
    assert events[-1]['data']['result']==reply['result']
    assert len([e for e in events if e['type']=='wcs.command.finished'])==4
    source=load_yaml(action.definition)
    assert source['metadata']['website']=='example' and source['custom']=={'keep':True}
    assert (action.definition.parent/source['projects']['main'][0]).resolve()==tmp_path/'experiments/fragment.yaml'


def test_explicit_retry_reuses_preparation_after_render_failure(tmp_path,monkeypatch):
    fixture(tmp_path)
    action=catalog.Creation({'recipe':'recipe.yaml','purpose':'generate','note':'','start':False},Settings(tmp_path,{}))
    calls=[];failed=False
    def prepare(package,argv,cwd,*,settings):
        def run(observer):
            nonlocal failed
            calls.append(argv[0])
            if argv[0]=='assemble':
                action.assembled.mkdir(parents=True)
                (action.assembled/'experiment.yaml').write_bytes(action.definition.read_bytes())
            code=0
            if argv[0]=='compose' and not failed:
                code=1;failed=True
            return {'exit_code':code,'result':document(argv[0],'error' if code else 'ok',{},
                errors=[{'code':'no_resources','message':'Test allocation failure'}] if code else [])}
        return SimpleNamespace(run=run)
    monkeypatch.setattr(catalog,'prepare',prepare)
    assert action.run()['exit_code']==1
    assert calls==['inspect','assemble','compose']
    result=action.run()
    assert result['exit_code']==0
    assert calls==['inspect','assemble','compose','inspect','compose']
    assert result['result']['data']['stages'][1]['reused'] is True


def test_infer_creation_keeps_its_recipe_folder_and_business_metadata(tmp_path, monkeypatch):
    fixture(tmp_path)
    folder = tmp_path / 'experiments/infer/example'
    folder.mkdir(parents=True)
    source = folder / 'infer.yml'
    source.write_text('projects: {sandbox: [../../fragment.yaml]}\ndatabase_password: public-test-value\n'
        'metadata: {website: example, title: Example, purpose: infer, harness: mini-swe-agent}\n')
    (tmp_path/'experiments/models.yaml').write_text(dump_yaml({'providers': {
        'example': {'base_url_env': 'EXAMPLE_URL', 'api_key_env': 'EXAMPLE_KEY', 'models': {'demo-model': {}}}}}))
    monkeypatch.setattr(catalog, 'prepare', lambda *a, **k: SimpleNamespace(run=lambda observer:
        {'exit_code': 0, 'result': document('stub', 'ok', {})}))
    action = catalog.Creation({'recipe': 'infer/example/infer.yml', 'purpose': 'infer', 'start': False,
        'models': ['demo-model']}, Settings(tmp_path, {}))
    assert action.run()['exit_code'] == 0
    assert action.definition.parent == folder / 'definitions'
    assert action.directory.parent == tmp_path / 'workspace/example'
    assert action.directory.name.startswith('infer_demo-model_mini-swe-agent_')
    created = load_yaml(action.definition)
    assert created['database_password'] == 'public-test-value'
    assert created['models'] == ['demo-model'] and 'providers' not in created
    assert created['metadata']['harness'] == 'mini-swe-agent'
    assert created['metadata']['recipe'] == 'infer/example/infer.yml'
    assert (action.definition.parent / created['projects']['sandbox'][0]).resolve() == tmp_path / 'experiments/fragment.yaml'


def test_create_http_adapter_accepts_infer_recipe(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from wcs_dashboard.app import create_app
    fixture(tmp_path)
    app = create_app(tmp_path)
    monkeypatch.setattr(app.state.operations, 'start', lambda action: {'recipe': action.site['recipe'], 'name': action.name})
    with TestClient(app) as client:
        response = client.post('/api/experiments/create', json={'recipe': 'recipe.yaml', 'purpose': 'infer', 'start': False})
        assert response.status_code == 202
        assert response.json()['recipe'] == 'recipe.yaml'


def test_copy_keeps_snapshot_overrides_and_inherits_missing_recipe_metadata(tmp_path, monkeypatch):
    fixture(tmp_path)
    previous = tmp_path / 'old-instance'
    previous.mkdir()
    (previous / 'experiment.yaml').write_text('projects: {old: [obsolete.yaml]}\ncustom: {keep: snapshot}\nmetadata: {harness: custom-harness}\n')
    monkeypatch.setattr(catalog, 'prepare', lambda *a, **k: SimpleNamespace(run=lambda observer:
        {'exit_code': 0, 'result': document('stub', 'ok', {})}))
    action = catalog.Creation({'recipe': 'recipe.yaml', 'purpose': 'adapt', 'note': 'copy',
        'from_directory': str(previous), 'start': False}, Settings(tmp_path, {}))
    assert action.run()['exit_code'] == 0
    value = load_yaml(action.definition)
    assert value['custom'] == {'keep': 'snapshot'}
    assert value['metadata']['website'] == 'example'
    assert value['metadata']['harness'] == 'custom-harness'
    assert value['metadata']['purpose'] == 'adapt'
    assert set(value['projects']) == {'main'}
