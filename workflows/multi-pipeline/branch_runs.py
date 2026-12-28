"""Schedule and resume one parallel group using native WCS worker runs."""

import asyncio
from importlib import import_module
from pathlib import Path
from uuid import UUID

from prefect import task
from prefect.context import FlowRunContext
from prefect.exceptions import MissingResult
from prefect.utilities.asyncutils import run_coro_as_sync
from wcs_cli import current_settings
from wcs_cli.output import UsageError
from wcs_exp.prefect_config import client, read_for_coordinator
from wcs_exp import workflow, workflow_processes


ENTRYPOINT = "workflows/multi-pipeline/generate.py:branch"
BRANCH_FLOW = "testsuite-multi-group"
PARAMETERS = {"recipe", "analysis_directory", "partition", "role", "options"}
JUDGE_ENTRYPOINTS = ("workflows/tasks/multi-judge.py:infer_group",
                     "workflows/tasks/multi-judge.py:golden_group")
JUDGE_PARAMETERS = {"plan", "role", "options"}


@task(name=BRANCH_FLOW)
def group_slot():
    """Native parent link for one independently scheduled group."""


def judge_entrypoint(run):
    raw = run.parameters
    if not run.deployment_id or not raw.get("settings_cwd"):
        return None
    return next((entry for entry in JUDGE_ENTRYPOINTS
                 if raw.get("entrypoint") == str(Path(raw["settings_cwd"]) / entry)), None)


def group_parameters(run):
    raw = getattr(run, "parameters", {})
    fields = PARAMETERS
    if "entrypoint" in raw:
        if judge_entrypoint(run):
            fields = JUDGE_PARAMETERS
        elif raw["entrypoint"] != str(Path(raw["settings_cwd"]) / ENTRYPOINT):
            return None
        raw = {"directory": raw["directory"], **raw["parameters"]}
    required = fields | {"directory"}
    optional = {"refine_until"} if fields == PARAMETERS else set()
    if not required <= raw.keys() <= required | optional:
        return None
    if raw["role"] != run.name:
        return None
    return raw


def attempts(connection, pipeline_id):
    runs = workflow.child_runs(connection, [pipeline_id])
    return sorted((run for run in runs if group_parameters(run)),
                  key=lambda run: (run.created, run.id))


def failure(run):
    return run.state and run.state.type.value in {"FAILED", "CRASHED"}


def retry(root_id, branch_id, settings, *, extra_rounds=None):
    if extra_rounds is not None and (type(extra_rounds) is not int or extra_rounds < 1):
        raise UsageError("Additional refinement rounds must be a positive integer")
    with client(settings) as connection:
        root = connection.read_flow_run(UUID(str(root_id)))
        selected = connection.read_flow_run(UUID(str(branch_id)))
        if judge_entrypoint(selected):
            raise UsageError('Evaluation groups cannot be rerun')
        params = group_parameters(selected)
        slot = workflow.parallel_slot(selected)
        if extra_rounds is not None:
            if not params or not slot or not selected.state or not selected.state.is_completed():
                raise UsageError("Select a completed parallel generation group")
        elif (not params or not slot or not selected.state
              or selected.state.type.value not in workflow.PARALLEL_RETRY_STATES):
            raise UsageError("Select a failed, crashed, or cancelled parallel group")
        if (root.parameters.get("settings_cwd") != str(settings.cwd)
                or root.parameters.get("directory") != params["directory"]):
            raise UsageError("The group does not belong to this Task run")
        pipeline_id = connection.read_task_run(slot).flow_run_id
        parent = connection.read_flow_run(pipeline_id)
        cancelled_parent = bool(parent.state and parent.state.is_cancelled())
        while parent.id != root.id and parent.parent_task_run_id:
            owner = connection.read_task_run(parent.parent_task_run_id)
            parent = connection.read_flow_run(owner.flow_run_id)
            cancelled_parent |= bool(parent.state and parent.state.is_cancelled())
        if parent.id != root.id:
            raise UsageError("The group does not belong to this workflow run")
        latest = next(run for run in reversed(attempts(connection, pipeline_id))
                      if workflow.parallel_slot(run) == slot)
        if latest.id != selected.id:
            return {"run_id": str(latest.id), "state": latest.state_name, "reused": True}
        if not selected.deployment_id and connection.read_flow(selected.flow_id).name != BRANCH_FLOW:
            raise UsageError("The selected subflow is not a parallel generation group")
    action = "retry"
    if extra_rounds is not None:
        from AutoTestSuiteV2.shared.lib_io import load_json
        from wcs_task import Task

        generate = import_module("workflows.multi-pipeline.generate")
        context = Task.open(params["directory"])
        try:
            plan = load_json(params["partition"])
        except FileNotFoundError as error:
            raise UsageError("The original group partition is unavailable") from error
        saved = generate.published_group(context, plan, params["role"], source_run=selected.id)
        if saved is None or "completed_refine_rounds" not in saved["result"]:
            raise UsageError("Select the latest group run with a usable publication")
        params = {**params, "refine_until": saved["result"]["completed_refine_rounds"] + extra_rounds}
        action = "refine"
    key = f"wcs:{action}:{selected.id}"

    def submit_retry(params, slot, key, settings):
        association = (
            {"tags": workflow.parallel_retry_tags(pipeline_id, slot)}
            if cancelled_parent else {"parent_task_run_id": slot}
        )
        return workflow.submit(
            ENTRYPOINT, params["directory"],
            {field: value for field, value in params.items() if field != "directory"},
            settings, name=params["role"], idempotency_key=key, **association,
        )

    if selected.state.is_cancelled():
        workflow_processes.terminate(selected)
    if root.state and root.state.is_final():
        return submit_retry(params, slot, key, settings)
    attempt = submit_attempt(params, slot, key, settings, submit_retry, root_id=root.id)
    if attempt is None:
        raise UsageError("The parent workflow is being cancelled")
    return attempt


