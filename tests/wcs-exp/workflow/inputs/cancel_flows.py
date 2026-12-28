"""No business cancellation hooks: the framework must own the exec family."""
import shlex
import subprocess
import sys
from prefect import flow
from wcs_exp.workflow_tasks import execute


@flow
def leaf(directory: str, marker: str, mode: str):
    orphan = 'sh -c ' + shlex.quote('while :; do sleep 1; done')
    orphan += ' </dev/null >/dev/null 2>&1 & echo $! > /work/' + marker + '.child.pid'
    command = 'setsid sh -c ' + shlex.quote(orphan) + ' </dev/null >/dev/null 2>&1; '
    command += 'touch /work/' + marker + '.started; '
    command += 'while [ ! -e /work/' + marker + '.release ]; do sleep .1; done'
    if mode == 'library':
        from wcs_exp import operations
        from wcs_cli import current_settings
        operations.execute(directory, 'main/left', ['sh', '-c', command], current_settings())
    elif mode == 'cli':
        subprocess.run([sys.executable, '-m', 'wcs_exp', 'exec', directory, 'main/left',
            '--', 'sh', '-c', command], check=True)
    else:
        execute(directory, 'main/left', ['sh', '-c', command])


@flow
def root(directory: str, marker: str, mode: str = 'task', target: str | None = None):
    return leaf(target or directory, marker, mode)
