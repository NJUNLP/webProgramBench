"""Release only the two Sulu test experiments, preserving product images."""

import argparse
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import EXPERIMENT, OUTPUT, SCENE, SECOND, WORK, exp, logs
from wcs_resource_manager.connection import docker_connection
from workspace_support import resource_ledger


def reset(*, keep_output=False, remove_images=False):
    projects = []
    for name in ("render-second.json", "render.json"):
        path = OUTPUT / name
        if path.exists():
            projects.extend(json.loads(path.read_text())["data"]["projects"])
    destroyed = False
    if (SECOND / "experiment.yaml").exists():
        logs()
        result = exp(["destroy", str(SECOND)], "reset-second")
        assert result["reservation_state"] == "released"
        destroyed = True
    if (EXPERIMENT / "experiment.yaml").exists():
        logs()
        result = exp(["destroy", str(EXPERIMENT)], "reset-destroy")
        assert result["reservation_state"] == "released"
        destroyed = True
    if destroyed:
        with closing(docker_connection().client()) as client:
            for project in projects:
                filters = {"label": f"com.docker.compose.project={project['name']}"}
                assert not client.containers.list(all=True, filters=filters)
                assert not client.networks.list(filters=filters)
                assert not client.volumes.list(filters=filters)
        ledger_path = resource_ledger(WORK)
        if ledger_path is not None and ledger_path.exists():
            with closing(
                sqlite3.connect(f"file:{ledger_path}?mode=ro", uri=True)
            ) as ledger:
                assert ledger.execute(
                    "SELECT count(*) FROM borrowings WHERE workspace IN (?, ?)",
                    (str(EXPERIMENT.resolve()), str(SECOND.resolve())),
                ).fetchone() == (0,)
        print(
            "[释放] 本场景主实例与第二实例的容器、网络、卷及借贷均已释放。",
            flush=True,
        )
    if remove_images:
        print(
            "[镜像保留] Sulu 网站与配套 Serena 是产品镜像，CoreDNS/VNC/Ground/Mailu 是执行环境，"
            "PostgreSQL 16 是拉取依赖；本场景没有测试专用构建镜像。",
            flush=True,
        )
    for cache in (SCENE / "__pycache__", SCENE / "inputs/__pycache__"):
        if cache.is_dir() and not cache.is_symlink():
            shutil.rmtree(cache)
    if not keep_output and OUTPUT.exists():
        shutil.rmtree(OUTPUT)
    print(f"[复位完成] {SCENE}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="恢复 Sulu 测试工作区并释放本场景运行资源。"
    )
    parser.add_argument(
        "-f", action="store_true", help="额外清理测试专用镜像；本场景无此类构建镜像"
    )
    reset(remove_images=parser.parse_args().f)
