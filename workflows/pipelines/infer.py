"""Complete inference with native checkpoint recovery and success-only publication."""

from pathlib import Path
import sys
from typing import Annotated

from prefect import flow
from wcs_exp.workflow_metadata import display, parameter

root = str(Path(__file__).resolve().parents[2])
if root not in sys.path:
    sys.path.insert(0, root)

from workflows.infer import security as sandbox_security
from workflows.llm import infer as infer_models
from workflows.infer import prepare, execution
from workflows.infer import policy as network_policy
from workflows.pipelines.parameters import parameters_for, invoke


Security = parameters_for(sandbox_security.configure, 'Security', __name__)
Models = parameters_for(infer_models.configure, 'Models', __name__)
Policy = parameters_for(network_policy.configure, 'Policy', __name__)
Inputs = parameters_for(prepare.prepare, 'Inputs', __name__)
Task = parameters_for(prepare.configure, 'Task', __name__)
Execution = parameters_for(execution.run, 'Execution', __name__)
Collect = parameters_for(execution.collect, 'Collect', __name__)


@display(
    top_level=True,
    title_key='catalog.infer_pipeline.title',
    description_key='catalog.infer_pipeline.description',
    icon='play_arrow',
    children=(sandbox_security.configure, network_policy.configure, infer_models.configure, prepare.prepare, prepare.configure, execution.run, execution.collect),
    sequential=True,
)
@flow(name='infer-pipeline', retries=0, persist_result=False,on_cancellation=[execution.cancel_run])
async def run(
    directory: str,
    security: Annotated[Security, parameter(node=sandbox_security.configure)] = Security(),
    models: Annotated[Models, parameter(node=infer_models.configure)] = Models(),
    policy: Annotated[Policy, parameter(node=network_policy.configure)] = Policy(),
    inputs: Annotated[Inputs, parameter(node=prepare.prepare)] = Inputs(),
    task: Annotated[Task, parameter(node=prepare.configure)] = Task(),
    inference: Annotated[Execution, parameter(node=execution.run)] = Execution(),
    collect: Annotated[Collect, parameter(node=execution.collect)] = Collect(),
):
    previous = execution.previous(directory)
    if previous is not None:
        return previous
    record = execution.record_path(directory)
    if record.is_file():
        # Reuse the same task and model profile when recovering a native session.
        inferred = await invoke(execution.run, directory, inference)
    else:
        secured = await invoke(sandbox_security.configure, directory, security)
        restricted = await invoke(network_policy.configure, directory, policy, wait_for=[secured])
        configured = await invoke(infer_models.configure, directory, models, wait_for=[restricted])
        exported = await invoke(prepare.prepare, directory, inputs, wait_for=[configured])
        prepared = await invoke(prepare.configure, directory, task, wait_for=[exported])
        inferred = await invoke(execution.run, directory, inference, wait_for=[prepared])
    if inferred.get('native_status') != 'completed' or inferred['state'] not in ('executed', 'collected', 'completed'):
        reason = inferred.get('reason') or inferred['state']
        raise RuntimeError(f'Inference stopped ({reason}); environment and checkpoint retained. See {record}')
    return await invoke(execution.collect, directory, collect, wait_for=[inferred])
