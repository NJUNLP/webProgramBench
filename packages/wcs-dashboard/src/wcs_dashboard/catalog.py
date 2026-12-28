"""Presentation metadata for repository presets, never a second workflow DSL."""

from copy import deepcopy
from datetime import datetime
from functools import lru_cache
import os
from pathlib import Path
import re
from types import SimpleNamespace

import jsonref

from prefect.flows import Flow
from prefect.exceptions import ScriptError
from prefect.utilities.importtools import load_script_as_module
from wcs_cli.events import emit
from wcs_cli.invocation import invoke
from wcs_exp.results import document
from wcs_exp.workflow_metadata import Display, reference
from wcs_exp.models import available, references, resolve
from wcs_cli import load_settings
from wcs_recipe.yaml_io import load_yaml, dump_yaml
from wcs_recipe.assembly import load_experiment, RecipeError

from .commands import prepare


@lru_cache(maxsize=256)
def _experiment(path, modified, size):
    try:
        return load_experiment(path)
    except RecipeError:
        return None


def recipes(cwd):
    """Discover recipe-format YAML; Compose checking stays in inspect/assemble."""
    root = Path(cwd) / 'experiments'
    result = []
    for path in sorted(root.rglob('*')):
        if not path.is_file() or path.suffix.lower() not in ('.yaml', '.yml'):
            continue
        stat = path.stat()
        definition = _experiment(str(path.resolve()), stat.st_mtime_ns, stat.st_size)
        if definition is None:
            continue
        metadata = definition.get('metadata')
        metadata = metadata if isinstance(metadata, dict) else {}
        relative = path.relative_to(root).as_posix()
        result.append({**deepcopy(metadata), 'recipe': relative,
                       'title': metadata.get('title') or metadata.get('website') or relative,
                       'projects': list(definition['projects']),
                       'models': references(definition),
                       'variables': deepcopy(definition.get('variables', {}))})
    return result


@lru_cache(maxsize=None)
def _flows(path, modified):
    # The workspace workflows directory is trusted Python, like CLI entrypoints.
    # Prefect's loader retains package imports; inspection never calls a flow.
    module = load_script_as_module(path)
    return {name: value for name, value in vars(module).items()
            if isinstance(value, Flow) and Path(value.fn.__code__.co_filename).resolve() == Path(path)}


def _key(value, root):
    source, _, name = value.rpartition(':')
    file = Path(source)
    source = file.relative_to(root).as_posix() if file.is_relative_to(root) else str(file)
    return source + ':' + name


def _node(definition, root):
    metadata = getattr(definition, 'wcs', Display())
    file = Path(definition.fn.__code__.co_filename).resolve()
    key = file.relative_to(root).as_posix() if file.is_relative_to(root) else str(file)
    result = {'key': key + ':' + definition.fn.__name__,
              'kind': 'flow' if isinstance(definition, Flow) else 'task',
              'name': definition.name, 'title': definition.name,
              'description': definition.description or '', **metadata.attributes(),
              'top_level': metadata.top_level,
              'after': [_key(reference(item), root) for item in metadata.after],
              'children': [_node(child, root) for child in metadata.children]}
    if metadata.loop_body is not None:
        result['loop_body'] = _key(reference(metadata.loop_body), root)
    if metadata.parallel:
        parallel = {_key(reference(item), root) for item in metadata.parallel}
        for child in result['children']:
            if child['key'] in parallel:
                child['parallel_branch'] = True
    if metadata.sequential:
        # Parent-local order must not mutate a reused child's own metadata.
        for previous, child in zip(result['children'], result['children'][1:]):
            child['after'] = list(dict.fromkeys([*child['after'], previous['key']]))
    if isinstance(definition, Flow):
        result['entrypoint'] = str(file) + ':' + definition.fn.__name__
        result['fields'] = _fields(definition, root)
    else:
        result['task_key'] = definition.task_key
    return result


def _fields(flow, root):
    # Resolve native Pydantic references through a JSON Reference implementation.
    schema = jsonref.replace_refs(flow.parameters.model_dump(), proxies=False, merge_props=True)
    return _properties(schema, root)


