"""Discover Task manifests without a registry or a required Task dependency."""

from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace

from wcs_cli.events import emit
from wcs_cli.invocation import invoke
from wcs_exp.results import document
from wcs_resource_manager.inventory import registered_workspaces

from .commands import prepare, task_module


def available():
    return find_spec('wcs_task') is not None


def presentation(cwd, directory):
    # describe() reads and validates the manifest, including all experiment bindings.
    task = task_module().Task(Path(cwd) / directory)
    return {**task.describe(), 'title': task.directory.name}


def inventory(cwd):
    enabled = available()
    items = []
    if enabled:
        # Experiments contain large source trees, browser caches and pipeline
        # artifacts. Discover the Task area, never traverse those unrelated trees.
        for path in sorted((Path(cwd) / 'workspace/tasks').rglob('task.yaml')):
            try:
                items.append(presentation(cwd, path.parent))
            except (ValueError, OSError) as exc:
                items.append({'directory': str(path.parent), 'title': path.parent.name,
                              'experiments': {}, 'error': str(exc)})
    return {'available': enabled, 'items': items}


class ExperimentLifecycle:
    package = 'wcs-dashboard'

    def __init__(self, operation, task, settings):
        self.operation, self.settings = operation, settings
        self.args = SimpleNamespace(command_id=f'task.experiments.{operation}', directory=task['directory'])
        self.source = f'urn:wcs:{self.package}:{self.args.command_id}'
        self.targets = {}
        for role, directory in task['experiments'].items():
            self.targets.setdefault(Path(directory).resolve(), []).append(role)

    def run(self, observer=None, started=None):
        def execute(args):
            results = {}
            if self.operation == 'stop' and self.targets:
                released = {Path(batch['directory']) for batch in registered_workspaces(self.settings)['batches']
                            if batch['reservation_state'] == 'released'}
                for directory in self.targets.keys() & released:
                    results[directory] = document('stop', 'ok', {
                        'directory': str(directory), 'reservation_state': 'released', 'skipped': True,
                    })
            skipped = len(results)
            pending = [directory for directory in self.targets if directory not in results]
            total = len(pending)
            phase = f'task_experiments_{self.operation}'
            completed = 0
            while pending:
                deferred = []
                before = completed
                for directory in pending:
                    emit('progress', phase=phase, directory=str(directory), completed=completed, total=total)
                    reply = prepare('wcs-exp', [self.operation, str(directory)], self.settings.cwd,
                                    settings=self.settings).run(observer)
                    results[directory] = reply['result']
                    if reply['result']['status'] == 'ok':
                        completed += 1
                    elif self.operation == 'destroy' and any(
                        w['code'] in ('consumer_conflict', 'cleanup_blocked') for w in reply['result']['warnings']
                    ):
                        deferred.append(directory)
                # A sibling may own a consumer removed during this pass.
                # Retry only those blocked by consumers, and only after progress.
                if completed == before:
                    break
                pending = deferred

            errors = []
            experiments = []
            for directory, roles in self.targets.items():
                result = results[directory]
                experiments.append({'directory': str(directory), 'roles': roles, 'result': result})
                if result['status'] != 'ok':
                    for issue in result['errors'] + result['warnings']:
                        errors.append({'code': issue['code'],
                                       'message': f"{', '.join(roles)} · {issue['message']}"})
            emit('progress', phase=phase, completed=completed, total=total)
            count_key = 'stopped' if self.operation == 'stop' else 'destroyed'
            data = {'directory': args.directory, 'total': total, count_key: completed,
                    'experiments': experiments}
            if self.operation == 'stop':
                data['skipped'] = skipped
            return document(args.command_id, 'ok' if completed == total else 'error',
                            data, errors=errors), int(completed != total)

        result, code = invoke(self.args, execute=execute, document=document, settings=self.settings,
                              source=self.source, observer=observer, started=started)
        return {'exit_code': code, 'result': result}
