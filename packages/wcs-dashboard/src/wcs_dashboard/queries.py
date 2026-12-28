"""Filesystem and native SDK projections. No dashboard state database."""

from pathlib import Path, PurePosixPath
from datetime import datetime, timezone
import json
import importlib
import importlib.util
import hashlib
import sys

from wcs_cli import load_settings
from wcs_exp.prefect_config import client
from wcs_exp.results import document
from wcs_exp.operations import completion_services
from wcs_recipe.yaml_io import load_yaml
from wcs_resource_manager.inventory import registered_workspaces
from wcs_resource_manager.workspace import Workspace


def read(call, command):
    try:
        return {'exit_code': 0, 'result': document(command, 'ok', call())}
    except Exception as exc:
        return {'exit_code': 1, 'result': document(command, 'error', errors=[{
            'code': getattr(exc, 'code', 'observation_failed'), 'message': str(exc)}])}


def definitions(cwd):
    from .catalog import recipes
    return ['experiments/' + item['recipe'] for item in recipes(cwd)]


def assembled(cwd):
    base = cwd / 'workspace'
    return [str(path.parent) for path in sorted(base.glob('*/assembled/**/experiment.yaml'))]


def completion_targets(directory, projects):
    # Frozen rendered files already contain Docker's normalized Compose model.
    targets = []
    for project in projects:
        path = Path(directory) / Path(project['file']).name
        if path.is_file():
            targets.extend({'project': project['name'], 'service': service}
                           for service in sorted(completion_services(load_yaml(path))))
    return targets


def infrastructure(settings):
    with client(settings) as connection:
        pools = connection.read_work_pools()
        return {'pools': [{'name': pool.name, 'type': pool.type,
            'status': str(pool.status), 'workers': [
                {'name': worker.name, 'status': str(worker.status),
                 'last_heartbeat_time': str(worker.last_heartbeat_time)}
                for worker in connection.read_workers_for_work_pool(pool.name)]}
            for pool in pools]}


def mounts(directory, settings, service='ground/ground'):
    with Workspace(directory, settings, readonly=True) as workspace:
        target = workspace.locate(service, running=False)
        return workspace.client.api.inspect_container(target['id'])['Mounts']


def host_path(remote, bind_mounts):
    remote = PurePosixPath(remote)
    for mount in sorted(bind_mounts, key=lambda m: len(m['Destination']), reverse=True):
        destination = PurePosixPath(mount['Destination'])
        if mount['Type'] == 'bind' and remote.is_relative_to(destination):
            return Path(mount['Source']) / str(remote.relative_to(destination))
    raise ValueError(f'No host bind mount for {remote}; use copy out to inspect it')


def execution_jobs(executions):
    """Generic Task command evidence, without assuming a ground project."""
    items = []
    for execution in executions:
        stdout = Path(execution['stdout'])
        code = execution.get('process_exit_code')
        state = 'running' if code is None else 'ok' if code == 0 else 'error'
        items.append({'label': Path(execution['directory']).name + ' · ' + execution['service'],
                      'logs': str(stdout.parent), 'status': state, 'result': None,
                      'files': [str(path) for path in sorted(stdout.parent.iterdir()) if path.is_file()],
                      'artifacts': []})
    return {'jobs': items}


