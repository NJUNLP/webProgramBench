"""Invoke the actual service-omitted shared Prefect export flow, never raw copy.

A local synchronous native Prefect harness needs no worker; it uses only an
available port in Redmine's scene allocation. Serialize export and prepare for
the same experiment. Default host collection and generic ``wcs-exp copy out``
are NOT transactional: interrupted copying can leave a partial or mixed bundle.
"""
import json
import os
from pathlib import Path
import socket
import tempfile
from unittest.mock import patch


def validate_result(directory, result):
    """Check successful native discovery/copy paths, not failure preservation."""
    host = Path(directory).resolve() / 'exports'
    exported, copied = result['export'], result['copy']
    assert exported['service'] == copied['service'] == 'website/target'
    assert exported['container_id'] == copied['container_id']
    assert copied['destination'] == str(host)
    assert result['endpoints_file'] == str(host / 'endpoints.json')
    assert result['schema_file'] == str(host / 'schema.json')


def invoke(directory, work, output, label='export-workflow'):
    directory, work, output = map(lambda p: Path(p).resolve(), (directory, work, output))
    output.mkdir(parents=True, exist_ok=True)
    temporary = output / 'tmp'
    temporary.mkdir(exist_ok=True)
    host = directory / 'exports'
    assert not host.is_symlink() and not os.path.ismount(host), 'exports must be an ordinary non-mounted directory'
    repo = Path(__file__).resolve().parents[3]
    from wcs_cli import Parser, add_output_argument, run_cli, emit
    from wcs_exp.cli import human
    from wcs_exp.results import document
    from wcs_exp.workflow_runtime import run_workflow
    from prefect.testing.utilities import prefect_test_harness
    from prefect.settings import PREFECT_HOME, temporary_settings

    # This harness is deliberately synchronous, not worker submission. Avoid
    # inheriting any existing site's server/home, including the user's profile.
    from workspace_support import available_local_port
    port = available_local_port()
    print(f'[Collision checked] Redmine Prefect harness 127.0.0.1:{port}', flush=True)
    parser = Parser(prog='redmine-native-export')
    parser.set_defaults(command_id=label)
    add_output_argument(parser)
    result_path, event_path = output / f'{label}.json', output / f'{label}.events.jsonl'

    def execute(args):
        emit('progress', phase=label)
        assert any(json.loads(line)['type'] == 'wcs.command.progress'
                   for line in event_path.read_text().splitlines())
        try:
            entry = str(repo / 'workflows/testsuite/export.py') + ':run'
            # Empty workflow arguments are intentional: discovery is under test.
            result = run_workflow(entry, str(directory), str(work), {})
            validate_result(directory, result)
        except Exception as exc:
            return document(label, 'error', getattr(exc, 'data', None),
                            errors=[{'code': type(exc).__name__, 'message': str(exc)}]), 1
        return document(label, 'ok', result), 0

    options = ['-o', 'human', '-o', f'json={result_path}', '-o', f'event={event_path}']
    with temporary_settings({PREFECT_HOME: output / 'prefect'}), \
            patch.object(tempfile, 'tempdir', str(temporary)), \
            patch.dict(os.environ, {'TMPDIR': str(temporary)}), \
            patch('prefect.testing.utilities._find_available_port', return_value=port), \
            prefect_test_harness(server_startup_timeout=180):
        code = run_cli(options, parser=parser, execute=execute, document=document, human=human)
    result = json.loads(result_path.read_text())
    events = [json.loads(line) for line in event_path.read_text().splitlines()]
    assert events[-1]['data'] == {'exit_code': code, 'result': result}
    if code:
        raise RuntimeError(f'Shared export failed: {result}')
    return result