def _properties(schema, root):
    fields = []
    for key, shape in schema['properties'].items():
        if key == 'directory' or shape.get('internal'):
            continue
        field = {'key': key, 'label': shape.get('title', key), **shape,
                 'required': key in schema.get('required', [])}
        variants = field.get('anyOf', [])
        kind = field.get('type') or next((v.get('type') for v in variants if v.get('type') != 'null'), None)
        if kind is None and field.get('default') is not None:
            kind = {bool: 'boolean', int: 'integer', float: 'number'}.get(type(field['default']), 'string')
        field['type'] = kind or 'string'
        field['item_type'] = field.get('items', next((v.get('items', {}) for v in variants if v.get('type') == 'array'), {})).get('type')
        field['nullable'] = any(variant.get('type') == 'null' for variant in variants)
        if field['type'] == 'object' and field.get('properties'):
            field['fields'] = _properties(shape, root)
        if field.get('node'):
            field['node'] = _key(field['node'], root)
        fields.append(field)
    return fields


def tasks(cwd, context=None):
    """Discover explicit top-level flows; nested definitions stay under parents."""
    root = Path(cwd) / 'workflows'
    result = []
    for file in sorted(root.rglob('*.py')):
        if file.name == '__init__.py':
            continue
        try:
            definitions = _flows(str(file.resolve()), file.stat().st_mtime_ns)
        except ScriptError as exc:
            # Optional Task entrypoints must not prevent ordinary experiment
            # discovery in a base installation. Other import errors stay visible.
            if isinstance(exc.__cause__, ModuleNotFoundError) and exc.__cause__.name == 'wcs_task':
                continue
            raise
        for name, flow in definitions.items():
            metadata = getattr(flow, 'wcs', Display())
            if metadata.top_level and (context is None or metadata.context == context):
                result.append(_node(flow, root.resolve()))
    return result


def walk(nodes):
    for node in nodes:
        yield node
        yield from walk(node.get('children', []))


def definition(cwd, entrypoint):
    source, separator, name = entrypoint.rpartition(':')
    root = (Path(cwd) / 'workflows').resolve()
    path = Path(source).resolve()
    if not separator or path.suffix != '.py' or not path.is_relative_to(root) or not path.is_file():
        return {}
    flow = _flows(str(path), path.stat().st_mtime_ns).get(name)
    return _node(flow, root) if flow is not None else {}

def presentation(cwd, directory, choices=None, *, include_models=True):
    path = Path(directory) / 'experiment.yaml'
    definition = (load_yaml(path) or {}) if path.is_file() else {}
    metadata = definition.get('metadata') or {}
    choices = recipes(cwd) if choices is None else choices
    site = next((s for s in choices if s['recipe'] == metadata.get('recipe')), None)
    if site is None and metadata.get('website'):
        candidates = [s for s in choices if s.get('website') == metadata['website']]
        site = min(candidates, key=lambda s: (s.get('purpose') != metadata.get('purpose'),
                                             'definitions' in Path(s['recipe']).parts), default=None)
    if site is None and definition.get('projects'):
        # Exact fragment references identify legacy presets. Never parse
        # directory names into business metadata or guess an unregistered website.
        matches = [s for s in choices if (load_yaml(Path(cwd) / 'experiments' / s['recipe']) or {}).get('projects') == definition['projects']]
        if len(matches) == 1:
            site = matches[0]
    purpose = metadata.get('purpose')
    names = references(definition)
    result = {'title': metadata.get('title') or (site or {}).get('title') or metadata.get('website'),
            'title_key': metadata.get('title_key') or (site or {}).get('title_key'),
            'recipe': metadata.get('recipe') or (site or {}).get('recipe'),
            'website': metadata.get('website'),
            'purpose': purpose, 'note': metadata.get('note', ''),
            'model_refs': names, 'variables': definition.get('variables', {})}
    if include_models:
        options = {option['value']: option for option in available(load_settings(Path(cwd)))} if names else {}
        # A frozen selection can outlive its catalog entries. Keep the original
        # references, and avoid shifting positional defaults to another model.
        result['models'] = [options[name] for name in names] if all(name in options for name in names) else []
    return result


