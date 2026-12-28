"""Installed, module-addressable worker entrypoint. User code loads only here."""

from contextvars import ContextVar
from dataclasses import dataclass
import inspect
import os
from pathlib import Path

from prefect import flow
from prefect.context import FlowRunContext
from prefect.flows import load_flow_from_entrypoint
from prefect.utilities.asyncutils import run_coro_as_sync
from wcs_cli import Settings, load_settings
from wcs_cli.settings import invocation_settings
from .workflow_logs import capture_logs
from .models import model_scope


@dataclass(frozen=True)
class Runtime:
    directory: str
    root_flow_run_id: str
    settings: Settings
    cancelling: bool = False


runtime: ContextVar[Runtime] = ContextVar("wcs_workflow_runtime")


def cancellation_hooks(flow, flow_run, state):
    """Forward native worker cancellation to the explicitly submitted flow.

    Prefect runs these hooks in the worker after terminating the flow process;
    an async finally block in that terminated process cannot provide cleanup.
    """
    parameters=flow_run.parameters
    settings=load_settings(Path(parameters['settings_cwd']))
    settings_token=invocation_settings.set(settings)
    runtime_token=runtime.set(Runtime(parameters['directory'],str(flow_run.id),settings,cancelling=True))
    try:
        try:
            definition=load_flow_from_entrypoint(parameters['entrypoint'],use_placeholder_flow=False)
            submitted=flow_run.model_copy(update={'parameters':{
                'directory':parameters['directory'],**parameters.get('parameters',{})}})
            for hook in definition.on_cancellation_hooks:
                result=hook(definition,submitted,state)
                if inspect.isawaitable(result):run_coro_as_sync(result)
        finally:
            from .workflow import cancel_linked_runs
            from .workflow_processes import terminate
            try:
                cancel_linked_runs(flow_run, settings)
            finally:
                terminate(flow_run)
    finally:
        runtime.reset(runtime_token)
        invocation_settings.reset(settings_token)


@flow(name="wcs-workflow", retries=0, persist_result=True,on_cancellation=[cancellation_hooks])
def run_workflow(entrypoint: str, directory: str, settings_cwd: str, parameters: dict):
    settings = load_settings(Path(settings_cwd))
    token = invocation_settings.set(settings)
    context = runtime.set(
        Runtime(directory, str(FlowRunContext.get().flow_run.id), settings)
    )
    inherited = {'WCS_WORKFLOW_RUN_ID': runtime.get().root_flow_run_id,
                 'WCS_WORKFLOW_DIRECTORY': directory}
    previous = {key: os.environ.get(key) for key in inherited}
    os.environ.update(inherited)
    try:
        with capture_logs(runtime.get().root_flow_run_id), model_scope(settings):
            user_flow = load_flow_from_entrypoint(
                entrypoint, use_placeholder_flow=False
            )
            result = user_flow(directory=directory, **parameters)
            return run_coro_as_sync(result) if inspect.isawaitable(result) else result
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        runtime.reset(context)
        invocation_settings.reset(token)
