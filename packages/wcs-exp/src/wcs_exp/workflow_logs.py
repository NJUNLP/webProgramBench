"""Export native workflow log records through the same persistent Events channel."""

from contextlib import contextmanager
from datetime import datetime, timezone
import logging
from uuid import UUID

from prefect.events.worker import EventsWorker
from wcs_cli.events import make_event

from .workflow_events import emit_workflow_event


@contextmanager
def capture_logs(root_flow_run_id):
    sent = False

    class Forward(logging.Handler):
        def emit(self, record):
            nonlocal sent
            from .workflow_runtime import runtime

            context = runtime.get(None)
            if context is None or context.root_flow_run_id != root_flow_run_id:
                return
            # Container logs already have their original CloudEvent; avoid a second copy.
            if record.name.endswith(".wcs_events"):
                return
            event = make_event(
                "urn:prefect:logs",
                "wcs.command.log",
                {
                    "stream": "prefect",
                    "level": record.levelname,
                    "name": record.name,
                    "text": record.getMessage() + "\n",
                },
                subject="prefect.flow-run." + root_flow_run_id,
            )
            event["time"] = datetime.fromtimestamp(
                record.created, timezone.utc
            ).isoformat()
            try:
                emitted = emit_workflow_event(
                    event,
                    id=UUID(event["id"]),
                    resource={
                        "prefect.resource.id": "prefect.flow-run." + root_flow_run_id
                    },
                )
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "Could not forward Prefect log event %s: %s", event["id"], type(exc).__name__
                )
            else:
                sent = sent or emitted is not None

    handler = Forward()
    loggers = [
        logging.getLogger(name) for name in ("prefect.flow_runs", "prefect.task_runs")
    ]
    for logger in loggers:
        logger.addHandler(handler)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeHandler(handler)
        if sent:
            EventsWorker.instance().drain()
