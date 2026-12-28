import json
import os
from pathlib import Path
import select
import signal
import sqlite3
import subprocess
import sys
from unittest.mock import Mock

import pytest
from wcs_resource_manager.connection import DockerConnection, docker_connection
from wcs_resource_manager.workspace import Workspace
from wcs_cli import docker as connection
from wcs_recipe import compose


def worker(workspace, mode, directory=None):
    return subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).with_name("lock_worker.py")),
            str(workspace.ledger.state_dir),
            str(directory or workspace.directory),
            mode,
            json.dumps(workspace.identity),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def line(process):
    assert select.select([process.stdout], [], [], 5)[0], process.poll()
    value = process.stdout.readline().strip()
    if value == "WAITING":
        process.stdin.write("\n")
        process.stdin.flush()
    return value


def finish(process):
    if process.poll() is None:
        process.stdin.write("\n")
        process.stdin.flush()
    out, err = process.communicate(timeout=5)
    assert process.returncode == 0, (out, err)


def abort(process):
    if process.poll() is None:
        process.kill()
        process.communicate()


@pytest.mark.parametrize("mode", ["exclusive", "sql"])
def test_real_process_competition_waits_then_continues(registered, mode):
    directory, settings, *_ = registered
    with Workspace(directory, settings) as workspace:
        scope = (
            workspace.ledger.transaction()
            if mode == "sql"
            else workspace.ledger.target_lock(directory, shared=True)
        )
        with scope:
            process = worker(workspace, mode)
            try:
                assert line(process) == "WAITING"
                assert not select.select([process.stdout], [], [], 0.15)[0]
            except BaseException:
                abort(process)
                raise
        try:
            assert line(process) == "ACQUIRED"
            finish(process)
        finally:
            abort(process)


def test_shared_uses_parallel_independent_workspace_and_interrupt(registered):
    directory, settings, *_ = registered
    with Workspace(directory, settings) as workspace:
        with workspace.ledger.target_lock(directory, shared=True):
            shared = worker(workspace, "shared")
            other = worker(workspace, "exclusive", directory.parent / "independent")
            waiting = worker(workspace, "exclusive")
            try:
                for process in (shared, other):
                    assert line(process) == "WAITING"
                    assert line(process) == "ACQUIRED"
                    finish(process)
                assert line(waiting) == "WAITING"
                assert not select.select([waiting.stdout], [], [], 0.1)[0]
                waiting.send_signal(signal.SIGINT)
                waiting.communicate(timeout=5)
                assert waiting.returncode != 0
            finally:
                for process in (shared, other, waiting):
                    abort(process)


def test_docker_connection_priority_and_no_request_deadline(monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "unix:///host.sock")
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    client = Mock()
    monkeypatch.setattr(connection.docker, "DockerClient", client)
    selected = docker_connection()
    assert selected.endpoint == "unix:///host.sock"
    selected.client()
    assert client.call_args.kwargs["timeout"] is None
    monkeypatch.setenv("DOCKER_CONTEXT", "selected-context")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "foreign")
    run = Mock(
        return_value=subprocess.CompletedProcess([], 0, '"unix:///context.sock"', "")
    )
    monkeypatch.setattr(connection.subprocess, "run", run)
    selected = docker_connection()
    assert selected.endpoint == "unix:///context.sock"
    selected.run(["info"])
    assert run.call_args.kwargs["env"]["DOCKER_HOST"] == "unix:///context.sock"
    assert "DOCKER_CONTEXT" not in run.call_args.kwargs["env"]
    assert "COMPOSE_PROJECT_NAME" not in run.call_args.kwargs["env"]
    assert "timeout" not in run.call_args.kwargs


def test_compose_adapter_has_no_process_deadline(monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, '{"services": {}}', "")

    monkeypatch.setattr(compose.subprocess, "run", run)
    assert compose.compose_config(["-"], content=b"services: {}") == {"services": {}}
    assert "timeout" not in calls[0][1]
    assert "--no-consistency" not in calls[0][0]


@pytest.mark.parametrize("winner", ["close", "borrow"])
def test_close_and_borrow_writer_order(registered, winner):
    directory, settings, *_ = registered
    with Workspace(directory, settings) as workspace:
        processes = {}
        try:
            for mode in ("close", "borrow"):
                process = subprocess.Popen(
                    [
                        sys.executable,
                        str(Path(__file__).with_name("closing_worker.py")),
                        str(workspace.ledger.state_dir),
                        str(directory),
                        str(directory.parent / "consumer"),
                        mode,
                        json.dumps(workspace.identity),
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                processes[mode] = process
                assert line(process) == "READY"
            outcomes = {}
            for mode in (winner, "borrow" if winner == "close" else "close"):
                process = processes[mode]
                process.stdin.write("\n")
                process.stdin.flush()
                outcomes[mode] = json.loads(line(process))
                finish(process)
            assert outcomes[winner]["ok"]
            loser = "borrow" if winner == "close" else "close"
            assert not outcomes[loser]["ok"]
            workspace.refresh()
            assert workspace.batch["phase"] == (
                "closing" if winner == "close" else "reserved"
            )
            assert workspace.resources
        finally:
            for process in processes.values():
                abort(process)
