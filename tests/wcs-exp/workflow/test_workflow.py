from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from wcs_cli import Settings, SettingsError
from wcs_cli.output import UsageError
from wcs_exp import workflow
from wcs_exp.workflow_tasks import Telemetry
from wcs_cli.events import make_event


def test_missing_server_does_not_run_user_code(tmp_path):
    from prefect.settings import temporary_settings, PREFECT_API_URL

    # A user's native profile may point to a real server. Isolate the missing
    # server condition rather than assuming the host has no Prefect settings.
    with temporary_settings({PREFECT_API_URL: None}), pytest.raises(SettingsError):
        workflow.submit(
            "absent.py:flow",
            "experiment",
            {},
            Settings(tmp_path, {"WCS_PREFECT_WORK_POOL": "test"}),
        )


@pytest.mark.parametrize("parameters", [[], {"directory": "duplicate"}])
def test_invalid_parameters_do_not_submit(tmp_path, parameters):
    with pytest.raises(UsageError):
        workflow.submit(
            "absent.py:flow", "experiment", parameters, Settings(tmp_path, {})
        )


def test_submission_passes_only_paths_and_explicit_parameters(tmp_path, monkeypatch):
    connection = Mock()
    connection.read_work_pool.return_value = SimpleNamespace(id=uuid4(), type="process")
    connection.read_deployment_by_name.return_value = SimpleNamespace(id=uuid4())
    connection.create_flow_run_from_deployment.side_effect = [
        SimpleNamespace(id=uuid4(), state_name="Scheduled"),
        SimpleNamespace(id=uuid4(), state_name="Scheduled"),
    ]

    @contextmanager
    def client(settings):
        yield connection

    monkeypatch.setattr(workflow, "client", client)
    settings = Settings(
        tmp_path, {"WCS_PREFECT_WORK_POOL": "test", "SECRET": "do-not-send"}
    )
    first = workflow.submit("one.py:flow", "one", {"value": 1}, settings)
    second = workflow.submit("two.py:flow", "two", {"value": 2}, settings)
    calls = connection.create_flow_run_from_deployment.call_args_list
    assert (
        calls[0].kwargs["parameters"]["directory"]
        != calls[1].kwargs["parameters"]["directory"]
    )
    assert calls[0].kwargs["job_variables"] == {"working_dir": str(tmp_path)}
    assert "SECRET" not in repr(calls)
    assert first["run_id"] != second["run_id"]


def test_run_listing_sorts_all_matching_records_before_pagination(tmp_path, monkeypatch):
    settings = Settings(tmp_path, {})
    directory = tmp_path / "experiment"

    def record(identity, day, *, parent=None, cwd=tmp_path, target=directory):
        return SimpleNamespace(
            id=identity, name=identity, parent_task_run_id=parent,
            parameters={"settings_cwd": str(cwd), "directory": str(target), "entrypoint": "flow.py:run"},
            state_name="Completed", state_type=SimpleNamespace(value="COMPLETED"),
            created=datetime(2026, 10, day, tzinfo=timezone.utc), run_count=1,
        )

    # Native API order differs from time order, including across API pages.
    records = [record("z-old", 1), record("y-middle", 2),
               record("x-child", 6, parent="parent"),
               record("w-other-workspace", 7, cwd=tmp_path / "elsewhere"),
               record("v-other-experiment", 8, target=tmp_path / "other"),
               record("b-newest", 4), record("a-newer", 3)]
    retry = record("retry", 9)
    retry.tags = workflow.parallel_retry_tags(uuid4(), uuid4())
    records.append(retry)

    def read(*, offset, flow_filter, flow_run_filter):
        assert flow_filter.name.any_ == [workflow.run_workflow.name]
        assert flow_run_filter.parent_task_run_id.is_null_ is True
        roots = [r for r in records if r.parent_task_run_id is None]
        return roots[offset:offset + 2]
    monkeypatch.setattr(workflow, "client", lambda _: nullcontext(SimpleNamespace(read_flow_runs=read)))
    pages = [workflow.list_runs(settings, directory="experiment", offset=offset, limit=2)
             for offset in (0, 2)]
    assert [[r["run_id"] for r in page["runs"]] for page in pages] == [
        ["b-newest", "a-newer"], ["y-middle", "z-old"]]
    assert pages[0]["next_offset"] == 2 and pages[1]["next_offset"] is None
    all_runs = workflow.list_runs(settings, directory="experiment", limit=None)
    assert [r["run_id"] for r in all_runs["runs"]] == ["b-newest", "a-newer", "y-middle", "z-old"]
    assert not workflow.list_runs(settings, directory="experiment", state="RUNNING")["runs"]


