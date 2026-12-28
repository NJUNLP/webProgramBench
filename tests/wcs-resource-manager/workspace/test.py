import sys
from pathlib import Path

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from exp_support import setup, command
from workspace_support import describe
from wcs_cli import load_settings
from wcs_resource_manager.workspace import Workspace

if __name__ == "__main__":
    describe(
        SCENE,
        "公共 workspace 接口：按目录读取冻结信息、资源图和稳定拓扑，随后启动并观察；不依赖原 assembled。",
    )
    work = SCENE / "output" / "manual"
    directory, rendered = setup(SCENE, work)
    with Workspace(directory, load_settings(work)) as workspace:
        print("[公共库] projects:", [p["group"] for p in workspace.projects])
        print(
            "[公共库] resources:",
            len(workspace.resources),
            "borrowings:",
            len(workspace.uses),
        )
        print("[公共库] start_order:", workspace.preflight(workspace.observe()))
        from dataclasses import replace
        from wcs_resource_manager.ledger import ResourceError

        observed = workspace.observe()
        port = next(
            r["attributes"] for r in workspace.resources if r["kind"] == "host_port"
        )
        foreign = {
            "id": "synthetic-foreign",
            "name": "outside-project",
            "project": "outside-project",
            "service": "worker",
            "workspace": None,
            "active": True,
            "mounts": [],
            "networks": [],
            "ports": [
                {
                    "protocol": port["protocol"],
                    "host_ip": "0.0.0.0",
                    "host_port": port["published"],
                }
            ],
        }
        print("[公共库] 外部占用反例：仅合成观察输入，不启动额外容器。")
        try:
            workspace.preflight(
                replace(observed, containers=(*observed.containers, foreign))
            )
        except ResourceError as exc:
            assert exc.code == "resource_conflict"
            print("[预期拒绝]", exc.code, exc.data["conflicts"][0]["message"])
        else:
            raise AssertionError("Expected conflict from the synthetic foreign port")

    command(SCENE, work, ["up", str(directory)], "up")
    command(SCENE, work, ["status", str(directory)], "status")
    print("[清理入口] uv run python", SCENE / "reset.py")
