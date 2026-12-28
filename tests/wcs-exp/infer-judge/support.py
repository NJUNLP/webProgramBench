"""Scoped ordinary experiment setup; no modifications to delivered images."""
from pathlib import Path
import sys
from wcs_recipe.assembly import assemble_experiment
from wcs_recipe.yaml_io import dump_yaml, load_yaml

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
sys.path.insert(0, str(REPO / 'tests'))
from managed_docker_support import setup, remember, OWNER
from workspace_support import cli


def initialize(work):
    setup(SCENE, work)


def prepare(work, name, definition):
    if isinstance(definition, Path):
        recipe = load_yaml(definition)
        recipe['projects'] = {group: [str((definition.parent / path).resolve()) for path in paths]
            for group, paths in recipe['projects'].items()}
    else:
        recipe = definition
    source = work / 'inputs' / (name + '.yaml')
    source.write_text(dump_yaml(recipe))
    model = assemble_experiment(source)
    for group, compose in model.projects.items():
        labels = {section: {key: {'labels': {OWNER: str(SCENE)}} for key, value in compose.get(section, {}).items()
            if not value.get('external')} for section in ('services', 'networks', 'volumes')}
        label_file = work / 'inputs' / (name + '-' + group + '.compose.yaml')
        label_file.write_text(dump_yaml(labels))
        recipe['projects'][group].append(str(label_file))
    source.write_text(dump_yaml(recipe))
    assembled, directory = work / (name + '-assembled'), work / name
    cli(SCENE, 'wcs_recipe.cli', ['assemble', str(source), '-dest', str(assembled)], work.name + '-' + name + '-assemble', cwd=work)
    cli(SCENE, 'wcs_resource_manager', ['compose', 'render', str(assembled), '-dest', str(directory)], work.name + '-' + name + '-render', cwd=work)
    remember(work, directory)
    return directory


def command(work, arguments, label, expected=0):
    return cli(SCENE, 'wcs_exp', arguments, work.name + '-' + label, expected, cwd=work)['data']
