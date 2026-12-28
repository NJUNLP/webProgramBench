#!/usr/bin/env python3
"""Release this scene's dedicated worker and Prefect server."""

import json
from pathlib import Path
import sys

import psutil

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from task_support import server_mechanics
from workspace_support import reset
from wcs_cli import load_settings
from wcs_exp import workflow


if __name__ == '__main__':
    work = SCENE / 'output/manual'
    record = work / 'worker.json'
    if (work / '.env').is_file():
        settings = load_settings(work)
        assert settings.require('PREFECT_SERVER_DATABASE_CONNECTION_URL') == f'sqlite+aiosqlite:///{work / "fixture.db"}'
        for run in workflow.list_runs(settings, limit=None)['runs']:
            if run['state_type'] not in {'COMPLETED', 'FAILED', 'CANCELLED', 'CRASHED'}:
                workflow.cancel(run['run_id'], settings)
    if record.is_file():
        worker = json.loads(record.read_text())
        try:
            process = psutil.Process(worker['pid'])
            if process.create_time() == worker['created']:
                process.terminate()
                process.wait(timeout=30)
        except psutil.NoSuchProcess:
            pass
    if (work / '.env').is_file():
        server_mechanics().cleanup(work)
    reset(SCENE)
