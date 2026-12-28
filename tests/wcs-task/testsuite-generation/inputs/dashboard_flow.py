from pathlib import Path
import sys
from typing import Annotated
from prefect import flow
from wcs_exp.workflow_metadata import display, parameter

sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents
                          if (parent / 'workflows/tasks/generate.py').is_file())))
from workflows.tasks import generate as source


@display(top_level=True, context='task', title_key='task_workflows.generate_title',
         children=source.run.wcs.children, sequential=True)
@flow
async def run(directory: str,
              environment: Annotated[source.Environment, parameter(node=source.prepare)],
              pipeline: Annotated[source.Pipeline, parameter(node=source.generate.run)] = source.Pipeline()):
    raise AssertionError('The UI scene must never start the real pipeline')