@pytest.mark.parametrize("state", ["RUNNING", "AwaitingRetry", None])
def test_run_listing_requests_root_and_state_filters(tmp_path, monkeypatch, state):
    connection = Mock()
    connection.read_flow_runs.return_value = []
    monkeypatch.setattr(workflow, "client", lambda _: nullcontext(connection))
    workflow.list_runs(Settings(tmp_path, {}), state=state)
    filters = connection.read_flow_runs.call_args.kwargs["flow_run_filter"]
    assert filters.parent_task_run_id.is_null_ is True
    if state is None:
        assert filters.state is None
    else:
        assert filters.state.name.any_ == [state]
        if state == "RUNNING":
            assert filters.state.operator.value == "or_"
            assert [t.value for t in filters.state.type.any_] == [state]
        else:
            assert filters.state.type is None


def test_same_submission_time_has_stable_order(tmp_path, monkeypatch):
    created = datetime(2026, 10, 26, tzinfo=timezone.utc)
    records = [SimpleNamespace(id=identity, name=identity, parent_task_run_id=None,
               parameters={"settings_cwd": str(tmp_path), "directory": str(tmp_path / "experiment"), "entrypoint": "flow.py:run"},
               state_name="Scheduled", state_type=SimpleNamespace(value="SCHEDULED"), created=created, run_count=1)
               for identity in ("a", "b")]
    monkeypatch.setattr(workflow, "client", lambda _: nullcontext(SimpleNamespace(
        read_flow_runs=lambda *, offset, **kwargs: records if offset == 0 else [])))
    assert workflow.list_runs(Settings(tmp_path, {}), limit=1)["runs"][0]["run_id"] == "b"


def test_structured_telemetry_is_incremental_and_preserves_identity(caplog):
    event = make_event("urn:test", "progress", {"completed": 1, "total": 2})
    event["id"] = "a-valid-non-uuid"
    seen = []
    decoder = Telemetry(seen.append)
    payload = (json.dumps(event) + "\n").encode()
    decoder.consume("stdout", payload[:15])
    assert not seen
    decoder.consume("stdout", payload[15:])
    assert seen == [event]
    decoder.consume("stderr", b"ordinary text")
    decoder.consume("stdout", b"invalid\n")
    decoder.finish()
    assert "Could not forward CloudEvents stdout" in caplog.text


def test_workflow_replays_jsonl_with_unicode_line_separators(tmp_path):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from workflows.testsuite.maintenance import reply

    tool = make_event("urn:test", "wcs.autotestsuite.agent.event", {
        "output": "first\u2028second\u2029third",
    })
    data = {"selected": 14, "failed": 0}
    finished = make_event("urn:test", "wcs.command.finished", {
        "result": {"status": "ok", "data": data},
    })
    stdout = tmp_path / "stdout.jsonl"
    stdout.write_bytes(
        (json.dumps(tool, ensure_ascii=False) + "\n").encode("utf-8")
        + b"{}\ninvalid \xff record\n"
        + (json.dumps(finished) + "\n").encode("utf-8")
    )

    assert reply({"stdout": stdout}) == data


def test_detach_and_interrupted_observation_do_not_cancel(tmp_path, monkeypatch):
    monkeypatch.setattr(workflow, "submit", lambda *args: {"run_id": "run-one"})

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(workflow, "events", interrupted)
    monkeypatch.setattr(
        workflow, "cancel", lambda *args: pytest.fail("cancelled by observer")
    )
    assert workflow.run("x.py:flow", "x", {}, Settings(tmp_path, {}), detach=True) == (
        {"run_id": "run-one"},
        0,
    )
    data, code = workflow.run("x.py:flow", "x", {}, Settings(tmp_path, {}))
    assert code == 130 and data["run_id"] == "run-one"


