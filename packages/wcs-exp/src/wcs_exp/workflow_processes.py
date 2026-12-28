"""Terminate Docker exec families by native run evidence, including detached children."""

import json
import fcntl
import os
from pathlib import Path

from docker.errors import APIError, NotFound
from wcs_cli import emit
from wcs_resource_manager.connection import docker_connection
from wcs_resource_manager.ledger import ResourceError

TOKEN = 'WCS_EXECUTION_ID'


def execution_context(directory, events):
    """The adapter owns exec evidence, including library and child-CLI calls."""
    from .workflow_runtime import runtime
    context = runtime.get(None)
    values = dict(events)
    run_id = values.get('flow_run_id') or (context.root_flow_run_id if context else os.environ.get('WCS_WORKFLOW_RUN_ID'))
    if not run_id:
        return Path(directory), values
    values['flow_run_id'] = run_id
    owner = context.directory if context else os.environ.get('WCS_WORKFLOW_DIRECTORY', directory)
    return Path(owner), values

# No Python/WCS installation is required in the target image. Stop parents
# before discovering descendants, then kill the frozen families. Matching the
# inherited execution token also finds children that have reparented to init.
STOP = r'''
set -eu
if [ "$0" = wcs-cancel-busybox ]; then
    awk() { /bin/busybox awk "$@"; }
    grep() { /bin/busybox grep "$@"; }
    tr() { /bin/busybox tr "$@"; }
    kill() { /bin/busybox kill "$@"; }
    sleep() { /bin/busybox sleep "$@"; }
fi
for utility in awk grep tr kill sleep; do
    command -v "$utility" >/dev/null || { printf 'Missing process-control utility: %s\n' "$utility" >&2; exit 1; }
done
identity() {
    [ -r "/proc/$1/stat" ] || return 1
    awk '{sub(/^.*\) /, ""); print $20 ":" $1 ":" $2}' "/proc/$1/stat" 2>/dev/null
}
selected=""
while :; do
    added=0
    for proc in /proc/[0-9]*; do
        pid=${proc##*/}
        [ "$pid" != 1 ] && [ "$pid" != "$$" ] || continue
        info=$(identity "$pid") || continue
        start=${info%%:*}; rest=${info#*:}; state=${rest%%:*}; parent=${rest#*:}
        [ "$state" != Z ] || continue
        case " $selected " in *" $pid:$start "*) continue;; esac
        match=0
        for key do
            case "$key" in
                p:"$pid":"$start") match=1;;
                e:*)
                    if [ -r "$proc/environ" ] && tr '\000' '\n' < "$proc/environ" 2>/dev/null |
                        grep -Fx -- "WCS_EXECUTION_ID=${key#e:}" >/dev/null; then match=1; fi;;
            esac
        done
        if [ "$match" = 0 ]; then
            pinfo=$(identity "$parent") || pinfo=""
            pstart=${pinfo%%:*}
            case " $selected " in *" $parent:$pstart "*) match=1;; esac
        fi
        if [ "$match" = 1 ]; then
            kill -STOP "$pid" 2>/dev/null || continue
            selected="$selected $pid:$start"
            added=1
        fi
    done
    [ "$added" = 1 ] || break
done
for entry in $selected; do
    pid=${entry%%:*}; expected=${entry#*:}
    info=$(identity "$pid") || continue
    [ "${info%%:*}" = "$expected" ] || continue
    kill -KILL "$pid" 2>/dev/null || {
        info=$(identity "$pid") || continue
        case "$info" in "$expected":Z:*) continue;; esac
        exit 1
    }
done
# A successful kill request alone is insufficient: wait for actual exit.
for entry in $selected; do
    pid=${entry%%:*}; expected=${entry#*:}
    while info=$(identity "$pid"); do
        [ "${info%%:*}" = "$expected" ] || break
        case "$info" in "$expected":Z:*) break;; esac
        sleep 0.05
    done
done
set -- $selected
printf 'terminated=%s\n' "$#"
'''


def _stop_family(api, container, keys):
    def execute(shell, name):
        handle = api.exec_create(container, [*shell, '-c', STOP, name, *sorted(keys)], user='0')
        return api.exec_start(handle['Id']), api.exec_inspect(handle['Id'])

    missing_shell = b'exec: "sh": executable file not found'
    try:
        output, state = execute(['sh'], 'wcs-cancel')
    except APIError as exc:
        if missing_shell not in str(exc.explanation).encode():
            raise
    else:
        # On an attached exec stream Docker can return the OCI error as output.
        if state['ExitCode'] == 0 or missing_shell not in output:
            return output, state
    return execute(['/bin/busybox', 'sh'], 'wcs-cancel-busybox')


