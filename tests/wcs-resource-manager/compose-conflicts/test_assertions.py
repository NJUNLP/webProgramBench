import json
from pathlib import Path

from wcs_resource_manager import cli
from wcs_resource_manager.compose import parse_compose
from wcs_resource_manager.conflicts import analyze_conflicts
from wcs_resource_manager.observed import DockerInventory


def test_wildcard_port_and_parent_bind_path_conflict(tmp_path: Path):
    compose = tmp_path / "compose.yaml"
    compose.write_text(
        "name: planned\n"
        "services:\n"
        "  worker:\n"
        "    image: busybox:1.36\n"
        "    ports: ['0.0.0.0:49180:80']\n"
        "    volumes: ['./workspace/child:/data:ro']\n",
        encoding="utf-8",
    )
    plan, _ = parse_compose(compose)
    actual_container = {
        "id": "container-1",
        "name": "existing-worker-1",
        "project": "existing",
        "service": "worker",
        "active": True,
        "image_ref": "busybox:1.36",
        "ports": [{"protocol": "tcp", "host_ip": "127.0.0.1", "host_port": 49180}],
        "mounts": [{"type": "bind", "source": str(tmp_path / "workspace"), "read_only": False}],
    }
    observed = DockerInventory(daemon={}, networks=(), containers=(actual_container,), volumes=())

    result = analyze_conflicts(plan, observed)
    assert {item["code"] for item in result["conflicts"]} == {"host_port_in_use", "bind_path_overlap"}

    actual_container["mounts"][0]["read_only"] = True
    readonly = analyze_conflicts(plan, observed)
    assert {item["code"] for item in readonly["conflicts"]} == {"host_port_in_use"}

    actual_container["active"] = False
    stopped = analyze_conflicts(plan, observed)
    assert stopped["conflicts"] == []


def test_dynamic_subnet_is_only_a_warning_and_incomplete_inventory_fails_closed(tmp_path, monkeypatch, capsys):
    compose = tmp_path / "compose.yaml"
    compose.write_text("name: proposed\nservices:\n  worker:\n    image: busybox:1.36\n", encoding="utf-8")
    empty = DockerInventory(daemon={"id": "daemon-1"}, networks=(), containers=(), volumes=())
    monkeypatch.setattr(cli, "collect_docker_inventory", lambda: empty)

    assert cli.main(["compose", "conflicts", str(compose), "--output", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "partial"
    assert result["data"]["conflicts"] == []
    assert {item["code"] for item in result["warnings"]} == {"dynamic_subnet"}

    incomplete = DockerInventory(
        daemon={"id": "daemon-1"}, networks=(), containers=(), volumes=(),
        warnings=({"code": "network_disappeared", "message": "Network changed"},),
    )
    monkeypatch.setattr(cli, "collect_docker_inventory", lambda: incomplete)
    assert cli.main(["compose", "conflicts", str(compose), "--output", "json"]) == 1
    failure = json.loads(capsys.readouterr().out)
    assert failure["status"] == "error"
    assert failure["errors"][0]["code"] == "incomplete_docker_observation"
