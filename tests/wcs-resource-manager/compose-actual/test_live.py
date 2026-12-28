from pathlib import Path

from workspace_support import cli
from docker_support import cleanup_owned, live_project

HERE = Path(__file__).resolve().parent


def test_actual_occupancy(tmp_path, capsys):
    with live_project(HERE, tmp_path) as (project, render, subnet, port):
        actual = cli(tmp_path, "wcs_resource_manager", ["compose", "actual", project], "actual")
        assert actual["status"] == "ok"
        data = actual["data"]
        assert data["found"] is True
        assert len(data["containers"]) == 1
        assert len(data["networks"]) == 2
        assert len(data["volumes"]) == 1
        networks = {network["name"]: network for network in data["networks"]}
        assert set(networks) == {f"{project}_egress", f"{project}_isolated"}
        assert networks[f"{project}_isolated"]["subnets"][0]["subnet"] == str(subnet)
        assert networks[f"{project}_egress"]["subnets"][0]["subnet"]
        container = data["containers"][0]
        assert container["active"] is True
        assert container["state"] == "running"
        addresses = {network["name"]: network["ipv4_address"] for network in container["networks"]}
        assert addresses[f"{project}_isolated"] == str(subnet.network_address + 2)
        assert addresses[f"{project}_egress"]
        assert any(binding["host_port"] == port and binding["protocol"] == "tcp" for binding in container["ports"])
        assert any(mount["source"] == str(tmp_path / "state") and not mount["read_only"] for mount in container["mounts"])
        assert "Actual Compose resources" in capsys.readouterr().out


def test_retained_environment_requires_explicit_release(tmp_path, capsys):
    manifest = tmp_path / "ownership.json"
    try:
        with live_project(HERE, tmp_path, retain=True) as (project, render, subnet, port):
            pass
        capsys.readouterr()
        actual = cli(tmp_path, "wcs_resource_manager", ["compose", "actual", project], "actual")
        assert actual["data"]["found"] is True
        assert actual["data"]["containers"][0]["state"] == "running"
        cleanup_owned(manifest, HERE)
        actual = cli(tmp_path, "wcs_resource_manager", ["compose", "actual", project], "actual")
        assert actual["data"]["found"] is False
        assert actual["data"]["containers"] == []
        assert actual["data"]["networks"] == []
        assert actual["data"]["volumes"] == []
    finally:
        if manifest.exists():
            cleanup_owned(manifest, HERE)
