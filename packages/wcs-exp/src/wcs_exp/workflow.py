"""Submit and observe native Prefect runs; no WCS run registry."""

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import UUID, uuid4

from prefect.client.orchestration import get_client
from prefect.client.schemas.filters import FlowRunFilter, FlowFilter
from prefect.client.schemas.objects import StateType
from prefect.deployments.runner import RunnerDeployment, EntrypointType
from prefect.events.clients import get_events_subscriber
from prefect.events.filters import (
    EventFilter,
    EventOccurredFilter,
    EventAnyResourceFilter,
    EventOrder,
)
from prefect.states import Cancelling
from prefect.exceptions import ObjectNotFound
from prefect.utilities.urls import url_for
from wcs_cli import SettingsError, emit, publish
from wcs_cli.events import make_event
from wcs_cli.output import UsageError
from wcs_resource_manager.connection import docker_connection

from .prefect_config import prefect_context, client
from .workflow_runtime import run_workflow


PARALLEL_RETRY_STATES = frozenset({"FAILED", "CRASHED", "CANCELLED"})
_RETRY_PIPELINE_TAG = "wcs:retry-pipeline:"
_RETRY_SLOT_TAG = "wcs:retry-slot:"


class SubmissionUnknown(RuntimeError):
    """A create request may have committed even though its response was not usable."""


def submit(entrypoint, directory, parameters, settings, *, parent_task_run_id=None,
           name=None, idempotency_key=None, tags=(), work_queue_name=None):
    if not isinstance(parameters, dict) or "directory" in parameters:
        raise UsageError(
            "params must be a JSON object without the reserved directory key"
        )
    source, separator, function = str(entrypoint).rpartition(":")
    if not separator or not source or not function:
        raise UsageError("ENTRYPOINT must use file.py:flow")
    absolute_entrypoint = str((settings.cwd / source).resolve()) + ":" + function
    directory = str((settings.cwd / directory).resolve())
    pool_name = settings.require("WCS_PREFECT_WORK_POOL")
    with client(settings) as connection:
        pool = connection.read_work_pool(pool_name)
        if pool.type != "process":
            raise SettingsError(
                "The local workflow adapter requires a process work pool"
            )
        deployment_name = "worker-" + str(pool.id)
        try:
            deployment = connection.read_deployment_by_name(
                run_workflow.name + "/" + deployment_name
            )
            deployment_id = deployment.id
        except ObjectNotFound:
            native = RunnerDeployment.from_flow(
                run_workflow,
                name=deployment_name,
                work_pool_name=pool_name,
                entrypoint_type=EntrypointType.MODULE_PATH,
            )
            flow_id = connection.create_flow(run_workflow)
            deployment_id = connection.create_deployment(
                flow_id=flow_id,
                name=deployment_name,
                entrypoint=native.entrypoint,
                path=native._path,
                parameter_openapi_schema=native._parameter_openapi_schema.model_dump(),
                work_pool_name=pool_name,
                enforce_parameter_schema=True,
            )
        # Native idempotency protects the SDK's own transport retries. Never resubmit on an unknown response.
        try:
            run = connection.create_flow_run_from_deployment(
                deployment_id,
                parameters={
                    "entrypoint": absolute_entrypoint,
                    "directory": directory,
                    "settings_cwd": str(settings.cwd),
                    "parameters": parameters,
                },
                job_variables={"working_dir": str(settings.cwd)},
                idempotency_key=idempotency_key or str(uuid4()),
                parent_task_run_id=parent_task_run_id,
                name=name,
                **({"tags": tags} if tags else {}),
                **({"work_queue_name": work_queue_name} if work_queue_name else {}),
            )
        except Exception as exc:
            if getattr(getattr(exc, "response", None), "status_code", 500) < 500:
                raise
            raise SubmissionUnknown(type(exc).__name__) from exc
        result = {
            "run_id": str(run.id),
            "state": run.state_name,
            "directory": directory,
            "deployment_id": str(deployment_id),
            "submission_status": "submitted",
        }
        result["ui_url"] = url_for("flow-run", obj_id=run.id)
        emit("wcs.workflow.submitted", **result)
        return result


def _pages(read, **kwargs):
    offset = 0
    while True:
        page = read(offset=offset, **kwargs)
        if not page:
            return
        yield from page
        offset += len(page)


def parallel_retry_tags(pipeline_id, slot):
    return [f"{_RETRY_PIPELINE_TAG}{pipeline_id}", f"{_RETRY_SLOT_TAG}{slot}"]


def parallel_slot(run):
    if run.parent_task_run_id:
        return run.parent_task_run_id
    for tag in getattr(run, "tags", ()):
        if tag.startswith(_RETRY_SLOT_TAG):
            try:
                return UUID(tag.removeprefix(_RETRY_SLOT_TAG))
            except ValueError:
                continue
    return None