def submit(params, slot, key, settings):
    return workflow.submit(
        ENTRYPOINT, params["directory"], {name: params[name] for name in PARAMETERS}, settings,
        parent_task_run_id=slot, name=params["role"], idempotency_key=key,
    )


async def launch(params, *, wait_for=None, submitter=None):
    settings = current_settings()
    pipeline_id = FlowRunContext.get().flow_run.id
    slot = await group_slot.create_run(wait_for=[] if wait_for is None else [wait_for])
    key = f"wcs:group:{pipeline_id}:{params['role']}"
    return await asyncio.to_thread(submit_attempt, params, slot.id, key, settings, submitter)


def submit_attempt(params, slot, key, settings, submitter=None, *, root_id=None):
    from wcs_exp.workflow_runtime import runtime

    cancel_marker = workflow_processes.marker(params["directory"], root_id or runtime.get().root_flow_run_id)
    if cancel_marker.exists():
        return None
    submitted = (submitter or submit)(params, slot, key, settings)
    if cancel_marker.exists():
        workflow.cancel(submitted["run_id"], settings)
    return submitted


def latest_groups(connection, pipeline_id):
    return {run.name: run for run in attempts(connection, pipeline_id)}


def outcome(run):
    row = {"role": run.name, "branch_run_id": str(run.id),
           "state": run.state_type.value.lower() if run.state_type else "scheduled"}
    if run.state and run.state.is_completed():
        try:
            result = run_coro_as_sync(run.state.aresult())
        except MissingResult:
            pass  # Inline runs from before worker scheduling did not persist results.
        else:
            row.update(result)
    elif failure(run):
        row["error"] = run.state.message
    if (params := group_parameters(run)) and params.get("refine_until") is not None:
        row["refine_until"] = params["refine_until"]
    return row


def finished_groups(settings, pipeline_id, roles):
    def read(connection):
        latest = latest_groups(connection, pipeline_id)
        if all(role in latest and latest[role].state and latest[role].state.is_final() for role in roles):
            return [outcome(latest[role]) for role in roles]
        return None

    return read_for_coordinator(settings, read)


async def wait_for_groups(roles):
    settings = current_settings()
    pipeline_id = FlowRunContext.get().flow_run.id
    while True:
        rows = await asyncio.to_thread(finished_groups, settings, pipeline_id, roles)
        if rows is not None:
            return rows
        await asyncio.sleep(2)