def marker(directory, run_id):
    return Path(directory) / 'logs/workflows' / str(run_id) / 'cancelled'


def receipt(root):
    path = marker(root.parameters['directory'], root.id).with_name('cancellation.json')
    return json.loads(path.read_text()) if path.is_file() else {'confirmed': False, 'executions': [], 'containers': []}


def mark(root):
    path = marker(root.parameters['directory'], root.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


def check(directory, context):
    from .workflow_runtime import runtime
    current = runtime.get(None)
    if current and current.cancelling:
        return  # Trusted native cancellation hooks may issue cleanup commands.
    run_id = context.get('flow_run_id')
    if run_id and marker(directory, run_id).exists():
        raise ResourceError('workflow_cancelled', f'Workflow {run_id} was cancelled; no new exec will be started')


def terminate(root):
    """Idempotent cleanup, usable by CLI and the worker after process termination."""
    mark(root)
    # The CLI and native worker may cancel concurrently. Serialize cleanup of
    # this run only, using the existing marker as the lock file.
    with marker(root.parameters['directory'], root.id).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _terminate(root)


def _terminate(root):
    directory = Path(root.parameters['directory'])
    records = []
    for path in directory.glob('logs/exec/*/attempt.json'):
        value = json.loads(path.read_text())
        if value.get('workflow', {}).get('flow_run_id') == str(root.id) and value.get('exec_id'):
            records.append(value)
    report = {'confirmed': False, 'executions': [], 'containers': []}
    receipt = marker(directory, root.id).with_name('cancellation.json')
    from .operations import _evidence
    _evidence(receipt, report)
    if not records:
        report['confirmed'] = True
        _evidence(receipt, report)
        return report
    connection = docker_connection().client()
    try:
        groups = {}
        for value in records:
            try:
                actual = connection.api.exec_inspect(value['exec_id'])
            except NotFound:
                # Engine may discard exec metadata while detached descendants
                # still exist. The inherited token remains sufficient evidence.
                actual = {}
                if not value.get('execution_token'):
                    try:
                        alive = connection.containers.get(value['container_id']).attrs['State']['Running']
                    except NotFound:
                        alive = False
                    if alive:
                        raise ResourceError('cancellation_unconfirmed', 'Legacy exec metadata is missing on a running container', data=report)
                    continue
            group = groups.setdefault(value['container_id'], {'keys': set(), 'executions': []})
            group['executions'].append(value['exec_id'])
            if value.get('execution_token'):
                group['keys'].add('e:' + value['execution_token'])
            if actual.get('Running'):
                # Engine reports host PIDs. NSpid provides the same process's
                # container PID; starttime protects the legacy PID-only path.
                proc = Path('/proc') / str(actual['Pid'])
                try:
                    status = proc.joinpath('status').read_text()
                    pid = next(line.split()[-1] for line in status.splitlines() if line.startswith('NSpid:'))
                    started = proc.joinpath('stat').read_text().rsplit(')', 1)[1].split()[19]
                    group['keys'].add(f'p:{pid}:{started}')
                except (OSError, StopIteration):
                    if not value.get('execution_token'):
                        raise ResourceError('cancellation_unconfirmed', 'Cannot identify the running legacy Docker exec', data=report)
        for container, group in groups.items():
            if not group['keys']:
                continue
            emit('progress', phase='workflow.cancel.processes', container_id=container)
            try:
                if not connection.containers.get(container).attrs['State']['Running']:
                    report['containers'].append({'container_id': container, 'result': 'container stopped'})
                    continue
                output, completed = _stop_family(connection.api, container, group['keys'])
                if completed['ExitCode'] != 0:
                    raise ResourceError('cancellation_unconfirmed', output.decode(errors='replace'), data=report)
            except NotFound:
                continue  # Removed container has no surviving processes.
            report['containers'].append({'container_id': container, 'result': output.decode(errors='replace').strip()})
            for identity in group['executions']:
                try:
                    actual = connection.api.exec_inspect(identity)
                except NotFound:
                    actual = {'Running': False, 'ExitCode': None}
                report['executions'].append({'exec_id': identity, 'running': actual['Running'], 'exit_code': actual.get('ExitCode')})
                if actual['Running']:
                    raise ResourceError('cancellation_unconfirmed', f'Docker exec {identity} is still running', data=report)
        report['confirmed'] = True
        return report
    except Exception as error:
        report['error'] = str(error)
        raise
    finally:
        connection.close()
        _evidence(receipt, report)
