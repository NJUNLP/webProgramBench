"""Compose-driven restoration; Docker effects are delegated to WCS operations."""
from contextlib import asynccontextmanager
import asyncio
from datetime import datetime,timezone
import fcntl
import json
import os
from pathlib import Path
import shlex
import time
from typing import Annotated

import sys
_repo = str(Path(__file__).resolve().parents[2])
if _repo not in sys.path:
    sys.path.insert(0, _repo)

from anyio import CancelScope
from prefect import flow,get_run_logger,task
from prefect.cache_policies import NO_CACHE
from prefect.context import FlowRunContext
from prefect.utilities.asyncutils import run_sync_in_worker_thread
from wcs_cli import current_settings
from wcs_exp import operations
from wcs_exp.models import resolve
from wcs_exp.workflow_runtime import runtime
from wcs_exp.workflow_metadata import display,parameter
from wcs_exp.workflow_tasks import execute
from wcs_recipe.assembly import assemble_experiment,export_assembly
from wcs_recipe.yaml_io import load_yaml,dump_yaml
from wcs_resource_manager.compose_render import render_compose
from wcs_resource_manager.workspace import Workspace

REPO=Path(__file__).resolve().parents[2]
Infer=Annotated[str,parameter(widget='infer',label_key='fields.infer_directory')]
CANDIDATE_START_FAILED = 'candidate_start_failed'

HTTP_PROBE = '''import json
import urllib.error
import urllib.request

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def http_status(url):
    try:
        with opener.open(url) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except (urllib.error.URLError, ConnectionError):
        return None
'''

LOCAL_PROBE = HTTP_PROBE + '''
import os
from pathlib import Path
import sys
import time

root = Path('/workspace/.wcs-judge')
pid = int((root / 'website.pid').read_text())
while True:
    status = http_status('http://127.0.0.1:18000/')
    if status is not None:
        break
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        try:
            with (root / 'start.stderr.log').open('rb') as log:
                size = log.seek(0, 2)
                log.seek(max(0, size - 8192))
                sys.stderr.write(log.read().decode(errors='replace'))
        except OSError:
            pass
        break
    time.sleep(0.2)
print(json.dumps(status))
'''

RUNNER_PROBE = HTTP_PROBE + '''
print(json.dumps(http_status('http://website.test:18000/')))
'''


@asynccontextmanager
async def session(directory):
    root=Path(directory).resolve()/'workspace/evaluations';root.mkdir(parents=True,exist_ok=True)
    with (root/'.session.lock').open('a+') as stream:
        while True:
            try:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:await asyncio.sleep(0.1)
        marker=root/'active.json'
        marker.write_text(json.dumps({'flow_run_id':runtime.get().root_flow_run_id,'pid':os.getpid()}))
        try:yield
        finally:marker.unlink(missing_ok=True);fcntl.flock(stream,fcntl.LOCK_UN)


def source_record(directory,service='sandbox/agent'):
    source=Path(directory).resolve()
    record=source/'artifacts/containers'/service/'commit.json'
    data=json.loads(record.read_text())
    if data['state']!='committed' or data['service']!=service or Path(data['directory']).resolve()!=source:
        raise ValueError('Not a successful source commit: '+str(record))
    for mount in data.get('mounts_excluded', []):
        if mount['target'] in ('/workspace', '/results', '/'):
            raise ValueError('This legacy commit excludes the Agent workspace or trajectory; create a new infer experiment with container-local data')
    return data



def save(root,value):
    path=Path(root)/'result.json';path.parent.mkdir(parents=True,exist_ok=True)
    operations._evidence(path,value)


def context(directory,run_directory):
    return json.loads((Path(run_directory)/'result.json').read_text())


