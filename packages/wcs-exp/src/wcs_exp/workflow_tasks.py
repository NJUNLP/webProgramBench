"""Native Prefect tasks for resident experiment services."""

from contextlib import contextmanager
import json
import logging
from pathlib import Path
from uuid import uuid5, NAMESPACE_URL

from prefect import task, get_run_logger
from prefect.artifacts import (
    create_link_artifact,
)
from prefect.client.schemas.actions import ArtifactCreate, ArtifactUpdate
from prefect.cache_policies import NO_CACHE
from prefect.context import TaskRunContext
from prefect.exceptions import EventTooLarge
from prefect.logging.loggers import PrefectLogAdapter
from wcs_cli import event_scope
from wcs_cli.events import decode_event

from . import operations
from .results import document
from .workflow_events import emit_workflow_event
from .workflow_runtime import runtime
from .prefect_config import client


logger = logging.getLogger(__name__)


class TaskExecutionError(RuntimeError):
    def __init__(self, data, code):
        self.data, self.code = data, code
        super().__init__(
            f"{data.get('service')}: execution={data.get('execution_status')}, process_exit_code={data.get('process_exit_code')}; logs={data.get('stdout')}"
        )


class Telemetry:
    def __init__(self, forward):
        self.forward, self.pending = forward, b""

    def consume(self, stream, chunk):
        if stream != "stdout":
            return
        self.pending += chunk
        while b"\n" in self.pending:
            line, self.pending = self.pending.split(b"\n", 1)
            self.line(line)

    def line(self, line):
        try:
            self.forward(decode_event(line))
        except Exception as exc:
            logger.warning("Could not forward CloudEvents stdout: %s", type(exc).__name__)

    def finish(self):
        if self.pending:
            self.line(self.pending)
            self.pending = b""


class Bridge:
    def __init__(self, context, *, structured=False):
        self.context, self.structured = context, structured
        self.task = TaskRunContext.get().task_run
        self.artifacts = {}

    def __call__(self, event):
        try:
            identity = uuid5(
                NAMESPACE_URL,
                json.dumps([event["source"], event["id"]], ensure_ascii=False)
                .encode("utf-8", errors="replace"),
            )
            emitted = emit_workflow_event(
                event,
                id=identity,
                resource={
                    "prefect.resource.id": f"prefect.task-run.{self.task.id}",
                    "prefect.resource.name": self.task.name,
                },
                related=[
                    {
                        "prefect.resource.id": "prefect.flow-run."
                        + self.context.root_flow_run_id,
                        "prefect.resource.role": "flow-run",
                    }
                ],
            )
            if emitted is None:
                raise RuntimeError("Prefect event publication unavailable")
            data = emitted.payload["wcs_event"].get("data") or {}
            if event["type"].endswith(".log"):
                run_logger = get_run_logger()
                PrefectLogAdapter(
                    run_logger.logger.getChild("wcs_events"), run_logger.extra
                ).info("[%s] %s", data.get("stream", "log"), data.get("text", ""))
            if (
                event["type"].endswith(".progress")
                and isinstance(data.get("total"), (int, float))
                and data["total"] > 0
                and isinstance(data.get("completed"), (int, float))
            ):
                phase = str(data.get("phase", "progress"))
                percent = 100 * data["completed"] / data["total"]
                metadata = {"wcs_progress": json.dumps(data, ensure_ascii=False),
                            "attempt": str(self.task.run_count),
                            "task_name": TaskRunContext.get().task.name}
                with client(self.context.settings) as connection:
                    if phase not in self.artifacts:
                        artifact = connection.create_artifact(ArtifactCreate(
                            type="progress", data=percent, description=phase,
                            metadata_=metadata, task_run_id=self.task.id,
                            flow_run_id=self.task.flow_run_id))
                        self.artifacts[phase] = artifact.id
                    else:
                        connection.update_artifact(self.artifacts[phase], ArtifactUpdate(
                            data=percent, description=phase, metadata_=metadata))
        except EventTooLarge as exc:
            logger.warning("%s (%r)", exc, event.get("id"))
        except Exception as exc:
            logger.warning("Could not deliver workflow event %r: %s",
                           event.get("id"), type(exc).__name__)


@contextmanager
def operation(command, directory, service, *, structured=False):
    context = runtime.get()
    bridge = Bridge(context, structured=structured)

    def observed(event):
        data = event.get("data")
        if (
            structured
            and event["type"] == "wcs.command.log"
            and isinstance(data, dict)
            and data.get("stream") == "stdout"
        ):
            return
        bridge(event)

    with event_scope(
        "urn:wcs:wcs-exp:" + command,
        observed,
        context={
            "flow_run_id": context.root_flow_run_id,
            "task_run_id": str(bridge.task.id),
        },
    ) as publisher:
        publisher.emit(
            "wcs.command.started",
            {"command": command, "directory": str(directory), "service": service},
        )
        # Keep Prefect's shared publisher alive across concurrent task completions.
        # The wrapper and the native process lifecycle flush the final events.
        yield context, bridge, publisher


@task(name="exec", retries=0, cache_policy=NO_CACHE, persist_result=True)
def execute(
    directory: str, service: str, argv: list[str], *, events: str | None = None, user: str | None = None
):
    if events not in (None, "stdout"):
        raise ValueError("events must be None or stdout")
    with operation("exec", directory, service, structured=events == "stdout") as (
        context,
        bridge,
        publisher,
    ):
        telemetry = Telemetry(bridge) if events else None
        data, code = operations.execute(
            directory,
            service,
            argv,
            context.settings,
            stream_observer=telemetry.consume if telemetry else None,
            **({'user': user} if user is not None else {}),
        )
        if telemetry:
            telemetry.finish()
        publisher.emit(
            "wcs.command.finished",
            {
                "exit_code": code,
                "result": document("exec", "ok" if code == 0 else "error", data),
            },
        )
        for name in ("stdout", "stderr"):
            try:
                create_link_artifact(
                    link=Path(data[name]).as_uri(), description=name + " raw log"
                )
            except Exception as exc:
                logger.warning(
                    "Could not link %s log artifact: %s", name, type(exc).__name__
                )
        if code:
            raise TaskExecutionError(data, code)
        return data


def _copy(direction, directory, service, source, destination):
    with operation("copy." + direction, directory, service) as (context, _, publisher):
        data = operations.copy(
            direction, directory, service, source, destination, context.settings
        )
        publisher.emit(
            "wcs.command.finished",
            {"exit_code": 0, "result": document("copy." + direction, "ok", data)},
        )
        return data


@task(name="copy.in", retries=0, cache_policy=NO_CACHE, persist_result=True)
def copy_in(directory: str, service: str, source: str, destination: str):
    return _copy("in", directory, service, source, destination)


@task(name="copy.out", retries=0, cache_policy=NO_CACHE, persist_result=True)
def copy_out(directory: str, service: str, source: str, destination: str):
    return _copy("out", directory, service, source, destination)