def jobs(directory, settings, *, pipeline='AutoTestSuite', service='ground/ground', executions=()):
    bindings = mounts(directory, settings, service)
    root = host_path('/workspace/' + pipeline, bindings)
    expected = {}
    # Terminal stage data enumerates expected logs, including ones that went missing.
    for execution in executions:
        path = Path(execution['stdout'])
        if not path.is_file():
            continue
        with path.open(errors='replace') as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                    result = event.get('data', {}).get('result', {})
                    for item in (result.get('data') or {}).get('results', []):
                        expected[str(host_path(item['logs'], bindings))] = item
                except (ValueError, TypeError, KeyError):
                    continue
    log_dirs = {str(p.parent) for p in root.glob('*/output/**/_opencode_logs/*/result.json')}
    log_dirs.update(expected)
    result = []
    for name in sorted(log_dirs):
        folder = Path(name)
        record = json.loads((folder / 'result.json').read_text()) if (folder / 'result.json').exists() else None
        data = (record or {}).get('data') or expected.get(name, {})
        result.append({'label': data.get('label', folder.name), 'logs': name,
            'status': (record or {}).get('status', 'unknown'), 'result': record,
            'files': [str(p) for p in sorted(folder.iterdir()) if p.is_file()] if folder.exists() else [],
            'artifacts': [{'remote': value, 'host': str(host_path(value, bindings))}
                          for value in data.get('artifacts', [])]})
    inspection = None
    if expected:
        # Load the pipeline's own stdlib-only shared helper with its package context.
        name = '_wcs_shared_' + hashlib.sha256(str(root).encode()).hexdigest()[:16]
        if name not in sys.modules:
            spec = importlib.util.spec_from_file_location(name, root / 'shared/__init__.py',
                submodule_search_locations=[str(root / 'shared')])
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
        helper = importlib.import_module(name + '.lib_job_log')
        inspection = helper.inspect_logs(expected)
    return {'directory': str(root), 'jobs': result, 'expected_logs': list(expected), 'inspection': inspection}


def evaluation_inputs(settings, directory):
    """Discover explicit artifacts of registered experiments, including released sources."""
    from wcs_recipe.assembly import load_experiment
    target = load_experiment(Path(directory) / 'experiment.yaml')
    website = (target.get('metadata') or {}).get('website')
    result = {'infer': [], 'testsuite': []}
    for batch in registered_workspaces(settings)['batches']:
        root = Path(batch['directory'])
        if not (root / 'experiment.yaml').is_file():
            continue
        definition = load_experiment(root / 'experiment.yaml')
        metadata = definition.get('metadata') or {}
        if metadata.get('website') != website:
            continue
        if metadata.get('purpose') == 'infer':
            record = root / 'artifacts/containers/sandbox/agent/commit.json'
            if not record.is_file():
                continue
            commit = json.loads(record.read_text())
            if commit.get('state') != 'committed':
                continue
            if any(m.get('target') in ('/workspace', '/results', '/') for m in commit.get('mounts_excluded', [])):
                continue
            outcome = root / 'artifacts/inference/result.json'
            execution = json.loads(outcome.read_text()) if outcome.is_file() else {}
            model = execution.get('model') or next((provider + '/' + name
                for provider, data in definition.get('providers', {}).items()
                for name in data.get('models', {})), '')
            result['infer'].append({'value': str(root), 'label': ' · '.join(filter(None,
                (metadata.get('title') or website, model, metadata.get('note'), commit.get('created_at')))),
                'image_id': commit['image_id'], 'state': execution.get('state'), 'record': str(record)})
        for record in sorted((root / 'published').glob('*/publication.json')):
            origin = json.loads(record.read_text())
            published_at = origin.get('published_at') or datetime.fromtimestamp(record.stat().st_mtime, timezone.utc).isoformat()
            timestamp = datetime.fromisoformat(published_at).astimezone().strftime('%Y-%m-%d %H:%M:%S %z')
            result['testsuite'].append({'value': str(record.parent),
                'label': (metadata.get('title') or website or '') + ' · ' + timestamp,
                'published_at': published_at, 'identity': origin['identity'], 'golden_run': origin['golden_run']})
    result['testsuite'].sort(key=lambda item: datetime.fromisoformat(item['published_at']), reverse=True)
    return result


def evaluation_artifacts(directory):
    """Read completed/failed evidence without launching or replaying a workflow."""
    root = Path(directory)
    return {'commits': [json.loads(path.read_text()) for path in sorted((root/'artifacts/containers').glob('*/*/commit.json'))],
            'inference': json.loads((root/'artifacts/inference/result.json').read_text())
                if (root/'artifacts/inference/result.json').is_file() else None,
            'evaluations': [json.loads(path.read_text()) for path in sorted((root/'workspace/evaluations').glob('*/result.json'))]}