@display(title_key='stages.judge_restore',icon='deployed_code')
@task(name='render-committed-sandbox',retries=0,cache_policy=NO_CACHE,persist_result=False)
def restore_task(directory,infer_directory,run_directory,image_id=None):
    root=Path(run_directory).resolve();root.mkdir(parents=True,exist_ok=True)
    site = load_yaml(Path(directory)/'experiment.yaml')['metadata']['website']
    source = Path(infer_directory).resolve() if infer_directory else None
    source_model = None
    if source is None:
        if not image_id:
            raise ValueError('Select an inference image or a committed inference experiment')
        # Only the local recipe supplies credentials and mounts for imported images.
        experiment = load_yaml(REPO/'experiments/infer'/site/'infer.yaml')
        hub = REPO/'experiments/infer/shared/sandbox-hub.compose.yaml'
        mounts = [dict(mount, source=str((hub.parent/mount['source']).resolve()))
                  for mount in load_yaml(hub)['services']['agent']['volumes']
                  if mount['type'] == 'bind' and mount.get('read_only')]
        commit = {'image_id': image_id, 'record': None, 'mounts_excluded': mounts}
    else:
        commit = source_record(source)
        if image_id is not None and commit['image_id'] != image_id:
            raise ValueError('Infer commit changed since this evaluation selected the image')
        experiment = load_yaml(source/'experiment.yaml')
        report = source/'artifacts/inference/result.json'
        source_model = (json.loads(report.read_text()).get('model') if report.exists() else next(
            (provider+'/'+model for provider, definition in resolve(experiment,current_settings()).providers.items()
             for model in definition.get('models',{})), None))
    if experiment['metadata']['website'] != site:
        raise ValueError('Infer and judge websites differ')
    recipe={'dependencies':{'judge':str(Path(directory).resolve())},'projects':{'sandbox':[
        str(REPO/'docker/shared/sandbox/compose.yaml'),str(REPO/'experiments/judge/shared/restored-image.compose.yaml'),
        str(REPO/'experiments/judge/shared/sandbox-judge.compose.yaml')]},
        'variables':{'restored_image':commit['image_id'],'runtime_instance':root.name},
        'database_password':experiment['database_password'],'metadata':{'website':site,'purpose':'judge-runtime'}}
    name='restore_'+root.name
    website_root=Path(directory).resolve().parent
    assembled=website_root/'assembled'/name
    rendered=website_root/name
    result={'state':'preparing','directory':str(Path(directory).resolve()),'infer_directory':str(source) if source else None,
        'image_id':commit['image_id'],'commit_record':commit['record'],'rendered':str(rendered),'assembled':str(assembled),
        'flow_run_id':runtime.get().root_flow_run_id,'run_directory':str(root),
        'created_at':datetime.now(timezone.utc).isoformat(),
        'source_model':source_model}
    save(root,result)
    assembled.parent.mkdir(parents=True,exist_ok=True)
    source_yaml=assembled.parent/(name+'.recipe.yaml')
    readonly = [dict(type='bind',source=mount['source'],target=mount['target'],read_only=True)
        for mount in commit.get('mounts_excluded', []) if mount['type']=='bind' and mount.get('read_only')]
    overlay=assembled.parent/(name+'.inputs.yaml')
    overlay.write_text(dump_yaml({'services':{
        'proxy':{'volumes':[dict(type='bind', source=str(REPO/'docker/websites'/site/'scripts/url-blacklist.txt'),
                                  target='/opt/wcs/site.txt', read_only=True)]},
        **({'agent':{'volumes':readonly}} if readonly else {}),
    }}))
    recipe['projects']['sandbox'].append(str(overlay))
    source_yaml.write_text(dump_yaml(recipe))
    result['definition']=str(source_yaml)
    save(root,result)
    export_assembly(assemble_experiment(source_yaml),assembled)
    render_compose(assembled,rendered,current_settings())
    result['state']='rendered';save(root,result)
    return result


@display(title_key='stages.judge_start_sandbox',icon='play_arrow',after=(restore_task,))
@task(name='start-restored-sandbox',retries=0,cache_policy=NO_CACHE,persist_result=False)
def start_task(directory,result):
    operations.up(result['rendered'],current_settings())
    return result


@display(top_level=False,title_key='catalog.judge_restore.title',description_key='catalog.judge_restore.description',
    icon='deployed_code',children=(restore_task,start_task),sequential=True)
@flow(name='restore-judge-sandbox',retries=0,persist_result=False)
def restore(directory:str,infer_directory:Infer,run_directory:Annotated[str,parameter(internal=True)],
            image_id:Annotated[str|None,parameter(internal=True)]=None):
    rendered=restore_task(directory,infer_directory,run_directory,image_id)
    return start_task(directory,rendered)


