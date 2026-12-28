"""Release only this scenario's two Mailu experiments, keep product images."""

import argparse
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import OUTPUT, SCENE, WORK, exp, logs
from wcs_resource_manager.connection import docker_connection


def reset(*, keep_output=False, remove_images=False):
    if WORK.exists():
        logs()
        for name in ("beta", "alpha"):
            if not (WORK / name).exists():
                continue
            result = exp(name, ["destroy"], f"destroy-{name}")
            assert result["reservation_state"] == "released"
            projects = json.loads((OUTPUT / f"render-{name}.json").read_text())["data"][
                "projects"
            ]
            with closing(docker_connection().client()) as client:
                for project in projects:
                    filters = {"label": f"com.docker.compose.project={project['name']}"}
                    assert not client.containers.list(all=True, filters=filters)
                    assert not client.networks.list(filters=filters)
                    assert not client.volumes.list(filters=filters)
        state = WORK / "state/ledger.sqlite3"
        if state.exists():
            with closing(
                sqlite3.connect(f"file:{state}?mode=ro", uri=True)
            ) as connection:
                assert connection.execute(
                    "SELECT count(*) FROM resources"
                ).fetchone() == (0,)
                assert connection.execute(
                    "SELECT count(*) FROM borrowings"
                ).fetchone() == (0,)
    if remove_images:
        print(
            "[镜像保留] Mailu/CoreDNS/ground 为产品目标镜像；本场景无测试专用构建镜像。",
            flush=True,
        )
    if not keep_output and OUTPUT.exists():
        shutil.rmtree(OUTPUT)
    print(f"[复位完成] {SCENE}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="释放本场景容器、网络、卷与借贷并清空 output。"
    )
    parser.add_argument(
        "-f", action="store_true", help="清理测试专用镜像；本场景无此类镜像"
    )
    reset(remove_images=parser.parse_args().f)
