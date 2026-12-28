"""An imported candidate needs the local sandbox recipe but no inference workspace."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from wcs_recipe.yaml_io import load_yaml
from workflows.judge import environment, inputs


def test_restore_unregistered_image(tmp_path, monkeypatch):
    tag = 'wcs/infer-result/ckan/external:latest'
    image_id = 'sha256:' + '1' * 64
    connection = Mock()
    connection.client.return_value.api.images.return_value = [
        {'Id': image_id, 'RepoTags': [tag, 'wcs/judge-bundle/ckan/runner:latest', 'ghcr.io/vendor/tool:v1']},
    ]
    monkeypatch.setattr(inputs, 'docker_connection', lambda: connection)
    monkeypatch.setattr(inputs, 'registered_workspaces', lambda _: {'batches': []})
    choice, = inputs.image_choices(None)
    assert (choice['value'], choice['website'], choice['image_id']) == (tag, 'ckan', image_id)
    judge = tmp_path / 'judge'
    judge.mkdir()
    (judge / 'experiment.yaml').write_text('metadata: {website: ckan}\n')
    monkeypatch.setattr(environment, 'runtime', SimpleNamespace(get=lambda: SimpleNamespace(root_flow_run_id='run')))
    monkeypatch.setattr(environment, 'current_settings', lambda: None)
    monkeypatch.setattr(environment, 'render_compose', Mock())
    result = environment.restore_task.fn(judge, choice['directory'], judge / 'workspace/evaluations/run', image_id)
    assert result['infer_directory'] is None and result['commit_record'] is None
    assert result['source_model'] is None
    recipe = load_yaml(Path(result['definition']))
    assert recipe['variables']['restored_image'] == image_id
    assert recipe['dependencies']['judge'] == str(judge)
    assert recipe['database_password'] == load_yaml(environment.REPO/'experiments/infer/ckan/infer.yaml')['database_password']
    overlay = load_yaml(Path(recipe['projects']['sandbox'][-1]))['services']
    assert Path(overlay['proxy']['volumes'][0]['source']) == environment.REPO/'docker/websites/ckan/scripts/url-blacklist.txt'
    assert all(m['read_only'] and Path(m['source']).is_relative_to(environment.REPO)
               for m in overlay['agent']['volumes'])
    assert not any(m['target'] == '/logs' for m in overlay['agent']['volumes'])
    assert (Path(result['assembled']) / 'experiment.yaml').exists()
