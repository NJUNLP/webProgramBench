"""Focused live regression; reuse the retained Redmine scene without rebuilding.

Run under output/site.lock. The actual baseline service-omitted Prefect
workflow performs a successful nontransactional host copy; no host fault probe.
"""
import json
from pathlib import Path
import sys
from datetime import datetime, timezone

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
sys.path.insert(0, str(SCENE))
sys.path.insert(0, str(REPO))
from export_workflow import invoke
import importlib.util

_support_spec = importlib.util.spec_from_file_location('redmine_scene_support', SCENE / 'support.py')
_support = importlib.util.module_from_spec(_support_spec)
sys.modules[_support_spec.name] = _support
_support_spec.loader.exec_module(_support)
EXPERIMENT, WORK, SITE = _support.EXPERIMENT, _support.WORK, _support.SITE


def main():
    output = SCENE / 'output/drop-framework-native-export' / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    output.mkdir(parents=True, exist_ok=True)
    host = EXPERIMENT / 'exports'
    assert EXPERIMENT.is_dir() and not host.is_symlink()
    print('[TEST] Real Redmine native export: successful discovery and export; no rebuild/reset.', flush=True)
    # A prior full scene's website-only reset removes /exports inside target.
    # This first invocation regenerates it using the real Rails exporter.
    first = invoke(EXPERIMENT, WORK, output, 'first-export')['data']
    assert first['copy']['destination'] == str(host)
    assert first['export']['service'] == first['copy']['service'] == 'website/target'
    assert first['export']['container_id'] == first['copy']['container_id']
    assert first['endpoints_file'] == str(host / 'endpoints.json')
    assert first['schema_file'] == str(host / 'schema.json')
    for name in ('initial_rsg.json', 'initial_variables.json', 'provided_resource_values.json'):
        assert (host / name).read_bytes() == (SITE / 'input' / name).read_bytes()
    endpoints = json.loads((host / 'endpoints.json').read_text())
    schema = json.loads((host / 'schema.json').read_text())
    assert len(endpoints['endpoints']) == 383 and len(schema['tables']) == 60
    result = {'passed': True, 'service_omitted': True, 'native_prefect_workflow': True,
              'host_copy_transactional': False, 'export': first,
              'three_initial_files_byte_identical': True,
              'limitations': ['serialize export/prepare per experiment',
                             'default host copy can leave a partial or mixed bundle on failure'],
              'optional_host_failure_probe': 'removed with shared framework fix'}
    (output / 'verification.json').write_text(json.dumps(result, indent=2) + '\n')
    print('[PASS] Baseline native workflow discovered target and exported 383 endpoints / 60 tables; default host copy is nontransactional.', flush=True)
    print(f'[Evidence] {output}', flush=True)
    print('[Retained] No reset; cleanup: uv run python tests/wcs-docker/website-redmine/reset.py', flush=True)


if __name__ == '__main__':
    main()
