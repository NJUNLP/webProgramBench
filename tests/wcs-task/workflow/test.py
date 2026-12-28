#!/usr/bin/env python3
from pathlib import Path
import json
import shutil
import sys
import time

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import cli, describe
from task_support import setup, target, start_worker, wait_terminal
from wcs_task import Task
from wcs_exp import workflow, operations
from wcs_cli import load_settings
from wcs_recipe.yaml_io import load_yaml, dump_yaml


def exercise(work):
    describe(SCENE, "原生 worker：Task 首次准备两组实验、失败重跑、参数借用、模型默认值、实时进度及跨实验取消。")
    recipe, _ = setup(SCENE, work)
    (work / "experiments").mkdir(exist_ok=True)
    shutil.copyfile(work / "inputs/models.yaml", work / "experiments/models.yaml")
    for index, role in enumerate(("group-1", "group-2")):
        definition = load_yaml(recipe)
        if index:
            definition["models"].reverse()
        (work / "inputs" / (role + ".yaml")).write_text(dump_yaml(definition))
        target(work, role)
    directory = work / "task"
    Task.initialize(directory)
    (directory / ".env").write_text("WCS_RESOURCE_STATE_DIR=wrong-task-state\n")
    settings = start_worker(work)
    entry = str(work / "inputs/flows.py")
    def command(module, args, label, expected=0):
        return cli(SCENE, module, args, label, expected, cwd=work)["data"]
    def run(name, label, params=None, *, detach=False, expected=0):
        arguments = ["workflow", "run", entry + ":" + name, str(directory)]
        if params is not None:
            path = work / (label + ".params.json")
            path.write_text(json.dumps(params))
            arguments += ["--params", str(path)]
        if detach:
            arguments += ["-d"]
        return command("wcs_task", arguments, label, expected)
    run("run", "reserved-parameter-rejected", {"directory": "duplicate"}, expected=2)
    assert Task.open(directory).describe()["experiments"] == {}
    failed = run("run", "first-failure", {"fail": True}, expected=1)
    assert failed["state_type"] == "FAILED"
    context = Task.open(directory)
    ids = [operations.status(context.experiment(role), settings)["projects"][0]["services"][0]["container_id"] for role in ("group-1", "group-2")]
    succeeded = run("run", "rerun-success")
    assert succeeded["state_type"] == "COMPLETED" and succeeded["run_id"] != failed["run_id"]
    assert ids == [operations.status(context.experiment(role), settings)["projects"][0]["services"][0]["container_id"] for role in ("group-1", "group-2")]
    for index, role in enumerate(("group-1", "group-2")):
        data = command("wcs_exp", ["exec", str(context.experiment(role)), "main/worker", "--", "cat", "/state/count"], "count-" + role)
        assert len(Path(data["stdout"]).read_text().splitlines()) == index + 1
    run("inspect", "inspect-defaults")
    inspected = json.loads((directory / "inspection.json").read_text())
    assert inspected["analysis_model"] == "fixture/alpha"
    assert inspected["test_model"] == "fixture/beta"
    before = (directory / "task.yaml").read_bytes()
    run("inspect", "inspect-alternate", {"alternate": str(context.experiment("group-2"))})
    overridden = json.loads((directory / "inspection.json").read_text())
    assert overridden["analysis_model"] == "fixture/beta"
    assert overridden["settings_cwd"] == str(work)
    assert (directory / "task.yaml").read_bytes() == before
    peer = run("peer", "independent-peer", detach=True)
    active = run("run", "held-groups", {"hold": True}, detach=True)
    # Both remote commands must really be running before cancellation, proving overlap.
    while True:
        status = workflow.status(active["run_id"], settings)
        peer_status = workflow.status(peer["run_id"], settings)
        if len(status["remote_executions"]) == 2 and len(peer_status["remote_executions"]) == 1 and len(status["artifacts"]) >= 2:
            break
        assert status["state_type"] not in ("FAILED", "CRASHED", "CANCELLED"), status
        time.sleep(.1)
    assert all(row["execution_status"] in ("unknown", "running") for row in status["remote_executions"])
    history = command("wcs_exp", ["workflow", "events", active["run_id"]], "live-history")
    assert history["event_count"] > 0 and not wait_is_final(active["run_id"], settings)
    cancelled = command("wcs_exp", ["workflow", "cancel", active["run_id"]], "cancel-both-groups")
    assert cancelled["process_cleanup"]["confirmed"]
    wait_terminal(active["run_id"], settings)
    assert not wait_is_final(peer["run_id"], settings)
    command("wcs_exp", ["exec", str(context.experiment("group-1")), "main/worker", "--", "touch", "/state/peer.release"], "release-independent-peer")
    assert wait_terminal(peer["run_id"], settings).state.is_completed()
    for role in ("group-1", "group-2"):
        assert operations.status(context.experiment(role), settings)["projects"][0]["services"][0]["state"] == "running"
    print(f"[保留现场] API、worker 和常驻实验留至 reset；清理：uv run --extra task {SCENE / 'reset.py'}")


def wait_is_final(run_id, settings):
    from uuid import UUID
    from wcs_exp.prefect_config import client
    with client(settings) as connection:
        return connection.read_flow_run(UUID(run_id)).state.is_final()


if __name__ == "__main__":
    exercise(SCENE / "output/manual")
