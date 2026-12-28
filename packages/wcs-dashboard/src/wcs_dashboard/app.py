"""HTTP input adapters and SSE transport for existing business operations."""

import asyncio
import getpass
import os
import mimetypes
from threading import Event
from urllib.parse import quote
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from sse_starlette import EventSourceResponse, JSONServerSentEvent
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from wcs_cli import load_settings
from wcs_cli.output import UsageError
from wcs_cli.events import make_event
from wcs_exp import workflow
from wcs_exp import files as container_files
from wcs_exp.results import document
from wcs_exp.models import available
from wcs_resource_manager.ledger import ResourceError
from . import queries, catalog, resource_map, workflow_views, desktop, task_views, inference_views, judge_views
from .commands import prepare
from .operations import Operations


class Action(BaseModel):
    package: Literal['wcs-exp', 'wcs-recipe', 'wcs-resource-manager', 'wcs-task']
    argv: list[str]


class TextFile(BaseModel):
    path: str
    content: str


class DesktopOpening(BaseModel):
    directory: str
    display: str


class WorkflowSubmission(BaseModel):
    directory: str
    entrypoint: str
    parameters: dict = {}
    context: Literal['experiment', 'task'] = 'experiment'


class TaskCreation(BaseModel):
    name: str
    kind: Literal['general', 'inference', 'judge'] = 'general'


class TaskExperimentsAction(BaseModel):
    directory: str


class BranchRefinement(BaseModel):
    rounds: int = Field(strict=True, gt=0)


class ExperimentCreation(BaseModel):
    recipe: str
    purpose: str
    note: str = ''
    models: list[str] | None = None
    variables: dict | None = None
    start: bool = True
    from_directory: str | None = None
    task_directory: str | None = None
    task_role: str | None = None


async def thread_stream(factory, stop):
    """Keep a synchronous filesystem session on one thread, with backpressure."""
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue(maxsize=1)
    pending = set()
    def send(item):
        if stop.is_set():
            return
        future = asyncio.run_coroutine_threadsafe(queue.put(item), loop)
        pending.add(future)
        try:
            if stop.is_set():
                future.cancel()
            else:
                future.result()
        finally:
            pending.discard(future)
    def produce():
        try:
            for value in factory():
                if stop.is_set():
                    break
                send(('data', value))
        except Exception as error:
            if not stop.is_set():
                send(('error', error))
        finally:
            send(('done', None))
    task = asyncio.create_task(asyncio.to_thread(produce))
    try:
        while True:
            kind, value = await queue.get()
            if kind == 'done':
                break
            if kind == 'error':
                raise value
            yield value
    finally:
        stop.set()
        for future in list(pending):
            future.cancel()
        await asyncio.gather(task, return_exceptions=True)


