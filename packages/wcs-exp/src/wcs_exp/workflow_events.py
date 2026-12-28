"""Limit the Prefect projection of WCS events to one publishable message."""

from datetime import datetime, timezone
from itertools import islice

from prefect.events import emit_event
from prefect.events.schemas.events import ReceivedEvent
from prefect.exceptions import EventTooLarge
from prefect.settings import get_current_settings


MAX_EVENT_BYTES = 1_500_000
NUL_ESCAPE = r"\u0000"


def _forward_text(value):
    if value is None:
        return "None"
    if isinstance(value, (bytes, bytearray)):
        return "[{} Bytes]".format(len(value))
    if not isinstance(value, str):
        value = str(value)
    return value.encode("utf-8", errors="replace").decode("utf-8").replace("\0", NUL_ESCAPE)


def _forward_value(value):
    """Copy event data into UTF-8 text that PostgreSQL can store."""
    if isinstance(value, (str, bytes, bytearray)):
        return _forward_text(value)
    if isinstance(value, list):
        return [_forward_value(item) for item in value]
    if isinstance(value, dict):
        escaped = {}
        for key, item in value.items():
            name = _forward_text(key)
            if name != key:
                # Reserve existing literal keys and keep both fields on collision.
                while name in value or name in escaped:
                    name = name.replace(NUL_ESCAPE, "\\" + NUL_ESCAPE, 1) if isinstance(key, str) and "\0" in key else name + "?"
            escaped[name] = _forward_value(item)
        return escaped
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return _forward_text(value)


def _shorten(value, width, *, limit_members=False):
    if isinstance(value, str):
        return value[:width]
    if isinstance(value, dict):
        items = islice(value.items(), width) if limit_members else value.items()
        return {
            key: _shorten(item, width, limit_members=limit_members)
            for key, item in items
        }
    if isinstance(value, list):
        items = islice(value, width) if limit_members else value
        return [_shorten(item, width, limit_members=limit_members) for item in items]
    return value


def emit_workflow_event(event, *, id, resource, related=None):
    """Publish a CloudEvent using Prefect's serialized size, including its envelope."""
    limit = min(MAX_EVENT_BYTES, get_current_settings().server.events.maximum_size_bytes)
    event = _forward_value(event)
    resource = _forward_value(resource)
    related = _forward_value(related or [])
    occurred = event.get("time") or datetime.now(timezone.utc)
    envelope = ReceivedEvent(
        event=event["type"],
        id=id,
        occurred=occurred,
        resource=resource,
        related=related,
        # The server adds this field on receipt. Size it with full timestamp precision.
        received=datetime.now(timezone.utc).replace(microsecond=999999),
        payload={"wcs_event": event},
    )
    size = envelope.size_bytes
    if size > limit:
        content = "data_base64" if "data_base64" in event else "data"
        if content not in event:
            raise EventTooLarge(size, limit)
        original = event[content]
        bounded = {**event, "wcstruncated": True}
        envelope.payload = {"wcs_event": bounded}

        def fits(width, *, limit_members=False):
            if content == "data_base64":
                bounded[content] = original[:width - width % 4]
            else:
                bounded[content] = _shorten(
                    original, width, limit_members=limit_members
                )
            return envelope.size_bytes <= limit

        # Shorten string values first so ordinary tool events keep their nested keys
        # and numeric token counts. Trim collection members only if shape alone is too big.
        empty_text_fits = fits(0)
        width = limit // 2
        while width and not fits(width, limit_members=not empty_text_fits):
            width //= 2
        if not width and not fits(0, limit_members=not empty_text_fits):
            raise EventTooLarge(envelope.size_bytes, limit)

    return emit_event(
        event=envelope.event,
        id=id,
        occurred=occurred,
        resource=resource,
        related=related,
        payload=envelope.payload,
    )
