"""Resolve experiment model references against the workspace's shared catalog."""

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from wcs_recipe.yaml_io import load_yaml


_snapshot = ContextVar('wcs_model_catalog', default=None)


def references(experiment):
    names = experiment.get('models')
    if names is None:
        # Existing frozen experiments still carry the old inline declarations.
        # Only their selection is retained; connections come from models.yaml.
        names = [name for provider in experiment.get('providers', {}).values()
                 for name in provider.get('models', {})]
    if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
        raise ValueError('experiment.yaml: models must be a list of model names')
    return list(names)


def _read(cwd):
    path = Path(cwd) / 'experiments/models.yaml'
    return (load_yaml(path) or {}) if path.is_file() else {}


@contextmanager
def model_scope(settings):
    """One catalog snapshot for a submitted workflow and all its children."""
    token = _snapshot.set((settings.cwd, _read(settings.cwd)))
    try:
        yield
    finally:
        _snapshot.reset(token)


def catalog(settings):
    snapshot = _snapshot.get()
    document = snapshot[1] if snapshot and snapshot[0] == settings.cwd else _read(settings.cwd)
    providers = document.get('providers', {})
    index = {}
    for provider, configuration in providers.items():
        for name, model in configuration.get('models', {}).items():
            index.setdefault(name, (provider, configuration, model))
    return index


@dataclass
class ResolvedModels:
    names: list[str]
    providers: dict

    def native(self, name):
        # Accept previously recorded qualified parameters as well as short refs.
        short = name if name in self.names else name.split('/', 1)[-1]
        if short not in self.names:
            raise ValueError(f'Model is not referenced by this experiment: {name}')
        return next(f'{provider}/{short}' for provider, configuration in self.providers.items()
                    if short in configuration['models'])

    def default(self, selected=None, *, index=0, preferred=None):
        if selected is not None:
            return self.native(selected)
        if preferred in self.names:
            return self.native(preferred)
        if index == 0 and not self.names:
            return None
        if len(self.names) <= index:
            raise ValueError(f'experiment.yaml must declare at least {index + 1} models, or select a model explicitly')
        return self.native(self.names[index])

    def choices(self):
        result = []
        for name in self.names:
            provider, _ = self.native(name).split('/', 1)
            model = self.providers[provider]['models'][name]
            body = model.get('body') or {}
            thinking = body.get('thinking') or {}
            result.append({'value': name, 'label': name, 'provider': provider,
                           'temperature': body.get('temperature'),
                           'thinking': thinking.get('type') if isinstance(thinking, dict) else None})
        return result


def resolve(experiment, settings):
    names = references(experiment)
    index = catalog(settings) if names else {}
    return _project(names, index)


def _project(names, index):
    selected = {}
    for name in names:
        if name not in index:
            raise ValueError(f'experiments/models.yaml: model not found: {name}')
        provider, configuration, model = index[name]
        if provider not in selected:
            selected[provider] = {key: deepcopy(value) for key, value in configuration.items() if key != 'models'}
            selected[provider]['models'] = {}
        selected[provider]['models'][name] = deepcopy(model)
    return ResolvedModels(names, selected)


def available(settings):
    index = catalog(settings)
    return _project(list(index), index).choices()
