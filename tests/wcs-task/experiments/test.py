#!/usr/bin/env python3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import cli, describe
from task_support import setup, target
from wcs_task import Task
from wcs_exp import operations
from wcs_recipe.yaml_io import load_yaml


def exercise(work):
    describe(SCENE, "常驻 BusyBox：首次准备、冻结复用、停止后启动、绑定/改绑、双组准备和清理后原路径重建。")
    recipe, settings = setup(SCENE, work)
    task_directory = work / "task"
    directory = target(work, "first")
    def command(module, args, label, expected=0):
        return cli(SCENE, module, args, label, expected, cwd=work)["data"]
    command("wcs_task", ["init", str(task_directory)], "task-init")
    prepared = command("wcs_task", ["experiment", "prepare", str(task_directory), "analysis", str(recipe), "-dest", str(directory)], "prepare")
    assert not prepared["reused"]
    first_id = prepared["projects"][0]["services"][0]["container_id"]
    command("wcs_exp", ["exec", str(directory), "main/worker", "--", "sh", "-c", "echo keep >/state/proof"], "write-state")
    # No source re-read is needed once the environment is frozen.
    recipe.rename(recipe.with_suffix(".unavailable"))
    repeated = command("wcs_task", ["experiment", "prepare", str(task_directory), "analysis", str(recipe)], "reuse-without-source")
    assert repeated["reused"] and repeated["projects"][0]["services"][0]["container_id"] == first_id
    command("wcs_exp", ["stop", str(directory)], "stop")
    resumed = command("wcs_task", ["experiment", "prepare", str(task_directory), "analysis", str(recipe)], "resume")
    assert resumed["projects"][0]["services"][0]["container_id"] == first_id
    read = command("wcs_exp", ["exec", str(directory), "main/worker", "--", "cat", "/state/proof"], "retained-state")
    assert Path(read["stdout"]).read_text() == "keep\n"
    recipe.with_suffix(".unavailable").rename(recipe)
    task = Task.open(task_directory)
    destinations = [target(work, name) for name in ("group-1", "group-2")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda pair: task.prepare_experiment(pair[0], recipe, destination=pair[1], settings=settings), zip(("group-1", "group-2"), destinations)))
    assert len({r["projects"][0]["services"][0]["container_id"] for r in results}) == 2
    command("wcs_exp", ["stop", str(destinations[0])], "stop-before-bind")
    command("wcs_task", ["experiment", "bind", str(task_directory), "borrowed", str(destinations[0])], "bind-stopped")
    command("wcs_task", ["experiment", "bind", str(task_directory), "borrowed", str(destinations[1])], "explicit-rebind")
    assert task.experiment("borrowed") == destinations[1]
    assert operations.status(destinations[0], settings)["projects"][0]["services"][0]["state"] == "exited"
    command("wcs_exp", ["destroy", str(destinations[0])], "explicit-destroy")
    command("wcs_task", ["experiment", "prepare", str(task_directory), "group-1", str(recipe)], "released-not-recreated", 1)
    shutil.rmtree(destinations[0])
    recipe.write_text(recipe.read_text() + "\nmetadata:\n  note: rebuilt after cleanup\n")
    rebuilt = command("wcs_task", ["experiment", "prepare", str(task_directory), "group-1", str(recipe)], "prepare-clean-released-path")
    assert rebuilt["reservation_state"] == "reserved" and not rebuilt["reused"]
    service, = rebuilt["projects"][0]["services"]
    assert service["state"] == "running"
    assert service["container_id"] != results[0]["projects"][0]["services"][0]["container_id"]
    assert load_yaml(destinations[0] / "experiment.yaml")["metadata"]["note"] == "rebuilt after cleanup"
    command("wcs_task", ["show", str(task_directory)], "final-associations")
    print(f"[保留现场] 常驻容器及输出保留；清理：uv run --extra task {SCENE / 'reset.py'}")


if __name__ == "__main__":
    exercise(SCENE / "output/manual")
