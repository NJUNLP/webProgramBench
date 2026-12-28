"""Only this scene's consumers, providers, submitted test images and outputs."""
import argparse
import json
import os
import signal
import psutil
from pathlib import Path
from wcs_cli import load_settings
from wcs_exp import operations,prefect_server
from importlib.util import spec_from_file_location, module_from_spec
from support import SCENE
from managed_docker_support import reset_managed
from workspace_support import reset

if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('-f', action='store_true', help='also remove test-only images (public judge/ground/hivekit images retained)')
    parser.parse_args()
    for manifest in (SCENE/'output').rglob('managed-test.json'):
        work=manifest.parent
        settings=load_settings(work)
        worker_record=work/'worker.json'
        if worker_record.exists():
            owner=json.loads(worker_record.read_text())
            try:
                process=psutil.Process(owner['pid'])
                if process.create_time()==owner['created']:
                    os.killpg(process.pid,signal.SIGTERM)
                    process.wait()
            except psutil.NoSuchProcess:
                pass
            worker_record.unlink()
        if settings.values.get('PREFECT_HOME'):
            assert Path(settings.values['PREFECT_HOME']).is_relative_to(work.resolve())
            prefect_server.stop(settings)
        # Runtime experiments are peers. Only explicit records of this owned
        # test judge authorize their cleanup; directory nesting grants nothing.
        judge=work/'judge'
        for evidence in (judge/'workspace/evaluations').glob('*/result.json'):
            data=json.loads(evidence.read_text())
            assert data['directory']==str(judge.resolve())
            runtime=Path(data['rendered'])
            assert runtime.is_relative_to(work.resolve())
            if runtime.exists():
                state=operations.status(runtime,settings)
                if state['reservation_state']!='released':operations.destroy(runtime,settings)
    reset_managed(SCENE)
    spec=spec_from_file_location('commit_reset',SCENE.parent/'container-commit/reset.py')
    helper=module_from_spec(spec);spec.loader.exec_module(helper)
    helper.reset_images(SCENE)
    reset(SCENE)
