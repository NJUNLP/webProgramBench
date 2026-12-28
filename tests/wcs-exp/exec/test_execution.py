from dataclasses import replace
import json
from pathlib import Path

import pytest
from docker.errors import DockerException
from exp_unit_support import populate
from wcs_exp.operations import execute
from wcs_exp.cli import main
from wcs_cli import output
from wcs_cli import event_scope


def test_argv_logs_exit_and_container_remains(registered):
    directory, settings, client, *_ = registered
    populate(registered)
    client.api.exec_create.return_value = {"Id": "exec-one"}
    client.api.exec_start.return_value = iter(
        [(b"hello\n", None), (None, b"error\n"), (b"x" * 100000, None)]
    )
    client.api.exec_inspect.return_value = {"Running": False, "ExitCode": 7}
    argv = ["program", "-o", "--output", "a b", "$(untouched)"]
    data, code = execute(directory, "zeta/worker", argv, settings)
    assert code == 1 and data["process_exit_code"] == 7
    assert Path(data["stdout"]).stat().st_size == 100006
    assert Path(data["stderr"]).read_bytes() == b"error\n"
    client.api.exec_create.assert_called_once_with(
        "owned-container", argv, stdin=False, tty=False, environment=None
    )
    assert not client.containers.get.called


def test_logs_emit_while_docker_stream_is_active(registered):
    directory, settings, client, *_ = registered
    populate(registered)
    events = []
    client.api.exec_create.return_value = {"Id": "exec-one"}
    def chunks():
        yield b'{"ordinary":true}', None
        logs = [e for e in events if e["type"] == "wcs.command.log"]
        assert logs[-1]["data"]["text"] == '{"ordinary":true}'
        assert not client.api.exec_inspect.called
        yield None, b"no newline"
    client.api.exec_start.return_value = chunks()
    client.api.exec_inspect.return_value = {"Running": False, "ExitCode": 0}
    with event_scope("urn:wcs:test", events.append, context={"flow_run_id": "test-run"}):
        data, code = execute(directory, "zeta/worker", ["program"], settings)
    assert code == 0 and data["exec_id"] == "exec-one"
    assert data["workflow"]["flow_run_id"] == "test-run"
    assert json.loads((Path(data["stdout"]).parent/'attempt.json').read_text())["exec_id"] == "exec-one"
    assert Path(data["stderr"]).read_bytes() == b"no newline"


@pytest.mark.parametrize(
    "failure,code", [(DockerException("disconnected"), 1), (KeyboardInterrupt(), 130)]
)
def test_unknown_never_replays(registered, failure, code):
    directory, settings, client, *_ = registered
    populate(registered)
    client.api.exec_create.return_value = {"Id": "exec-one"}
    client.api.exec_start.side_effect = failure
    data, actual = execute(directory, "zeta/worker", ["command"], settings)
    assert (
        actual == code
        and data["execution_status"] == "unknown"
        and data["process_exit_code"] is None
    )
    client.api.exec_create.assert_called_once()
    assert Path(data["stdout"]).exists()


def test_output_once_before_business_and_failure_after_business(
    registered, monkeypatch, capsys
):
    directory, settings, client, *_ = registered
    populate(registered)
    monkeypatch.chdir(settings.cwd)
    (settings.cwd / ".env").write_text("WCS_RESOURCE_STATE_DIR=state\n")
    client.api.exec_create.return_value = {"Id": "exec-one"}
    client.api.exec_start.return_value = []
    client.api.exec_inspect.return_value = {"Running": False, "ExitCode": 0}
    path = settings.cwd / "result.json"
    assert (
        main(
            [
                "exec",
                str(directory),
                "zeta/worker",
                "-o",
                "human",
                "-o",
                "json=" + str(path),
                "--",
                "command",
                "-o",
                "native",
            ]
        )
        == 0
    )
    assert "process_exit_code: 0" in capsys.readouterr().out
    assert json.loads(path.read_text())["data"]["process_exit_code"] == 0
    client.api.exec_create.assert_called_once_with(
        "owned-container", ["command", "-o", "native"], stdin=False, tty=False, environment=None
    )
    client.api.exec_create.reset_mock()
    assert (
        main(
            [
                "exec",
                str(directory),
                "zeta/worker",
                "-o",
                "json=" + str(settings.cwd / "missing" / "out"),
                "--",
                "command",
            ]
        )
        == 1
    )
    client.api.exec_create.assert_not_called()
    original = output.os.replace

    def fail(src, dest):
        if str(src).endswith(".tmp"):
            raise OSError("late output failure")
        return original(src, dest)

    monkeypatch.setattr(output.os, "replace", fail)
    assert (
        main(
            [
                "exec",
                str(directory),
                "zeta/worker",
                "-o",
                "json=" + str(path),
                "--",
                "command",
            ]
        )
        == 1
    )
    client.api.exec_create.assert_called_once()


def test_logs_failure_prevents_execution(registered):
    directory, settings, client, *_ = registered
    populate(registered)
    (directory / "logs").write_text("not a directory")
    with pytest.raises(OSError):
        execute(directory, "zeta/worker", ["command"], settings)
    client.api.exec_create.assert_not_called()


def test_global_output_before_exec_keeps_business_boundary(
    registered, monkeypatch, capsys
):
    directory, settings, client, *_ = registered
    populate(registered)
    monkeypatch.chdir(settings.cwd)
    (settings.cwd / ".env").write_text("WCS_RESOURCE_STATE_DIR=state\n")
    client.api.exec_create.return_value = {"Id": "exec-one"}
    client.api.exec_start.return_value = []
    client.api.exec_inspect.return_value = {"Running": False, "ExitCode": 0}
    assert (
        main(
            [
                "-o",
                "json",
                "exec",
                str(directory),
                "zeta/worker",
                "--",
                "program",
                "--output=business",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["data"]["process_exit_code"] == 0
    client.api.exec_create.assert_called_once_with(
        "owned-container", ["program", "--output=business"], stdin=False, tty=False, environment=None
    )
