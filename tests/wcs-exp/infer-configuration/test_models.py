"""Native image model conversion and private configuration writes; no processes."""

from copy import deepcopy
import json
from pathlib import Path
import sys
import subprocess

import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
from workflows.llm.infer import compile_model, hivekit_model, lacks_image_input
from workflows.llm.apply_infer import apply, profile_for_harness
from workflows.infer.apply_security import proxy
from workflows.infer.apply_security import upstream
from workflows.infer.apply_policy import apply as apply_policy
from workflows.infer.apply_system_prompt import apply as apply_system_prompt
from workflows.infer import preserve_failed_trajectory


@pytest.fixture(autouse=True)
def model_settings(tmp_path):
    from wcs_cli import Settings
    from wcs_cli.settings import invocation_settings
    token = invocation_settings.set(Settings(tmp_path, {'TEST_URL': 'https://example.invalid/v1'}))
    try:
        yield
    finally:
        invocation_settings.reset(token)


def declaration():
    return {'gateway': {'base_url_env': 'TEST_URL', 'api_key_env': 'TEST_KEY',
        'models': {'local-name': {'modelID': '@actual/name', 'metadata_model': 'metadata/slug'},
                   'second': {'modelID': 'openai/already-prefixed', 'metadata_model': 'metadata/slug'}}}}


@pytest.mark.parametrize('exit_status', ['NoBashCompletion', 'ContextWindowExceededError', None])
def test_native_publisher_reads_available_mini_trajectory(tmp_path, monkeypatch, exit_status):
    import os
    from types import SimpleNamespace

    name = 'mini-example'
    private = tmp_path / 'private'
    results = tmp_path / 'results'
    source = private / name / 'hivekit-mini.fixture' / 'trajectory.json'
    output = results / name / 'trajectory.json'
    source.parent.mkdir(parents=True)
    output.parent.mkdir(parents=True)
    fixture = {'info': {'exit_status': exit_status}, 'messages': [{'role': 'exit'}]}
    source.write_text(json.dumps(fixture))
    if exit_status:
        output.with_suffix('.json.status').write_text('{"status":"failed"}')
    monkeypatch.setitem(sys.modules, 'entrypoint', SimpleNamespace(
        merged_model_config=lambda _: {'apiKey': 'test-secret'}, saved_override=lambda: {}))
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.setenv('HIVEKIT_MODEL_SECRET_JSON', '')
    monkeypatch.setenv('HIVEKIT_REDACT_FILE', '')

    def publish(original, published, output_format):
        assert original == source and published == output and output_format == 'json'
        assert Path(os.environ['HIVEKIT_REDACT_FILE']) == private / name / 'redact.json'
        published.write_text(json.dumps(fixture))

    monkeypatch.setattr(preserve_failed_trajectory.runpy, 'run_path', lambda _: {'publish': publish})
    preserve_failed_trajectory.preserve(name, private, results)
    assert json.loads(output.read_text()) == fixture
    if exit_status:
        assert json.loads(output.with_suffix('.json.status').read_text())['status'] == 'failed'