def child_runs(connection, parent_ids, *, include_retries=True):
    # The retry tags retain the display slot without attaching the new run to
    # Prefect's cancellation lifecycle for the old coordinator.
    parents = {"any_": parent_ids}
    flow_filter = FlowRunFilter(
        operator="or_",
        parent_flow_run_id=parents,
        tags={"any_": [f"{_RETRY_PIPELINE_TAG}{identity}" for identity in parent_ids]},
    ) if include_retries else FlowRunFilter(parent_flow_run_id=parents)
    return _pages(connection.read_flow_runs, flow_run_filter=flow_filter)


def _tree(connection, root, *, include_retries=True):
    flows, pending = {root.id: root}, [root.id]
    while pending:
        children = list(child_runs(connection, pending, include_retries=include_retries))
        pending = [flow.id for flow in children if flow.id not in flows]
        flows.update({flow.id: flow for flow in children})
    tasks = list(
        _pages(
            connection.read_task_runs,
            flow_run_filter=FlowRunFilter(id={"any_": list(flows)}),
        )
    )
    return flows, tasks


def _evidence(root, children=()):
    directory = root.parameters.get("directory")
    if not directory:
        return []
    run_ids = {str(root.id), *(str(child.id) for child in children
                               if child.parameters.get("directory") == directory)}
    evidence = []
    for attempt in Path(directory).glob("logs/exec/*/attempt.json"):
        data = json.loads(attempt.read_text())
        if data.get("workflow", {}).get("flow_run_id") not in run_ids:
            continue
        terminal = attempt.with_name("result.json")
        if terminal.exists():
            data = json.loads(terminal.read_text())
        evidence.append(data)
    pending = [
        item
        for item in evidence
        if item.get("execution_status") == "unknown" and item.get("exec_id")
    ]
    if pending:
        engine = None
        try:
            engine = docker_connection().client()
            for item in pending:
                try:
                    actual = engine.api.exec_inspect(item["exec_id"])
                    item["remote_running"] = actual.get("Running")
                    if (
                        actual.get("Running") is False
                        and actual.get("ExitCode") is not None
                    ):
                        item.update(
                            execution_status="completed",
                            process_exit_code=actual["ExitCode"],
                            observation_source="docker",
                        )
                except Exception as exc:
                    item["observation_error"] = type(exc).__name__
        except Exception as exc:
            for item in pending:
                item["observation_error"] = type(exc).__name__
        finally:
            if engine is not None:
                engine.close()
    return evidence


def list_runs(settings, *, directory=None, state=None, offset=0, limit=50):
    """Page native WCS submissions by creation time, newest first."""
    wanted = str((settings.cwd / directory).resolve()) if directory else None
    state_filter = None
    if state:
        state_filter = {"name": {"any_": [state]}}
        if state in StateType.__members__:
            state_filter.update(operator="or_", type={"any_": [state]})
    roots = FlowRunFilter(parent_task_run_id={"is_null_": True}, state=state_filter)
    matched = []
    with client(settings) as connection:
        for run in _pages(
            connection.read_flow_runs,
            flow_filter=FlowFilter(name={"any_": [run_workflow.name]}),
            flow_run_filter=roots,
        ):
            # Detached retries also have no parent task. Their slot tag still identifies a branch.
            if parallel_slot(run) is not None:
                continue
            params = run.parameters
            if not all(key in params for key in ('settings_cwd', 'directory', 'entrypoint')):
                continue
            if Path(params['settings_cwd']).resolve() != settings.cwd:
                continue
            if wanted and str(Path(params['directory']).resolve()) != wanted:
                continue
            if state and state not in (run.state_name, run.state_type.value if run.state_type else None):
                continue
            matched.append(run)
    # Prefect's supported FlowRunSort values do not include creation time.
    # Sort the complete matching set before slicing, not each API/UI page.
    matched.sort(key=lambda run: (run.created, str(run.id)), reverse=True)
    page = matched[offset:None if limit is None else offset + limit]
    from .workflow_processes import receipt
    results = [{'run_id': str(run.id), 'name': run.name,
                'state': run.state_name, 'state_type': run.state_type.value if run.state_type else None,
                'directory': run.parameters['directory'], 'entrypoint': run.parameters['entrypoint'],
                'parameters': run.parameters.get('parameters', {}),
                'created': run.created.isoformat(), 'run_count': run.run_count,
                **({'process_cleanup': receipt(run)} if run.state_type and run.state_type.value == 'CANCELLED' else {})}
               for run in page]
    end = offset + len(page)
    return {'runs': results, 'offset': offset, 'next_offset': end if page and end < len(matched) else None}


