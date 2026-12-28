"""Adapt the shared providers declaration to the native HiveKit runner."""

import json
from copy import deepcopy
from pathlib import Path
import sys
from typing import Annotated

from prefect import flow, task, get_run_logger
from prefect.cache_policies import NO_CACHE
from wcs_cli import current_settings
from wcs_exp.workflow_metadata import display, parameter
from wcs_exp.models import resolve
from wcs_resource_manager.workspace import Workspace

from . import openrouter
# Prefect loads file entrypoints as synthetic packages from the invocation cwd.
# The shared sibling lives in this repository, independently of that cwd.
root = str(Path(__file__).resolve().parents[2])
if root not in sys.path:
    sys.path.insert(0, root)
from workflows.infer.container_files import staging, upload, run

HIVEKIT_APIS = {'chat': 'chat-completion', 'responses': 'response', 'anthropic': 'anthropic'}


def compile_model(providers, catalog, selection=None, settings=None):
    """Keep the configuration contract of older, already rendered images."""
    settings = settings or current_settings()
    if selection is None:
        selection = openrouter.first_model(providers)
    provider_name, model_name = selection.split('/', 1)
    provider = providers[provider_name]
    model = provider['models'][model_name]
    slug = model['metadata_model']
    if slug not in catalog:
        raise ValueError(f'OpenRouter model not found: {slug}')
    native_model = model.get('modelID', model_name)
    if not native_model.startswith('openai/'):
        native_model = 'openai/' + native_model
    # Keep runtime options verbatim, even when the legacy image ignores them.
    # Metadata selectors/overrides belong to WCS, not to the native model file.
    native = {key: deepcopy(value) for key, value in provider.items()
              if key not in ('base_url_env', 'api_key_env', 'models')}
    native.update({key: deepcopy(value) for key, value in model.items()
                   if key not in ('modelID', 'metadata_model', 'overrides')})
    if 'api' in provider:
        native['api'] = provider['api']
    native.update(baseUrl=settings.require(provider['base_url_env']), model=native_model)
    if 'thinkingEffort' not in native:
        options = {**model.get('settings', {}), **model.get('body', {})}
        effort = options.get('reasoning_effort')
        thinking = options.get('thinking')
        if isinstance(thinking, dict) and thinking.get('type') == 'disabled':
            effort = 'none'
        # This image's native thinkingEffort vocabulary; other values remain
        # in their original fields rather than becoming a configuration error.
        if effort in ('none', 'minimal', 'low', 'medium', 'high', 'xhigh'):
            native['thinkingEffort'] = effort
    return selection, provider, native


def hivekit_model(provider, model_name, base_url, api_key):
    model = provider['models'][model_name]
    hparams = {
        **provider.get('settings', {}), **provider.get('body', {}),
        **model.get('settings', {}), **model.get('body', {}),
    }
    headers = {
        **provider.get('headers', {}), **model.get('headers', {}),
        **hparams.get('extra_headers', {}),
    }
    if headers:
        hparams['extra_headers'] = headers
    return {
        'baseUrl': base_url,
        'apiKey': api_key,
        'model': model.get('modelID', model_name),
        'api': HIVEKIT_APIS[provider.get('api', 'chat')],
        'hparams': hparams,
    }


def lacks_image_input(model, catalog):
    metadata = openrouter.merge_metadata(catalog[model['metadata_model']], model.get('overrides', {}))
    modalities = (metadata.get('architecture') or {}).get('input_modalities')
    return isinstance(modalities, list) and 'image' not in modalities


@display(title_key='catalog.configure_infer.title', icon='settings')
@task(name='configure-infer-model', retries=0, cache_policy=NO_CACHE, persist_result=False)
def configure_model(directory: str, service: str, model: str | None):
    settings = current_settings()
    with Workspace(directory, settings, readonly=True) as workspace:
        with workspace.operation(shared=True):
            experiment = workspace.read_experiment()
            workspace.locate(service, running=True)
    providers = openrouter.declarations(experiment, settings, api_formats=tuple(HIVEKIT_APIS))
    selection = resolve(experiment, settings).default(model)
    get_run_logger().info('Fetching OpenRouter metadata for the inference model')
    catalog = openrouter.fetch_catalog(settings)
    selection, provider, native = compile_model(providers, catalog, selection, settings)
    native['apiKey'] = settings.require(provider['api_key_env'])
    model_name = selection.split('/', 1)[1]
    profile = hivekit_model(provider, model_name, native['baseUrl'], native['apiKey'])
    disable_read_image = lacks_image_input(provider['models'][model_name], catalog)
    with staging(directory, service) as (local, remote):
        payload = local / 'model.json'
        payload.write_text(json.dumps({'legacy': native, 'profile': profile, 'disable_read_image': disable_read_image}))
        payload.chmod(0o600)
        upload(directory, service, payload, remote + '/model.json')
        upload(directory, service, Path(__file__).with_name('apply_infer.py'), remote + '/apply.py')
        summary = json.loads(run(directory, service, ['python3', remote + '/apply.py', remote + '/model.json']))
    record = Path(directory).resolve() / 'artifacts/inference/model.json'
    record.parent.mkdir(parents=True, exist_ok=True)
    configuration = {'service': service, 'model': selection, 'native_model': summary['native_model']}
    if 'harness_instructions_enabled' in summary:
        configuration['harness_instructions_enabled'] = summary['harness_instructions_enabled']
        get_run_logger().info('Disabled HiveKit read_image for %s', selection)
    record.write_text(json.dumps(configuration))
    return {'service': service, 'model': selection, **summary}


@display(top_level=False, title_key='catalog.configure_infer.title',
         description_key='catalog.configure_infer.description', icon='settings', children=(configure_model,))
@flow(name='configure-infer-model', retries=0, persist_result=False)
def configure(
    directory: str,
    service: Annotated[str, parameter(widget='service', label_key='fields.service', advanced=True)] = 'sandbox/agent',
    model: Annotated[str | None, parameter(widget='model', label_key='fields.model', advanced=False)] = None,
):
    return configure_model(directory, service, model)