@pytest.mark.parametrize('has_result', [False, True])
def test_manual_commit_saves_container_even_when_trajectory_cannot_be_exported(tmp_path, monkeypatch, has_result):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from workflows.infer import execution

    evidence = {}
    if has_result:
        stdout = tmp_path / 'stdout.log'
        stdout.write_text('{"results":"/results/mini-example"}\n')
        evidence = {'state': 'timed_out', 'execution': {'stdout': str(stdout)}}
        execution.save(tmp_path, evidence)

    recovery = Mock(side_effect=OSError('trajectory recovery failed'))
    logger = Mock()
    commit = Mock(return_value={'image_id': 'saved-image'})
    destroy = Mock(return_value={'reservation_state': 'released'})
    monkeypatch.setattr(execution, 'execute', SimpleNamespace(fn=recovery))
    monkeypatch.setattr(execution, 'get_run_logger', lambda: logger)
    monkeypatch.setattr(execution, 'cancelled', lambda: False)
    monkeypatch.setattr(execution, 'runtime', SimpleNamespace(get=lambda: SimpleNamespace(root_flow_run_id='manual')))
    monkeypatch.setattr(execution, 'commit_container', commit)
    monkeypatch.setattr(execution, 'current_settings', lambda: None)
    monkeypatch.setattr(execution.operations, 'destroy', destroy)
    monkeypatch.setattr(execution, 'checkpoint_status', lambda *_: pytest.fail('Manual commit probed Harness state'))

    def export(directory, result):
        saved = json.loads(execution.record_path(directory).read_text())
        assert saved['commit'] == result['commit']
        raise OSError('no trajectory to export')

    monkeypatch.setattr(execution, 'export_trajectory', export)
    result = execution.manual_commit(tmp_path)
    assert result['commit']['image_id'] == 'saved-image'
    assert result['state'] == 'completed'
    assert result['release']['reservation_state'] == 'released'
    assert result['manual_commit']['flow_run_id'] == 'manual'
    assert recovery.call_count == int(has_result)
    assert logger.warning.call_count == 1 + int(has_result)
    assert execution.manual_commit(tmp_path) == result
    commit.assert_called_once_with(tmp_path, 'sandbox/agent')
    destroy.assert_called_once_with(tmp_path, None)


