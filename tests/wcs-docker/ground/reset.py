from pathlib import Path
import argparse
import json
import shutil
import sqlite3
import sys

import docker

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import (
    SCENE,
    OUTPUT,
    WORK,
    EXPERIMENT,
    assert_no_project_objects,
    exp,
    snapshot,
)
from image_support import remove_test_images


def _save_container_logs(projects):
    client = docker.from_env(timeout=None)
    try:
        for project in projects:
            containers = client.containers.list(
                all=True,
                filters={"label": f"com.docker.compose.project={project['name']}"},
            )
            for container in containers:
                folder = OUTPUT / "containers"
                folder.mkdir(exist_ok=True)
                (folder / f"{container.name}.log").write_bytes(
                    container.logs(timestamps=True)
                )
    finally:
        client.close()


def reset(*, keep_output=False, remove_images=False):
    projects = json.loads((OUTPUT / "render.json").read_text())["data"]["projects"] if EXPERIMENT.exists() else []
    baseline = snapshot(exclude_projects=[project['name'] for project in projects])
    if EXPERIMENT.exists():
        try:
            _save_container_logs(projects)
        finally:
            result = exp(["destroy", str(EXPERIMENT)], "reset-destroy")
            assert result["reservation_state"] == "released"
        assert_no_project_objects([project["name"] for project in projects])
        with sqlite3.connect(
            f"file:{WORK / 'state/ledger.sqlite3'}?mode=ro", uri=True
        ) as ledger:
            assert ledger.execute(
                "SELECT phase FROM batches WHERE workspace=?", (str(EXPERIMENT),)
            ).fetchone() == ("released",)
            assert ledger.execute("SELECT count(*) FROM borrowings").fetchone() == (0,)
            assert ledger.execute("SELECT count(*) FROM resources").fetchone() == (0,)
        print(
            "[资源核对] 本场景容器/网络/卷为零；借贷表 released，borrowings/resources 为零。",
            flush=True,
        )
    current = snapshot()
    for kind in baseline:
        assert set(baseline[kind]) <= set(current[kind]), (
            f"本次 reset 期间非本场景的 {kind} 出现变化，请检查现场"
        )
    print('[归属核对] 本次 reset 保留其他 Docker 容器、网络和卷。', flush=True)
    if remove_images:
        remove_test_images([(SCENE / "inputs/compose.build.yaml", "site")])
    if keep_output:
        print(
            f"[输出保留] {OUTPUT}\n[清空工作区] uv run {SCENE / 'reset.py'}", flush=True
        )
    else:
        if OUTPUT.exists():
            shutil.rmtree(OUTPUT)
        print(f"[复位完成] {SCENE}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="恢复 ground 测试工作区；默认保留镜像。"
    )
    parser.add_argument(
        "-f", action="store_true", help="同时清理测试专用网站镜像；保留 ground 镜像"
    )
    reset(remove_images=parser.parse_args().f)
