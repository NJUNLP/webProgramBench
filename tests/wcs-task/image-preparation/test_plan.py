from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from docker.errors import ImageNotFound
import pytest

from workflows.tasks import prepare_images as entry


REPO = Path(__file__).resolve().parents[3]


def test_plan_uses_runtime_images_and_excludes_hivekit():
    plan = entry.image_plan(REPO, ['taskview', 'ckan', 'ckan'])
    assert plan['websites'] == ['ckan', 'taskview']
    assert set(plan['builds']['docker/websites/taskview/compose.build.yaml']) == {'target', 'api', 'migration'}
    assert set(plan['builds']['docker/websites/ckan/compose.build.yaml']) == {'target'}
    assert plan['builds'][entry.GROUND] == {'ground': 'wcs/ground:0.1.0'}
    assert plan['builds'][entry.JUDGE] == {'judge': 'wcs/judge:0.1.0'}
    pulled = {item['image'] for item in plan['pulls']}
    assert {'ckan/ckan-solr:2.11-solr9', 'postgres:16-alpine', 'redis:7-alpine'} <= pulled
    assert len(pulled) == len(plan['pulls'])
    assert all(not image.startswith('hivekit-') for image in pulled)


def test_pull_uses_local_image_or_checks_the_imported_image(tmp_path, monkeypatch):
    local = SimpleNamespace(id='sha256:fixture')
    engine = Mock()
    connection = Mock()
    connection.client.return_value = engine
    connection.run.return_value = SimpleNamespace(stdout='success\n', stderr='', returncode=0)
    monkeypatch.setattr(entry, 'get_run_logger', Mock())
    monkeypatch.setattr(entry, 'docker_connection', lambda: connection)
    image = 'registry.example/fixture:latest'
    log = tmp_path / 'pull' / 'docker.log'

    engine.images.get.side_effect = [local, ImageNotFound('missing'), local]
    assert entry.pull_image.fn(image, None, log) == {'state': 'present', 'image_id': local.id}
    connection.run.assert_not_called()
    assert entry.pull_image.fn(image, None, log) == {'state': 'pulled', 'image_id': local.id}
    assert connection.run.call_args.args == (['pull', '--', image],)
    assert log.read_text() == 'success\n'

    engine.images.get.side_effect = [ImageNotFound('missing'), ImageNotFound('still missing')]
    with pytest.raises(ImageNotFound, match='still missing'):
        entry.pull_image.fn(image, None, log)
