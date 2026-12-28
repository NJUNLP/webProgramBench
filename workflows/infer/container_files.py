"""Private, short-lived transfers through existing WCS exec/copy operations."""

from contextlib import contextmanager
from pathlib import Path
import tempfile
from uuid import uuid4

from wcs_exp.workflow_tasks import execute, copy_in


@contextmanager
def staging(directory, service):
    root = Path(directory).resolve() / 'logs/workflow-tmp'
    root.mkdir(parents=True, exist_ok=True)
    remote = '/tmp/wcs-infer-' + uuid4().hex
    with tempfile.TemporaryDirectory(dir=root) as local:
        execute.fn(directory, service, ['mkdir', '-m', '700', remote])
        try:
            yield Path(local), remote
        finally:
            execute.fn(directory, service, ['rm', '-rf', remote])


def upload(directory, service, local, remote):
    copy_in.fn(directory, service, str(local), remote)


def run(directory, service, argv):
    result = execute.fn(directory, service, argv)
    return Path(result['stdout']).read_text()