def status(run_id, settings, *, include_evidence=True):
    from .workflow_processes import receipt
    with client(settings) as connection:
        root = connection.read_flow_run(UUID(str(run_id)))
        flows, tasks = _tree(connection, root)
        artifacts = list(
            _pages(
                connection.read_artifacts,
                flow_run_filter=FlowRunFilter(id={"any_": list(flows)}),
            )
        )
        flow_names = {identity: connection.read_flow(identity).name
                      for identity in {getattr(flow, 'flow_id', None) for flow in flows.values()} if identity}
        return {
            "run_id": str(root.id),
            "state": root.state_name,
            "state_type": root.state_type.value if root.state_type else None,
            "state_message": root.state.message if root.state else None,
            **({'process_cleanup': receipt(root)} if root.state and root.state.is_cancelled() else {}),
            "directory": root.parameters.get("directory"),
            "entrypoint": root.parameters.get("entrypoint"),
            "parameters": root.parameters.get("parameters", {}),
            "deployment_id": str(root.deployment_id) if root.deployment_id else None,
            "flows": [
                {"run_id": str(flow.id), "name": flow.name, "state": flow.state_name,
                 "flow_name": flow_names.get(getattr(flow, 'flow_id', None)),
                 "created": flow.created.isoformat() if getattr(flow, 'created', None) else '',
                 "state_message": flow.state.message if flow.state else None,
                 "state_type": flow.state_type.value if flow.state_type else None,
                 "run_count": getattr(flow, 'run_count', 1),
                 "parameters": flow.parameters,
                 "parent_task_run_id": str(slot) if (slot := parallel_slot(flow)) else None}
                for flow in flows.values()
            ],
            "tasks": [
                {
                    "task_run_id": str(task.id),
                    "flow_run_id": str(task.flow_run_id),
                    "inputs": {key: [value.model_dump(mode='json') for value in values]
                               for key, values in task.task_inputs.items()},
                    "name": task.name,
                    "state": task.state_name,
                    "state_type": task.state_type.value if task.state_type else None,
                    "task_key": task.task_key,
                    "created": task.created.isoformat(),
                    "start_time": task.start_time.isoformat() if task.start_time else None,
                    "end_time": task.end_time.isoformat() if task.end_time else None,
                    "run_count": task.run_count,
                }
                for task in tasks
            ],
            "artifacts": [
                {"id": str(item.id), "type": item.type, "data": item.data,
                 "task_run_id": str(item.task_run_id) if item.task_run_id else None,
                 "flow_run_id": str(item.flow_run_id) if item.flow_run_id else None,
                 "description": item.description, "metadata": item.metadata_ or {},
                 "created": item.created.isoformat(), "updated": item.updated.isoformat()}
                for item in artifacts
            ],
            **({"remote_executions": _evidence(root, flows.values())} if include_evidence else {}),
        }


def cancel_linked_runs(root, settings):
    """Cancel scheduled WCS child processes along with their owning run."""
    from . import workflow_processes
    with client(settings) as connection:
        flows, _ = _tree(connection, root, include_retries=False)
        for child in flows.values():
            if (child.id == root.id or not child.deployment_id or not child.state
                    or child.state.is_final() or child.parameters.get('settings_cwd') != str(settings.cwd)):
                continue
            workflow_processes.mark(child)
            connection.set_flow_run_state(child.id, Cancelling())
            workflow_processes.terminate(child)


def cancel(run_id, settings):
    from . import workflow_processes
    with client(settings) as connection:
        root = connection.read_flow_run(UUID(str(run_id)))
        if not all(key in root.parameters for key in ('directory', 'settings_cwd', 'entrypoint')):
            raise UsageError('Use the WCS submission run ID returned by workflow run; this ID has no complete WCS cancellation scope')
        response = None
        cleanup = None
        if not root.state.is_completed():
            workflow_processes.mark(root)
        try:
            if not root.state.is_final():
                response = connection.set_flow_run_state(root.id, Cancelling())
                cancel_linked_runs(root, settings)
        finally:
            if not root.state.is_completed():
                cleanup = workflow_processes.terminate(root)
        current = connection.read_flow_run(root.id)
        return {
            "run_id": str(root.id),
            "state": current.state_name,
            "cancellation_requested": response is not None,
            "request_status": str(response.status.value)
            if response
            else "already_terminal",
            "remote_executions": _evidence(root),
            'process_cleanup': cleanup,
        }


def _event_document(event):
    if event.payload.get("wcs_event"):
        return event.payload["wcs_event"]
    data = {
        "event": event.event,
        "resource": dict(event.resource),
        "related": [dict(item) for item in event.related],
        "payload": event.payload,
    }
    converted = make_event(
        "urn:prefect", "wcs.workflow.state", data, subject=event.resource.id
    )
    converted.update(id=str(event.id), time=event.occurred.isoformat())
    return converted