def create_app(cwd=None):
    cwd = Path(cwd or Path.cwd()).resolve()
    operations = Operations(cwd)

    @asynccontextmanager
    async def lifespan(app):
        yield
        await run_in_threadpool(operations.close)

    app = FastAPI(title='WCS Dashboard', lifespan=lifespan)
    app.state.operations = operations
    app.state.cwd = cwd
    app.include_router(inference_views.router(cwd, operations))
    app.include_router(judge_views.router(cwd, operations))

    def command(package, argv):
        return prepare(package, argv, cwd).run()

    @app.get('/api/context')
    def context():
        return {'directory': str(cwd), 'identity': {'user': getpass.getuser(), 'uid': os.getuid(), 'gid': os.getgid()},
                'definitions': queries.definitions(cwd),
                'assembled': queries.assembled(cwd), 'workflow_files': [
                    str(p.relative_to(cwd)) for p in sorted((cwd / 'workflows').rglob('*.py'))
                    if p.name != '__init__.py']}

    @app.get('/api/catalog')
    def choices(context: Literal['experiment', 'task'] = 'experiment'):
        settings = load_settings(cwd)
        return {'recipes': catalog.recipes(cwd), 'tasks': catalog.tasks(cwd, context),
                'models': available(settings),
                'credentials': sorted(key for key, value in settings.values.items()
                                      if value and any(s in key for s in ('API_KEY', 'API_TOKEN')))}

    @app.post('/api/experiments/create', status_code=202)
    def create(body: ExperimentCreation):
        if body.task_directory:
            try:
                task_views.presentation(cwd, body.task_directory)
            except (UsageError, ValueError, OSError) as exc:
                raise HTTPException(400, str(exc)) from exc
            if not body.task_role:
                raise HTTPException(400, {'message_key': 'tasks.roleRequired'})
        try:
            creation = catalog.Creation(body.model_dump(), load_settings(cwd))
        except StopIteration as exc:
            raise HTTPException(400, {'message_key': 'errors.recipeUnavailable'}) from exc
        return operations.start(creation)

    @app.get('/api/tasks')
    def tasks():
        return task_views.inventory(cwd)

    @app.get('/api/tasks/presentation')
    def task_presentation(directory: str):
        try:
            return task_views.presentation(cwd, directory)
        except (UsageError, ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get('/api/tasks/evaluation-inputs')
    def task_evaluation_inputs(images: bool = False):
        def observe():
            from prefect.utilities.importtools import load_script_as_module
            sources = load_script_as_module(str(cwd / 'workflows/judge/inputs.py'))
            return {'generation_task': sources.generation_choices(cwd),
                    'infer_image': sources.image_choices(load_settings(cwd)) if images else []}
        return queries.read(observe, 'task.evaluation.inputs')

    @app.post('/api/tasks/create', status_code=202)
    def task_create(body: TaskCreation):
        if not body.name.strip():
            raise HTTPException(400, {'message_key': 'tasks.nameRequired'})
        try:
            invocation = prepare('wcs-task', ['init', str(cwd / 'workspace/tasks' / body.name.strip()),
                                              '--kind', body.kind], cwd)
        except UsageError as exc:
            raise HTTPException(400, str(exc)) from exc
        return operations.start(invocation)

    @app.post('/api/tasks/experiments/{operation}', status_code=202)
    def task_experiments_action(operation: Literal['stop', 'destroy'], body: TaskExperimentsAction):
        try:
            task = task_views.presentation(cwd, body.directory)
        except (UsageError, ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return operations.start(task_views.ExperimentLifecycle(operation, task, load_settings(cwd)))

    @app.get('/api/experiments/presentation')
    def presentation(directory: str):
        return catalog.presentation(cwd, (cwd / directory).resolve())

    @app.get('/api/overview/workflows')
    def workflow_summary():
        return queries.read(lambda: workflow.list_runs(load_settings(cwd), limit=None), 'workflow.list')

    @app.get('/api/resources/host')
    def host():
        return command('wcs-resource-manager', ['host', 'status'])

    @app.get('/api/resources/actual')
    def actual(project: str | None = None):
        return command('wcs-resource-manager', ['compose', 'actual'] + ([project] if project else []))

    @app.get('/api/resources/allocations')
    def allocation_map():
        return queries.read(lambda: resource_map.snapshot(load_settings(cwd)), 'dashboard.resource-map')

    @app.get('/api/experiments')
    def experiments():
        def observe():
            result = queries.registered_workspaces(load_settings(cwd))
            choices = catalog.recipes(cwd)
            for item in result['batches']:
                item.update(catalog.presentation(cwd, item['directory'], choices, include_models=False))
                used = {b['resource_id'] for b in result['borrowings'] if b['workspace'] == item['directory']}
                item['expected_containers'] = sum(r['id'] in used and r['kind'] == 'container' for r in result['resources'])
                item['completion_services'] = queries.completion_targets(item['directory'], item['projects'])
            return result
        return queries.read(observe, 'dashboard.experiments')

    @app.get('/api/experiments/status')
    def status(directory: str):
        return command('wcs-exp', ['status', directory])

    @app.post('/api/experiments/desktop', status_code=202)
    def open_desktop(body: DesktopOpening):
        try:
            action = desktop.open_command((cwd / body.directory).resolve(), body.display, load_settings(cwd))
        except Exception as exc:
            raise HTTPException(400, str(exc)) from exc
        return operations.start(action)

    @app.get('/api/workflows')
    def runs(directory: str, state: str | None = None, offset: int = 0, limit: int = 50):
        return queries.read(lambda: workflow.list_runs(load_settings(cwd), directory=directory,
            state=state, offset=offset, limit=limit), 'workflow.list')

    @app.get('/api/workflows/inputs')
    def evaluation_inputs(directory: str):
        return queries.read(lambda: queries.evaluation_inputs(load_settings(cwd), (cwd / directory).resolve()), 'workflow.inputs')

    @app.get('/api/experiments/artifacts')
    def evaluation_artifacts(directory: str):
        return queries.read(lambda: queries.evaluation_artifacts((cwd / directory).resolve()), 'experiment.artifacts')

    @app.get('/api/workflows/{run_id}')
    def run_status(run_id: str):
        # Current progress comes only from Prefect. Host execution evidence is
        # read on demand by the business-results endpoint, not on every poll.
        reply = queries.read(lambda: workflow.status(run_id, load_settings(cwd), include_evidence=False), 'workflow.status')
        if reply['exit_code'] == 0:
            reply['result']['data'] = workflow_views.snapshot(cwd, reply['result']['data'])
        return reply

    @app.get('/api/workflows/{run_id}/logs')
    def run_logs(run_id: str, offset: int = 0, limit: int = 100):
        return queries.read(lambda: workflow_views.logs(run_id, load_settings(cwd), offset=offset, limit=limit), 'workflow.logs')

    def submit_branch(run_id: str, branch_id: str, *, extra_rounds=None):
        from prefect.exceptions import ObjectNotFound
        from prefect.utilities.importtools import load_script_as_module

        source = cwd / 'workflows/multi-pipeline/branch_runs.py'
        if not source.is_file():
            raise HTTPException(404, 'Parallel group retry is unavailable in this workspace')
        retry = load_script_as_module(str(source)).retry
        try:
            return retry(run_id, branch_id, load_settings(cwd), extra_rounds=extra_rounds)
        except ObjectNotFound as exc:
            raise HTTPException(404, 'Workflow run or branch not found') from exc
        except (UsageError, ValueError, ResourceError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post('/api/workflows/{run_id}/branches/{branch_id}/retry', status_code=202)
    def retry_branch(run_id: str, branch_id: str):
        return submit_branch(run_id, branch_id)

    @app.post('/api/workflows/{run_id}/branches/{branch_id}/refine', status_code=202)
    def refine_branch(run_id: str, branch_id: str, body: BranchRefinement):
        return submit_branch(run_id, branch_id, extra_rounds=body.rounds)

    @app.get('/api/infrastructure')
    def infrastructure():
        return queries.read(lambda: queries.infrastructure(load_settings(cwd)), 'prefect.workers')

    @app.get('/api/infrastructure/server')
    def server_status():
        return command('wcs-exp', ['prefect', 'server', 'status'])

    @app.post('/api/actions', status_code=202)
    def action(body: Action):
        try:
            invocation = prepare(body.package, body.argv, cwd)
        except (UsageError, ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return operations.start(invocation)

    @app.post('/api/workflows', status_code=202)
    def submit(body: WorkflowSubmission):
        try:
            invocation = prepare('wcs-task' if body.context == 'task' else 'wcs-exp',
                ['workflow', 'run', body.entrypoint, body.directory, '-d'], cwd)
        except UsageError as exc:
            raise HTTPException(400, str(exc)) from exc
        invocation.args.parameters = body.parameters
        return operations.start(invocation)

    @app.get('/api/operations')
    def active_operations():
        return [item.info() for item in list(operations.active.values())]

    @app.get('/api/operations/{identity}')
    def operation(identity: str):
        value = operations.get(identity)
        return value.info() if value else operations.history(identity)

    @app.get('/api/operations/{identity}/events')
    async def operation_events(identity: str, request: Request, after: int = 0):
        value = operations.get(identity)
        if value is None:
            raise HTTPException(404, 'Operation not active; query retained result or actual state')
        async def stream():
            offset = int(request.headers.get('last-event-id') or after)
            while True:
                rows, next_offset, at_end = await run_in_threadpool(value.events, offset)
                for event, cursor in rows:
                    # Cursor describes file position, while CloudEvents identity remains unmodified.
                    yield JSONServerSentEvent(data=event, id=str(cursor))
                offset = next_offset
                # A prior EOF snapshot may race a new terminal write. Drain the actual
                # terminal event, not merely the worker's concurrently updated result.
                if any(event['type'] == 'wcs.command.finished' and event['source'] == value.command.source
                       for event, _ in rows):
                    return
                if not value.thread.is_alive() and value.reply is None:
                    return
                if at_end:
                    await asyncio.sleep(0.05)
        return EventSourceResponse(stream())

    @app.get('/api/workflows/{run_id}/events')
    async def workflow_events(run_id: str, request: Request):
        async def stream():
            queue = asyncio.Queue(maxsize=1)
            source = 'urn:wcs:wcs-exp:workflow.events'
            settings = load_settings(cwd)
            async def observer(event):
                await queue.put(event)
            async def observe():
                try:
                    data = await workflow.observe_events(run_id, True, settings, observer)
                    reply = {'exit_code': 0, 'result': document('workflow.events', 'ok', data)}
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    reply = {'exit_code': 1, 'result': document('workflow.events', 'error', errors=[{
                        'code': 'observation_failed', 'message': str(exc)}])}
                await queue.put(make_event(source, 'wcs.command.finished', reply))
                await queue.put(None)
            task = asyncio.create_task(observe())
            try:
                while True:
                    event = await queue.get()
                    if event is None:
                        return
                    yield JSONServerSentEvent(data=event, id=event['id'])
            finally:
                task.cancel()  # Only the native observation coroutine is cancelled.
                await asyncio.gather(task, return_exceptions=True)
        return EventSourceResponse(stream())

    @app.get('/api/files')
    def files(directory: str, path: str = '.', service: str | None = None):
        if service:
            result = container_read(container_files.list_files, directory, service, path)
            return {**result, 'directory': result['path']}
        folder = (cwd / directory / path).resolve()
        return {'directory': str(folder), 'entries': [
            {'path': str(p), 'name': p.name, 'directory': p.is_dir(),
             'size': p.stat().st_size if p.is_file() else None}
            for p in sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name))
            if p.name != '.env']}

    @app.get('/api/text')
    def text(path: str, offset: int = 0, size: int = 65536, directory: str = '.', service: str | None = None):
        if service:
            return container_read(container_files.read_file, directory, service, path, offset=offset, size=size)
        target = (cwd / path).resolve()
        with target.open('rb') as stream:
            stream.seek(offset)
            content = stream.read(size)
            return {'path': str(target), 'content': content.decode('utf-8', errors='replace'),
                    'offset': offset, 'next_offset': stream.tell(), 'size': target.stat().st_size}

    @app.put('/api/definitions')
    @app.put('/api/parameters')
    def save(body: TextFile):
        target = (cwd / body.path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        staged = target.with_name('.' + target.name + '.writing')
        staged.write_text(body.content, encoding='utf-8')
        staged.replace(target)
        return {'path': str(target)}

    @app.get('/api/download')
    def download(path: str, directory: str = '.', service: str | None = None):
        if service:
            return container_response(directory, service, path, download=True)
        target = (cwd / path).resolve()
        return FileResponse(target, filename=target.name)

    @app.get('/api/artifact')
    def artifact(path: str, directory: str = '.', service: str | None = None):
        if service:
            return container_response(directory, service, path)
        return FileResponse((cwd / path).resolve(), headers={'Content-Security-Policy': 'sandbox allow-scripts'})

    def container_read(function, directory, service, path, **options):
        try:
            return function((cwd / directory).resolve(), service, path, load_settings(cwd), **options)
        except Exception as error:
            raise HTTPException(400, str(error)) from error

    def container_response(directory, service, path, download=False):
        container_read(container_files.read_file, directory, service, path, size=1)
        settings = load_settings(cwd)
        stop = Event()
        body = thread_stream(lambda: container_files.iter_file_bytes((cwd / directory).resolve(), service, path, settings, stop=stop), stop)
        headers = {'Content-Security-Policy': 'sandbox allow-scripts'}
        if download:
            headers['Content-Disposition'] = "attachment; filename*=utf-8''" + quote(Path(path).name)
        return StreamingResponse(body, media_type=mimetypes.guess_type(path)[0] or 'application/octet-stream', headers=headers)

    @app.get('/api/files/follow')
    async def follow_file(directory: str, service: str, path: str, offset: int = 0):
        settings = load_settings(cwd)
        stop = Event()
        async def stream():
            source = 'urn:wcs:wcs-exp:files.read'
            try:
                async for chunk in thread_stream(lambda: container_files.follow_file((cwd / directory).resolve(), service, path, settings, offset=offset, stop=stop), stop):
                    yield JSONServerSentEvent(data=make_event(source, 'wcs.command.progress', {'phase': 'file_read', **chunk}))
            except asyncio.CancelledError:
                raise
            except Exception as error:
                result = document('files.read', 'error', errors=[{'code': getattr(error, 'code', 'file_read_failed'), 'message': str(error)}])
                yield JSONServerSentEvent(data=make_event(source, 'wcs.command.finished', {'exit_code': 1, 'result': result}))
        return EventSourceResponse(stream())

    @app.get('/api/jobs')
    def jobs(directory: str, run_id: str | None = None, pipeline: str = 'AutoTestSuite', service: str = 'ground/ground', context: Literal['experiment', 'task'] = 'experiment'):
        def observe():
            settings = load_settings(cwd)
            executions = workflow.status(run_id, settings)['remote_executions'] if run_id else []
            if context == 'task':
                return queries.execution_jobs(executions)
            return queries.jobs(directory, settings, pipeline=pipeline, service=service, executions=executions)
        return queries.read(observe, 'dashboard.jobs')

    static = Path(__file__).parent / 'static/browser'
    if not static.exists():
        static = Path(__file__).parent / 'static'
    if static.exists():
        app.mount('/assets', StaticFiles(directory=static), name='assets')

    @app.get('/{path:path}', include_in_schema=False)
    def frontend(path: str):
        if path.startswith('api/'):
            raise HTTPException(404, 'Unknown API endpoint')
        target = static / path
        if path and target.is_file() and target.resolve().is_relative_to(static.resolve()):
            return FileResponse(target)
        index = static / 'index.html'
        if not index.exists():
            raise HTTPException(503, 'Build the Angular frontend: npm --prefix packages/wcs-dashboard/web run build')
        return FileResponse(index)

    return app