def models(directory):
    with Workspace(directory,current_settings(),readonly=True) as workspace:
        return workspace.capture()


def cancel_run(flow,flow_run,state):
    """Worker hook: stop only this run's application/runner, retain evidence."""
    directory=Path(flow_run.parameters['directory']).resolve()
    for path in (directory/'workspace/evaluations').glob('*/result.json'):
        result=json.loads(path.read_text())
        if result.get('flow_run_id')!=str(flow_run.id):continue
        if result.get('state')=='completed':continue
        rendered=Path(result['rendered'])
        # An interrupted render/up may not have created the application yet.
        status=operations.status(rendered,current_settings()) if rendered.exists() else {}
        agent=next((s for p in status.get('projects',[]) for s in p['services']
            if s['service']=='agent' and s.get('state')=='running'),None)
        if agent:
            code="import os,signal; from pathlib import Path\np=Path('/workspace/.wcs-judge/website.pid')\nif p.exists():\n try: os.killpg(int(p.read_text()),signal.SIGTERM)\n except ProcessLookupError: pass\n"
            operations.execute(rendered,'sandbox/agent',['bash','-c',
                'printf %s '+shlex.quote('python3 -c '+shlex.quote(code))+' | hivekit-agent shell'],current_settings())
        if (path.parent/'package').exists():
            remote='/workspace/'+path.parent.relative_to(directory/'workspace').as_posix()
            code='from shared.lib_multi import cancel; print(cancel(['+repr(remote+'/control')+']))'
            operations.execute(directory,'runner/runner',['env','PYTHONPATH='+remote+'/package','python3','-c',code],current_settings())
        result['state']='cancelled';save(path.parent,result)


def bind_dns(directory,address):
    text=(address+' website.test\n') if address else ''
    command="/bin/busybox mkdir -p /run/wcs-dns; printf %s "+shlex.quote(text)+" >/run/wcs-dns/hosts.next; /bin/busybox mv /run/wcs-dns/hosts.next /run/wcs-dns/hosts"
    execute.fn(directory,'infra/coredns',['/bin/busybox','sh','-ec',command])
    # Query actual resolver behavior instead of guessing the hosts reload delay.
    code='''import socket,time
expected=%r
while True:
 try: actual=socket.gethostbyname('website.test')
 except socket.gaierror: actual=None
 if actual==expected: break
 time.sleep(0.1)
print('DNS binding confirmed')
''' % address
    execute.fn(directory,'runner/runner',['python3','-c',code])


@display(title_key='stages.judge_dns',icon='dns')
@task(name='bind-judge-website-dns',retries=0,cache_policy=NO_CACHE,persist_result=False)
def dns_task(directory,run_directory):
    result=context(directory,run_directory)
    sandbox=models(result['rendered'])['sandbox']
    address=sandbox['services']['proxy']['networks']['hub']['ipv4_address']
    bind_dns(directory,address)
    return {'address':address,'domain':'website.test'}


@display(top_level=False,title_key='catalog.judge_dns.title',description_key='catalog.judge_dns.description',
    icon='dns',children=(dns_task,))
@flow(name='bind-judge-website',retries=0,persist_result=False)
def dns(directory:str,run_directory:Annotated[str,parameter(internal=True)]):return dns_task(directory,run_directory)


