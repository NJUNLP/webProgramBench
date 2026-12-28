"""Scene-owned setup; business flows never call these lifecycle helpers."""

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import UUID

import docker
import psutil
from prefect.client.schemas.actions import WorkPoolCreate
from prefect.workers.process import ProcessWorker
from prefect.events.filters import (
    EventAnyResourceFilter,
    EventFilter,
    EventNameFilter,
    EventOccurredFilter,
)
from wcs_cli import load_settings
from wcs_exp import operations
from wcs_exp.prefect_config import client, prefect_context, subprocess_environment
from wcs_resource_manager.compose import canonical_compose
from wcs_resource_manager.observed import WORKSPACE_LABEL
from exp_support import setup as setup_experiment
from workspace_support import cli

SCENE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "server_scene_mechanics", SCENE.parent / "prefect-server/support.py"
)
server_support = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server_support)


def snapshot():
    connection = docker.from_env()
    try:
        return {
            "containers": sorted(x.id for x in connection.containers.list(all=True)),
            "networks": sorted(x.id for x in connection.networks.list()),
            "volumes": sorted(x.name for x in connection.volumes.list()),
        }
    finally:
        connection.close()


def setup(work):
    before = snapshot()
    directory, _ = setup_experiment(SCENE, work)
    resource_settings = (work / ".env").read_text()
    server_support.configure(work)
    with (work / ".env").open("a") as stream:
        stream.write(resource_settings + "WCS_PREFECT_WORK_POOL=wcs-test\n")
    settings = load_settings(work)
    shutil.copyfile(work / "inputs/input.txt", directory / "input.txt")
    cli(SCENE, "wcs_exp", ["up", str(directory)], "environment-up", cwd=work)
    model = canonical_compose(directory / "main.compose.yaml")
    shared = Path(model["services"]["left"]["volumes"][0]["source"])
    (work / "scene.json").write_text(
        json.dumps(
            {"baseline": before, "directory": str(directory), "shared": str(shared)}
        )
    )
    cli(
        SCENE, "wcs_exp", ["prefect", "server", "start", "-d", "--server-only"], "server-start", cwd=work
    )
    server_support.ready(settings)
    with client(settings) as connection:
        connection.create_work_pool(
            WorkPoolCreate(
                name="wcs-test",
                type="process",
                base_job_template=ProcessWorker.get_default_base_job_template(),
            )
        )
    worker_cwd = work / "worker-cwd"
    worker_cwd.mkdir()
    with prefect_context(settings) as config, (work / "worker.log").open("ab") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "prefect", "worker", "start", "--pool", "wcs-test"],
            cwd=worker_cwd,
            env=subprocess_environment(config),
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    (work / "worker.json").write_text(
        json.dumps(
            {"pid": process.pid, "created": psutil.Process(process.pid).create_time()}
        )
    )
    return directory, settings, shared


def wait_file(path):
    while not path.exists():
        time.sleep(0.05)


def wait_terminal(run_id, settings):
    while True:
        with client(settings) as connection:
            run = connection.read_flow_run(run_id)
            if run.state.is_final():
                return run
        time.sleep(0.1)


def wait_progress_history(run_id, phase, settings):
    """Wait on the actual Events store, independently of Artifact persistence."""
    identity = UUID(str(run_id))
    with client(settings) as connection:
        root = connection.read_flow_run(identity)
        event_filter = EventFilter(
            occurred=EventOccurredFilter(
                since=root.created, until=datetime.max.replace(tzinfo=timezone.utc)
            ),
            event=EventNameFilter(name=["wcs.command.progress"]),
            any_resource=EventAnyResourceFilter(
                id=["prefect.flow-run." + str(identity)]
            ),
        )
        while True:
            page = connection.read_events(filter=event_filter, limit=50)
            while True:
                for item in page.events:
                    event = item.payload.get("wcs_event") or {}
                    if (event.get("data") or {}).get("phase") == phase:
                        return event
                if not page.next_page:
                    break
                page = connection.read_events_page(page.next_page)
            current = connection.read_flow_run(identity)
            if current.state.is_final():
                raise AssertionError(
                    f"Run {identity} reached {current.state_name} before progress {phase!r} was queryable"
                )
            time.sleep(0.1)


def cleanup(work, *, remove=False):
    if not (work / "scene.json").exists():
        manifest = work / "managed-test.json"
        if manifest.exists():
            state = json.loads(manifest.read_text())
            assert state["scene"] == str(SCENE) and state["work"] == str(work)
            from wcs_resource_manager.ledger import ResourceError

            for destination in state["destinations"]:
                try:
                    operations.destroy(destination, load_settings(work))
                except ResourceError as exc:
                    if exc.code != "reservation_not_found":
                        raise
            manifest.unlink()
        if remove and work.exists():
            shutil.rmtree(work)
        return
    state = json.loads((work / "scene.json").read_text())
    settings = load_settings(work)
    shared = Path(state["shared"])
    assert shared.is_relative_to(work)
    for started in shared.glob("*.started"):
        started.with_suffix(".release").touch()
    worker_record = work / "worker.json"
    if worker_record.exists():
        record = json.loads(worker_record.read_text())
        try:
            process = psutil.Process(record["pid"])
            if (
                process.create_time() == record["created"]
                and process.status() != psutil.STATUS_ZOMBIE
            ):
                children = process.children(recursive=True)
                process.terminate()
                process.wait()
                psutil.wait_procs(children)
        except psutil.NoSuchProcess:
            pass
        worker_record.unlink()
    server_support.cleanup(work)
    manifest = work / 'managed-test.json'
    destinations = json.loads(manifest.read_text())['destinations'] if manifest.exists() else [state['directory']]
    for destination in destinations:
        operations.destroy(destination, settings)
    after = snapshot()
    delta = {
        kind: {
            "added": sorted(set(after[kind]) - set(before)),
            "removed": sorted(set(before) - set(after[kind])),
        }
        for kind, before in state["baseline"].items()
    }
    connection = docker.from_env()
    try:
        filters = {"label": f"{WORKSPACE_LABEL}={state['directory']}"}
        assert not connection.containers.list(all=True, filters=filters)
        assert not connection.networks.list(filters=filters)
        assert not connection.volumes.list(filters=filters)
    finally:
        connection.close()
    (work / "cleanup.json").write_text(
        json.dumps({"owned_resources_released": True, "host_inventory_delta": delta})
    )
    if any(change["added"] or change["removed"] for change in delta.values()):
        print(
            "[共享宿主变化] 本场景资源已释放；其他对象的变化仅记录，不处理："
            + json.dumps(delta),
            flush=True,
        )
    (work / "managed-test.json").unlink(missing_ok=True)
    (work / "scene.json").unlink()
    if remove:
        shutil.rmtree(work)
