"""Focused successful native export on the retained scene; run under output/site.lock.

No setup/reset/build or business mutations. Uses the real native shared flow,
service omitted. The baseline host copy is nontransactional; no host fault probe.
Evidence is appended in a fresh timestamped directory, never overwriting receipts.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from unittest.mock import patch

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(SCENE))
from support import EXPERIMENT, WORK, EXPORT_FILES


def hashes(path):
    return {str(p.relative_to(path)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(path.rglob('*')) if p.is_file()}


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n')


def action(out, label, operation, expected=0):
    from wcs_cli import Parser, add_output_argument, run_cli, emit
    from wcs_exp.results import document
    from wcs_exp.cli import human
    parser = Parser(prog='vikunja-shared-export-check')
    parser.set_defaults(command_id=label)
    add_output_argument(parser)
    result_file, events = out / f'{label}.json', out / f'{label}.events.jsonl'

    def execute(args):
        emit('progress', phase=label)
        assert any(json.loads(line)['type'] == 'wcs.command.progress'
                   for line in events.read_text().splitlines())
        try:
            data = operation()
        except Exception as exc:
            return document(label, 'error', getattr(exc, 'data', None),
                            errors=[{'code': type(exc).__name__, 'message': str(exc)}]), 1
        return document(label, 'ok', data), 0

    options = ['-o', 'human', '-o', f'json={result_file}', '-o', f'event={events}']
    print('[Single invocation]', label, *options, flush=True)
    assert run_cli(options, parser=parser, execute=execute, document=document, human=human) == expected
    result = json.loads(result_file.read_text())
    rows = [json.loads(line) for line in events.read_text().splitlines()]
    assert rows[-1]['type'] == 'wcs.command.finished'
    assert rows[-1]['data'] == {'exit_code': expected, 'result': result}
    return result


def scene_identity():
    # Targeted read-only audit; WCS operations still use their full inventory safety.
    result = subprocess.run(['docker', 'ps', '-aq', '--filter', 'name=wcs-b542b32bdb2c7348-'],
                            check=True, text=True, capture_output=True)
    ids = result.stdout.split()
    assert ids, 'Retained primary scene not found; no setup is performed here'
    result = subprocess.run(['docker', 'inspect', '--format',
        '{{.Id}} {{.State.StartedAt}} {{.State.Status}} {{index .Config.Labels "com.docker.compose.service"}}',
        *ids], check=True, text=True, capture_output=True)
    return sorted(result.stdout.splitlines())


def main():
    out = SCENE / 'output/manual-shared-integration' / datetime.now(timezone.utc).strftime('runtime-%Y%m%dT%H%M%S%fZ')
    out.mkdir(parents=True)
    print('[Evidence]', out, flush=True)
    print('[Test] Retained Vikunja: baseline service-omitted export validates all 11 files; host copy is nontransactional.', flush=True)
    host = EXPERIMENT / 'exports'
    assert host.is_dir() and not host.is_symlink() and not host.is_mount(), 'Host exports must be an ordinary non-mounted directory'
    assert not any(p.is_symlink() for p in host.rglob('*'))
    old_identity = scene_identity()
    write(out / 'scene-before.json', old_identity)
    shutil.copytree(host, out / 'original-host-exports')
    write(out / 'original-host-hashes.json', hashes(host))
    runtime = out / 'runtime'
    runtime.mkdir()
    (runtime / 'tmp').mkdir()
    tempfile.tempdir = str(runtime / 'tmp')
    os.environ.update(TMPDIR=tempfile.tempdir, PREFECT_HOME=str(runtime / 'prefect'),
                      PREFECT_SERVER_ANALYTICS_ENABLED='false', PREFECT_API_URL='')
    from workspace_support import available_local_port, write_workspace_settings
    write_workspace_settings(REPO, runtime)
    port = available_local_port()
    from prefect.testing.utilities import prefect_test_harness
    from prefect.settings import PREFECT_API_URL
    from prefect.client.orchestration import get_client
    from wcs_exp.workflow_runtime import run_workflow
    from workflow_check import _validate_package
    runs = []
    entry = str(REPO / 'workflows/testsuite/export.py') + ':run'

    def export(label):
        state = run_workflow(entry, str(EXPERIMENT), str(runtime), {}, return_state=True)
        runs.append({'label': label, 'run_id': str(state.state_details.flow_run_id), 'state': state.name})
        write(out / 'flow-runs.json', runs)
        return state.result()

    def validate(result):
        assert result['export']['service'] == result['copy']['service'] == 'website/target'
        assert result['export']['container_id'] == result['copy']['container_id']
        assert any(line.startswith(result['copy']['container_id'] + ' ') and line.endswith(' target') for line in old_identity)
        assert result['copy']['destination'] == str(host)
        assert result['endpoints_file'] == str(host / 'endpoints.json')
        assert result['schema_file'] == str(host / 'schema.json')
        package = _validate_package(host, result['export'])
        assert set(package['hashes']) == set(EXPORT_FILES)
        for name in ('initial_rsg.json', 'initial_variables.json', 'provided_resource_values.json'):
            assert (host / name).read_bytes() == (REPO / 'docker/websites/vikunja/input' / name).read_bytes() == b''
        return package['hashes']

    with patch('prefect.testing.utilities._find_available_port', return_value=port), prefect_test_harness(server_startup_timeout=120):
        with (runtime / '.env').open('a') as stream:
            stream.write('PREFECT_API_URL=' + str(PREFECT_API_URL.value()) + '\n')
        first = action(out, 'baseline-export', lambda: export('baseline'))['data']
        baseline = validate(first)
        shutil.copytree(host, out / 'baseline-host-exports')
        target = first['copy']['container_id']

        with get_client(sync_client=True) as client:
            flows = client.read_flow_runs(limit=30)
            tasks = client.read_task_runs(limit=30)
            write(out / 'native-flow-states.json', [
                {'id': str(f.id), 'name': f.name, 'parameters': f.parameters, 'state': f.state_name}
                for f in flows])
            write(out / 'native-task-states.json', [
                {'id': str(t.id), 'name': t.name, 'flow_run_id': str(t.flow_run_id), 'state': t.state_name}
                for t in tasks])
        children = [f for f in flows if 'directory' in f.parameters and 'entrypoint' not in f.parameters]
        assert len(children) == 1 and all(f.parameters.get('service') is None for f in children)
        assert [r['state'] for r in runs] == ['Completed']
    after_identity = scene_identity()
    write(out / 'scene-after.json', after_identity)
    assert old_identity == after_identity
    write(out / 'verification.json', {'passed': True, 'experiment': str(EXPERIMENT),
        'container_id': target, 'service_omitted': True, 'host_normal_directory': True,
        'host_copy_transactional': False, 'summary_matches_all_11_files': True,
        'optional_host_failure_probe': 'removed with shared framework fix',
        'limitation': 'default host copy can leave a partial or mixed bundle on failure',
        'initial_files_unchanged_zero_bytes': True, 'scene_container_ids_started_at_unchanged': True,
        'prefect_port': port, 'native_flows': runs, 'baseline_hashes': baseline,
        'scope': 'Synchronous native Prefect harness, not production worker submission; no full suite/browser rerun.'})
    print('[PASS] Baseline native service-omitted export validates all 11 files; no host-copy atomicity guarantee.', flush=True)
    print('[Retained] No containers reset. Scene cleanup: uv run python tests/wcs-docker/website-vikunja/reset.py --keep-output', flush=True)


if __name__ == '__main__':
    main()
