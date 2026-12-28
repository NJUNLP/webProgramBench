from unittest.mock import Mock
from functools import partial
import os
import socket

import httpx
import pytest
from wcs_cli import Settings
from wcs_exp import prefect_server as server
from wcs_exp import prefect_config
from wcs_exp.prefect_config import prefect_context, subprocess_environment


def test_native_settings_do_not_mutate_environment(tmp_path):
    before = dict(os.environ)
    with prefect_context(
        Settings(
            tmp_path, {"PREFECT_HOME": "state", "PREFECT_SERVER_API_PORT": "47777"}
        )
    ) as config:
        assert config.home == tmp_path / "state"
        assert config.server.api.port == 47777
        assert subprocess_environment(config)["PREFECT_HOME"] == str(tmp_path / "state")
    assert dict(os.environ) == before


@pytest.mark.parametrize(("responses", "expected_requests", "error"), [
    ([httpx.ConnectError, httpx.ReadTimeout, 500, 503, 504, 200], 6, None),
    ([500] * 7, 6, httpx.HTTPStatusError),
    ([httpx.ConnectError] * 7, 6, httpx.ConnectError),
    ([403], 1, httpx.HTTPStatusError),
])
def test_coordinator_prefect_read_retries_transient_errors(tmp_path, monkeypatch, responses, expected_requests, error):
    settings = Settings(tmp_path, {
        "PREFECT_API_URL": "http://prefect.example.test/api",
        "PREFECT_API_REQUEST_TIMEOUT": "47",
        "PREFECT_CLIENT_SERVER_VERSION_CHECK_ENABLED": "false",
        "PREFECT_CLIENT_CSRF_SUPPORT_ENABLED": "false",
        "PREFECT_CLIENT_MAX_RETRIES": "9",
    })
    requests = []
    pauses = []
    monkeypatch.setattr(prefect_config, "Retrying", partial(prefect_config.Retrying, sleep=pauses.append))
    client_factory = prefect_config.get_client

    def respond(request):
        assert request.url.path == "/api/flow_runs/filter"
        response = responses[len(requests)]
        requests.append(request)
        if isinstance(response, type):
            raise response("temporarily unavailable", request=request)
        return httpx.Response(response, json=[])

    def mock_client(*, httpx_settings, sync_client):
        return client_factory(sync_client=sync_client, httpx_settings={
            **httpx_settings, "transport": httpx.MockTransport(respond),
        })

    monkeypatch.setattr(prefect_config, "get_client", mock_client)

    def read(connection):
        return connection.read_flow_runs()

    if error:
        with pytest.raises(error):
            prefect_config.read_for_coordinator(settings, read)
    else:
        assert prefect_config.read_for_coordinator(settings, read) == []
    assert len(requests) == expected_requests
    assert len(pauses) == expected_requests - 1
    assert all(request.extensions["timeout"]["read"] == 47 for request in requests)


def test_status_uses_local_listener_and_independent_process_state(
    tmp_path, monkeypatch
):
    settings = Settings(
        tmp_path,
        {
            "PREFECT_HOME": str(tmp_path),
            "PREFECT_API_URL": "http://remote:4200/api",
            "PREFECT_SERVER_API_PORT": "47777",
        },
    )
    (tmp_path / server.native.SERVER_PID_FILE_NAME).write_text(str(os.getpid()))
    connection = Mock()
    connection.api_healthcheck.return_value = RuntimeError("not ready")
    factory = Mock()
    factory.return_value.__enter__ = Mock(return_value=connection)
    factory.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(server, "PrefectClient", factory)
    data, code = server.status(settings)
    assert code == 0 and data["process_state"] == "running" and not data["api_healthy"]
    assert data["api_url"] == "http://127.0.0.1:47777/api"
    assert "remote" not in factory.call_args.args[0]


def test_native_port_conflict_never_kills_occupant(tmp_path):
    with socket.socket() as occupant:
        occupant.bind(("127.0.0.1", 0))
        occupant.listen()
        port = occupant.getsockname()[1]
        settings = Settings(
            tmp_path,
            {
                "PREFECT_HOME": str(tmp_path / "prefect"),
                "PREFECT_SERVER_API_PORT": str(port),
            },
        )
        # Avoid querying the intentional non-HTTP occupant; this test concerns native startup.
        from unittest.mock import patch

        with patch.object(
            server, "_snapshot", return_value={"process_state": "missing"}
        ):
            data, code = server.start(settings, detach=True)
        assert code == 1
        assert "already in use" in (tmp_path / "prefect/server.log").read_text()
        assert occupant.fileno() >= 0


def test_postgres_status_reports_external_backend(tmp_path, monkeypatch):
    settings = Settings(tmp_path, {
        "PREFECT_SERVER_DATABASE_CONNECTION_URL": "postgresql+asyncpg://fixture@pg.example.test/prefect",
    })
    client = Mock()
    client.return_value.__enter__ = Mock(return_value=Mock())
    client.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(server, "PrefectClient", client)
    data, code = server.status(settings)
    assert code == 0 and data["database"] == {"backend": "postgresql", "managed": False}


def test_interrupt_during_worker_start_reports_rollback(tmp_path, monkeypatch):
    settings = Settings(tmp_path, {"PREFECT_HOME": str(tmp_path), "WCS_PREFECT_WORK_POOL": "test-pool"})
    pid_file = tmp_path / server.native.SERVER_PID_FILE_NAME

    def launch(*args):
        pid_file.write_text("12345")
        return 0

    stopped_worker = {"pid": 12346, "process_state": "stopped"}
    stopped = Mock(return_value=({"worker": stopped_worker}, 0))
    monkeypatch.setattr(server, "_launch_server", launch)
    monkeypatch.setattr(server, "_wait_for_api", Mock())
    monkeypatch.setattr(server, "_stop_locked", stopped)
    monkeypatch.setattr(server, "_snapshot", Mock(return_value={"worker": None}))
    monkeypatch.setattr(server.prefect_worker, "start", Mock(side_effect=KeyboardInterrupt))
    data, code = server.start(settings)
    assert code == 130 and data["interrupted"]
    assert data["worker"] == stopped_worker
    stopped.assert_called_once()


def test_reused_worker_checks_pool_and_registration(tmp_path, monkeypatch):
    worker = server.prefect_worker
    connection = Mock()
    connection.read_work_pool.return_value.type = "process"
    connection.read_workers_for_work_pool.return_value = [Mock()]
    connection.read_workers_for_work_pool.return_value[0].name = "local"
    monkeypatch.setattr(worker, "_record", lambda _: {"pool": "pool", "name": "local"})
    monkeypatch.setattr(worker, "_process", lambda _: Mock())
    worker.start(tmp_path, tmp_path, {}, connection, "pool")
    connection.read_work_pool.assert_called_once_with("pool")
    connection.create_work_pool.assert_not_called()
    connection.read_workers_for_work_pool.assert_called_once()


def test_worker_stop_ignores_recycled_pid(tmp_path, monkeypatch):
    worker = server.prefect_worker
    process = Mock()
    process.create_time.return_value = 123
    monkeypatch.setattr(worker.psutil, "Process", lambda pid: process)
    record = {"name": "old", "pool": "local", "pid": 42, "created": 100}
    monkeypatch.setattr(worker, "_record", lambda _: record)
    assert worker.stop(tmp_path)["process_state"] == "stopped"
    process.terminate.assert_not_called()