async def observe_events(run_id, follow, settings, observer=None):
    identity = UUID(str(run_id))
    with prefect_context(settings, require_api=True):
        async with get_client(httpx_settings={"timeout": None}) as connection:
            root = await connection.read_flow_run(identity)
            # Subscribe before history. New descendants are resolved from native parent records.
            filter = EventFilter(
                occurred=EventOccurredFilter(
                    since=root.created, until=datetime.max.replace(tzinfo=timezone.utc)
                ),
                any_resource=EventAnyResourceFilter(
                    id_prefix=["prefect.flow-run.", "prefect.task-run."]
                ),
                order=EventOrder.ASC,
            )
            known = {identity: True}
            seen = set()
            count = 0

            async def belongs(event):
                ids = [
                    item.id
                    for item in [event.resource, *event.related]
                    if item.id.startswith("prefect.flow-run.")
                ]
                if not ids and event.resource.id.startswith("prefect.task-run."):
                    task = await connection.read_task_run(
                        UUID(event.resource.id.rsplit(".", 1)[1])
                    )
                    ids = ["prefect.flow-run." + str(task.flow_run_id)]
                for resource in ids:
                    current = UUID(resource.rsplit(".", 1)[1])
                    trail = []
                    while current not in known:
                        trail.append(current)
                        flow = await connection.read_flow_run(current)
                        if (slot := parallel_slot(flow)) is None:
                            known[current] = False
                            break
                        parent = await connection.read_task_run(slot)
                        current = parent.flow_run_id
                    accepted = known[current]
                    known.update({item: accepted for item in trail})
                    if accepted:
                        return True
                return False

            async def consume(event):
                nonlocal count
                if event.id not in seen and await belongs(event):
                    seen.add(event.id)
                    if observer is None:
                        publish(_event_document(event))
                    else:
                        await observer(_event_document(event))
                    count += 1

            async def history():
                historical = filter.model_copy(
                    update={
                        "occurred": EventOccurredFilter(
                            since=root.created, until=datetime.now(timezone.utc)
                        )
                    }
                )
                # This Prefect endpoint caps page size at 50 (the SDK default is 100).
                # Follow next_page until exhausted; this is not a history/result limit.
                page = await connection.read_events(filter=historical, limit=50)
                while True:
                    for event in page.events:
                        await consume(event)
                    if not page.next_page:
                        break
                    page = await connection.read_events_page(page.next_page)

            if not follow or root.state.is_final():
                await history()
                return {
                    "run_id": str(identity),
                    "state": root.state_name,
                    "event_count": count,
                }
            async with get_events_subscriber(filter=filter) as subscriber:
                incoming = asyncio.create_task(anext(subscriber))
                try:
                    await history()
                    last_state_check = 0
                    while True:
                        # Polling cadence is not a run deadline: wait for any duration until terminal/interrupted.
                        done, _ = await asyncio.wait({incoming}, timeout=0.5)
                        if done:
                            await consume(incoming.result())
                            incoming = asyncio.create_task(anext(subscriber))
                        now = asyncio.get_running_loop().time()
                        if now - last_state_check < 0.5:
                            continue
                        last_state_check = now
                        # A persisted business event can arrive in the subscribe/history
                        # handoff without reaching the live socket. Reconcile on idle;
                        # stable native identities suppress duplicates, never business.
                        if not done:
                            await history()
                        current = await connection.read_flow_run(identity)
                        if current.state.is_final():
                            await history()
                            if incoming.done():
                                await consume(incoming.result())
                            return {
                                "run_id": str(identity),
                                "state": current.state_name,
                                "event_count": count,
                            }
                finally:
                    incoming.cancel()
                    await asyncio.gather(incoming, return_exceptions=True)


def events(run_id, settings, *, follow=False):
    return asyncio.run(observe_events(run_id, follow, settings))


def run(entrypoint, directory, parameters, settings, *, detach=False):
    submitted = None
    try:
        submitted = submit(entrypoint, directory, parameters, settings)
        if detach:
            return submitted, 0
        observed = events(submitted["run_id"], settings, follow=True)
        data = status(submitted["run_id"], settings)
        data["event_count"] = observed["event_count"]
        return data, 0 if data["state_type"] == "COMPLETED" else 1
    except KeyboardInterrupt:
        return {
            **(submitted or {}),
            "interrupted": True,
            "message": "Observer disconnected; run was not cancelled",
        }, 130
    except (SettingsError, UsageError):
        raise
    except Exception as exc:
        return {
            **(
                submitted
                or {
                    "submission_status": "unknown"
                    if isinstance(exc, SubmissionUnknown)
                    else "not_submitted"
                }
            ),
            "observation_error": f"{type(exc).__name__}: {exc}",
        }, 1