def test_native_prefect_file_loading_from_another_working_directory(tmp_path):
    script = '''from prefect.flows import load_flow_from_entrypoint
import sys
for path in sys.argv[1:]:
    flow = load_flow_from_entrypoint(path + ':configure', use_placeholder_flow=False)
    assert flow.name.startswith('configure-')
'''
    result = subprocess.run([sys.executable, '-c', script,
        *(str(REPO / path) for path in ('workflows/llm/ground.py', 'workflows/llm/infer.py', 'workflows/infer/security.py','workflows/infer/policy.py'))],
        cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def test_system_prompt_uses_native_harness_configuration(tmp_path):
    from yaml import safe_load

    prompt = '# Fixture system prompt\n\nUse the provided inputs.\n'
    mini = tmp_path / 'prompts/mini.yaml'
    mini.parent.mkdir()
    mini.write_text('agent:\n  confirm_exit: false\nenvironment:\n  timeout: 600\n')
    apply_system_prompt('mini-swe-agent', tmp_path, prompt)
    assert safe_load(mini.read_text()) == {
        'agent': {'confirm_exit': False, 'system_template': prompt}, 'environment': {'timeout': 600},
    }

    opencode = tmp_path / 'opencode.base.json'
    opencode.write_text(json.dumps({'default_agent': 'custom', 'tools': {'task': False},
                                    'agent': {'custom': {'temperature': 0}}}))
    apply_system_prompt('opencode', tmp_path, prompt)
    assert json.loads(opencode.read_text()) == {
        'default_agent': 'custom', 'tools': {'task': False},
        'agent': {'custom': {'temperature': 0, 'prompt': prompt}},
    }

    launcher = tmp_path / 'bin/pi'
    launcher.parent.mkdir()
    launcher.symlink_to('/usr/bin/fixture-pi')
    apply_system_prompt('pi', tmp_path, prompt)
    apply_system_prompt('pi', tmp_path, prompt)
    assert launcher.with_name('pi-native').readlink() == Path('/usr/bin/fixture-pi')
    assert '--system-prompt' in launcher.read_text()
    assert (tmp_path / 'system-prompt.md').read_text() == prompt


def test_selection_uses_actual_slug_and_shared_metadata_without_mutation():
    providers = declaration()
    before = deepcopy(providers)
    selected, provider, value = compile_model(providers, {'metadata/slug': {}})
    assert selected == 'gateway/local-name' and provider == providers['gateway']
    assert value == {'baseUrl': 'https://example.invalid/v1', 'model': 'openai/@actual/name'}
    assert compile_model(providers, {'metadata/slug': {}}, 'gateway/second')[2]['model'] == 'openai/already-prefixed'
    assert providers == before


@pytest.mark.parametrize(('metadata', 'overrides', 'disabled'), [
    ({'architecture': {'input_modalities': ['text'], 'output_modalities': ['image']}}, {}, True),
    ({'architecture': {'input_modalities': ['text', 'image']}}, {}, False),
    ({}, {}, False),
    ({'architecture': {'input_modalities': ['text']}}, {'architecture': {'input_modalities': ['text', 'image']}}, False),
])
def test_read_image_is_disabled_for_known_text_only_input(metadata, overrides, disabled):
    model = {'metadata_model': 'metadata/slug', 'overrides': overrides}
    assert lacks_image_input(model, {'metadata/slug': metadata}) is disabled


@pytest.mark.parametrize('field', ['api', 'settings', 'body'])
def test_options_unknown_to_the_image_are_preserved(field):
    providers = declaration()
    if field == 'api':
        providers['gateway']['api'] = 'responses'
    else:
        providers['gateway']['models']['local-name'][field] = {'temperature': 1}
    before=deepcopy(providers)
    value=compile_model(providers, {'metadata/slug': {}})[2]
    assert value[field]==('responses' if field=='api' else {'temperature':1})
    assert providers==before


@pytest.mark.parametrize('effort',['none','minimal','low','medium','high','xhigh','max'])
def test_native_effort_mapping_keeps_original_body(effort):
    providers=declaration()
    body={'thinking':{'type':'enabled'},'reasoning_effort':effort,'temperature':1}
    providers['gateway']['models']['local-name']['body']=body
    value=compile_model(providers,{'metadata/slug':{}})[2]
    assert value['body']==body
    if effort=='max':assert 'thinkingEffort' not in value
    else:assert value['thinkingEffort']==effort


def test_disabled_thinking_and_unrecognized_options_are_kept():
    providers=declaration()
    providers['gateway']['headers']={'X-Example':'fixture'}
    model=providers['gateway']['models']['local-name']
    model.update(body={'thinking':{'type':'disabled'}},customOption={'nested':True})
    value=compile_model(providers,{'metadata/slug':{}})[2]
    assert value['thinkingEffort']=='none' and value['customOption']=={'nested':True}
    assert value['headers']=={'X-Example':'fixture'}
    model['body']['thinking']='custom-format'
    assert compile_model(providers,{'metadata/slug':{}})[2]['body']['thinking']=='custom-format'


@pytest.mark.parametrize(('api', 'native'), [
    ('chat', 'chat-completion'), ('responses', 'response'), ('anthropic', 'anthropic'),
])
def test_hivekit_profile_keeps_model_slug_and_forwards_runtime_parameters(api, native):
    provider = declaration()['gateway']
    provider.update(api=api, headers={'X-Example': 'provider'}, body={'temperature': 1})
    provider['models']['local-name'].update(
        body={'temperature': 0, 'max_tokens': 42, 'vendor_extension': {'enabled': True}},
        headers={'X-Example': 'model'},
    )
    before = deepcopy(provider)
    result = hivekit_model(provider, 'local-name', 'https://example.invalid/v1', 'fixture')
    assert result == {
        'baseUrl': 'https://example.invalid/v1', 'apiKey': 'fixture', 'model': '@actual/name',
        'api': native, 'hparams': {'temperature': 0, 'max_tokens': 42,
            'vendor_extension': {'enabled': True}, 'extra_headers': {'X-Example': 'model'}},
    }
    assert provider == before


def test_model_file_is_private_idempotent_and_does_not_touch_other_config(tmp_path):
    unrelated = tmp_path / 'other.json'
    unrelated.write_text('{"keep":true}')
    path = tmp_path / 'model.json'
    value = {'baseUrl': 'https://example.invalid/v1', 'apiKey': 'test-only-key', 'model': 'openai/example',
             'api':'responses','body':{'reasoning_effort':'max'},'settings':{'temperature':0}}
    assert apply(value, path)['changed']
    before = path.stat().st_mtime_ns
    assert not apply(value, path)['changed']
    assert path.stat().st_mtime_ns == before and path.stat().st_mode & 0o777 == 0o400
    assert json.loads(path.read_text()) == value and unrelated.read_text() == '{"keep":true}'


@pytest.mark.parametrize('harness, expected', [
    ('mini-swe-agent', 'https://example.invalid/gateway'),
    ('pi', 'https://example.invalid/gateway'),
    ('opencode', 'https://example.invalid/gateway/v1'),
])
def test_anthropic_base_url_matches_each_harness(harness, expected):
    source = {'api': 'anthropic', 'baseUrl': 'https://example.invalid/gateway/v1'}
    assert profile_for_harness(source, harness)['baseUrl'] == expected
    assert source['baseUrl'] == 'https://example.invalid/gateway/v1'
    chat = {**source, 'api': 'chat-completion'}
    assert profile_for_harness(chat, harness) == chat


def test_policy_retries_an_interrupted_reload_without_rewriting_sources(tmp_path):
    source=tmp_path/'desired.txt';source.write_text('https://github.com/ckan/ckan\n')
    fixed=tmp_path/'fixed.txt';fixed.write_text('# fixed input\nhttps://example.invalid/\n')
    destination=tmp_path/'private/blocked.txt'
    descriptor=tmp_path/'descriptor.json'
    descriptor.write_text(json.dumps({'policyFiles':[str(fixed),str(destination)]}))
    active=tmp_path/'active.txt'
    before=fixed.read_bytes()
    assert apply_policy(source,destination,descriptor,active)=={'changed':True,'reload_required':True}
    # The desired file exists, but a crashed attempt has not reloaded the plugin.
    assert apply_policy(source,destination,descriptor,active)=={'changed':False,'reload_required':True}
    active.write_text(fixed.read_text()+source.read_text())
    assert apply_policy(source,destination,descriptor,active)=={'changed':False,'reload_required':False}
    assert fixed.read_bytes()==before


def test_ca_is_generated_per_container_and_reused_on_retry(tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    seed = REPO / 'experiments/infer/shared/defaults/proxy-ca.crt'
    root = tmp_path / 'proxy'
    root.mkdir()
    (root / 'ca-cert').write_bytes(seed.read_bytes())
    assert proxy(root, seed)['changed']
    key = (root / 'ca-key').read_bytes()
    certificate = (root / 'ca-cert').read_bytes()
    assert certificate != seed.read_bytes()
    active = tmp_path / 'active.pem'
    retry = proxy(root, seed, active)
    assert not retry['changed'] and retry['reload_required']
    active.write_bytes(certificate)
    assert not proxy(root, seed, active)['reload_required']
    assert (root / 'ca-key').read_bytes() == key and (root / 'ca-cert').read_bytes() == certificate
    parsed_key = serialization.load_pem_private_key(key, password=None)
    parsed_cert = x509.load_pem_x509_certificate(certificate)
    assert parsed_key.public_key().public_numbers() == parsed_cert.public_key().public_numbers()
    other = tmp_path / 'other'
    other.mkdir()
    (other / 'ca-cert').write_bytes(seed.read_bytes())
    proxy(other, seed)
    assert (other / 'ca-cert').read_bytes() != certificate


def test_upstream_waits_for_application_and_can_be_disabled(tmp_path):
    desired, private, active = (tmp_path / name for name in ('desired.json', 'private/upstream.json', 'active.json'))
    content = {'url': 'http://test:fixture@example.invalid:7897', 'bypass': ['.test', '10.1.0.2']}
    desired.write_text(json.dumps(content))
    assert upstream(desired, private, active) == {'changed': True, 'reload_required': True}
    assert private.stat().st_mode & 0o777 == 0o400
    assert upstream(desired, private, active) == {'changed': False, 'reload_required': True}
    active.write_bytes(private.read_bytes())
    assert upstream(desired, private, active) == {'changed': False, 'reload_required': False}
    desired.write_text(json.dumps({'url': '', 'bypass': []}))
    assert upstream(desired, private, active) == {'changed': True, 'reload_required': True}
