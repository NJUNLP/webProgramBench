"""Shared test mechanics; assets and runtime resources stay in each Task scene."""
import importlib.util
import json
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

import psutil
from wcs_cli import load_settings
from wcs_exp import operations, workflow
from wcs_exp.prefect_config import client, prefect_context, subprocess_environment
from wcs_resource_manager.ledger import ResourceError
from wcs_resource_manager.workspace import Workspace
from managed_docker_support import setup as managed_setup, remember, cleanup as managed_cleanup


def setup(scene, work):
    from dotenv import set_key
    recipe = managed_setup(scene, work)
    # Manual and pytest environments in one scene coexist in the same pool.
    # Their reservations therefore share one scene-owned ledger.
    set_key(work / ".env", "WCS_RESOURCE_STATE_DIR", str(scene / "output/state"))
    return recipe, load_settings(work)


def target(work, name):
    directory = work / "experiments" / name
    path = work / "managed-test.json"
    if str(directory) not in json.loads(path.read_text())["destinations"]:
        remember(work, directory)
    return directory


def server_mechanics():
    path = Path(__file__).parent / "wcs-exp/prefect-server/support.py"
    spec = importlib.util.spec_from_file_location("task_scene_server", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def start_worker(work):
    from prefect.client.schemas.actions import WorkPoolCreate
    from prefect.workers.process import ProcessWorker
    resources = (work / ".env").read_text()
    server = server_mechanics()
    server.configure(work)
    with (work / ".env").open("a") as stream:
        stream.write(resources + "\nWCS_PREFECT_WORK_POOL=wcs-task-test\n")
    settings = load_settings(work)
    from wcs_exp import prefect_server
    _, code = prefect_server.start(settings, detach=True, server_only=True)
    assert code == 0
    server.ready(settings)
    with client(settings) as connection:
        connection.create_work_pool(WorkPoolCreate(name="wcs-task-test", type="process",
            base_job_template=ProcessWorker.get_default_base_job_template()))
    worker_cwd = work / "worker-cwd"
    worker_cwd.mkdir()
    (worker_cwd / ".env").write_text("WCS_RESOURCE_STATE_DIR=wrong-worker-state\n")
    with prefect_context(settings) as config, (work / "worker.log").open("ab") as log:
        process = subprocess.Popen([sys.executable, "-m", "prefect", "worker", "start", "--pool", "wcs-task-test"],
            cwd=worker_cwd, env=subprocess_environment(config), stdout=log, stderr=log, start_new_session=True)
    (work / "worker.json").write_text(json.dumps({"pid": process.pid, "created": psutil.Process(process.pid).create_time()}))
    return settings


def wait_file(path):
    while not path.exists():
        time.sleep(0.05)


def wait_terminal(run_id, settings):
    from uuid import UUID
    while True:
        with client(settings) as connection:
            run = connection.read_flow_run(UUID(str(run_id)))
            if run.state.is_final():
                return run
        time.sleep(0.1)


def cleanup(scene, work):
    manifest = work / "managed-test.json"
    if not manifest.exists():
        return
    settings = load_settings(work)
    state = json.loads(manifest.read_text())
    assert state["scene"] == str(scene.resolve()) and state["work"] == str(work.resolve())
    assert work.resolve().is_relative_to(scene.resolve() / "output")
    if settings.values.get("WCS_PREFECT_WORK_POOL"):
        for run in workflow.list_runs(settings, limit=None)["runs"]:
            if run["state_type"] not in ("COMPLETED", "FAILED", "CANCELLED", "CRASHED"):
                workflow.cancel(run["run_id"], settings)
        record_path = work / "worker.json"
        if record_path.exists():
            record = json.loads(record_path.read_text())
            try:
                process = psutil.Process(record["pid"])
                if process.create_time() == record["created"]:
                    process.send_signal(signal.SIGTERM)
                    process.wait()
            except psutil.NoSuchProcess:
                pass
            record_path.unlink()
        server_mechanics().cleanup(work)
    # A persisted prepare intent may precede the very first ledger write.
    registered = []
    for directory in state["destinations"]:
        assert Path(directory).resolve().is_relative_to(work.resolve())
        try:
            with Workspace(directory, settings, readonly=True):
                registered.append(directory)
        except ResourceError as exc:
            if exc.code != "reservation_not_found":
                raise
    state["destinations"] = registered
    manifest.write_text(json.dumps(state))
    managed_cleanup(scene, work)


def reset_scene(scene):
    from workspace_support import reset
    for manifest in (scene / "output").rglob("managed-test.json"):
        cleanup(scene, manifest.parent)
    reset(scene)
