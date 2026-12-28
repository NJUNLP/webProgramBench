"""Release only the two Vikunja test experiments, preserving product images."""

import argparse
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import EXPERIMENT, OUTPUT, SCENE, SECOND, WORK, exp, logs  # noqa: E402
from workspace_support import resource_ledger
from dotenv import dotenv_values  # noqa: E402
from wcs_recipe.yaml_io import load_yaml  # noqa: E402
from wcs_resource_manager.connection import docker_connection  # noqa: E402


def reset(*, keep_output=False, remove_images=False):
    # Refuse repointed scene inputs before any destructive lifecycle call.
    assert WORK.resolve() == SCENE.resolve() / "output/run"
    if WORK.exists():
        for directory in (EXPERIMENT, SECOND):
            assert directory.resolve().parent == WORK
            if (directory / "experiment.yaml").exists():
                assert load_yaml(directory / "experiment.yaml")["metadata"]["website"] == "vikunja"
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
            "[镜像保留] wcs/website-vikunja:* 与 wcs/website-vikunja-serena:* 是产品镜像，"
            "CoreDNS/VNC/Ground/Mailu 是执行环境，postgres:16-bookworm 是拉取依赖；"
            "本场景没有测试专用构建镜像。",
            flush=True,
        )
    if not keep_output and OUTPUT.exists():
        # The pilot orchestration writes its own run logs next to the scene
        # artefacts.  They describe the workflow that produced this checkout,
        # not the test environment, so reset removes only test artefacts.
        for child in OUTPUT.iterdir():
            if child.name.startswith(("pilot-", "manual-")) or child.name in {
                "preflight.json", "batch-status.json", "final-report.md", "acceptance.md",
            }:
                continue
            if child.is_symlink() or child.is_file():
                child.unlink()
            else:
                shutil.rmtree(child)
        if not any(OUTPUT.iterdir()):
            OUTPUT.rmdir()
    # Importing the scene helper (and running the test) creates bytecode caches
    # next to the sources; they are generated artefacts, not inputs.
    for cache in (SCENE / "__pycache__", SCENE / "inputs" / "__pycache__"):
        if cache.is_symlink() or cache.is_file():
            cache.unlink()
        elif cache.exists():
            shutil.rmtree(cache)
    print(f"[复位完成] {SCENE}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="恢复 Vikunja 测试工作区并释放本场景运行资源。"
    )
    parser.add_argument(
        "-f", action="store_true", help="额外清理测试专用镜像；本场景没有此类镜像"
    )
    parser.add_argument(
        "--keep-output", action="store_true",
        help="释放运行资源但保留证据与 rendered 目录；可重复执行核对幂等性",
    )
    args = parser.parse_args()
    reset(keep_output=args.keep_output, remove_images=args.f)
