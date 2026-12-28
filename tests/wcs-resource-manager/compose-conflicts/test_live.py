from pathlib import Path

from workspace_support import cli
from docker_support import live_project

HERE = Path(__file__).resolve().parent


def test_running_vs_planned_conflicts(tmp_path, capsys):
    with live_project(HERE, tmp_path) as (project, render, subnet, port):
        overlap = render("planned-overlap.compose.yaml", f"{project}-overlap")
        checked = cli(tmp_path, "wcs_resource_manager", ["compose", "conflicts", str(overlap)], "overlap", 3)
        assert checked["status"] == "conflict"
        codes = {item["code"] for item in checked["data"]["conflicts"]}
        assert {"subnet_overlap", "host_port_in_use", "volume_name_in_use", "bind_path_overlap"} <= codes
        assert "Compose resource conflicts" in capsys.readouterr().out

        safe = render("planned-safe.compose.yaml", f"{project}-safe")
        checked = cli(tmp_path, "wcs_resource_manager", ["compose", "conflicts", str(safe)], "safe")
        assert checked["status"] == "ok"
        assert checked["data"]["conflicts"] == []

        ip_overlap = render("planned-ip-overlap.compose.yaml", f"{project}-ip")
        checked = cli(tmp_path, "wcs_resource_manager", ["compose", "conflicts", str(ip_overlap)], "ip", 3)
        assert {item["code"] for item in checked["data"]["conflicts"]} == {"ip_address_in_use"}
