from contextlib import contextmanager
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from wcs_cli import Settings
from wcs_cli.events import make_event


def scene_support():
    spec = importlib.util.spec_from_file_location(
        "progress_scene_support", Path(__file__).with_name("support.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_progress_waits_for_history_visibility_and_reads_later_pages(
    tmp_path, monkeypatch
):
    support = scene_support()
    identity = uuid4()
    root = SimpleNamespace(
        created=datetime.now(timezone.utc),
        state=SimpleNamespace(is_final=lambda: False),
    )
    target = make_event(
        "urn:test:progress",
        "wcs.command.progress",
        {"phase": "detached", "completed": 1, "total": 2},
    )
    unrelated = make_event(
        "urn:test:progress", "wcs.command.progress", {"phase": "other"}
    )
    connection = Mock()
    connection.read_flow_run.return_value = root
    # Model delayed persistence: an immediate history snapshot has no progress.
    connection.read_events.side_effect = [
        SimpleNamespace(events=[], next_page=None),
        SimpleNamespace(
            events=[SimpleNamespace(payload={"wcs_event": unrelated})],
            next_page="next-page",
        ),
    ]
    connection.read_events_page.return_value = SimpleNamespace(
        events=[SimpleNamespace(payload={"wcs_event": target})], next_page=None
    )

    @contextmanager
    def client(settings):
        yield connection

    monkeypatch.setattr(support, "client", client)
    monkeypatch.setattr(support.time, "sleep", Mock())
    assert (
        support.wait_progress_history(identity, "detached", Settings(tmp_path, {}))
        == target
    )
    assert connection.read_events.call_count == 2
    connection.read_events_page.assert_called_once_with("next-page")
    event_filter = connection.read_events.call_args.kwargs["filter"]
    assert event_filter.any_resource.id == ["prefect.flow-run." + str(identity)]
    assert event_filter.event.name == ["wcs.command.progress"]


def test_missing_progress_reports_terminal_run_instead_of_waiting_forever(
    tmp_path, monkeypatch
):
    support = scene_support()
    identity = uuid4()
    root = SimpleNamespace(
        created=datetime.now(timezone.utc),
        state_name="Failed",
        state=SimpleNamespace(is_final=lambda: True),
    )
    connection = Mock()
    connection.read_flow_run.return_value = root
    connection.read_events.return_value = SimpleNamespace(events=[], next_page=None)

    @contextmanager
    def client(settings):
        yield connection

    monkeypatch.setattr(support, "client", client)
    with pytest.raises(
        AssertionError, match="reached Failed before progress 'detached'"
    ):
        support.wait_progress_history(identity, "detached", Settings(tmp_path, {}))