def test_worker_loads_settings_once_and_propagates_snapshot(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context
    from wcs_cli import current_settings
    from wcs_exp import workflow_runtime

    path = tmp_path / ".env"
    path.write_text("TEST_VALUE=queued\n")
    path.write_text("TEST_VALUE=at-execution\n")
    root = uuid4()
    monkeypatch.setattr(
        workflow_runtime.FlowRunContext,
        "get",
        lambda: SimpleNamespace(flow_run=SimpleNamespace(id=root)),
    )

    def user_flow(directory, value):
        snapshot = current_settings()
        assert snapshot.require("TEST_VALUE") == "at-execution"
        path.write_text("TEST_VALUE=changed-during-flow\n")
        with ThreadPoolExecutor() as pool:
            futures = [
                pool.submit(copy_context().run, current_settings) for _ in range(2)
            ]
            assert all(future.result() is snapshot for future in futures)
        assert workflow_runtime.runtime.get().root_flow_run_id == str(root)
        return {"directory": directory, "value": value}

    monkeypatch.setattr(
        workflow_runtime, "load_flow_from_entrypoint", lambda *args, **kwargs: user_flow
    )
    assert workflow_runtime.run_workflow.fn(
        "file.py:flow", "experiment", str(tmp_path), {"value": 7}
    ) == {"directory": "experiment", "value": 7}


def test_bridge_preserves_business_identity_and_updates_progress(tmp_path, monkeypatch):
    from prefect.events.schemas.events import Event
    from wcs_exp import workflow_events, workflow_tasks

    context = SimpleNamespace(root_flow_run_id=str(uuid4()), settings=object())
    monkeypatch.setattr(
        workflow_tasks.TaskRunContext,
        "get",
        lambda: SimpleNamespace(task_run=SimpleNamespace(id=uuid4(), name="test", flow_run_id=uuid4(), run_count=1), task=SimpleNamespace(name="test")),
    )
    emitted = Mock(side_effect=Event)
    monkeypatch.setattr(workflow_events, "emit_event", emitted)
    create = Mock(return_value=SimpleNamespace(id=uuid4()))
    update = Mock()
    connection = SimpleNamespace(create_artifact=create, update_artifact=update)
    monkeypatch.setattr(workflow_tasks, "client", lambda settings: nullcontext(connection))
    event = make_event(
        "urn:test",
        "wcs.command.progress",
        {"phase": "scan", "completed": 1, "total": 2},
    )
    event["id"] = "a-valid-non-uuid"
    bridge = workflow_tasks.Bridge(context)
    bridge(event)
    bridge(event)
    assert (
        emitted.call_args_list[0].kwargs["id"] == emitted.call_args_list[1].kwargs["id"]
    )
    assert emitted.call_args.kwargs["payload"]["wcs_event"] == event
    create.assert_called_once()
    update.assert_called_once()
    saved = create.call_args.args[0]
    assert saved.type == "progress" and saved.data == 50
    assert json.loads(saved.metadata_["wcs_progress"]) == event["data"]
    assert saved.task_run_id == bridge.task.id
    # A legal '#' in source or id must not collapse two CloudEvents identities.
    first = dict(event, type="custom", source="urn:test#a", id="b")
    second = dict(event, type="custom", source="urn:test", id="a#b")
    bridge(first)
    first_native_id = emitted.call_args.kwargs["id"]
    bridge(second)
    assert emitted.call_args.kwargs["id"] != first_native_id


def test_oversized_agent_event_preserves_raw_log_and_command_result(
    tmp_path, monkeypatch
):
    from prefect.events import utilities
    from prefect.events.clients import PrefectEventsClient
    from prefect.settings import PREFECT_SERVER_EVENTS_MAXIMUM_SIZE_BYTES, temporary_settings
    from prefect.server.events.schemas.events import Event
    from wcs_exp import workflow_runtime, workflow_tasks

    sent = []
    monkeypatch.setattr(utilities, "should_emit_events", lambda: True)
    monkeypatch.setattr(
        utilities.EventsWorker,
        "instance",
        lambda: SimpleNamespace(client_type=PrefectEventsClient, send=sent.append),
    )
    task = SimpleNamespace(id=uuid4(), name="refine")
    monkeypatch.setattr(
        workflow_tasks.TaskRunContext, "get", lambda: SimpleNamespace(task_run=task)
    )
    monkeypatch.setattr(workflow_tasks, "create_link_artifact", Mock())
    tokens = {"input": 123, "output": 45, "reasoning": 6, "cache": {"read": 78, "write": 0}}
    content = '截图🖼️"\\\n\0' * 130_000
    event = make_event(
        "urn:test",
        "wcs.autotestsuite.agent.event",
        {
            "agent": "refiner",
            "native": {"type": "tool_use", "part": {"output": content, "tokens": tokens}},
        },
    )
    stdout = tmp_path / "stdout.log"
    data = {
        "service": "main/ground",
        "execution_status": "completed",
        "process_exit_code": 0,
        "stdout": str(stdout),
        "stderr": str(tmp_path / "stderr.log"),
    }

    def execute(*args, stream_observer, **kwargs):
        raw = (json.dumps(event, ensure_ascii=False) + "\n").encode()
        stdout.write_bytes(raw)
        stream_observer("stdout", raw)
        return data, 0

    monkeypatch.setattr(workflow_tasks.operations, "execute", execute)
    context = workflow_runtime.Runtime("experiment", str(uuid4()), Settings(tmp_path, {}))
    token = workflow_runtime.runtime.set(context)
    try:
        with temporary_settings({PREFECT_SERVER_EVENTS_MAXIMUM_SIZE_BYTES: 2_000_000}):
            assert workflow_tasks.execute.fn(
                "experiment", "main/ground", ["refine"], events="stdout"
            ) == data
    finally:
        workflow_runtime.runtime.reset(token)

    forwarded = next(item for item in sent if item.event == event["type"])
    received = Event.model_validate_json(forwarded.model_dump_json()).receive()
    assert len(received.model_dump_json().encode()) <= 1_500_000
    bounded = forwarded.payload["wcs_event"]
    assert bounded["wcstruncated"] is True
    assert {key: bounded[key] for key in event if key != "data"} == {
        key: value for key, value in event.items() if key != "data"
    }
    assert bounded["data"]["agent"] == "refiner"
    part = bounded["data"]["native"]["part"]
    assert part["tokens"] == tokens
    assert 0 < len(part["output"]) < len(content)
    assert content.replace("\0", r"\u0000").startswith(part["output"])
    assert json.loads(stdout.read_bytes()) == event
    assert sent[-1].event == "wcs.command.finished"


def test_prefect_projection_escapes_nul_and_preserves_original(monkeypatch):
    from prefect.events.schemas.events import Event
    from wcs_exp import workflow_events

    monkeypatch.setattr(workflow_events, "emit_event", Event)
    values = {
        "tool": {"parts": ["value\0suffix", r"literal\u0000"], "tokens": 17},
        "key\0": "actual",
        r"key\u0000": "literal",
    }
    event = make_event("urn:test", "custom", values)
    resource = {"prefect.resource.id": "custom", "label": "label\0suffix"}
    related = [{"prefect.resource.id": "upstream", "prefect.resource.role": "related",
                "label": "related\0suffix"}]
    emitted = workflow_events.emit_workflow_event(
        event, id=uuid4(), resource=resource, related=related
    )
    published = emitted.payload["wcs_event"]["data"]
    assert published == {
        "tool": {"parts": [r"value\u0000suffix", r"literal\u0000"], "tokens": 17},
        r"key\\u0000": "actual",
        r"key\u0000": "literal",
    }
    assert event["data"] == values
    assert emitted.resource["label"] == r"label\u0000suffix"
    assert emitted.related[0]["label"] == r"related\u0000suffix"
    assert resource["label"] == "label\0suffix"
    assert related[0]["label"] == "related\0suffix"
    assert "wcstruncated" not in emitted.payload["wcs_event"]


def test_prefect_projection_replaces_lone_surrogates_preserving_original(monkeypatch):
    from prefect.events.schemas.events import Event
    from wcs_exp import workflow_events

    monkeypatch.setattr(workflow_events, "emit_event", Event)
    event = make_event("urn:test", "custom", {
        "parts": ["🇨\ud83c...", "\udc00 中文 🇨🇦"],
        "key\ud83c": 12,
        "key?": 13,
        "tokens": 17,
    })
    emitted = workflow_events.emit_workflow_event(
        event, id=uuid4(), resource={"prefect.resource.id": "test.resource", "label": "\ud83c"}
    )
    assert emitted.payload["wcs_event"]["data"] == {
        "parts": ["🇨?...", "? 中文 🇨🇦"],
        "key??": 12,
        "key?": 13,
        "tokens": 17,
    }
    assert emitted.resource["label"] == "?"
    assert event["data"]["parts"][0] == "🇨\ud83c..."
    emitted.model_dump_json().encode("utf-8")


def test_oversized_collection_fits_configured_prefect_limit(monkeypatch):
    from prefect.events.schemas.events import Event, ReceivedEvent
    from prefect.settings import PREFECT_SERVER_EVENTS_MAXIMUM_SIZE_BYTES, temporary_settings
    from wcs_exp import workflow_events

    monkeypatch.setattr(workflow_events, "emit_event", Event)
    event = make_event("urn:test", "custom", {"rows": [123] * 2000, "total": 2000})
    with temporary_settings({PREFECT_SERVER_EVENTS_MAXIMUM_SIZE_BYTES: 4096}):
        emitted = workflow_events.emit_workflow_event(
            event, id=uuid4(), resource={"prefect.resource.id": "test.resource"}, related=[]
        )
    received = ReceivedEvent(received=datetime.now(timezone.utc), **emitted.model_dump())
    assert received.size_bytes <= 4096
    bounded = emitted.payload["wcs_event"]
    assert bounded["wcstruncated"] is True
    rows = bounded["data"]["rows"]
    assert 0 < len(rows) < len(event["data"]["rows"])
    assert rows == event["data"]["rows"][:len(rows)]
    assert bounded["data"]["total"] == event["data"]["total"]


@pytest.mark.parametrize("code,process_exit", [(1, 7), (1, None), (0, 0)])
def test_task_reuses_operation_once_and_preserves_exit_metadata(
    tmp_path, monkeypatch, code, process_exit
):
    from wcs_exp import workflow_tasks

    data = {
        "service": "main/left",
        "execution_status": "completed" if process_exit is not None else "unknown",
        "process_exit_code": process_exit,
        "stdout": str(tmp_path / "stdout.log"),
        "stderr": str(tmp_path / "stderr.log"),
    }
    operation = Mock(return_value=(data, code))
    monkeypatch.setattr(workflow_tasks.operations, "execute", operation)
    monkeypatch.setattr(workflow_tasks, "create_link_artifact", Mock())
    settings = Settings(tmp_path, {})

    @contextmanager
    def scope(*args, **kwargs):
        yield SimpleNamespace(settings=settings), SimpleNamespace(errors=[]), Mock()

    monkeypatch.setattr(workflow_tasks, "operation", scope)
    if code:
        with pytest.raises(workflow_tasks.TaskExecutionError) as caught:
            workflow_tasks.execute.fn(
                "experiment", "main/left", ["program", "-o", "raw"]
            )
        assert caught.value.data is data
    else:
        assert (
            workflow_tasks.execute.fn(
                "experiment", "main/left", ["program", "-o", "raw"]
            )
            is data
        )
    operation.assert_called_once_with(
        "experiment",
        "main/left",
        ["program", "-o", "raw"],
        settings,
        stream_observer=None,
    )


def test_telemetry_failure_does_not_fail_completed_process(
    tmp_path, monkeypatch, caplog
):
    from wcs_exp import workflow_tasks

    data = {
        "service": "main/left",
        "execution_status": "completed",
        "process_exit_code": 0,
        "stdout": str(tmp_path / "stdout.log"),
        "stderr": str(tmp_path / "stderr.log"),
    }
    calls = []
    received = make_event("urn:test", "custom", {"progress": 1})
    bridge = Mock(side_effect=OSError("temporary publication failure"))

    def execute(*args, stream_observer=None, **kwargs):
        calls.append(1)
        stream_observer("stdout", b"not an event\n")
        stream_observer("stdout", (json.dumps(received) + "\n").encode("utf-8"))
        return data, 0

    monkeypatch.setattr(workflow_tasks.operations, "execute", execute)
    monkeypatch.setattr(workflow_tasks, "create_link_artifact", Mock())

    @contextmanager
    def scope(*args, **kwargs):
        yield (
            SimpleNamespace(settings=Settings(tmp_path, {})),
            bridge,
            Mock(),
        )

    monkeypatch.setattr(workflow_tasks, "operation", scope)
    assert workflow_tasks.execute.fn("experiment", "main/left", ["program"], events="stdout") is data
    bridge.assert_called_once_with(received)
    assert "Could not forward CloudEvents stdout: OSError" in caplog.text
    assert calls == [1] and data["process_exit_code"] == 0


def _native_event_capture(monkeypatch):
    from prefect.events import utilities
    from prefect.events.clients import PrefectEventsClient

    sent = []
    monkeypatch.setattr(utilities, "should_emit_events", lambda: True)
    monkeypatch.setattr(
        utilities.EventsWorker,
        "instance",
        lambda: SimpleNamespace(client_type=PrefectEventsClient, send=sent.append),
    )
    return sent


def _task_context(monkeypatch, tmp_path, name="exec"):
    from wcs_exp import workflow_runtime, workflow_tasks

    task = SimpleNamespace(id=uuid4(), name=name, run_count=1, flow_run_id=uuid4())
    monkeypatch.setattr(
        workflow_tasks.TaskRunContext, "get", lambda: SimpleNamespace(task_run=task)
    )
    context = workflow_runtime.Runtime("experiment", str(uuid4()), Settings(tmp_path, {}))
    return workflow_tasks, workflow_runtime.runtime.set(context)


def test_log_artifact_failure_does_not_fail_execution(tmp_path, monkeypatch):
    from wcs_exp import workflow_runtime, workflow_tasks

    _native_event_capture(monkeypatch)
    _, token = _task_context(monkeypatch, tmp_path)
    monkeypatch.setattr(
        workflow_tasks,
        "create_link_artifact",
        Mock(side_effect=RuntimeError("Prefect API unavailable")),
    )
    stdout = tmp_path / "stdout.log"
    stdout.write_text("")
    (tmp_path / "stderr.log").write_text("")
    data = {
        "service": "main/ground",
        "execution_status": "completed",
        "process_exit_code": 0,
        "stdout": str(stdout),
        "stderr": str(tmp_path / "stderr.log"),
    }
    monkeypatch.setattr(
        workflow_tasks.operations,
        "execute",
        lambda *args, stream_observer, **kwargs: (data, 0),
    )
    try:
        assert workflow_tasks.execute.fn("experiment", "main/ground", ["true"]) == data
    finally:
        workflow_runtime.runtime.reset(token)


def test_structured_filter_forwards_events_without_data(tmp_path, monkeypatch):
    from wcs_cli.events import publish
    from wcs_exp import workflow_runtime, workflow_tasks

    forwarded = []

    def record(event, **kwargs):
        forwarded.append(event)
        return SimpleNamespace(payload={"wcs_event": event})

    _native_event_capture(monkeypatch)
    monkeypatch.setattr(workflow_tasks, "emit_workflow_event", record)
    _, token = _task_context(monkeypatch, tmp_path)
    try:
        with workflow_tasks.operation("exec", tmp_path, "main/ground", structured=True):
            publish({"type": "wcs.command.log", "source": "urn:test", "id": "no-data"})
    finally:
        workflow_runtime.runtime.reset(token)
    assert any(event.get("id") == "no-data" for event in forwarded)


def test_prefect_projection_replaces_bytes_and_non_text_values(monkeypatch):
    from prefect.events.schemas.events import Event
    from wcs_exp import workflow_events

    monkeypatch.setattr(workflow_events, "emit_event", Event)
    values = {
        "blob": b"\xff\x00\xfe",
        None: "nil-key",
        "path": __file__,
        "nil": None,
        "tokens": 7,
    }
    event = make_event("urn:test", "custom", values)
    emitted = workflow_events.emit_workflow_event(
        event,
        id=uuid4(),
        resource={"prefect.resource.id": "custom"},
    )
    data = emitted.payload["wcs_event"]["data"]
    assert data["blob"] == "[3 Bytes]"
    assert data["None"] == "nil-key"
    assert data["nil"] is None
    assert data["tokens"] == 7
    assert data["path"] == __file__
