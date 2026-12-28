from pathlib import Path
from exp_support import setup, command, cleanup
from workspace_support import cli


def test_recipe_render_runtime_pipeline(tmp_path):
    scene = Path(__file__).parent
    try:
        directory, rendered = setup(scene, tmp_path)
        target = str(directory)
        result = command(scene, tmp_path, ["up", target], "pipeline-up")["data"]
        initial_ids = [
            s["container_id"] for p in result["projects"] for s in p["services"]
        ]
        material = directory / "material"
        material.mkdir()
        (material / "input.txt").write_text("business input\n")
        command(
            scene,
            tmp_path,
            ["copy", "in", target, "zeta/worker", "material/.", "/state"],
            "pipeline-copy-in",
        )
        execution = command(
            scene,
            tmp_path,
            [
                "exec",
                target,
                "zeta/worker",
                "--",
                "sh",
                "-c",
                "cat /state/input.txt > /state/result.txt; echo complete",
            ],
            "pipeline-exec",
        )["data"]
        assert Path(execution["stdout"]).read_text() == "complete\n"
        command(
            scene,
            tmp_path,
            ["copy", "out", target, "zeta/worker", "/state/result.txt", "exported.txt"],
            "pipeline-copy-out",
        )
        assert (directory / "exported.txt").read_text() == "business input\n"
        provider = next(p for p in rendered["projects"] if p["group"] == "zeta")
        actual = cli(
            scene,
            "wcs_resource_manager",
            ["compose", "actual", provider["name"]],
            "pipeline-actual",
            cwd=tmp_path,
        )["data"]
        assert actual["containers"][0]["state"] == "running"
        planned_network = next(
            r
            for r in rendered["resources"]
            if r["kind"] == "network" and not r["attributes"].get("external")
        )
        assert any(n["name"] == planned_network["key"] for n in actual["networks"])
        planned_port = next(
            r["attributes"]["published"]
            for r in rendered["resources"]
            if r["kind"] == "host_port"
        )
        assert any(
            port["host_port"] == planned_port
            for c in actual["containers"]
            for port in c["ports"]
        )
        for resource in rendered["resources"]:
            if resource["kind"] == "subnet":
                assert any(
                    block["subnet"] == resource["key"]
                    for n in actual["networks"]
                    for block in n["subnets"]
                )
            elif resource["kind"] == "ip_address":
                # actual includes the provider endpoint; the consumer is independently owned.
                use = next(
                    u
                    for u in rendered["borrowings"]
                    if u["resource_id"] == resource["id"]
                )
                if use["project"] == provider["name"]:
                    assert any(
                        n["ipv4_address"] == resource["attributes"]["address"]
                        for c in actual["containers"]
                        for n in c["networks"]
                    )
            elif resource["kind"] == "volume" and not resource["attributes"].get(
                "external"
            ):
                assert any(v["name"] == resource["key"] for v in actual["volumes"])
            elif resource["kind"] == "bind_path":
                assert any(
                    m["source"] == resource["key"]
                    for c in actual["containers"]
                    for m in c["mounts"]
                )
        command(scene, tmp_path, ["stop", target], "pipeline-stop")
        resumed = command(scene, tmp_path, ["up", target], "pipeline-resume")["data"]
        assert initial_ids == [
            s["container_id"] for p in resumed["projects"] for s in p["services"]
        ]
        command(scene, tmp_path, ["destroy", target], "pipeline-destroy")
        assert (directory / "exported.txt").exists()
        released = command(scene, tmp_path, ["status", target], "pipeline-released")[
            "data"
        ]
        assert (
            released["reservation_state"] == "released" and released["projects"] == []
        )
    finally:
        cleanup(scene, tmp_path)
