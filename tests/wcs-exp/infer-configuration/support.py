"""An isolated real sandbox and Prefect worker, owned only by this scene."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import psutil
from prefect.client.schemas.actions import WorkPoolCreate
from prefect.workers.process import ProcessWorker
from wcs_cli import load_settings
from wcs_exp import operations
from wcs_exp.prefect_config import client, prefect_context, subprocess_environment
from wcs_recipe.yaml_io import load_yaml, dump_yaml

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
sys.path.insert(0, str(REPO / 'tests'))
from workspace_support import cli, reset

spec = importlib.util.spec_from_file_location('infer_prefect_support', SCENE.parent / 'prefect-server/support.py')
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


def setup(work):
    work.mkdir(parents=True)
    server.configure(work)
    with (work / '.env').open('a') as stream:
        stream.write('WCS_RESOURCE_STATE_DIR=./state\nWCS_RESOURCE_IPV4_POOLS=10.249.240.0/20\n'
            'WCS_RESOURCE_HOST_PORT_RANGES=62400-62415\nWCS_RESOURCE_DEFAULT_SUBNET_PREFIX=28\n'
            'WCS_PREFECT_WORK_POOL=wcs-infer-test\nTEST_INFER_KEY=test-only-infer-key-sentinel\nTEST_INFER_URL=https://gateway.example.invalid/v1\n')
    definition = REPO / 'experiments/infer/ckan/infer.yaml'
    recipe = load_yaml(definition)
    for fragments in recipe['projects'].values():
        fragments[:] = [str((definition.parent / path).resolve()) for path in fragments]
    recipe['database_password'] = 'example-test-application-password'
    providers = {'fixture': {'base_url_env': 'TEST_INFER_URL',
        'api_key_env': 'TEST_INFER_KEY', 'api': 'responses',
        'models': {'example': {'modelID': 'native-model', 'metadata_model': 'example/model',
            'settings':{'temperature':0.5},'body':{'reasoning_effort':'max','thinking':{'type':'enabled'}}}}}}
    recipe['models'] = ['example']
    (work / 'experiments').mkdir(exist_ok=True)
    (work / 'experiments/models.yaml').write_text(dump_yaml({'providers': providers}))
    path = work / 'infer.yaml'
    path.write_text(dump_yaml(recipe))
    cli(SCENE, 'wcs_recipe.cli', ['assemble', str(path), '-dest', str(work / 'assembled')], 'assemble', cwd=work)
    directory = work / 'experiment'
    cli(SCENE, 'wcs_resource_manager', ['compose', 'render', str(work / 'assembled'), '-dest', str(directory)], 'render', cwd=work)
    (work / 'owned.json').write_text(json.dumps({'scene': str(SCENE), 'directory': str(directory)}))
    cli(SCENE, 'wcs_exp', ['up', str(directory)], 'up', cwd=work)
    settings = load_settings(work)
    cli(SCENE, 'wcs_exp', ['prefect', 'server', 'start', '-d', '--server-only'], 'server-start', cwd=work)
    server.ready(settings)
    with client(settings) as api:
        api.create_work_pool(WorkPoolCreate(name='wcs-infer-test', type='process',
            base_job_template=ProcessWorker.get_default_base_job_template()))
    with prefect_context(settings) as config, (work / 'worker.log').open('ab') as log:
        process = subprocess.Popen([sys.executable, '-m', 'prefect', 'worker', 'start', '--pool', 'wcs-infer-test'],
            cwd=REPO, env=subprocess_environment(config), stdout=log, stderr=log, start_new_session=True)
    (work / 'worker.json').write_text(json.dumps({'pid': process.pid, 'created': psutil.Process(process.pid).create_time()}))
    return directory, settings


def cleanup(work):
    work = Path(work)
    record = work / 'worker.json'
    if record.exists():
        data = json.loads(record.read_text())
        try:
            process = psutil.Process(data['pid'])
            if process.create_time() == data['created']:
                children = process.children(recursive=True)
                process.terminate()
                process.wait()
                psutil.wait_procs(children)
        except psutil.NoSuchProcess:
            pass
        record.unlink()
    if (work / '.env').is_file():
        settings = load_settings(work)
        server.cleanup(work)
        manifest = work / 'owned.json'
        if manifest.exists():
            data = json.loads(manifest.read_text())
            assert data['scene'] == str(SCENE) and Path(data['directory']).parent == work.resolve()
            operations.destroy(data['directory'], settings)
            manifest.unlink()
