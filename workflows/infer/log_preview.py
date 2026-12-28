"""Bounded previews of the public HiveKit logs for one inference attempt."""

import json
from pathlib import Path

from docker.errors import NotFound
from rich.text import Text
from wcs_exp.files import ContainerFiles, content_bytes
from wcs_resource_manager.ledger import ResourceError
from workflows.infer.execution import result_name


LOG_NAME = 'trajectory.json.log'
PAGE_BYTES = 64 * 1024


def result_sessions(task_directory, directory, run_id):
    # Native run/resume commands print the individual result directory.
    # Checkpoint probes, model configuration and other execs share this log area.
    logs = task_directory / 'logs/exec'
    sessions = {}
    for path in logs.glob('*/attempt.json'):
        try:
            attempt = json.loads(path.read_text())
            if (attempt.get('directory') == str(directory)
                    and attempt.get('service') == 'sandbox/agent'
                    and attempt.get('workflow', {}).get('flow_run_id') == str(run_id)):
                stdout = path.with_name('stdout.log')
                name = result_name({'stdout': str(stdout)})
                if name:
                    sessions[name] = path.stat().st_mtime_ns
        except FileNotFoundError:
            continue
    return [{'id': name, 'ordinal': index} for index, name in
            enumerate(sorted(sessions, key=lambda name: (sessions[name], name)), 1)]


def bounds(size, end):
    end = size if end is None else min(size, end)
    return max(0, end - PAGE_BYTES), end


def page(content, size, start, end):
    return {'content': Text.from_ansi(content.decode('utf-8', errors='replace')).plain,
            'older_end': start or None,
            'newer_end': min(end + PAGE_BYTES, size) if end < size else None}


def read_log(directory, session, end, settings):
    local = directory / 'artifacts/inference/trajectory' / session / LOG_NAME
    if local.is_file() and local.resolve() == local:
        with local.open('rb') as log:
            size = log.seek(0, 2)
            start, end = bounds(size, end)
            log.seek(start)
            return page(log.read(end - start), size, start, end)
    remote = f'/results/{session}'
    try:
        with ContainerFiles(directory, 'sandbox/agent', settings) as files:
            entries = files.list(remote)['entries']
            log = next((entry for entry in entries if entry['name'] == LOG_NAME and entry['type'] == 'file'), None)
            if log is not None:
                size = log['size']
                start, end = bounds(size, end)
                data = files.read(f'{remote}/{LOG_NAME}', offset=start, size=end - start)
                return page(content_bytes(data), size, start, end)
    except NotFound:
        pass
    except ResourceError as error:
        if error.code not in {'reservation_not_found', 'invalid_reservation_state', 'unknown_service', 'file_read_failed'}:
            raise
    return {'content': None, 'older_end': None, 'newer_end': None}


def preview(task_directory, directory, run_id, session, end, settings):
    sessions = result_sessions(task_directory, directory, run_id)
    if session is not None and session not in {row['id'] for row in sessions}:
        raise ValueError('Harness result does not belong to this inference attempt')
    selected = session or (sessions[-1]['id'] if sessions else None)
    return {'sessions': sessions, 'session': selected,
            **(read_log(directory, selected, end, settings) if selected else
               {'content': None, 'older_end': None, 'newer_end': None})}
