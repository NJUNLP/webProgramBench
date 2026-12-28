from contextlib import contextmanager
from datetime import datetime, timezone
import json
import logging
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from wcs_cli import Settings
from wcs_exp import cli, workflow, workflow_logs, workflow_runtime


@pytest.mark.parametrize("name", ["run", "status", "events", "cancel"])
@pytest.mark.parametrize("failed", [False, True])
def test_workflow_commands_share_one_result_across_three_formats(
    tmp_path, monkeypatch, capsys, name, failed
):
    data = {
        "run_id": str(uuid4()),
        "state": "Failed" if name == "status" else "Completed",
    }
    if name == "run":
        operation = Mock(return_value=(data, int(failed)))
        arguments = ["workflow", "run", "flow.py:generate", "experiment"]
    else:
        operation = Mock(
            return_value=data,
            side_effect=RuntimeError("API unavailable") if failed else None,
        )
        arguments = ["workflow", name, data["run_id"]]
    monkeypatch.setattr(workflow, name, operation)
    result_file, events_file = tmp_path / "result.json", tmp_path / "events.jsonl"
    code = cli.main(
        [
            *arguments,
            "-o",
            "human",
            "-o",
            f"json={result_file}",
            "-o",
            f"event={events_file}",
        ]
    )
    assert code == int(failed)
    operation.assert_called_once()
    result = json.loads(result_file.read_text())
    rows = [json.loads(line) for line in events_file.read_text().splitlines()]
    assert rows[0]["type"] == "wcs.command.started"
    assert rows[-1]["data"] == {"exit_code": code, "result": result}
    assert result["command"] == "workflow." + name
    assert "wcs-exp" in capsys.readouterr().out


def test_unknown_submission_response_does_not_submit_again(tmp_path, monkeypatch):
    connection = Mock()
    connection.read_work_pool.return_value = SimpleNamespace(id=uuid4(), type="process")
    connection.read_deployment_by_name.return_value = SimpleNamespace(id=uuid4())
    connection.create_flow_run_from_deployment.side_effect = ConnectionError(
        "response lost"
    )

    @contextmanager
    def client(settings):
        yield connection

    monkeypatch.setattr(workflow, "client", client)
    data, code = workflow.run(
        "flow.py:generate",
        "experiment",
        {},
        Settings(tmp_path, {"WCS_PREFECT_WORK_POOL": "test"}),
    )
    assert code == 1 and data["submission_status"] == "unknown"
    connection.create_flow_run_from_deployment.assert_called_once()


def test_interrupted_event_subscription_preserves_run_id(tmp_path, monkeypatch):
    identity = str(uuid4())
    monkeypatch.setattr(workflow, "events", Mock(side_effect=KeyboardInterrupt))
    cancellation = Mock()
    monkeypatch.setattr(workflow, "cancel", cancellation)
    target = tmp_path / "result.json"
    assert (
        cli.main(["workflow", "events", identity, "--follow", "-o", f"json={target}"])
        == 130
    )
    assert json.loads(target.read_text())["data"]["run_id"] == identity
    cancellation.assert_not_called()


@pytest.mark.parametrize("parameters", [[], {"directory": "duplicate"}])
def test_invalid_params_cli_reports_usage_before_submission(
    tmp_path, monkeypatch, parameters
):
    target, params = tmp_path / "result.json", tmp_path / "params.json"
    params.write_text(json.dumps(parameters))
    connection = Mock()
    monkeypatch.setattr(workflow, "client", connection)
    assert (
        cli.main(
            [
                "workflow",
                "run",
                "absent.py:generate",
                "experiment",
                "--params",
                str(params),
                "-o",
                f"json={target}",
            ]
        )
        == 2
    )
    assert json.loads(target.read_text())["errors"][0]["code"] == "usage_error"
    connection.assert_not_called()


@pytest.mark.parametrize("text,truncated", [
    ("native proof", False),
    ("native\0proof", False),
    ("原生日志" * 140_000, True),
])
def test_native_log_forwarding_drains_sync_service_once(monkeypatch, text, truncated):
    from prefect.events.schemas.events import ReceivedEvent
    from wcs_exp import workflow_events

    identity = str(uuid4())
    token = workflow_runtime.runtime.set(SimpleNamespace(root_flow_run_id=identity))
    emitted, drained = Mock(return_value=object()), Mock(return_value=True)
    monkeypatch.setattr(workflow_events, "emit_event", emitted)
    monkeypatch.setattr(
        workflow_logs.EventsWorker, "instance", lambda: SimpleNamespace(drain=drained)
    )
    try:
        with workflow_logs.capture_logs(identity):
            logger = logging.getLogger("prefect.flow_runs")
            # Exercise only the newly attached bridge, leaving native API logging alone.
            handler = logger.handlers[-1]
            handler.emit(
                logger.makeRecord(
                    logger.name, logging.INFO, __file__, 0, text, (), None
                )
            )
        drained.assert_called_once()
        fields = {**emitted.call_args.kwargs, "related": []}
        published = ReceivedEvent(received=datetime.now(timezone.utc), **fields)
        assert published.size_bytes <= 1_500_000
        cloud_event = published.payload["wcs_event"]
        message = cloud_event["data"]["text"]
        if not truncated:
            assert message == text.replace("\0", r"\u0000") + "\n"
        else:
            assert cloud_event["wcstruncated"]
            assert 0 < len(message) < len(text) and text.startswith(message)
    finally:
        workflow_runtime.runtime.reset(token)


@pytest.mark.parametrize(
    "actual",
    [
        RuntimeError("disconnected"),
        {"Running": True, "ExitCode": None},
        {"Running": False, "ExitCode": 7},
    ],
)
def test_missing_terminal_evidence_uses_engine_without_rewriting_files(
    tmp_path, monkeypatch, actual
):
    identity = uuid4()
    attempt = tmp_path / "logs/exec/attempt/attempt.json"
    attempt.parent.mkdir(parents=True)
    original = {
        "execution_status": "unknown",
        "process_exit_code": None,
        "exec_id": "engine-exec",
        "workflow": {"flow_run_id": str(identity)},
    }
    attempt.write_text(json.dumps(original))
    engine = Mock()
    if isinstance(actual, Exception):
        engine.api.exec_inspect.side_effect = actual
    else:
        engine.api.exec_inspect.return_value = actual
    monkeypatch.setattr(
        workflow, "docker_connection", lambda: SimpleNamespace(client=lambda: engine)
    )
    data = workflow._evidence(
        SimpleNamespace(id=identity, parameters={"directory": str(tmp_path)})
    )[0]
    assert data["execution_status"] == (
        "completed" if isinstance(actual, dict) and not actual["Running"] else "unknown"
    )
    if data["execution_status"] == "completed":
        assert data["process_exit_code"] == 7
    assert json.loads(attempt.read_text()) == original
    engine.close.assert_called_once()
