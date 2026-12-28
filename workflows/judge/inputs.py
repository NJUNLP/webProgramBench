"""Resolve runner bundles and local inference images to immutable image IDs."""

import json
from pathlib import Path
import sys

from docker.errors import ImageNotFound
from docker.utils import parse_repository_tag
from wcs_cli import load_settings
from wcs_recipe.assembly import RecipeError, load_experiment
from wcs_resource_manager.connection import docker_connection
from wcs_resource_manager.inventory import registered_workspaces
from wcs_exp.models import references, resolve

root = str(Path(__file__).resolve().parents[2])
if root not in sys.path:
    sys.path.insert(0, root)

from workflows.judge.environment import source_record
from workflows.judge.evaluation import FALLBACK_MODEL_INDEX, PREFERRED_MODEL


def website_definition(cwd, website):
    if not website or website in ('.', '..') or Path(website).name != website:
        raise ValueError('Select a website')
    for purpose, name in (('judge', 'judge.yaml'), ('testsuite', 'generate.yaml')):
        source = cwd / 'experiments' / purpose / website / name
        if source.is_file():
            return load_experiment(source)
    raise ValueError(f'No evaluation definition for {website}')


BUNDLE_LABEL = 'io.webclonesuite.judge-bundle.publications'


def runner_website(value):
    repository, tag = parse_repository_tag(value)
    parts = repository.split('/')
    if len(parts) == 4 and parts[:2] == ['wcs', 'judge-bundle'] and all(parts[2:]) and tag in (None, 'latest'):
        return parts[2]
    return None


def runner_choices(settings):
    cwd = settings.cwd
    engine = docker_connection().client()
    try:
        images = engine.api.images(filters={'reference': 'wcs/judge-bundle/*/*:latest'})
    finally:
        engine.close()
    choices = []
    for item in images:
        if BUNDLE_LABEL not in (item.get('Labels') or {}):
            continue
        for value in item.get('RepoTags') or ():
            website = runner_website(value)
            if not website:
                continue
            try:
                definition = website_definition(cwd, website)
            except ValueError:
                continue
            try:
                default = resolve(definition, settings).default(index=FALLBACK_MODEL_INDEX, preferred=PREFERRED_MODEL)
            except ValueError:
                default = None
            choices.append({'value': value, 'label': value.removeprefix('wcs/judge-bundle/').removesuffix(':latest'),
                            'image_id': item['Id'], 'website': website,
                            'default_model': default.split('/', 1)[-1] if default else None,
                            'reference': (cwd / 'experiments/testsuite' / website / 'generate.yaml').is_file()})
    return sorted(choices, key=lambda item: item['label'], reverse=True)


def runner_bundle(settings, value, image_id):
    website = runner_website(value)
    if not website:
        raise ValueError('Select an image under wcs/judge-bundle/<website>/<timestamp>')
    engine = docker_connection().client()
    try:
        try:
            image = engine.api.inspect_image(value)
        except ImageNotFound as error:
            raise ValueError(f'Judge runner image is unavailable: {value}') from error
    finally:
        engine.close()
    if image['Id'] != image_id:
        raise ValueError(f'The judge runner image changed: {value}')
    label = (image['Config'].get('Labels') or {}).get(BUNDLE_LABEL)
    if label is None:
        raise ValueError(f'Judge runner image has no publication index: {value}')
    return {'value': value, 'image_id': image_id, 'repository_digests': image.get('RepoDigests') or [],
            'website': website}, json.loads(label)


def publication_choices(rows):
    experiments = {}
    for row in rows:
        experiment, _ = row['package'].split('/')
        experiments.setdefault(experiment, []).append({'experiment': experiment, **row})
    return [{'experiment': name, 'versions': sorted(versions, key=lambda row: (row['published_at'], row['package']),
                                                      reverse=True)}
            for name, versions in sorted(experiments.items())]


def pinned_groups(rows, packages):
    if not packages:
        raise ValueError('Select at least one published package')
    indexed = {row['package']: row for group in publication_choices(rows) for row in group['versions']}
    groups = []
    experiments = set()
    for index, choice in enumerate(packages, 1):
        package = indexed.get(choice['package'])
        if package is None or choice['identity'] != package['identity']:
            raise ValueError(f"The selected publication is not in the runner image: {choice['package']}")
        if package['experiment'] in experiments:
            raise ValueError(f"Select one package per experiment: {package['experiment']}")
        experiments.add(package['experiment'])
        groups.append({'role': f'group-{index}', **package})
    return groups


def generation_choices(cwd):
    from wcs_task import Task

    settings = load_settings(cwd)
    choices = []
    for report in sorted((Path(cwd) / 'workspace/tasks').rglob('output/multi-generate.json')):
        try:
            source = Task.open(report.parent.parent)
            analysis = source.experiment('multi-analysis')
            definition = load_experiment(analysis / 'experiment.yaml')
            metadata = definition['metadata']
            judge = Path(cwd) / 'experiments/judge' / metadata['website'] / 'judge.yaml'
            definition = load_experiment(judge) if judge.is_file() else definition
            models = references(definition)
        except (ValueError, OSError, RecipeError, KeyError):
            continue
        try:
            default = resolve(definition, settings).default(index=FALLBACK_MODEL_INDEX, preferred=PREFERRED_MODEL)
        except ValueError:
            default = None
        choices.append({'value': str(source.directory), 'label': source.directory.name,
                        'website': metadata['website'], 'models': models,
                        'default_model': default.split('/', 1)[-1] if default else None})
    return choices


def _result_tag(value):
    repository, tag = parse_repository_tag(value)
    parts = repository.split('/')
    return len(parts) == 4 and parts[:2] == ['wcs', 'infer-result'] and bool(tag)


def image_choices(settings):
    engine = docker_connection().client()
    try:
        images = {tag: item['Id'] for item in engine.api.images(filters={'reference': 'wcs/infer-result/*/*:*'})
                  for tag in item.get('RepoTags') or () if _result_tag(tag)}
    finally:
        engine.close()
    if not images:
        return []
    choices = []
    for row in registered_workspaces(settings)['batches']:
        directory = Path(row['directory'])
        if not (directory / 'artifacts/containers/sandbox/agent/commit.json').is_file():
            continue
        try:
            commit = source_record(directory)
        except (ValueError, OSError):
            continue
        tag = commit['image']
        if images.get(tag) != commit['image_id']:
            continue
        try:
            definition = load_experiment(directory / 'experiment.yaml')
            metadata = definition['metadata']
        except (RecipeError, KeyError):
            continue
        if metadata.get('purpose') != 'infer':
            continue
        models = references(definition)
        choices.append({'value': tag, 'label': tag.removeprefix('wcs/infer-result/').removesuffix(':latest'),
                        'website': metadata['website'], 'directory': str(directory), 'image_id': commit['image_id'],
                        'model': models[0] if len(models) == 1 else None, 'harness': metadata.get('harness')})
    # Transported candidates have no local inference workspace. Keep the Docker
    # ID in the plan so that all groups run the exact same image.
    registered = {choice['value'] for choice in choices}
    for tag, image_id in images.items():
        if tag not in registered:
            choices.append({'value': tag, 'label': tag.removeprefix('wcs/infer-result/').removesuffix(':latest'),
                            'website': tag.split('/')[2], 'directory': '', 'image_id': image_id,
                            'model': None, 'harness': None})
    return sorted(choices, key=lambda item: item['label'])
