"""Release only the two Redmine test experiments owned by this scenario."""

import argparse
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import EXPERIMENT, OUTPUT, SCENE, WORK, exp, logs  # noqa: E402
from wcs_resource_manager.connection import docker_connection
from workspace_support import resource_ledger  # noqa: E402


def reset_inventory():
    projects = []
    for name in ("render.json", "render-second.json"):
        if (OUTPUT / name).exists():
            projects += json.loads((OUTPUT / name).read_text())["data"]["projects"]
    with closing(docker_connection().client()) as client:
        for project in projects:
            filters = {"label": f"com.docker.compose.project={project['name']}"}
            assert not client.containers.list(all=True, filters=filters)
            assert not client.networks.list(filters=filters)
            assert not client.volumes.list(filters=filters)
    ledger_path = resource_ledger(WORK)
    if ledger_path is not None and ledger_path.exists():
        with sqlite3.connect(f"file:{ledger_path}?mode=ro", uri=True) as ledger:
            workspaces = (str(EXPERIMENT.resolve()), str((WORK / "second").resolve()))
            assert ledger.execute(
                "SELECT count(*) FROM borrowings WHERE workspace IN (?, ?)", workspaces
            ).fetchone() == (0,)
    return projects


def reset(*, keep_output=False, remove_images=False):
    second = WORK / "second"
    if (OUTPUT / "render.json").exists():
        logs()
    for label, directory in (("reset-second", second), ("reset-main", EXPERIMENT)):
        if (directory / "experiment.yaml").exists():
            result = exp(["destroy", str(directory)], label)
            assert result["reservation_state"] == "released"
            print(f"[释放] {directory}", flush=True)
    if (OUTPUT / "render.json").exists():
        projects = reset_inventory()
        print(
            f"[通过] 本场景 {len(projects)} 个 project 的容器、网络、卷与借贷均已释放。",
            flush=True,
        )
    if remove_images:
        print(
            "[镜像保留] Redmine target/Serena 是本站产品镜像，CoreDNS/VNC/ground/Mailu 是共享产品镜像，"
            "PostgreSQL 为拉取依赖；本场景没有测试专用构建镜像。",
            flush=True,
        )
    # ``source_support.verify_source`` writes its temporary manifest under
    # <scene>/output/run; remove only that shared helper's leftovers while
    # preserving the supervisor's files directly under <scene>/output.
    temporary = [
        SCENE / "output/run",
        SCENE / "__pycache__",
        SCENE / "inputs/__pycache__",
    ]
    # image_support may leave build logs directly under output/ when setup
    # aborts before support.setup() can move them into output/scene/build/.
    temporary.extend(sorted((SCENE / "output").glob("build-*.log")))
    if not keep_output:
        temporary.insert(0, OUTPUT)
    for path in temporary:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)
    print(f"[复位完成] {SCENE}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="释放 Redmine 测试场景的两个实验并恢复场景目录。"
    )
    parser.add_argument(
        "-f", action="store_true", help="额外清理测试专用镜像；本场景没有此类镜像"
    )
    parser.add_argument(
        "--keep-output", action="store_true", help="保留 output/scene 中的日志与证据"
    )
    arguments = parser.parse_args()
    reset(keep_output=arguments.keep_output, remove_images=arguments.f)
