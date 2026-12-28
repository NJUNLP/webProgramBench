import json
import os
from importlib import import_module
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import pytest
from wcs_cli import load_settings
from wcs_dashboard import queries
from wcs_exp.workflow_runtime import Runtime, runtime
from wcs_recipe.yaml_io import dump_yaml, load_yaml
from workflows.judge import inputs


def definition(path,purpose,website='hours'):
    path.mkdir(parents=True,exist_ok=True)
    (path/'experiment.yaml').write_text(dump_yaml({'projects':{'example':['compose.yaml']},
        'metadata':{'website':website,'purpose':purpose,'title':'Hours'},
        'providers':{'test':{'models':{'model':{}}}}}))


def test_released_inference_and_package_discovered_from_explicit_records(tmp_path,monkeypatch):
    judge,source,other,generated=[tmp_path/name for name in ('judge','source','other','generate')]
    for path,purpose,site in [(judge,'judge','hours'),(source,'infer','hours'),(other,'infer','fugu'),(generated,'generate','hours')]:
        definition(path,purpose,site)
    for path in (source,other):
        record=path/'artifacts/containers/sandbox/agent/commit.json';record.parent.mkdir(parents=True)
        record.write_text(json.dumps({'state':'committed','image_id':'sha256:example','created_at':'2026-11-02T00:00:00Z','mounts_excluded':[]}))
    record=generated/'published/version/publication.json';record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'identity':'abc123','golden_run':'/explicit/results-golden'}))
    monkeypatch.setattr(queries,'registered_workspaces',lambda _: {'batches':[{'directory':str(p),'reservation_state':'released'} for p in (source,other,generated)]})
    result=queries.evaluation_inputs(load_settings(tmp_path),judge)
    assert [row['value'] for row in result['infer']]==[str(source)]
    assert result['infer'][0]['image_id']=='sha256:example'
    assert result['testsuite'][0]['value']==str(record.parent)
    assert result['testsuite'][0]['golden_run']=='/explicit/results-golden'
    assert 'test/model' in result['infer'][0]['label']
    assert result['testsuite'][0]['published_at']
    assert 'abc123' not in result['testsuite'][0]['label']


def test_package_labels_use_publication_time_and_newest_first(tmp_path,monkeypatch):
    judge,generated=tmp_path/'judge',tmp_path/'generate'
    definition(judge,'judge');definition(generated,'generate')
    records=[]
    for identity,when in [('z-old','2026-11-01T03:00:00+00:00'),('a-new','2026-11-05T06:30:00+00:00'),('legacy',None)]:
        record=generated/'published'/identity/'publication.json';record.parent.mkdir(parents=True)
        origin={'identity':identity,'golden_run':'/explicit/golden'}
        if when:origin['published_at']=when
        record.write_text(json.dumps(origin));records.append((record,record.read_bytes()))
        # File copies and an arbitrary hash order must not override published_at.
        os.utime(record,(1,1))
    monkeypatch.setattr(queries,'registered_workspaces',lambda _: {'batches':[{'directory':str(generated)}]})
    rows=queries.evaluation_inputs(load_settings(tmp_path),judge)['testsuite']
    assert [row['identity'] for row in rows]==['a-new','z-old','legacy']
    assert rows[0]['published_at']=='2026-11-05T06:30:00+00:00'
    expected=datetime.fromisoformat(rows[0]['published_at']).astimezone().strftime('%Y-%m-%d %H:%M:%S %z')
    assert rows[0]['label']=='Hours · '+expected
    assert datetime.fromisoformat(rows[-1]['published_at']).timestamp()==1
    assert all(path.read_bytes()==before for path,before in records)


def test_artifact_observation_reads_only_files(tmp_path):
    path=tmp_path/'workspace/evaluations/run/result.json';path.parent.mkdir(parents=True)
    record={'state':'completed','rendered':'/peer/restore','score':{'task_score':{'score':0.2}}}
    path.write_text(json.dumps(record))
    assert queries.evaluation_artifacts(tmp_path)['evaluations']==[record]


