"""Use the production Task wrapper and groups, plus deterministic ATS analyzer fixtures."""

import asyncio
from hashlib import sha256
from importlib import import_module
import json
from pathlib import Path
import shutil
import sys
from unittest.mock import patch

from prefect import flow
from wcs_exp.workflow_tasks import execute

REPO = next(parent for parent in Path(__file__).resolve().parents
            if (parent / 'workflows/tasks/multi-generate.py').is_file())
sys.path.insert(0, str(REPO))

from workflows.pipelines.parameters import call
from workflows.testsuite.static_analysis import _location

wrapper = import_module('workflows.tasks.multi-generate')
source = wrapper.pipeline
PIPELINE = source.templates.PIPELINE
BRANCH_ENTRYPOINT = str(Path(__file__)) + ':branch'


async def run_fixture(directory, action):
    host, _ = _location(directory, 'ground/ground', PIPELINE)
    assert not (host.parent / 'AutoTestSuite').exists()
    shutil.copyfile(Path(__file__).with_name('partition_fixture.py'), host.parent / 'fixture.py')
    result = await call(execute, directory, 'ground/ground', ['python3', '/workspace/fixture.py', action, PIPELINE])
    return json.loads(Path(result['stdout']).read_text())


@flow(name='testsuite-multi-analysis', persist_result=False)
async def analyze(directory):
    host, _ = _location(directory, 'ground/ground', PIPELINE)
    exports = Path(directory) / 'exports'
    exports.mkdir(exist_ok=True)
    (exports / 'endpoints.json').write_text('{"endpoints":[]}')
    (exports / 'schema.json').write_text('{}')
    await call(source.templates.prepare, directory)
    await run_fixture(directory, 'partition')
    return {'workspace': str(host), 'partition': str(host / 'MultiPartition/output/partition.json')}


@flow(name='testsuite-multi-generate-group', persist_result=False)
async def generate(directory, task_directory, fail):
    report = Path(task_directory) / 'barrier'
    report.mkdir(exist_ok=True)
    marker = report / Path(directory).name
    marker.touch()
    async with asyncio.timeout(180):
        while len(list(report.iterdir())) != 2:
            await asyncio.sleep(.05)
    evidence = await run_fixture(directory, 'group')
    if fail and directory.endswith('group-2'):
        raise RuntimeError('Controlled second-group failure')
    package = Path(directory) / 'published/fixture'
    package.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(evidence).encode()
    (package / 'evidence.json').write_bytes(encoded)
    (package / 'publication.json').write_text(json.dumps({'files': {'evidence.json': sha256(encoded).hexdigest()}}))
    return {'publication': {**evidence, 'package': str(package)}}


@flow(persist_result=False)
async def run(directory: str, recipe: str, fail: bool = False):
    failure = Path(directory) / 'fail-group-2'
    if fail:
        failure.touch()
    else:
        failure.unlink(missing_ok=True)
    invoke = source.invoke

    async def dispatch(child, target, args, *, wait_for=()):
        if child is source.analysis.run:
            return await analyze(target, wait_for=wait_for)
        return await invoke(child, target, args, wait_for=wait_for)

    with patch.object(source, 'invoke', dispatch), patch.object(source.branch_runs, 'ENTRYPOINT', BRANCH_ENTRYPOINT):
        return await wrapper.run(directory, environment_options={'recipe': recipe})


@flow(name=source.branch_runs.BRANCH_FLOW, flow_run_name='{role}')
async def branch(directory: str, recipe: str, analysis_directory: str, partition: str,
                 role: str, options: source.Group):
    invoke = source.call
    fail = (Path(directory) / 'fail-group-2').is_file()

    async def dispatch(child, target, *args, **kwargs):
        if child is source.generate_group:
            return await generate(target, directory, fail, wait_for=kwargs['wait_for'])
        return await invoke(child, target, *args, **kwargs)

    with patch.object(source, 'call', dispatch), patch.object(source.branch_runs, 'ENTRYPOINT', BRANCH_ENTRYPOINT):
        return await source.branch.fn(directory, recipe, analysis_directory, partition, role, options)
