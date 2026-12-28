"""Prepare public interface facts, never the implementation or test oracle."""
import json
from pathlib import Path
import shutil
from typing import Annotated
import sys
_repo = str(Path(__file__).resolve().parents[2])
if _repo not in sys.path:
    sys.path.insert(0, _repo)

from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from wcs_cli import current_settings
from wcs_exp.workflow_metadata import display, parameter
from wcs_exp.workflow_tasks import copy_in, execute
from wcs_recipe.yaml_io import load_yaml
from workflows.infer.container_files import staging
from workflows.infer.task_contract import (
    DATABASE_CONTRACTS, ENDPOINTS, TASK_DIRECTORY, TASK_README, convert_endpoints, convert_schema,
)
from workflows.testsuite.export import run as export_inputs
from workflows.pipelines.parameters import parameters_for, invoke

Export = parameters_for(export_inputs, 'Export', __name__)


@display(title_key='stages.prepare_infer_task', icon='description')
@task(name='prepare-inference-task', retries=0, cache_policy=NO_CACHE, persist_result=False)
def prepare_task(directory: str, service: str, include_endpoints: bool = True,
                 include_database_contracts: bool = True):
    root = Path(directory).resolve()
    website = load_yaml(root/'experiment.yaml')['metadata']['website']
    source = current_settings().cwd/'docker/websites'/website/'task'
    if not (source/'README.md').is_file():
        raise FileNotFoundError(f'Inference task README is missing: {source / "README.md"}')
    exported = root / 'exports'
    target = root / 'artifacts/inference/task-inputs'
    target.mkdir(parents=True, exist_ok=True)
    filenames = ['accounts.json']
    contracts = (
        (include_endpoints, ENDPOINTS, ENDPOINTS, convert_endpoints),
        (include_database_contracts, 'schema.json', DATABASE_CONTRACTS, convert_schema),
    )
    for enabled, source_name, target_name, convert in contracts:
        output = target / target_name
        if enabled:
            document = convert(json.loads((exported / source_name).read_text(encoding='utf-8')))
            output.write_text(json.dumps(document, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            filenames.append(target_name)
        else:
            output.unlink(missing_ok=True)
    (target/'schema.json').unlink(missing_ok=True)
    accounts = exported/'provided_resource_values.json'
    (target/'accounts.json').write_bytes(accounts.read_bytes() if accounts.is_file() and accounts.read_text().strip() else b'{"resources":{}}\n')
    task_snapshot = target.parent / 'task'
    with staging(directory, service) as (local, remote):
        remote_inputs = f'{remote}/task-inputs'
        remote_task = f'{remote}/task'
        execute.fn(directory, service, ['mkdir', remote_inputs])
        for name in filenames:
            copy_in.fn(directory, service, str(target/name), f'{remote_inputs}/{name}')
        task_copy = local / 'task'
        shutil.copytree(source, task_copy, symlinks=True)
        copy_in.fn(directory, service, str(task_copy), remote_task)
        # docker cp can preserve restrictive source modes under a different UID.
        execute.fn(directory, service, ['chmod', '-R', 'a+rwX', '--', remote_inputs, remote_task])
        execute.fn(directory, service, ['/bin/sh', '-ec',
            'rm -rf -- "$3" "$4"; mv -- "$1" "$3"; mv -- "$2" "$4"',
            'wcs-site-task', remote_inputs, remote_task, '/workspace/task-inputs', TASK_DIRECTORY])
        if task_snapshot.exists():
            shutil.rmtree(task_snapshot)
        task_copy.replace(task_snapshot)
    return {'service':service,'task':TASK_README,'inputs':str(target)}


@display(top_level=False,title_key='catalog.infer_prepare.title',description_key='catalog.infer_prepare.description',
    icon='description',children=(export_inputs,),sequential=True)
@flow(name='prepare-inference-inputs',retries=0,persist_result=False)
async def prepare(directory:str, export:Annotated[Export,parameter(node=export_inputs)]=Export()):
    return await invoke(export_inputs,directory,export)


@display(top_level=False,title_key='catalog.infer_task.title',description_key='catalog.infer_task.description',
    icon='description',children=(prepare_task,))
@flow(name='prepare-inference-task',retries=0,persist_result=False)
def configure(
    directory: str,
    service: Annotated[str, parameter(widget='service', label_key='fields.service', advanced=True)] = 'sandbox/agent',
    include_endpoints: Annotated[bool, parameter(label_key='inference.includeEndpoints')] = True,
    include_database_contracts: Annotated[bool, parameter(label_key='inference.includeDatabaseContracts')] = True,
):
    return prepare_task(directory, service, include_endpoints, include_database_contracts)
