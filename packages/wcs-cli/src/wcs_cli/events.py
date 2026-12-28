"""CloudEvents observations with no orchestration dependency or background service."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
from uuid import uuid4

from cloudevents.http import CloudEvent
from cloudevents.conversion import from_json, to_json
from cloudevents.exceptions import GenericException

import logging

logger = logging.getLogger(__name__)


def _json_safe(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (bytes, bytearray)):
        return "[{} Bytes]".format(len(value))
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return str(value)


def decode_event(value: str | bytes) -> dict:
    """Use the official SDK to decode the structured CloudEvents representation."""
    try:
        event = from_json(CloudEvent, value)
    except GenericException as exc:
        raise ValueError("Invalid structured CloudEvent") from exc
    return json.loads(to_json(event))


def make_event(source: str, kind: str, data: dict, *, subject=None) -> dict:
    attributes = {
        "source": source,
        "type": kind,
        "id": str(uuid4()),
        "time": datetime.now(timezone.utc).isoformat(),
        "datacontenttype": "application/json",
    }
    if subject is not None:
        attributes["subject"] = subject
    try:
        return json.loads(to_json(CloudEvent(attributes, data)))
    except Exception:
        logger.warning(
            "Event payload was not JSON serializable; forwarding placeholders: %s",
            type(data).__name__,
        )
        return json.loads(to_json(CloudEvent(attributes, _json_safe(data))))


class Publisher:
    def __init__(self, source, observer, *, subject=None, context=None):
        self.source, self.observer = source, observer
        self.subject = subject
        self.context = context or {}

    def publish(self, event):
        if self.observer is not None:
            self.observer(event)
        return event

    def emit(self, kind, data):
        event = make_event(self.source, kind, data, subject=self.subject)
        if self.subject is None:
            self.subject = "urn:wcs:command:" + event["id"]
            event["subject"] = self.subject
        return self.publish(event)


_publisher: ContextVar[Publisher | None] = ContextVar(
    "wcs_event_publisher", default=None
)


@contextmanager
def event_scope(source, observer, *, subject=None, context=None):
    publisher = Publisher(source, observer, subject=subject, context=context)
    token = _publisher.set(publisher)
    try:
        yield publisher
    finally:
        _publisher.reset(token)


def emit(kind, **data):
    publisher = _publisher.get()
    if publisher is not None:
        return publisher.emit(kind if "." in kind else "wcs.command." + kind, data)


def publish(event):
    publisher = _publisher.get()
    if publisher is not None:
        return publisher.publish(event)


def event_context():
    publisher = _publisher.get()
    return dict(publisher.context) if publisher is not None else {}
