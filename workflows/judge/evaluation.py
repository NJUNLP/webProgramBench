"""Run a published package in the trusted runner and retain explicit provenance."""
from pathlib import Path
import json
from typing import Annotated
import sys
_repo = str(Path(__file__).resolve().parents[2])
if _repo not in sys.path:
    sys.path.insert(0, _repo)

from prefect import flow,get_run_logger,task
from prefect.cache_policies import NO_CACHE
from prefect.utilities.asyncutils import run_sync_in_worker_thread
from anyio import CancelScope
from wcs_cli import current_settings
from wcs_exp import operations
from wcs_exp.workflow_metadata import display,parameter
from wcs_exp.workflow_tasks import execute,TaskExecutionError
from AutoTestSuite.shared.lib_io import write_yaml,load_json,load_yaml,write_json
from AutoTestSuiteV2.shared.lib_evaluation import evaluate_run
from workflows.llm.openrouter import default_model
from workflows.testsuite.maintenance import reply
from .environment import CANDIDATE_START_FAILED,context,save,models,cancel_run

Publication = Annotated[dict, parameter(internal=True)]
BUNDLE_DIRECTORY = '/opt/wcs/judge-bundle'
BUNDLE_HELPER = Path(_repo) / 'docker/judge/testsuite/bundle.py'
DEFAULT_SERVICE = 'runner/runner'
PREFERRED_MODEL = 'deepseek-direct'
FALLBACK_MODEL_INDEX = 1
Model = Annotated[str | None, parameter(widget='model', label_key='fields.execution_model',
                                        suggest=PREFERRED_MODEL, model_index=FALLBACK_MODEL_INDEX)]


def remote_run(directory, root):
    return '/workspace/' + Path(root).relative_to(Path(directory).resolve() / 'workspace').as_posix()


@display(title_key='stages.judge_prepare_package',icon='inventory_2')
@task(name='prepare-published-evaluation',retries=0,cache_policy=NO_CACHE,persist_result=False)
def prepare_task(directory,run_directory,publication,service):
    root=Path(run_directory)
    result=context(directory,run_directory)
    remote=remote_run(directory,root)
    package=remote+'/package'
    execute.fn(directory,service,['python3','-c',BUNDLE_HELPER.read_text(),'prepare',
        publication['package'],publication['identity'],package])
    if load_json(root/'package/publication.json')['identity'] != publication['identity']:
        raise RuntimeError('The judge runner did not prepare the selected publication')
    execute.fn(directory,service,['rm','-rf','--',BUNDLE_DIRECTORY],user='0')
    config={'mailu':{'api_base':'http://mail.test/api/hacker/v1'}}
    if result.get('target') == 'golden':
        from workflows.testsuite.static_analysis import database_configuration
        config['project'] = {'base_url': 'http://website.test'}
        database = database_configuration(result['rendered'])
        if database is not None:
            config['database'] = database
    else:
        sandbox = models(result['rendered'])['sandbox']['services']
        database = sandbox['postgres']
        settings = sandbox['agent']['environment']
        config['project'] = {'base_url': 'http://website.test:18000'}
        config['database'] = {'host':database['networks']['hub']['ipv4_address'],'port':5432,
            'name':settings['HIVEKIT_DATABASE'],'user':settings['HIVEKIT_DATABASE_USER'],
            'password':load_yaml(Path(result['rendered'])/'experiment.yaml')['database_password']}
    write_yaml(root/'config.yaml',config)
    result.update(package=package,publication=publication['identity'])
    save(root,result)
    return {'package':package,'publication':publication['identity']}


@display(top_level=False,title_key='catalog.judge_package.title',description_key='catalog.judge_package.description',
    icon='inventory_2',children=(prepare_task,))
@flow(name='prepare-judge-package',retries=0,persist_result=False)
def prepare(directory:str,run_directory:Annotated[str,parameter(internal=True)],publication:Publication,
            service:Annotated[str,parameter(internal=True)]=DEFAULT_SERVICE):
    return prepare_task(directory,run_directory,publication,service)


def run_package(directory,root,selected_model,service):
    remote=remote_run(directory,root)
    package=remote+'/package'
    argv=['env','WCS_AUTOTESTSUITE_CONTROL_DIR='+remote+'/control','python3',package+'/Redistributable/execute.py',
        '--package',package,'--destination',remote+'/output','--config',remote+'/config.yaml',
        '--model',selected_model,'-o','event']
    try:
        data=execute.fn(directory,service,argv,events='stdout')
    except TaskExecutionError as exc:
        result=context(directory,root);result.update(state='execution_failed',execution=exc.data)
        save(root,result);raise
    parsed=reply(data)
    if parsed.get('agent_errors') or parsed.get('complete') is False:
        result=context(directory,root)
        result.update(state='execution_failed',execution=parsed,output=str(root/'output'))
        save(root,result)
        raise RuntimeError('Judge Harness did not complete the execution plan; see execution evidence: '+str(root/'output'))


@display(title_key='stages.judge_execute',icon='play_arrow')
@task(name='execute-published-testsuite',retries=0,cache_policy=NO_CACHE,persist_result=False)
def execute_task(directory,run_directory,model,service):
    root=Path(run_directory)
    selected_model = default_model(directory, model, index=FALLBACK_MODEL_INDEX, preferred=PREFERRED_MODEL)
    result=context(directory,root)
    if result.get('reason') != CANDIDATE_START_FAILED:
        run_package(directory,root,selected_model,service)
        result=context(directory,root)
    # When the candidate could not start, no tests ran. The frozen checklist
    # still provides every node and assertion that belongs in the denominator.
    output=root/'output'
    score=evaluate_run(load_json(root/'package/checklist.json'),output)
    write_json(output/'score.json',score)
    result.update(state='completed',score=score,model=selected_model,output=str(root/'output'))
    save(root,result)
    from prefect.artifacts import create_table_artifact,create_link_artifact
    create_table_artifact(table=[{'scope':'all_nodes',**score['task_score']}],
        description='All eligible EFG executions; errors and missing results remain in the denominator')
    create_link_artifact(link=(root/'result.json').as_uri(),description='Judge result and source provenance')
    return result


@display(top_level=False,title_key='catalog.judge_execution.title',description_key='catalog.judge_execution.description',
    icon='play_arrow',children=(execute_task,))
@flow(name='execute-judge-testsuite',retries=0,persist_result=False,on_cancellation=[cancel_run])
async def run(directory:str,run_directory:Annotated[str,parameter(internal=True)],model:Model=None,
    service:Annotated[str,parameter(widget='service',label_key='fields.service',advanced=True)]=DEFAULT_SERVICE):
    try:
        return await run_sync_in_worker_thread(execute_task,directory,run_directory,model,service)
    except BaseException:
        root=Path(run_directory)
        remote=remote_run(directory,root)
        code='from shared.lib_multi import cancel; print(cancel(['+repr(remote+'/control')+']))'
        with CancelScope(shield=True):
            try:
                if (root/'package/publication.json').is_file():
                    await run_sync_in_worker_thread(operations.execute,directory,service,
                        ['env','PYTHONPATH='+remote+'/package','python3','-c',code],current_settings())
            except Exception:
                get_run_logger().exception('Could not cancel the interrupted evaluator in %s', run_directory)
        raise
