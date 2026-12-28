"""Configure source URL restrictions independently of Compose startup."""
import json
from pathlib import Path
from typing import Annotated

from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from wcs_cli import current_settings
from wcs_exp.workflow_metadata import display, parameter
from wcs_resource_manager.workspace import Workspace

from .container_files import staging, upload, run
from . import security

REPO = Path(__file__).resolve().parents[2]


@display(title_key='catalog.infer_policy_files.title', icon='shield')
@task(name='configure-infer-policy-files', retries=0, cache_policy=NO_CACHE, persist_result=False)
def configure_files(directory: str, project: str):
    with Workspace(directory, current_settings(), readonly=True) as workspace:
        with workspace.operation(shared=True):
            website = workspace.read_experiment()['metadata']['website']
            workspace.locate(project + '/proxy', running=True)
    sources = [REPO/'docker/shared/sandbox/proxy/global.txt',
               REPO/'docker/websites'/website/'scripts/url-blacklist.txt']
    rows = list(dict.fromkeys(line.strip() for source in sources for line in source.read_text().splitlines()
                             if line.strip() and not line.lstrip().startswith('#')))
    service = project + '/proxy'
    with staging(directory, service) as (local, remote):
        payload = local/'blocked.txt'
        payload.write_text('\n'.join(rows) + '\n')
        upload(directory, service, payload, remote+'/blocked.txt')
        upload(directory, service, Path(__file__).with_name('apply_policy.py'), remote+'/apply.py')
        upload(directory, service, Path(__file__).with_name('apply_security.py'), remote+'/apply_security.py')
        result = json.loads(run(directory, service, ['python3', remote+'/apply.py', remote+'/blocked.txt']))
    return {'project': project, 'website': website, 'prefix_count': len(rows),
            'policy_changed': result['changed'], 'proxy_reload_required': result['reload_required'],
            'agent_reload_required': False}


@display(title_key='catalog.infer_policy_reload.title', icon='refresh', after=(configure_files,))
@task(name='apply-infer-network-policy', retries=0, cache_policy=NO_CACHE, persist_result=False)
def reload_runtime(directory: str, result: dict):
    return security.reload_runtime.fn(directory, result)


@display(top_level=False, title_key='catalog.infer_policy.title',
         description_key='catalog.infer_policy.description', icon='shield',
         children=(configure_files, reload_runtime), sequential=True)
@flow(name='configure-infer-network-policy', retries=0, persist_result=False)
def configure(directory: str,
    project: Annotated[str, parameter(label_key='fields.sandboxProject', advanced=True)] = 'sandbox',
):
    return reload_runtime(directory, configure_files(directory, project))
