"""Resume the native Harness within one inference budget and commit its completed result."""
from contextlib import contextmanager
import fcntl
import json
from pathlib import Path, PurePosixPath
import re
import sys
import time
from typing import Annotated

from anyio import CancelScope, get_cancelled_exc_class
import jsonlines
from pydantic import Field

_repo = str(Path(__file__).resolve().parents[2])
if _repo not in sys.path:
    sys.path.insert(0, _repo)

from prefect import flow, get_run_logger, task
from prefect.cache_policies import NO_CACHE
from prefect.utilities.asyncutils import run_sync_in_worker_thread
from wcs_cli import current_settings
from wcs_exp import operations, workflow_processes
from wcs_exp.workflow_runtime import runtime
from wcs_exp.workflow_metadata import display,parameter
from wcs_exp.workflow_tasks import execute,copy_out,TaskExecutionError
from workflows.llm.openrouter import default_model
from workflows.infer.container_files import run as run_in_container, staging, upload
from workflows.infer.task_contract import TASK_README, render_agent_prompt
from wcs_recipe.yaml_io import load_yaml

Service=Annotated[str,parameter(widget='service',label_key='fields.service',advanced=True)]
InferenceTimeout=Annotated[int, Field(ge=1, le=86400),
                          parameter(label_key='fields.inference_timeout_seconds',advanced=False)]
DEFAULT_MAX_RETRIES = 10
InferenceRetries = Annotated[int, Field(ge=0),
                             parameter(label_key='inference.maxRetries', advanced=True)]
SESSION = re.compile(r'mini-[A-Za-z0-9_-]+')


def record_path(directory):
    return Path(directory).resolve()/'artifacts/inference/result.json'


def previous(directory):
    path=record_path(directory)
    if not path.exists():return None
    value=json.loads(path.read_text())
    if value.get('state')=='completed' and value.get('commit',{}).get('image_id'):
        committed=json.loads(Path(value['commit']['record']).read_text())
        if committed['image_id']==value['commit']['image_id']:
            return value
    return None  # A new explicit submission may retry; preserve its prior evidence below.


def save(directory,value):
    path=record_path(directory);path.parent.mkdir(parents=True,exist_ok=True)
    operations._evidence(path,value)


def export_trajectory(directory, value):
    trajectory = record_path(directory).parent / 'trajectory'
    trajectory.mkdir(parents=True, exist_ok=True)
    copy_out.fn(directory, value['service'], '/results/.', str(trajectory))
    value['trajectory'] = str(trajectory)
    save(directory, value)


def finish_release(directory, value):
    if value.get('state') == 'completed':
        return value
    manual = value.get('manual_commit')
    if not value.get('commit') or (value.get('state') != 'collected' and not manual):
        raise RuntimeError('The inference image must be saved before releasing its environment')
    if not value.get('trajectory'):
        try:
            export_trajectory(directory, value)
        except Exception as error:
            if not manual:
                raise
            get_run_logger().warning('Image committed. Could not export the Harness trajectory: %s', error)
    released = operations.destroy(directory, current_settings())
    value.update(state='completed', release=released)
    save(directory, value)
    return value


def cancel_run(flow,flow_run,state):
    directory=flow_run.parameters['directory']
    path=record_path(directory)
    if not path.exists():return
    value=json.loads(path.read_text())
    active = runtime.get().root_flow_run_id
    if value.get('flow_run_id') != active or value.get('state') not in ('executing','failed','unknown'):
        return
    value.update(state='cancelled')
    save(directory,value)
    reply=operations.execute(directory,value['service'],['hivekit-agent','cancel'],current_settings())
    value['cancellation']=reply
    save(directory,value)


def cancelled():
    context = runtime.get()
    return workflow_processes.marker(context.directory, context.root_flow_run_id).exists()


def checkpoint_status(directory, service, result_name=''):
    source = Path(__file__).with_name('checkpoint_status.py').read_text()
    reply = execute.fn(directory, service, ['python3', '-c', source, result_name])
    return json.loads(Path(reply['stdout']).read_text())


def result_name(execution):
    if not execution.get('stdout'):
        return ''
    with Path(execution['stdout']).open(encoding='utf-8', errors='replace') as stream:
        for row in jsonlines.Reader(stream).iter(type=dict, skip_invalid=True):
            if isinstance(row.get('results'), str):
                path = PurePosixPath(row['results'])
                if path.parent == PurePosixPath('/results') and SESSION.fullmatch(path.name):
                    return path.name
    return ''


def checkpoint_for(value, evidence):
    checkpoints = evidence['checkpoints']
    session = value.get('checkpoint')
    if session is not None:
        return session if checkpoints.get(session) else None
    candidates = set(checkpoints).difference(value['prior_checkpoints'])
    if len(candidates) == 1:
        session = candidates.pop()
        if checkpoints[session] and SESSION.fullmatch(session):
            return session
    return None