class Creation:
    """A server-owned user action delegates each stage to its existing command."""
    package = 'wcs-dashboard'
    source = 'urn:wcs:wcs-dashboard:experiment.create'

    def __init__(self, request, settings):
        self.request, self.settings = request, settings
        site = next(s for s in recipes(settings.cwd) if s['recipe'] == request['recipe'])
        source = (settings.cwd / 'experiments' / site['recipe']).resolve()
        suffix = re.sub(r'[^\w.-]+', '-', request.get('note', '').strip()).strip('-')
        self.name = request['purpose'] + ('_' + suffix if suffix else '')
        if request['purpose'] in ('infer', 'judge'):
            models = request.get('models') if request.get('models') is not None else site['models']
            model = next(iter(models), 'unconfigured')
            parts = [request['purpose'], model, site.get('harness') or 'unconfigured', suffix, datetime.now().astimezone().strftime('%Y%m%d-%H%M%S')]
            self.name = '_'.join(re.sub(r'[^\w.-]+', '-', str(part)) for part in parts if part)
        self.site = site
        self.recipe_path = source
        group = site.get('website') or Path(site['recipe']).with_suffix('').as_posix()
        self.directory = settings.cwd / 'workspace' / group / self.name
        self.assembled = self.directory.parent / 'assembled' / self.name
        definitions = source.parent if source.parent.name == 'definitions' else source.parent / 'definitions'
        self.definition = definitions / (self.name + '.yaml')
        self.args = SimpleNamespace(command_id='experiment.create', directory=None, destination=self.directory)

    def run(self, observer=None, started=None):
        def execute(_):
            # Existing render/export commands own collision handling; don't change
            # frozen instances or silently clear an earlier attempt.
            source = self.recipe_path
            value = deepcopy(load_yaml(source))
            previous = self.request.get('from_directory')
            if previous:
                snapshot = load_yaml((self.settings.cwd / previous) / 'experiment.yaml')
                if snapshot:
                    metadata = {**value.get('metadata', {}), **snapshot.get('metadata', {})}
                    value = {**value, **snapshot, 'projects': value['projects'], 'metadata': metadata}
            value['projects'] = {name: [os.path.relpath((source.parent / f).resolve(), self.definition.parent)
                                       for f in files] for name, files in value['projects'].items()}
            value['metadata'] = {**value.get('metadata', {}), 'purpose': self.request['purpose'],
                'note': self.request.get('note', ''), 'recipe': self.site['recipe']}
            value['models'] = references(value)
            value.pop('providers', None)
            for field in ('models', 'variables'):
                if self.request.get(field) is not None:
                    value[field] = self.request[field]
            resolve(value, self.settings)
            # Never overwrite a definition belonging to an already rendered instance.
            if self.directory.exists():
                return document('experiment.create', 'error', {'directory': str(self.directory),
                    'rendered': (self.directory / 'experiment.yaml').is_file()},
                    errors=[{'code': 'destination_exists', 'message': 'The experiment already exists.', 'message_key': 'errors.destinationExists'}]), 1
            self.definition.parent.mkdir(parents=True, exist_ok=True)
            self.definition.write_text(dump_yaml(value))
            stages = [('creation.check', 'wcs-recipe', ['inspect', str(self.definition)]),
                      ('creation.assemble', 'wcs-recipe', ['assemble', str(self.definition), '-dest', str(self.assembled)]),
                      ('creation.render', 'wcs-resource-manager', ['compose', 'render', str(self.assembled), '-dest', str(self.directory)])]
            if self.request.get('start', True):
                stages.append(('creation.up', 'wcs-exp', ['up', str(self.directory)]))
            if self.request.get('task_directory'):
                stages.append(('creation.bind', 'wcs-task', ['experiment', 'bind',
                    self.request['task_directory'], self.request['task_role'], str(self.directory)]))
            result = {'directory': str(self.directory), 'source': str(self.definition), 'rendered': False, 'stages': []}
            for label, package, argv in stages:
                emit('progress', phase=label, completed=len(result['stages']), total=len(stages))
                if label == 'creation.assemble' and (self.assembled / 'experiment.yaml').is_file() and (
                    self.assembled / 'experiment.yaml').read_bytes() == self.definition.read_bytes():
                    result['stages'].append({'label': label, 'reused': True})
                    continue
                reply = prepare(package, argv, self.settings.cwd, settings=self.settings).run(observer)
                result['stages'].append({'label': label, **reply})
                if label == 'creation.render' and reply['exit_code'] == 0:
                    result['rendered'] = True
                if reply['exit_code']:
                    return document('experiment.create', reply['result']['status'], result,
                        errors=reply['result']['errors'], warnings=reply['result']['warnings']), reply['exit_code']
            emit('progress', phase='creation.complete', completed=len(stages), total=len(stages))
            return document('experiment.create', 'ok', result), 0
        result, code = invoke(self.args, execute=execute, document=document, settings=self.settings,
                              source=self.source, observer=observer, started=started)
        return {'exit_code': code, 'result': result}
