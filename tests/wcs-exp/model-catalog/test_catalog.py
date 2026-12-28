"""Shared references, provider changes and scoped injection without Docker/LLM."""
from copy import deepcopy
from pathlib import Path
import json
import shutil
import sys

import pytest
from wcs_cli import Settings
from wcs_cli.settings import invocation_settings
from wcs_exp.models import resolve, references, model_scope
from wcs_recipe.yaml_io import load_yaml, dump_yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from workflows.llm import openrouter, infer, apply_opencode

HERE = Path(__file__).resolve().parent


def setup(root):
    root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(HERE / 'inputs', root, dirs_exist_ok=True)
    return Settings(root, {'GATEWAY_A_URL': 'https://a.invalid/v1', 'GATEWAY_B_URL': 'https://b.invalid/v1'})


def exercise(root):
    settings = setup(root)
    experiment = load_yaml(root / 'experiment.yaml')
    result = resolve(experiment, settings)
    assert result.names == ['direct', 'think']
    assert [m['value'] for m in result.choices()] == result.names
    assert result.default() == 'gateway-b/direct'
    assert result.default(index=1) == 'gateway-a/think'
    assert result.default('think') == 'gateway-a/think'
    assert result.default('previous-provider/think') == 'gateway-a/think'
    with pytest.raises(ValueError, match='not referenced'):
        result.default('unused')
    assert set(result.providers) == {'gateway-b', 'gateway-a'}
    assert set(result.providers['gateway-a']['models']) == {'think'}
    metadata = {'example/model': {'context_length': 32000, 'top_provider': {'max_completion_tokens': 4096}}}
    native = openrouter.compile_providers(openrouter.declarations(experiment, settings), metadata, settings)
    assert native['gateway-a']['settings']['baseURL'] == 'https://a.invalid/v1'
    assert 'unused' not in native['gateway-a']['models']
    single = resolve({'models': ['think']}, settings)
    assert set(single.providers) == {'gateway-a'}
    # The unused provider's URL/key are unnecessary, as is its model metadata.
    sparse = Settings(root, {'GATEWAY_A_URL': 'https://changed.invalid/v1'})
    assert openrouter.compile_providers(single.providers, metadata, sparse)['gateway-a']['settings']['baseURL'] == 'https://changed.invalid/v1'
    value = infer.compile_model(result.providers, metadata, result.default(), settings)[2]
    assert value['baseUrl'] == 'https://b.invalid/v1' and value['model'] == 'openai/actual-direct'
    assert value['api'] == 'responses' and 'base_url_env' not in value
    token = invocation_settings.set(settings)
    try:
        assert openrouter.default_model(root) == 'gateway-b/direct'
        assert openrouter.default_model(root, index=1) == 'gateway-a/think'
    finally:
        invocation_settings.reset(token)

    config = root / 'opencode.json'
    config.write_text(json.dumps({'mcp': {'keep': True}, 'providers': {
        'gateway-a': {'models': {'think': {}, 'unused': {}}},
        'gateway-b': {'models': {'direct': {}}},
        'manual': {'models': {'custom': {}}}}}))
    payload = {'providers': {'gateway-a': native['gateway-a']}, 'keys': {'gateway-a': 'fixture-only'},
               'managed_models': ['think', 'direct', 'unused']}
    apply_opencode.apply(payload, config, key_root=root / 'keys')
    configured = json.loads(config.read_text())
    assert configured['mcp'] == {'keep': True, 'timeout': {'execution': 300_000}}
    assert set(configured['providers']) == {'gateway-a', 'manual'}
    assert set(configured['providers']['gateway-a']['models']) == {'think'}
    assert not apply_opencode.apply(payload, config, key_root=root / 'keys')['changed']

    path = root / 'experiments/models.yaml'
    changed = load_yaml(path)
    changed['providers']['gateway-b']['models']['think'] = changed['providers']['gateway-a']['models'].pop('think')
    with model_scope(settings):
        path.write_text(dump_yaml(changed))
        assert resolve(experiment, settings).default(index=1) == 'gateway-a/think'
    assert resolve(experiment, settings).default(index=1) == 'gateway-b/think'
    assert references(load_yaml(root / 'experiment.yaml')) == ['direct', 'think']
    return {'models': result.names, 'default': 'direct', 'execution_default': 'think',
            'only_referenced_models_injected': True, 'provider_move': True, 'runtime_snapshot': True}


def test_catalog_and_injection(tmp_path):
    exercise(tmp_path)
