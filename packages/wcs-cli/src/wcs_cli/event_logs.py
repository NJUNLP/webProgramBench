"""Read structured CloudEvents from JSON Lines files."""

from contextlib import contextmanager

import jsonlines

from .events import decode_event


@contextmanager
def open_event_log(path):
    with open(path, "rb") as stream:
        yield jsonlines.Reader(stream, loads=decode_event).iter(skip_invalid=True)
