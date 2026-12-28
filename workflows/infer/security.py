"""Configure existing sandbox files and explicitly apply changes to native runtimes."""

import json
from pathlib import Path
from typing import Annotated

from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from wcs_cli import current_settings
from wcs_exp.workflow_metadata import display, parameter
from wcs_exp.workflow_tasks import copy_out
from wcs_exp import operations
from wcs_resource_manager.workspace import Workspace
from wcs_resource_manager.runtime_proxy import RuntimeProxy, internal_hosts

from .container_files import staging, upload, run


@display(title_key='catalog.infer_security_files.title', icon='shield')
@task(name='configure-infer-security-files', retries=0, cache_policy=NO_CACHE, persist_result=False)
def configure_files(directory: str, project: str, use_workspace_proxy: bool = True):
    settings = current_settings()
    with Workspace(directory, settings, readonly=True) as workspace:
        with workspace.operation(shared=True):
            experiment = workspace.read_experiment()
            models = workspace.capture()
            for role in ('proxy', 'postgres', 'agent'):
                workspace.locate(project + '/' + role, running=True)
            upstream = RuntimeProxy.from_settings(settings)
            url = upstream.url if use_workspace_proxy else ''
            bypass = internal_hosts(models) | set(upstream.bypass)
            environment = models[project]['services']['proxy'].get('environment', {})
            for key in ('NO_PROXY', 'no_proxy'):
                bypass.update(part.strip() for part in environment.get(key, '').split(',') if part.strip())
            proxy_config = {'url': url, 'bypass': sorted(bypass) if url else []}
    password = experiment['database_password']
    if not isinstance(password, str):
        raise ValueError('experiment.yaml: database_password must be a string')
    proxy, postgres, agent = (project + '/' + role for role in ('proxy', 'postgres', 'agent'))
    helper = Path(__file__).with_name('apply_security.py')
    with staging(directory, proxy) as (local, remote):
        upload(directory, proxy, helper, remote + '/apply.py')
        config = local / 'upstream.json'
        config.write_text(json.dumps(proxy_config))
        config.chmod(0o600)
        upload(directory, proxy, config, remote + '/upstream.json')
        proxy_result = json.loads(run(directory, proxy, ['python3', remote + '/apply.py', 'proxy', remote + '/upstream.json']))
        certificate = local / 'proxy-ca.crt'
        copy_out.fn(directory, proxy, '/run/secrets/hivekit-proxy/ca-cert', str(certificate))
        application = local / 'database-password'
        application.write_text(password)
        application.chmod(0o600)
        with staging(directory, postgres) as (_, destination):
            upload(directory, postgres, application, destination + '/database-password')
            upload(directory, postgres, Path(__file__).with_name('apply_postgres.sh'), destination + '/apply.sh')
            postgres_result = json.loads(run(directory, postgres, ['sh', destination + '/apply.sh', destination + '/database-password']))
        with staging(directory, agent) as (_, destination):
            upload(directory, agent, helper, destination + '/apply.py')
            upload(directory, agent, application, destination + '/database-password')
            upload(directory, agent, certificate, destination + '/proxy-ca.crt')
            agent_result = json.loads(run(directory, agent, ['python3', destination + '/apply.py', 'agent',
                destination + '/database-password', destination + '/proxy-ca.crt']))
    return {'project': project, 'proxy_changed': proxy_result['changed'],
            'upstream_enabled': bool(url),
            'postgres_changed': postgres_result['changed'], 'agent_changed': agent_result['changed'],
            'proxy_reload_required': proxy_result['reload_required'],
            'agent_reload_required': agent_result['reload_required']}


@display(title_key='catalog.infer_security_reload.title', icon='refresh', after=(configure_files,))
@task(name='apply-infer-security', retries=0, cache_policy=NO_CACHE, persist_result=False)
def reload_runtime(directory: str, result: dict):
    project = result['project']
    namespaces = {role: run(directory, project + '/' + role,
        ['readlink', '/proc/self/ns/net']).strip() for role in ('proxy', 'agent')}
    roles = []
    if result['proxy_reload_required']:
        roles.append('proxy')
    if result['proxy_reload_required'] or result['agent_reload_required'] or namespaces['agent'] != namespaces['proxy']:
        roles.append('agent')
    applied = operations.restart(directory, [project + '/' + role for role in roles], current_settings()) if roles else {'restarted': []}
    return {**result, 'restarted': applied['restarted']}


@display(top_level=False, title_key='catalog.infer_security.title',
         description_key='catalog.infer_security.description', icon='shield',
         children=(configure_files, reload_runtime))
@flow(name='configure-infer-security', retries=0, persist_result=False)
def configure(directory: str,
    project: Annotated[str, parameter(label_key='fields.sandboxProject', advanced=True)] = 'sandbox',
    use_workspace_proxy: Annotated[bool, parameter(label_key='fields.useWorkspaceProxy', advanced=True)] = True,
):
    return reload_runtime(directory, configure_files(directory, project, use_workspace_proxy))