@contextmanager
def execution_lock(directory):
    record = record_path(directory)
    record.parent.mkdir(parents=True, exist_ok=True)
    with (record.parent / 'execution.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('This experiment already has an inference in progress') from error
        yield record


@display(title_key='stages.infer_execute',icon='play_arrow')
@task(name='run-native-inference',retries=0,cache_policy=NO_CACHE,persist_result=False)
def execute_task(directory, service, timeout_seconds, max_retries=DEFAULT_MAX_RETRIES, include_live_reference=True):
    with execution_lock(directory) as record:
        return execute_session(directory, service, timeout_seconds, max_retries, record, include_live_reference)


def execute_session(directory, service, timeout_seconds, max_retries, record, include_live_reference=True):
    run_id = runtime.get().root_flow_run_id
    value = json.loads(record.read_text()) if record.is_file() else None
    if value is not None:
        if value['state'] == 'timed_out' or (value.get('native_status') == 'completed'
                                              and value['state'] in ('executed', 'collected', 'completed')):
            return value
        if 'deadline' not in value:
            raise RuntimeError('This earlier inference has no saved checkpoint budget')
        service = value['service']
        value.setdefault('max_retries', max_retries)
        if value['flow_run_id'] != run_id:
            archived = record.parent / 'attempts' / value['flow_run_id'] / 'result.json'
            archived.parent.mkdir(parents=True, exist_ok=True)
            operations._evidence(archived, value)
            value['flow_run_id'] = run_id
            # An explicit continuation grants another set of retries under the original deadline.
            value['retry_limit'] = value['resumes'] + max(1, value['max_retries'])
        elif value['state'] == 'cancelled':
            return value
        value.setdefault('retry_limit', value['max_retries'])
        include_live_reference = value.get('include_live_reference', True)
        argv = None

    if not include_live_reference:
        operations.stop_project(directory, 'website', current_settings())

    if value is None:
        configured = record.parent / 'model.json'
        model_config = json.loads(configured.read_text()) if configured.is_file() else {}
        selected = model_config.get('model') or default_model(directory)
        with staging(directory, service) as (local, remote):
            prompt = local / 'agent-v2.md'
            prompt.write_text(
                render_agent_prompt(record.parent / 'task-inputs', include_live_reference=include_live_reference),
                encoding='utf-8',
            )
            upload(directory, service, prompt, f'{remote}/agent-v2.md')
            for name in ('apply_system_prompt.py', 'apply_security.py'):
                upload(directory, service, Path(__file__).with_name(name), f'{remote}/{name}')
            prefix = run_in_container(directory, service, ['/bin/sh', '-ec',
                'exec "${HIVEKIT_PYTHON_CONTROL:-/usr/bin/python3}" "$@"', 'wcs-system-prompt',
                f'{remote}/apply_system_prompt.py', f'{remote}/agent-v2.md']).strip()
        evidence = checkpoint_status(directory, service)
        if evidence.get('busy'):
            raise RuntimeError('HiveKit is already running in this container')
        value = {'state': 'executing', 'service': service, 'flow_run_id': run_id,
                 'model': selected, 'deadline': time.time() + timeout_seconds,
                 'prior_checkpoints': sorted(evidence['checkpoints']), 'resumes': 0,
                 'max_retries': max_retries, 'retry_limit': max_retries,
                 'include_live_reference': include_live_reference}
        if 'harness_instructions_enabled' in model_config:
            value['harness_instructions_enabled'] = model_config['harness_instructions_enabled']
        argv = ['hivekit-agent', 'run', '--task', TASK_README, '--timeout', str(timeout_seconds)]
        if prefix:
            argv.extend(['--system-message-file', prefix])

    instructions = value.get('harness_instructions_enabled')
    while not cancelled():
        if argv is None:
            if value['deadline'] - time.time() < 1:
                value.update(state='timed_out', reason='budget-exhausted')
                break
            evidence = checkpoint_status(directory, service)
            if evidence.get('busy'):
                raise RuntimeError('The original HiveKit attempt is still running')
            checkpoint = checkpoint_for(value, evidence)
            if not checkpoint:
                value.update(state='failed', reason='no-usable-checkpoint')
                break
            value['checkpoint'] = checkpoint
            if value['resumes'] >= value['retry_limit']:
                value.update(state='failed', reason='retry-limit-exhausted')
                break
            # Supply the WCS remainder explicitly. Native resume falls back to
            # 1800 seconds when a checkpoint reports an exhausted budget.
            remaining = int(value['deadline'] - time.time())
            if remaining < 1:
                value.update(state='timed_out', reason='budget-exhausted')
                break
            value['resumes'] += 1
            argv = ['hivekit-agent', 'resume', '--session', checkpoint, '--timeout', str(remaining),
                    '--no-system-message']
        value.update(state='executing', reason=None)
        save(directory, value)
        try:
            if instructions is not None:
                argv = ['env', f'HIVEKIT_HARNESS_INSTRUCTIONS_ENABLED={instructions}', *argv]
            execution = execute.fn(directory, service, argv)
        except TaskExecutionError as error:
            execution = error.data
        value.update(execution=execution, exit_code=execution.get('process_exit_code'))
        if cancelled():
            break
        evidence = checkpoint_status(directory, service, result_name(execution))
        if evidence.get('busy'):
            value.update(state='unknown', reason='hivekit-still-running')
            break
        native = evidence.get('native', {})
        status = native.get('status')
        value['native_status'] = status
        if status == 'completed':
            value.update(state='executed')
            break
        if status == 'cancelled':
            value.update(state='cancelled', reason='hivekit-cancelled')
            break
        if status == 'timeout' and int(value['deadline'] - time.time()) < 1:
            value.update(state='timed_out', reason='hivekit-timeout')
            break
        if value['resumes'] and value['deadline'] - time.time() > 1:
            time.sleep(1)
        argv = None
    if cancelled():
        value.update(state='cancelled', reason='workflow-cancelled')
    save(directory, value)
    return value


@display(top_level=False,title_key='catalog.infer_execution.title',description_key='catalog.infer_execution.description',
    icon='play_arrow',children=(execute_task,))
@flow(name='execute-inference',retries=0,persist_result=False,on_cancellation=[cancel_run])
async def run(directory:str,service:Service='sandbox/agent',timeout_seconds:InferenceTimeout=21600,
              max_retries:InferenceRetries=DEFAULT_MAX_RETRIES,
              include_live_reference: Annotated[bool, parameter(label_key='inference.includeLiveReference')] = True):
    try:
        return await run_sync_in_worker_thread(
            execute_task, directory, service, timeout_seconds, max_retries, include_live_reference,
        )
    except get_cancelled_exc_class():
        with CancelScope(shield=True):
            await run_sync_in_worker_thread(execute.fn,directory,service,['hivekit-agent','cancel'])
        raise


def commit_container(directory, service):
    root = Path(directory).resolve()
    website = load_yaml(root / 'experiment.yaml')['metadata']['website']
    image = f'wcs/infer-result/{website}/{root.name}'.lower()
    return operations.commit(directory, service, current_settings(), image=image)


def manual_commit(directory):
    with execution_lock(directory) as record:
        try:
            value = json.loads(record.read_text())
        except FileNotFoundError:
            value = {}
        if cancelled():
            raise RuntimeError('Manual commit was cancelled')
        if value.get('commit'):
            return finish_release(directory, value)
        service = value.setdefault('service', 'sandbox/agent')
        result = ''
        try:
            result = result_name(value.get('execution') or {})
            if result:
                source = Path(__file__).with_name('preserve_failed_trajectory.py').read_text()
                execute.fn(directory, service, ['python3', '-c', source, result])
        except Exception as error:
            get_run_logger().warning('Could not recover the Harness trajectory: %s', error)
        if cancelled():
            raise RuntimeError('Manual commit was cancelled')
        artifact = commit_container(directory, service)
        value.update(state='collected', commit=artifact, container_workspace='/workspace', container_results='/results',
                     manual_commit={'flow_run_id': runtime.get().root_flow_run_id, 'result': result})
        save(directory, value)
        return finish_release(directory, value)


@display(title_key='stages.infer_commit',icon='inventory_2')
@task(name='save-inference-container',retries=0,cache_policy=NO_CACHE,persist_result=False)
def collect_task(directory,service):
    value=json.loads(record_path(directory).read_text())
    if value.get('native_status') != 'completed' or value['state'] not in ('executed', 'collected', 'completed'):
        raise RuntimeError('HiveKit did not complete normally; inference environment retained')
    if value['state'] == 'completed':
        return value
    if cancelled():
        raise RuntimeError('Inference was cancelled before saving the result')
    if value['state'] == 'collected':
        return finish_release(directory, value)
    service = value['service']
    operations.stop(directory,current_settings())
    artifact=commit_container(directory,service)
    value.update(state='collected',commit=artifact,
                 container_workspace='/workspace',container_results='/results')
    save(directory,value)
    return finish_release(directory, value)


@display(top_level=False,title_key='catalog.infer_collect.title',description_key='catalog.infer_collect.description',
    icon='inventory_2',children=(collect_task,))
@flow(name='collect-inference-result',retries=0,persist_result=False)
def collect(directory:str,service:Service='sandbox/agent'):
    return collect_task(directory,service)
