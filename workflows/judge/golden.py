"""Evaluate the published package against a fresh reference deployment."""

from pathlib import Path
from typing import Annotated

from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from prefect.context import FlowRunContext
from wcs_cli import current_settings
from wcs_exp import operations
from wcs_exp.workflow_metadata import display, parameter
from wcs_exp.workflow_runtime import runtime

from workflows.judge import environment, evaluation, preparation
from workflows.llm import judge as judge_models
from workflows.pipelines import judge
from workflows.pipelines.parameters import call, invoke


@display(title_key='catalog.judge_prepare.title', icon='dns')
@task(name='start-golden-judge-support', retries=0, cache_policy=NO_CACHE, persist_result=False)
def start_support_task(directory):
    return operations.up(directory, current_settings(), exclude_groups=('mail', 'website'))


@display(title_key='multi_judge.golden_target', icon='language', after=(preparation.mail_task,))
@task(name='start-fresh-judge-reference', retries=0, cache_policy=NO_CACHE, persist_result=False)
def reference_task(directory, run_directory):
    # Reinitialize the website after Mailu so any startup mail belongs to this session.
    operations.reset_project(directory, 'website', current_settings())
    result = {'target': 'golden', 'directory': directory, 'rendered': directory,
              'run_directory': run_directory, 'flow_run_id': runtime.get().root_flow_run_id,
              'state': 'ready'}
    environment.save(Path(run_directory), result)
    return result


@display(title_key='multi_judge.golden_target', icon='language',
         children=(start_support_task, preparation.mail_task, reference_task), sequential=True)
@flow(name='prepare-golden-judge-reference', retries=0, persist_result=False)
def reference(directory: str, run_directory: Annotated[str, parameter(internal=True)]):
    support = start_support_task(directory)
    mail = preparation.mail_task(directory, wait_for=[support])
    return reference_task(directory, run_directory, wait_for=[mail])


@display(title_key='multi_judge.golden_title', icon='fact_check',
         children=(reference, judge_models.configure, evaluation.prepare, evaluation.run), sequential=True)
@flow(name='golden-judge-pipeline', retries=0, persist_result=False)
async def run(
    directory: str,
    publication: evaluation.Publication,
    models: Annotated[judge.Models, parameter(node=judge_models.configure)] = judge.Models(),
    execution: Annotated[judge.Execution, parameter(node=evaluation.run)] = judge.Execution(),
):
    run_directory = str(Path(directory) / 'workspace/evaluations' / str(FlowRunContext.get().flow_run.id))
    async with environment.session(directory):
        target = await call(reference, directory, run_directory)
        configured = await invoke(judge_models.configure, directory, models, wait_for=[target])
        prepared = await call(evaluation.prepare, directory, run_directory, publication, execution.service,
                              wait_for=[configured])
        return await evaluation.run(directory, run_directory, **execution.model_dump(), wait_for=[prepared])
