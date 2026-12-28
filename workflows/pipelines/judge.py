"""Reusable judge, independently rendered committed sandbox, fixed-package scoring."""
from pathlib import Path
import sys
from typing import Annotated
root=str(Path(__file__).resolve().parents[2])
if root not in sys.path:sys.path.insert(0,root)

from prefect import flow
from prefect.context import FlowRunContext
from wcs_exp.workflow_metadata import display,parameter
from workflows.pipelines.parameters import parameters_for,invoke,call
from workflows.infer import security
from workflows.llm import judge as judge_models
from workflows.judge import preparation,environment,evaluation

Security=parameters_for(security.configure,'Security',__name__)
Models=parameters_for(judge_models.configure,'Models',__name__)
Execution=parameters_for(evaluation.run,'Execution',__name__,exclude=('run_directory',))

@display(top_level=True,title_key='catalog.judge_pipeline.title',description_key='catalog.judge_pipeline.description',
    icon='fact_check',children=(preparation.prepare,environment.restore,security.configure,
        judge_models.configure,environment.dns,environment.application,evaluation.prepare,evaluation.run,environment.release),sequential=True)
@flow(name='judge-pipeline',retries=0,persist_result=False,on_cancellation=[environment.cancel_run])
async def run(directory:str,
    infer_directory:Annotated[str,parameter(node=environment.restore,widget="infer",label_key="fields.infer_directory")],
    publication:evaluation.Publication,
    security_options:Annotated[Security,parameter(node=security.configure)]=Security(),
    models:Annotated[Models,parameter(node=judge_models.configure)]=Models(),
    execution:Annotated[Execution,parameter(node=evaluation.run)]=Execution(),
    image_id:Annotated[str|None,parameter(internal=True)]=None,
):
    run_directory=str(Path(directory).resolve()/'workspace/evaluations'/str(FlowRunContext.get().flow_run.id))
    async with environment.session(directory):
        try:
            cleaned=await call(preparation.prepare,directory)
            restored=await call(environment.restore,directory,infer_directory,run_directory,image_id,wait_for=[cleaned])
            secured=await invoke(security.configure,restored['rendered'],security_options,wait_for=[restored])
            configured=await invoke(judge_models.configure,directory,models,wait_for=[secured])
            bound=await call(environment.dns,directory,run_directory,wait_for=[configured])
            started=await call(environment.application,directory,run_directory,wait_for=[bound])
            prepared=await call(evaluation.prepare,directory,run_directory,publication,execution.service,wait_for=[started])
            evaluated=await evaluation.run(directory,run_directory,**execution.model_dump(),wait_for=[prepared])
            await call(environment.release,directory,run_directory,wait_for=[evaluated])
            return environment.context(directory,run_directory)
        except BaseException as exc:
            from workflows.judge.environment import context,save
            import asyncio
            if (Path(run_directory)/'result.json').exists():
                result=context(directory,run_directory)
                if result.get('state') == 'completed':
                    raise
                result.update(state='cancelled' if isinstance(exc,asyncio.CancelledError) else 'failed',error=type(exc).__name__)
                save(run_directory,result)
            raise
