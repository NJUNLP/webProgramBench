"""Native Task workflow composition; no model calls or website dependencies."""
import asyncio
import json
from pathlib import Path
import shlex

from prefect import flow, task
from prefect.utilities.asyncutils import run_sync_in_worker_thread
from wcs_cli import current_settings
from wcs_cli.events import make_event
from wcs_exp.models import resolve
from wcs_exp.workflow_tasks import execute
from wcs_recipe.yaml_io import load_yaml
from wcs_task import Task


@task
def prepare_groups(directory):
    context = Task.open(directory)
    work = context.directory.parent
    for role in ("group-1", "group-2"):
        context.prepare_experiment(role, work / "inputs" / (role + ".yaml"),
                                   destination=work / "experiments" / role)


@flow
def prepare(directory):
    prepare_groups(directory)


@flow
async def business(directory, *, fail=False, hold=False, marker="ours"):
    event = make_event("urn:wcs:test:task", "wcs.command.progress", {"phase": marker, "completed": 1, "total": 2})
    if hold:
        script = f"printf '%s\\n' {shlex.quote(json.dumps(event))}; touch /state/{marker}.started; while [ ! -e /state/{marker}.release ]; do sleep .05; done"
    else:
        script = "if [ -e /state/done ]; then echo skipped; exit 0; fi; echo attempt >>/state/count; "
        script += "exit 7" if fail else "touch /state/done; echo completed"
    return await run_sync_in_worker_thread(execute, str(directory), "main/worker", ["sh", "-c", script], events="stdout" if hold else None)


@flow
async def run(directory: str, fail: bool = False, hold: bool = False):
    await run_sync_in_worker_thread(prepare, directory)
    context = Task.open(directory)
    return await asyncio.gather(
        business(str(context.experiment("group-1")), hold=hold),
        business(str(context.experiment("group-2")), fail=fail, hold=hold),
    )


@task
def inspect_experiment(directory, alternate):
    context = Task.open(directory)
    experiment = Path(alternate) if alternate else context.experiment("group-1")
    models = resolve(load_yaml(experiment / "experiment.yaml"), current_settings())
    result = {"directory": str(experiment), "models": models.names,
            "analysis_model": models.default(), "test_model": models.default(index=1),
            "settings_cwd": str(current_settings().cwd)}
    (context.directory / "inspection.json").write_text(json.dumps(result))
    return result


@flow
def inspect(directory: str, alternate: str | None = None):
    return inspect_experiment(directory, alternate)


@flow
def peer(directory: str):
    # This independent run uses the same service and must survive another run's cancellation.
    experiment = Task.open(directory).experiment("group-1")
    execute(str(experiment), "main/worker", ["sh", "-c", "touch /state/peer.started; while [ ! -e /state/peer.release ]; do sleep .05; done"])
