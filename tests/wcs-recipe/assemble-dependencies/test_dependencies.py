import json
from pathlib import Path
import shutil

import pytest

from wcs_recipe import RecipeError, assemble_experiment, export_assembly
from wcs_recipe.templates import reference_target

SCENE = Path(__file__).parent


def test_external_refs_and_paths_survive_without_provider(tmp_path, monkeypatch):
    source_dir = tmp_path / 'source'
    shutil.copytree(SCENE, source_dir, ignore=shutil.ignore_patterns('output', '__pycache__'))
    monkeypatch.setenv('DOCKER_HOST', 'unix:///nonexistent-dependencies-daemon.sock')
    monkeypatch.chdir(tmp_path)
    source = source_dir / 'experiment.yaml'
    assembly = assemble_experiment(source)
    environment = assembly.projects['sandbox']['services']['worker']['environment']
    assert environment['LOCAL'] == 'local-value'
    assert environment['EXTERNAL'].startswith('{{ ref:judge/infra#')
    assert environment['CHAIN'] == '{{ ref:sandbox#/services/worker/environment/EXTERNAL }}'
    assert len(assembly.automatic_resources) == 1
    assert assembly.dependencies == {'judge': str(tmp_path / 'provider')}
    destination = tmp_path / 'assembled'
    export_assembly(assembly, destination)
    assert (destination / 'experiment.yaml').read_bytes() == source.read_bytes()
    shutil.rmtree(source_dir)
    moved = tmp_path / 'other/assembled'
    moved.parent.mkdir()
    shutil.move(destination, moved)
    assert json.loads((moved / 'dependencies.json').read_text()) == assembly.dependencies


@pytest.mark.parametrize('target', ['missing/infra#/networks/hub/name', 'judge/infra#/bad~2escape', 'judge/infra/other#/networks/hub/name'])
def test_invalid_external_reference_is_local_diagnostic(tmp_path, target):
    (tmp_path / 'fragment.yaml').write_text('services:\n  app:\n    image: busybox:1.36\n    environment:\n      VALUE: "{{ ref:' + target + ' }}"\n')
    source = tmp_path / 'experiment.yaml'
    source.write_text('dependencies: {judge: ./not-present}\nprojects: {app: [fragment.yaml]}\n')
    with pytest.raises(RecipeError, match='undeclared|escape|invalid ref'):
        assemble_experiment(source)


def test_pointer_indices_and_escapes_share_existing_parser():
    assert reference_target('ref:judge/infra#/a~1b/0/~0', 'test') == ('judge/infra', ('a/b', '0', '~'))


def test_local_reference_cycle_is_still_an_error(tmp_path):
    (tmp_path / 'fragment.yaml').write_text('services:\n  app:\n    image: busybox:1.36\n    environment:\n      A: "{{ ref:app#/services/app/environment/B }}"\n      B: "{{ ref:app#/services/app/environment/A }}"\n')
    source = tmp_path / 'experiment.yaml'
    source.write_text('dependencies: {judge: ./provider}\nprojects: {app: [fragment.yaml]}\n')
    with pytest.raises(RecipeError, match='circular reference'):
        assemble_experiment(source)
