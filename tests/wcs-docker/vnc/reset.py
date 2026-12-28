"""Release registered scene resources, retaining the ground and VNC images."""

from contextlib import closing
import argparse
import json
from pathlib import Path
import shutil
import sqlite3
import sys

import docker

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import OUTPUT, WORK, SCENE, exp, logs, snapshot


def reset(*, keep_output=False, remove_images=False):
    registry = OUTPUT / "workspaces.json"
    if registry.exists():
        workspaces = json.loads(registry.read_text())
        logs()
        for index, workspace in reversed(list(enumerate(workspaces))):
            directory = Path(workspace["directory"])
            assert directory.parent == WORK and not directory.is_symlink()
            result = exp(["destroy", str(directory)], f"reset-{index}-destroy")
            assert result["reservation_state"] == "released"
            with closing(docker.from_env(timeout=None)) as client:
                for project in workspace["projects"]:
                    filters = {"label": f"com.docker.compose.project={project['name']}"}
                    assert not client.containers.list(all=True, filters=filters)
                    assert not client.networks.list(filters=filters)
                    assert not client.volumes.list(filters=filters)
        with sqlite3.connect(
            f"file:{WORK / 'state/ledger.sqlite3'}?mode=ro", uri=True
        ) as db:
            assert db.execute("SELECT count(*) FROM borrowings").fetchone() == (0,)
            assert db.execute("SELECT count(*) FROM resources").fetchone() == (0,)
            assert all(
                phase == "released"
                for (phase,) in db.execute("SELECT phase FROM batches")
            )
        print("[释放] 本场景容器/网络/卷为零，全部借贷 released。", flush=True)
    baseline_file = OUTPUT / "baseline.json"
    if baseline_file.exists():
        baseline, current = json.loads(baseline_file.read_text()), snapshot()
        for kind in baseline:
            assert set(baseline[kind]) <= set(current[kind]), f"原有 {kind} 出现变化"
    if remove_images:
        print("[镜像保留] 本场景没有测试专用镜像；保留 ground 和 VNC。", flush=True)
    if keep_output:
        print(f"[输出保留] {OUTPUT}", flush=True)
    elif OUTPUT.exists():
        shutil.rmtree(OUTPUT)
    print(f"[复位完成] {SCENE}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="恢复 VNC 测试工作区；默认保留镜像。")
    parser.add_argument(
        "-f",
        action="store_true",
        help="清理测试专用镜像（本场景无此类镜像，保留 ground/VNC）",
    )
    reset(remove_images=parser.parse_args().f)
