"""Recover a HiveKit mini trajectory through the native redacting publisher."""

import json
import os
from pathlib import Path
import re
import runpy
import sys


def preserve(result, private=Path('/run/hivekit-agent-private'), results=Path('/results')):
    if not re.fullmatch(r'mini-[A-Za-z0-9_-]+', result):
        raise ValueError('Invalid HiveKit result directory')
    output = results / result / 'trajectory.json'
    if output.is_file() and output.stat().st_size:
        return  # A native publisher already sanitized this result.

    session = private / result
    source = max(session.glob('hivekit-mini.*/trajectory.json'), key=lambda path: path.stat().st_mtime_ns,
                 default=None)
    if source is None:
        return

    runtime = Path('/opt/hivekit/runtime/agent')
    sys.path.insert(0, str(runtime))
    from entrypoint import merged_model_config, saved_override

    os.environ['HIVEKIT_MODEL_SECRET_JSON'] = json.dumps(merged_model_config(saved_override()))
    os.environ['HIVEKIT_REDACT_FILE'] = str(session / 'redact.json')
    publisher = Path('/opt/hivekit/harness/mini-swe-agent/executor/publish-output.py')
    output.parent.mkdir(parents=True, exist_ok=True)
    runpy.run_path(str(publisher))['publish'](source, output, 'json')
    owner = output.parent.stat()
    os.chown(output, owner.st_uid, owner.st_gid)


if __name__ == '__main__':
    preserve(sys.argv[1])
