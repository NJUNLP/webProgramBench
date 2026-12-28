"""Frozen experiment references, sharing the existing template and loan models."""

from contextlib import contextmanager, ExitStack
import copy
import hashlib
import json
from pathlib import Path

from wcs_recipe.templates import expression, lookup, pointer, reference_target, resolve_references, walk
from wcs_recipe.yaml_io import load_yaml_bytes

from .ledger import ResourceError, encoded


def read_bindings(source, experiment_bytes):
    declared = load_yaml_bytes(experiment_bytes).get('dependencies', {})
    if not declared:
        return {}
    try:
        bindings = json.loads((source / 'dependencies.json').read_bytes())
        if set(bindings) != set(declared) or any(
            not isinstance(value, str) or not Path(value).is_absolute()
            or str(Path(value).resolve()) != value for value in bindings.values()
        ):
            raise ValueError('expected canonical bindings for every declared dependency')
        return bindings
    except (OSError, ValueError, TypeError) as exc:
        raise ResourceError('dependency_bindings_invalid', f'{source}: assemble again to capture dependency paths: {exc}') from exc


@contextmanager
def allocation_locks(ledger, destination, bindings):
    with ExitStack() as stack:
        for path in sorted({str(destination), *bindings.values()}):
            stack.enter_context(ledger.target_lock(path, shared=path != str(destination)))
        yield


def source_identity(batch):
    return {key: batch.get(key) for key in ('stage', 'digests', 'experiment_digest', 'dependencies_digest')}


def validate_providers(ledger, providers):
    for alias, provider in providers.items():
        batch = ledger.batch(provider['directory'])
        if not batch or batch['phase'] != 'reserved':
            raise ResourceError('provider_unavailable', f'{alias}: dependency is not reserved: {provider["directory"]}', conflict=True)
        if source_identity(batch) != provider['source']:
            raise ResourceError('dependency_changed', f'{alias}: dependency reservation or frozen configuration changed', conflict=True)


def capture(models, bindings, settings, client):
    # Imported at the public workspace boundary to avoid a module dependency
    # cycle: Workspace already uses the ordinary render integrity functions.
    from .workspace import Workspace

    requests = []
    for group, model in models.items():
        for parts, value in walk(model):
            expr = expression(value, group + '#' + pointer(parts))
            if not expr or not expr.startswith('ref:'):
                continue
            target, target_parts = reference_target(expr, group + '#' + pointer(parts))
            if '/' in target:
                alias, source_group = target.split('/', 1)
                if alias not in bindings:
                    raise ResourceError('dependency_unbound', f'{group}#{pointer(parts)}: undeclared dependency {alias}')
                requests.append((alias, source_group, target_parts, group, parts))
    providers, combined = {}, copy.deepcopy(models)
    for alias in dict.fromkeys(request[0] for request in requests):
        directory = bindings[alias]
        with Workspace(directory, settings, readonly=True, client=client) as source:
            if source.batch['phase'] != 'reserved':
                raise ResourceError('provider_unavailable', f'{alias}: dependency is {source.batch["phase"]}', conflict=True)
            source.capture()
            providers[alias] = {'directory': directory, 'source': source_identity(source.batch), 'references': []}
            for group, model in source.models.items():
                combined[alias + '/' + group] = model
            for _, source_group, source_parts, group, parts in (row for row in requests if row[0] == alias):
                value = lookup(combined, alias + '/' + source_group, source_parts)
                if any(expression(item, alias) for _, item in walk(value)):
                    raise ResourceError('dependency_unresolved', f'{alias}/{source_group}#{pointer(source_parts)}: frozen value remains symbolic')
                providers[alias]['references'].append({
                    'project': group, 'pointer': pointer(parts),
                    'source_project': source_group, 'source_pointer': pointer(source_parts),
                })
    resolved = resolve_references(combined)
    return {group: resolved[group] for group in models}, providers


def fingerprint(original, bindings, providers):
    if not bindings:
        return original
    return hashlib.sha256((original + '\0' + encoded({'bindings': bindings, 'providers': providers})).encode()).hexdigest()


def verify_file(directory, batch):
    digest = batch.get('dependencies_digest')
    if not digest:
        return
    path = directory / 'dependencies.json'
    try:
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError('frozen dependencies changed')
    except (OSError, ValueError) as exc:
        raise ResourceError('workspace_drift', 'Frozen dependencies.json is missing or modified') from exc


def describe(ledger, providers, inventory):
    result = []
    for alias, provider in providers.items():
        batch = ledger.batch(provider['directory'])
        phase = batch['phase'] if batch else 'missing'
        matching = bool(batch and phase == 'reserved' and source_identity(batch) == provider['source'])
        groups = {row['source_project'] for row in provider['references']}
        projects = [p for p in (batch or {}).get('projects', []) if p['group'] in groups]
        active = []
        for project in projects:
            native = [c for c in inventory.containers if c.get('project') == project['name'] and c.get('workspace') == provider['directory'] and not c.get('oneoff')]
            active.append(bool(native) and all(c['state'] == 'running' for c in native))
        result.append({'alias': alias, 'directory': provider['directory'], 'reservation_state': phase,
                       'matching': matching, 'available': matching and bool(active) and all(active),
                       'references': provider['references']})
    return result
