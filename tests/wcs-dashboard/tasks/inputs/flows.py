"""Task-context fixture: native execution, no paid API or pipeline migration."""
from pathlib import Path
import json
from typing import Annotated
from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from wcs_exp.workflow_metadata import display, parameter
from wcs_exp.workflow_tasks import execute


@display(title='检查关联实验')
@task(cache_policy=NO_CACHE)
def inspect(directory: str, role: str, message: str):
    from wcs_task import Task
    target = Task.open(directory).experiment(role)
    execute.fn(str(target), 'ground/ground', ['sh', '-c', 'echo checked >> /workspace/count'])
    (Path(directory) / 'receipt.json').write_text(json.dumps({'role': role, 'message': message, 'experiment': str(target)}))


@display(top_level=True, context='task', title='Task 环境检查', icon='fact_check', children=(inspect,))
@flow(persist_result=False)
def check(directory: str,
          role: Annotated[str, parameter(label='关联实验', widget='experiment')] = 'analysis',
          message: Annotated[str, parameter(label='检查说明')] = 'ready'):
    inspect(directory, role, message)


@display(top_level=True, title='仅实验可见')
@flow
def experiment_only(directory: str):
    raise AssertionError('Discovery must not execute an experiment workflow')
