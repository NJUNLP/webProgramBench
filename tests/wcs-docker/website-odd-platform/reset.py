"""Release only the two ODD Platform test experiments, preserving product images.

The scene borrows from the repository's configured borrowing table, which is
shared with the user's other experiments, so this script never asserts that the
whole ledger is empty; it asserts that no borrowing remains for this scene's
own experiment directories and that their containers, networks and volumes are
gone.  It is safe to run repeatedly.
"""

import argparse
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import EXPERIMENT, OUTPUT, SCENE, SECOND, _state_dir, exp, logs
from wcs_resource_manager.connection import docker_connection


def _projects():
    projects = []
    for name in ("render-second.json", "render.json"):
        path = OUTPUT / name
        if path.exists():
            projects.extend(json.loads(path.read_text())["data"]["projects"])
    return projects


def reset(*, keep_output=False, remove_images=False):
    projects = _projects()
    destroyed = False
    for directory, label in ((SECOND, "reset-second"), (EXPERIMENT, "reset-destroy")):
        if (directory / "experiment.yaml").exists():
            logs()
            result = exp(["destroy", str(directory)], label)
            assert result["reservation_state"] == "released"
            destroyed = True
    if destroyed:
        with closing(docker_connection().client()) as client:
            for project in projects:
                filters = {"label": f"com.docker.compose.project={project['name']}"}
                assert not client.containers.list(all=True, filters=filters)
                assert not client.networks.list(filters=filters)
                assert not client.volumes.list(filters=filters)
        ledger_path = _state_dir() / "ledger.sqlite3"
        if ledger_path.exists():
            with closing(
                sqlite3.connect(f"file:{ledger_path}?mode=ro", uri=True)
            ) as ledger:
                workspaces = (str(SECOND.resolve()), str(EXPERIMENT.resolve()))
                placeholders = ",".join("?" for _ in workspaces)
                assert ledger.execute(
                    f"SELECT count(*) FROM borrowings WHERE workspace IN ({placeholders})",
                    workspaces,
                ).fetchone() == (0,)
                rows = ledger.execute(
                    f"SELECT phase FROM batches WHERE workspace IN ({placeholders})",
                    workspaces,
                ).fetchall()
                assert all(row[0] == "released" for row in rows), rows
        print(
            "[释放] 本场景主实例与第二实例的容器、网络、卷及借贷均已释放；共享借贷表其他实验不受影响。",
            flush=True,
        )
    if remove_images:
        print(
            "[镜像保留] ODD Platform 网站镜像与配套 Serena 是产品镜像，CoreDNS/VNC/Ground/Mailu 是执行环境，"
            "PostgreSQL 16 是拉取依赖；本场景没有测试专用构建镜像。",
            flush=True,
        )
    if not keep_output and OUTPUT.exists():
        shutil.rmtree(OUTPUT)
    print(f"[复位完成] {SCENE}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="恢复 ODD Platform 测试工作区并释放本场景运行资源。"
    )
    parser.add_argument(
        "-f", action="store_true", help="额外清理测试专用镜像；本场景无此类构建镜像"
    )
    reset(remove_images=parser.parse_args().f)