def test_runner_publications_keep_group_versions_and_pin_both_targets(tmp_path, monkeypatch):
    from types import SimpleNamespace

    multi = import_module('workflows.tasks.multi-judge')
    recipe = tmp_path / 'experiments/testsuite/kolibri/generate.yaml'
    recipe.parent.mkdir(parents=True)
    recipe.write_text(dump_yaml({
        'projects': {'website': ['compose.yaml']},
        'metadata': {'website': 'kolibri', 'purpose': 'generate', 'title': 'Kolibri'},
        'models': ['website-default', 'global-model'],
    }))
    (tmp_path / 'experiments/models.yaml').write_text(dump_yaml({
        'providers': {'example': {'base_url_env': 'MODEL_URL', 'api_key_env': 'MODEL_KEY',
                                  'models': {'website-default': {'metadata_model': 'example/default'},
                                             'global-model': {'metadata_model': 'example/global'}}}},
    }))

    def publication(experiment, identity, time):
        return {'package': f'{experiment}/{identity}', 'identity': identity, 'published_at': time}

    old = publication('foreign-group-1', 'old', '2026-12-10T12:00:00+00:00')
    latest = publication('foreign-group-1', 'latest', '2026-12-12T12:00:00+00:00')
    another = publication('foreign-group-2', 'another', '2026-12-13T12:00:00+00:00')
    value = 'wcs/judge-bundle/kolibri/20261222-173000:latest'
    labels = {inputs.BUNDLE_LABEL: json.dumps([old, latest, another])}
    image_id = 'sha256:runner'
    engine = SimpleNamespace(
        api=SimpleNamespace(
            images=lambda **_: [{'Id': image_id, 'RepoTags': [value, 'unrelated:latest'], 'Labels': labels}],
            inspect_image=lambda _: {'Id': image_id, 'Config': {'Labels': labels}},
        ), close=lambda: None,
    )
    monkeypatch.setattr(inputs, 'docker_connection', lambda: SimpleNamespace(client=lambda: engine))
    settings = load_settings(tmp_path)
    choices = inputs.runner_choices(settings)
    assert [(item['value'], item['website'], item['default_model']) for item in choices] == [
        (value, 'kolibri', 'global-model'),
    ]
    bundle, rows = inputs.runner_bundle(settings, value, image_id)
    assert bundle['image_id'] == image_id
    with pytest.raises(ValueError, match='image changed'):
        inputs.runner_bundle(settings, value, 'sha256:old')
    choices = inputs.publication_choices(rows)
    assert [group['experiment'] for group in choices] == ['foreign-group-1', 'foreign-group-2']
    assert [row['identity'] for row in choices[0]['versions']] == ['latest', 'old']
    with pytest.raises(ValueError, match='not in the runner image'):
        inputs.pinned_groups(rows, [{'package': 'unlisted/other', 'identity': 'other'}])
    with pytest.raises(ValueError, match='one package per experiment'):
        inputs.pinned_groups(rows, [old, latest])
    with pytest.raises(ValueError, match='not in the runner image'):
        inputs.pinned_groups(rows, [{**old, 'identity': 'another-version'}])

    run_id = str(uuid4())
    destination = tmp_path / 'judge'
    token = runtime.set(Runtime(str(destination), run_id, settings))
    monkeypatch.setattr(multi, 'current_settings', lambda: settings)
    monkeypatch.setattr(inputs, 'image_choices', lambda _: [
        {'value': 'infer-first', 'website': 'kolibri', 'image_id': 'sha256:test'},
    ])
    try:
        parameters = {'directory': str(destination), 'runner_image': value, 'runner_image_id': image_id,
                      'publications': [old, another]}
        multi.run.validate_parameters({**parameters, 'image': 'infer-first'})
        multi.reference.validate_parameters(parameters)
        golden = multi.select_task.fn(destination / 'golden', value, image_id, [old, another])
        infer = multi.select_task.fn(destination / 'infer', value, image_id, [old, another], 'infer-first',
                                     'global-model')
        for plan, expected_models in ((infer, ['global-model']), (golden, ['website-default', 'global-model'])):
            root = Path(plan['file']).parent
            experiment = load_yaml(root / 'experiment.yaml')
            assert experiment['models'] == expected_models
            selected = Path(experiment['projects']['runner'][-1])
            assert load_yaml(selected)['services']['runner']['image'] == image_id
            assert plan['runner']['image_id'] == image_id
        assert 'website' in load_yaml(Path(golden['file']).with_name('experiment.yaml'))['projects']
        assert 'website' not in load_yaml(Path(infer['file']).with_name('experiment.yaml'))['projects']
    finally:
        runtime.reset(token)
    assert [row['identity'] for row in golden['groups']] == ['old', 'another']
    assert infer['groups'] == golden['groups']
    assert infer['target'] == 'infer' and golden['target'] == 'golden'
