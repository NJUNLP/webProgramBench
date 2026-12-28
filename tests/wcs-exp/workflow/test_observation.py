import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from prefect.events.schemas.events import Event
from prefect.states import Completed, Running
from wcs_cli import Settings
from wcs_exp import workflow


def test_subscribe_before_history_and_deduplicate_handoff(tmp_path, monkeypatch):
    identity = uuid4()
    root = SimpleNamespace(
        id=identity,
        created=datetime.now(timezone.utc),
        state=Running(),
        state_name="Running",
    )
    records = [
        Event(
            event="prefect.flow-run.Running",
            resource={"prefect.resource.id": "prefect.flow-run." + str(identity)},
        )
        for _ in range(3)
    ]
    emitted = []
    connected = False
    queue = asyncio.Queue()
    for event in (records[0], records[2]):
        queue.put_nowait(event)

    class Subscriber:
        async def __aenter__(self):
            nonlocal connected
            connected = True
            return self

        async def __aexit__(self, *args):
            return False

        async def __anext__(self):
            return await queue.get()

    class Connection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def read_flow_run(self, run_id):
            assert run_id == identity
            if len(emitted) == 3:
                root.state, root.state_name = Completed(), "Completed"
            return root

        async def read_events(self, **kwargs):
            assert connected, (
                "History was fetched before the live channel was connected"
            )
            await asyncio.sleep(0)
            return SimpleNamespace(events=records[:2], next_page=None)

    @contextmanager
    def context(*args, **kwargs):
        yield

    monkeypatch.setattr(workflow, "prefect_context", context)
    monkeypatch.setattr(workflow, "get_client", lambda **kwargs: Connection())
    monkeypatch.setattr(
        workflow, "get_events_subscriber", lambda **kwargs: Subscriber()
    )
    monkeypatch.setattr(workflow, "publish", emitted.append)
    result = workflow.events(str(identity), Settings(tmp_path, {}), follow=True)
    assert result["event_count"] == 3
    assert {item["id"] for item in emitted} == {str(item.id) for item in records}


def test_completed_run_reads_all_history_pages_without_subscribing(
    tmp_path, monkeypatch
):
    identity = uuid4()
    root = SimpleNamespace(
        id=identity,
        created=datetime.now(timezone.utc),
        state=Completed(),
        state_name="Completed",
    )
    record = Event(
        event="prefect.flow-run.Completed",
        resource={"prefect.resource.id": "prefect.flow-run." + str(identity)},
    )
    emitted = []
    connection = SimpleNamespace(
        read_flow_run=AsyncMock(return_value=root),
        read_events=AsyncMock(
            return_value=SimpleNamespace(events=[], next_page="page-two")
        ),
        read_events_page=AsyncMock(
            return_value=SimpleNamespace(events=[record], next_page=None)
        ),
    )

    class Client:
        async def __aenter__(self):
            return connection

        async def __aexit__(self, *args):
            return False

    @contextmanager
    def context(*args, **kwargs):
        yield

    monkeypatch.setattr(workflow, "prefect_context", context)
    monkeypatch.setattr(workflow, "get_client", lambda **kwargs: Client())
    monkeypatch.setattr(
        workflow,
        "get_events_subscriber",
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("Terminal run subscribed")
        ),
    )
    monkeypatch.setattr(workflow, "publish", emitted.append)
    assert (
        workflow.events(str(identity), Settings(tmp_path, {}), follow=True)[
            "event_count"
        ]
        == 1
    )
    connection.read_events_page.assert_awaited_once_with("page-two")
    assert emitted[0]["id"] == str(record.id)
