"""Read-only views of the existing ledger, independent of directory naming."""

from pathlib import Path

from .connection import docker_connection
from .ledger import DATABASE_URL, ResourceError, local_identity, open_ledger


def registered_workspaces(settings):
    if not settings.values.get('WCS_RESOURCE_STATE_DIR'):
        return {'configured': False, 'batches': [], 'resources': [], 'borrowings': [], 'policy': None}
    state = settings.path('WCS_RESOURCE_STATE_DIR')
    if not settings.values.get(DATABASE_URL) and not (state / 'ledger.sqlite3').is_file():
        return {'configured': True, 'batches': [], 'resources': [], 'borrowings': [], 'policy': None}
    engine = docker_connection().client()
    ledger = None
    try:
        try:
            ledger = open_ledger(settings, local_identity(engine), readonly=True)
        except ResourceError as exc:
            if exc.code != 'reservation_not_found':
                raise
            return {'configured': True, 'batches': [], 'resources': [], 'borrowings': [], 'policy': None}
        with ledger.transaction(readonly=True):
            resources, uses = ledger.graph()
            registered = ledger.batches()
            consumers = ledger.consumer_blockers_by_workspace(registered)
            batches = [{'directory': b['workspace'], 'reservation_state': b['phase'],
                        'projects': b.get('projects', []), 'exists': Path(b['workspace']).is_dir(),
                        'dependencies': b.get('dependencies', {}), 'consumers': consumers.get(b['workspace'], [])}
                       for b in registered]
            policy = ledger.policy()
        return {'configured': True, 'batches': batches, 'resources': resources,
                'borrowings': uses, 'policy': policy}
    finally:
        if ledger:
            ledger.close()
        engine.close()
