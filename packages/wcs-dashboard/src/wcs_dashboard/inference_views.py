"""HTTP presentation for a Task's parallel inference runs."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from prefect.exceptions import ObjectNotFound
from prefect.utilities.importtools import load_script_as_module
from pydantic import BaseModel, Field
from wcs_cli import load_settings
from wcs_exp.prefect_config import client

from . import catalog, workflow_views
from .commands import prepare


class SettingsChange(BaseModel):
    directory: str
    limit: Annotated[int, Field(ge=1)]


class BatchSubmission(BaseModel):
    directory: str
    recipe: str
    combinations: list[dict]
    timeout_seconds: Annotated[int, Field(ge=1, le=86400)] = 21600
    max_retries: Annotated[int, Field(ge=0)] | None = None
    name: str = ''
    include_endpoints: bool = True
    include_database_contracts: bool = True
    include_live_reference: bool = True


class PresetSubmission(BaseModel):
    directory: str
    preset: dict


class BulkAction(BaseModel):
    directory: str
    action: Literal['retry', 'restart', 'cancel', 'release', 'commit', 'delete']
    targets: list[dict]


@lru_cache(maxsize=16)
def _load(source, modified):
    return load_script_as_module(str(source))


def router(cwd, operations):
    api = APIRouter(prefix='/api/tasks/inference')

    def context(directory):
        source = cwd / 'workflows/infer/batches.py'
        if not source.is_file():
            raise HTTPException(404, 'Parallel inference is unavailable in this workspace')
        module = _load(source, source.stat().st_mtime_ns)
        try:
            task = module.task_context(cwd / directory)
            settings = load_settings(cwd)
        except (ImportError, OSError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return module, task, settings

    def owned_attempt(module, task, settings, run_id):
        try:
            with client(settings) as connection:
                run = connection.read_flow_run(run_id)
        except ObjectNotFound as exc:
            raise HTTPException(404, 'Inference attempt not found') from exc
        if (run.work_queue_name != module.queue_name(task)
                or run.parameters.get('directory') != str(task.directory)):
            raise HTTPException(404, 'Inference attempt not found')
        return run

    @api.get('')
    def runs(directory: str):
        module, task, settings = context(directory)
        return module.snapshot(task, settings)

    @api.get('/options')
    def options(directory: str):
        module, task, settings = context(directory)
        return {
            'task': task.directory.name,
            'recipes': [
                {'recipe': 'experiments/' + recipe['recipe'],
                 'title': recipe['title'], 'models': recipe['models']}
                for recipe in catalog.recipes(cwd)
                if recipe.get('purpose') == 'infer' and 'definitions' not in Path(recipe['recipe']).parts[:-1]
            ],
            'models': module.available(settings),
            'harnesses': list(module.HARNESS_IMAGES),
            'presets': module.presets(task),
            'max_retries': module.DEFAULT_MAX_RETRIES,
        }

    @api.put('/presets')
    def save_preset(body: PresetSubmission):
        module, task, _ = context(body.directory)
        try:
            return module.save_preset(task, body.preset)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @api.delete('/presets/{preset_id}')
    def delete_preset(directory: str, preset_id: UUID):
        module, task, _ = context(directory)
        module.delete_preset(task, preset_id)
        return {'id': str(preset_id)}

    @api.put('/capacity')
    def capacity(body: SettingsChange):
        module, task, settings = context(body.directory)
        return module.capacity(task, settings, limit=body.limit)

    @api.post('/batches', status_code=202)
    def submit(body: BatchSubmission):
        module, task, settings = context(body.directory)
        try:
            combinations = [module.Combination.model_validate(item) for item in body.combinations]
            module.create_plan(
                task, settings, UUID(int=0), body.recipe, combinations, body.timeout_seconds, body.name,
                max_retries=module.DEFAULT_MAX_RETRIES if body.max_retries is None else body.max_retries,
                include_endpoints=body.include_endpoints, include_database_contracts=body.include_database_contracts,
                include_live_reference=body.include_live_reference,
            )
            invocation = prepare('wcs-task', ['workflow', 'run', module.ENTRYPOINT, str(task.directory), '-d'],
                                 cwd, settings=settings)
        except (OSError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc
        invocation.args.parameters = {**body.model_dump(exclude={'directory'}, exclude_none=True),
                                      'combinations': [item.model_dump() for item in combinations]}
        return operations.start(invocation)

    @api.post('/actions')
    def action(body: BulkAction):
        module, task, settings = context(body.directory)
        try:
            targets = [module.Target.model_validate(item) for item in body.targets]
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {'items': module.act(task, settings, body.action, targets)}

    @api.get('/{run_id}/logs')
    def logs(directory: str, run_id: UUID, offset: int = 0):
        module, task, settings = context(directory)
        owned_attempt(module, task, settings, run_id)
        return workflow_views.logs(str(run_id), settings, offset=offset, limit=100)

    @api.get('/{run_id}/harness-logs')
    def harness_logs(directory: str, run_id: UUID, session: str | None = None,
                     end: Annotated[int | None, Query(ge=1)] = None):
        module, task, settings = context(directory)
        run = owned_attempt(module, task, settings, run_id)
        if run.parameters.get('entrypoint') != str(cwd / module.BRANCH):
            raise HTTPException(404, 'Inference attempt not found')
        params = module.trial_parameters(run)
        record = module.read(module.attempt_path(task, params['batch'], run_id))
        target = record.get('directory')
        if not target or target not in task.describe()['experiments'].values():
            return {'sessions': [], 'session': None, 'content': None, 'older_end': None, 'newer_end': None}

        from workflows.infer.execution import record_path
        from workflows.infer.log_preview import preview

        target = Path(target).resolve()
        # A commit or release retry works on the native results of the original execution.
        if params.get('operation') in ('commit', 'release'):
            run_id = module.read(record_path(target)).get('flow_run_id', run_id)
        try:
            return preview(task.directory, target, run_id, session, end, settings)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    return api
