"""Read the native supervisor and checkpoint evidence inside the sandbox."""

import fcntl
import json
from pathlib import Path
import sqlite3
import sys


def ready(directory):
    if not (directory / 'task.md').is_file():
        return False
    if not (directory / 'hivekit-session.json').is_file():
        return False
    harness = json.loads((directory / 'hivekit-session.json').read_text()).get('harness')
    if harness == 'mini-swe-agent':
        return (directory / 'latest.json').is_file()
    if harness == 'opencode':
        database = directory / 'xdg/data/opencode/opencode-harness.db'
        if not database.is_file():
            return False
        with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True) as connection:
            return connection.execute('SELECT 1 FROM session LIMIT 1').fetchone() is not None
    if harness == 'pi':
        return any((directory / 'pi-sessions').rglob('*.jsonl'))
    return False


def inspect(result_name):
    lock = Path('/run/hivekit-agent-private/session.lock')
    if lock.is_file():
        with lock.open('rb') as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {'busy': True}

    checkpoints = {}
    for directory in Path('/checkpoints').glob('mini-*'):
        if directory.is_dir():
            try:
                checkpoints[directory.name] = ready(directory)
            except (OSError, ValueError, sqlite3.Error):
                checkpoints[directory.name] = False

    evidence = {'checkpoints': checkpoints}
    if result_name:
        result = Path('/results') / result_name / 'trajectory.json'
        try:
            status = json.loads(result.with_suffix('.json.status').read_text())
        except (OSError, ValueError):
            status = {}
        if status.get('status') == 'completed' and not (result.is_file() and result.stat().st_size):
            status = {}
        evidence['native'] = status
    return evidence


if __name__ == '__main__':
    print(json.dumps(inspect(sys.argv[1])))
