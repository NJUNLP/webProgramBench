import json

import pytest

from wcs_resource_manager import cli, docker, host


@pytest.fixture
def snapshot():
    return {
        "host": {
            "hostname": "test-host",
            "cpu": {
                "logical_cores": 4,
                "physical_cores": 2,
                "busy_percent": 25.0,
                "idle_percent": 75.0,
                "load_average": {"1m": 1.0, "5m": 0.5, "15m": 0.25},
            },
            "memory": {"total_bytes": 1024, "used_bytes": 256, "available_bytes": 768, "used_percent": 25.0},
            "swap": {"total_bytes": 0, "used_bytes": 0, "available_bytes": 0, "used_percent": None},
            "filesystems": [{
                "mountpoint": "/",
                "filesystem_type": "ext4",
                "used_bytes": 256,
                "available_bytes": 768,
                "total_bytes": 1024,
                "used_percent": 25.0,
                "inodes": {"available": 20},
            }],
            "inotify_limits": None,
        },
        "docker": {"available": False, "reason": "docker_cli_missing"},
    }


@pytest.mark.parametrize("arguments", [
    ["host", "status", "--output", "json"],
    ["--output", "json", "host", "status"],
])
def test_json_output_is_one_object(arguments, snapshot, monkeypatch, capsys):
    monkeypatch.setattr(cli, "collect_host_status", lambda paths: (snapshot, []))

    assert cli.main(arguments) == 0

    output = capsys.readouterr()
    document = json.loads(output.out)
    assert output.err == ""
    assert output.out.count("\n") == 1
    assert document["schema_version"] == 2
    assert document["command"] == "host.status"
    assert document["status"] == "ok"
    assert document["data"] == snapshot


def test_human_output_is_readable(snapshot, monkeypatch, capsys):
    monkeypatch.setattr(cli, "collect_host_status", lambda paths: (snapshot, []))

    assert cli.main(["host", "status"]) == 0

    output = capsys.readouterr().out
    assert "Host resources" in output
    assert "Compute and memory" in output
    assert "Filesystems" in output
    assert "Docker daemon unavailable" in output


def test_json_errors_keep_the_same_envelope(snapshot, monkeypatch, capsys):
    assert cli.main(["host", "status", "--output", "json", "--unknown"]) == 2
    usage = json.loads(capsys.readouterr().out)
    assert usage["status"] == "error"
    assert usage["data"] is None
    assert usage["errors"][0]["code"] == "usage_error"

    def fail(_paths):
        raise ValueError("bad path")

    monkeypatch.setattr(cli, "collect_host_status", fail)
    assert cli.main(["host", "status", "--output", "json"]) == 1
    failure = json.loads(capsys.readouterr().out)
    assert failure["command"] == "host.status"
    assert failure["errors"][0]["code"] == "collection_failed"


def test_docker_unavailable_does_not_block_host_inspection(monkeypatch):
    monkeypatch.setattr(docker.shutil, "which", lambda _: None)
    status, warnings = docker.collect_docker_status()
    assert status == {"available": False, "reason": "docker_cli_missing"}
    assert warnings[0]["code"] == "docker_cli_missing"


def test_partial_status_is_a_successful_json_result(snapshot, monkeypatch, capsys):
    warning = {"code": "docker_unavailable", "message": "Docker daemon is unavailable"}
    monkeypatch.setattr(cli, "collect_host_status", lambda paths: (snapshot, [warning]))

    assert cli.main(["host", "status", "--output", "json"]) == 0

    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "partial"
    assert document["warnings"] == [warning]
    assert document["errors"] == []


def test_real_host_capacity_is_internally_consistent():
    data, _warnings = host.collect_host_status()
    cpu = data["host"]["cpu"]
    assert cpu["busy_percent"] + cpu["idle_percent"] == pytest.approx(100.0)
    for filesystem in data["host"]["filesystems"]:
        assert filesystem["used_bytes"] + filesystem["free_bytes"] == filesystem["total_bytes"]
        assert 0 <= filesystem["available_bytes"] <= filesystem["free_bytes"]
    json.dumps(data, allow_nan=False)
