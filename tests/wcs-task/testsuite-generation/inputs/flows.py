"""Exercise the production wrapper; replace only the paid generation child."""
from pathlib import Path
import json
import sys
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents
                              if (parent / "workflows/tasks/generate.py").is_file())))
from unittest.mock import patch
from prefect import flow
from wcs_exp.workflow_tasks import execute
from workflows.tasks import generate as source
from workflows.llm.openrouter import default_model
from workflows.pipelines.parameters import call


@flow(name='testsuite-generate', retries=0, persist_result=False)
async def business(directory, options, *, fail=False):
    await call(execute, directory, 'ground/ground', ['sh', '-c', 'echo attempt >> /state/count'])
    receipt = {'directory': directory, 'options': options.model_dump(),
               'analysis_model': default_model(directory), 'test_model': default_model(directory, index=1)}
    (Path(directory) / 'received.json').write_text(json.dumps(receipt))
    if fail:
        raise RuntimeError('Controlled pipeline failure after environment preparation')
    return receipt


@flow(retries=0, persist_result=False)
async def run(directory: str, recipe: str, fail: bool = False):
    invoke = source.invoke
    async def dispatch(child, target, options, *, wait_for=()):
        if child is source.generate.run:
            return await business(target, options, fail=fail, wait_for=wait_for)
        return await invoke(child, target, options, wait_for=wait_for)
    options = source.Pipeline()
    options.generation_options.static.endpoint.workers = 7
    with patch.object(source, 'invoke', dispatch):
        return await source.run(directory, environment={'recipe': recipe}, pipeline=options)