@display(title_key='stages.judge_start_application',icon='language')
@task(name='start-submitted-website',retries=0,cache_policy=NO_CACHE,persist_result=False)
def application_task(directory,run_directory):
    result=context(directory,run_directory)
    script='''set -e
cd /workspace
mkdir -p /workspace/.wcs-judge
python3 - <<'WCS_START'
from pathlib import Path
import subprocess
root=Path('/workspace/.wcs-judge')
with (root/'start.stdout.log').open('ab') as out,(root/'start.stderr.log').open('ab') as err:
    process=subprocess.Popen(['bash','/workspace/start.sh'],stdin=subprocess.DEVNULL,stdout=out,stderr=err,start_new_session=True)
(root/'website.pid').write_text(str(process.pid))
WCS_START
'''
    execute.fn(result['rendered'],'sandbox/agent',['bash','-c','printf %s '+shlex.quote(script)+' | hivekit-agent shell'])
    local = execute.fn(result['rendered'], 'sandbox/agent', ['python3', '-c', LOCAL_PROBE])
    local_status = json.loads(Path(local['stdout']).read_text())
    runner = execute.fn(directory, 'runner/runner', ['python3', '-c', RUNNER_PROBE])
    runner_status = json.loads(Path(runner['stdout']).read_text())
    if local_status is None and runner_status is None:
        result.update(reason=CANDIDATE_START_FAILED, startup_log=local['stderr'])
        save(run_directory, result)
        get_run_logger().warning('Candidate startup failed. start.sh exited and both HTTP probes failed. Scoring zero.')
        return {'started': False, 'reason': CANDIDATE_START_FAILED}
    if local_status is None or runner_status is None:
        raise RuntimeError(f'Candidate readiness probes disagree (sandbox={local_status}, runner={runner_status})')
    return {'started':True,'rendered':result['rendered'],'logs':str(Path(result['rendered'])/'results')}


@display(top_level=False,title_key='catalog.judge_application.title',description_key='catalog.judge_application.description',
    icon='language',children=(application_task,))
@flow(name='start-judge-application',retries=0,persist_result=False,on_cancellation=[cancel_run])
async def application(directory:str,run_directory:Annotated[str,parameter(internal=True)]):
    try:
        return await run_sync_in_worker_thread(application_task,directory,run_directory)
    except BaseException:
        code="import os,signal; from pathlib import Path; p=Path('/workspace/.wcs-judge/website.pid'); os.killpg(int(p.read_text()),signal.SIGTERM) if p.exists() else None"
        with CancelScope(shield=True):
            try:
                result=context(directory,run_directory)
                await run_sync_in_worker_thread(operations.execute,result['rendered'],'sandbox/agent',
                    ['bash','-c','printf %s '+shlex.quote('python3 -c '+shlex.quote(code))+' | hivekit-agent shell'],
                    current_settings())
            except Exception:
                get_run_logger().exception('Could not stop the interrupted application in %s', run_directory)
        raise


@display(title_key='stages.judge_cleanup',icon='delete_sweep')
@task(name='cleanup-judge-runtime',retries=0,cache_policy=NO_CACHE,persist_result=False)
def cleanup_task(directory,run_directory=None):
    root=Path(directory).resolve()/'workspace/evaluations'
    cleaned=[]
    paths=[Path(run_directory)/'result.json'] if run_directory is not None else sorted(root.glob('*/result.json'))
    records=[(path,json.loads(path.read_text())) for path in paths]
    if any(result['directory']!=str(Path(directory).resolve()) for _,result in records):
        raise ValueError('Judge result ownership changed')
    bind_dns(directory,None)
    for path,result in records:
        rendered=Path(result['rendered']).resolve()
        if rendered.exists():
            state=operations.status(rendered,current_settings())
            if state['reservation_state']!='released':
                if not any(dep['directory']==str(Path(directory).resolve()) for dep in state.get('dependencies', [])):
                    raise ValueError('Restored batch does not reference this judge')
                operations.destroy(rendered,current_settings())
        result['runtime_released']=True;save(path.parent,result);cleaned.append(str(rendered))
    return {'cleaned':cleaned}


@display(top_level=False,title_key='catalog.judge_release.title',description_key='catalog.judge_release.description',
    icon='delete_sweep',children=(cleanup_task,))
@flow(name='release-judge-runtime',retries=0,persist_result=False)
async def release(directory:str,run_directory:Annotated[str,parameter(internal=True)]):
    # The parent pipeline already owns the judge session lock.
    return await run_sync_in_worker_thread(cleanup_task,directory,run_directory)


@display(top_level=False,title_key='catalog.judge_cleanup.title',description_key='catalog.judge_cleanup.description',
    icon='delete_sweep',children=(cleanup_task,))
@flow(name='cleanup-judge-environment',retries=0,persist_result=False)
async def cleanup(directory:str):
    async with session(directory):
        return await run_sync_in_worker_thread(cleanup_task,directory)
