"""Scene infrastructure; the business flow itself only configures providers."""

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

import docker
import psutil
from prefect.client.schemas.actions import WorkPoolCreate
from prefect.workers.process import ProcessWorker
from wcs_cli import load_settings
from wcs_exp import operations
from wcs_exp.prefect_config import client, prefect_context, subprocess_environment
from wcs_resource_manager.workspace import Workspace

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
sys.path.insert(0, str(REPO / "tests"))
from exp_support import setup as setup_experiment
from workspace_support import cli, run, reset

spec = importlib.util.spec_from_file_location("provider_server_support", SCENE.parent / "prefect-server/support.py")
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


def setup(work):
    work = Path(work).resolve()
    connection = docker.from_env()
    try:
        try:
            connection.images.get("wcs/ground:0.1.0")
        except docker.errors.ImageNotFound:
            print("[镜像] ground 不存在，先通过正式 Compose 构建入口构建。", flush=True)
            run(SCENE, ["docker", "compose", "-f", str(REPO / "docker/ground/compose.build.yaml"), "build", "ground"], "build-ground")
    finally:
        connection.close()
    directory, _ = setup_experiment(SCENE, work)
    resource_env = (work / ".env").read_text()
    server.configure(work)
    with (work / ".env").open("a") as output:
        output.write(resource_env + "\nWCS_PREFECT_WORK_POOL=wcs-providers\n")
    registry = work / 'experiments'
    registry.mkdir(exist_ok=True)
    shutil.copyfile(SCENE / 'inputs/models.yaml', registry / 'models.yaml')
    with (work / '.env').open('a') as output:
        output.write('\nGATEWAY_A_URL=https://gateway-a.example/v1\nGATEWAY_B_URL=https://gateway-b.example/v1\n')
    settings = load_settings(work)
    cli(SCENE, "wcs_exp", ["up", str(directory)], "environment-up", cwd=work)
    cli(SCENE, "wcs_exp", ["prefect", "server", "start", "-d", "--server-only"], "server-start", cwd=work)
    server.ready(settings)
    with client(settings) as api:
        api.create_work_pool(WorkPoolCreate(name="wcs-providers", type="process", base_job_template=ProcessWorker.get_default_base_job_template()))
    worker_cwd = work / "worker-cwd"
    worker_cwd.mkdir()
    with prefect_context(settings) as config, (work / "worker.log").open("ab") as log:
        process = subprocess.Popen([sys.executable, "-m", "prefect", "worker", "start", "--pool", "wcs-providers"], cwd=worker_cwd, env=subprocess_environment(config), stdout=log, stderr=log, start_new_session=True)
    (work / "worker.json").write_text(json.dumps({"pid": process.pid, "created": psutil.Process(process.pid).create_time()}))
    return directory, settings


def wait_terminal(run_id, settings):
    from uuid import UUID
    while True:
        with client(settings) as api:
            state = api.read_flow_run(UUID(str(run_id))).state
        if state.is_final():
            return state
        time.sleep(0.1)


def wait_metadata_history(run_id, settings):
    """Wait for native eventual persistence before testing history/live handoff."""
    from prefect.events.filters import EventFilter, EventNameFilter, EventAnyResourceFilter
    identity = "prefect.flow-run." + str(run_id)
    query = EventFilter(
        event=EventNameFilter(name=["wcs.command.log"]),
        any_resource=EventAnyResourceFilter(id=[identity]),
    )
    while True:
        with client(settings) as api:
            page = api.read_events(filter=query, limit=50)
            if any("Fetching OpenRouter" in str(item.payload) for item in page.events):
                return
        time.sleep(0.1)


def cleanup(work):
    work = Path(work)
    record = work / "worker.json"
    if record.exists():
        info = json.loads(record.read_text())
        try:
            process = psutil.Process(info["pid"])
            if process.create_time() == info["created"] and process.status() != psutil.STATUS_ZOMBIE:
                children = process.children(recursive=True)
                process.terminate()
                process.wait()
                psutil.wait_procs(children)
        except psutil.NoSuchProcess:
            pass
        record.unlink()
    if (work / ".env").exists():
        settings = load_settings(work)
        if settings.values.get("PREFECT_HOME"):
            server.cleanup(work)
        manifest = work / "managed-test.json"
        if manifest.exists():
            state = json.loads(manifest.read_text())
            assert state["scene"] == str(SCENE) and state["work"] == str(work.resolve())
            for destination in state["destinations"]:
                operations.destroy(destination, settings)
            manifest.unlink()
    if work.exists():
        # Docker-created user configuration can be owned by root. Only the
        # recorded scene subtree is writable in this cleanup container.
        assert work.resolve().is_relative_to(SCENE / "output")
        result = subprocess.run(["docker", "run", "--rm", "--user", "0:0", "--pull", "never", "--network", "none", "--mount", f"type=bind,source={work.resolve()},target=/cleanup", "wcs/ground:0.1.0", "python3", "-c", "import pathlib,shutil; [(shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()) for p in pathlib.Path('/cleanup').iterdir()]"], capture_output=True)
        if result.returncode:
            raise RuntimeError("Scene filesystem cleanup failed")
        work.rmdir()


def container_file(directory, settings, path):
    with Workspace(directory, settings, readonly=True) as workspace:
        container = workspace.locate("ground/ground", running=True)
        result = workspace.client.containers.get(container["id"]).exec_run(["cat", path])
        assert result.exit_code == 0
        return result.output
