"""Manage the local process worker started with a WCS Prefect server."""

import json
import subprocess
import sys
import time
from uuid import uuid4

import psutil
from prefect.client.schemas.actions import WorkPoolCreate
from prefect.client.schemas.filters import WorkerFilter
from prefect.exceptions import ObjectAlreadyExists, ObjectNotFound
from prefect.workers.process import ProcessWorker
from wcs_cli import SettingsError, emit

STARTUP_TIMEOUT = 90
STATE_FILE = "wcs-worker.json"


def _record(home):
    try:
        return json.loads((home / STATE_FILE).read_text())
    except FileNotFoundError:
        return None


def _process(record):
    if record is None:
        return None
    try:
        process = psutil.Process(record["pid"])
        if process.create_time() == record["created"] and process.status() != psutil.STATUS_ZOMBIE:
            return process
    except psutil.NoSuchProcess:
        pass
    return None


def status(home, record=None):
    if record is None:
        record = _record(home)
    if record is None:
        return None
    return {
        "name": record["name"],
        "pool": record["pool"],
        "pid": record["pid"],
        "process_state": "running" if _process(record) else "stopped",
        "log": str(home / "worker.log"),
    }


def _ensure_pool(connection, name):
    try:
        pool = connection.read_work_pool(name)
    except ObjectNotFound:
        try:
            pool = connection.create_work_pool(WorkPoolCreate(
                name=name, type="process",
                base_job_template=ProcessWorker.get_default_base_job_template(),
            ))
        except ObjectAlreadyExists:
            pool = connection.read_work_pool(name)
    if pool.type != "process":
        raise SettingsError(f"Prefect work pool {name!r} must be of type process")


def _wait_online(connection, pool, name, running, path):
    deadline = time.monotonic() + STARTUP_TIMEOUT
    online = WorkerFilter(status={"any_": ["ONLINE"]})
    while running() and time.monotonic() < deadline:
        if any(item.name == name for item in connection.read_workers_for_work_pool(pool, worker_filter=online)):
            return
        time.sleep(0.25)
    raise SettingsError(f"Prefect worker did not come online. See {path}")


def start(home, cwd, environment, connection, pool):
    record = _record(home)
    existing = _process(record)
    if existing is not None and record["pool"] != pool:
        raise SettingsError("Stop Prefect before changing the managed worker's work pool")
    _ensure_pool(connection, pool)
    path = home / "worker.log"
    if existing is not None:
        _wait_online(connection, pool, record["name"], lambda: _process(record) is not None, path)
        return
    name = f"wcs-{uuid4().hex[:12]}"
    temporary_directory = home / "worker-tmp"
    temporary_directory.mkdir(exist_ok=True)
    environment = {**environment, "TMPDIR": str(temporary_directory)}
    command = [sys.executable, "-m", "prefect", "worker", "start", "--pool", pool,
               "--type", "process", "--name", name]
    emit("progress", phase="prefect_worker_start", pool=pool, log=str(path))
    with path.open("ab", buffering=0) as log:
        process = subprocess.Popen(command, cwd=cwd, env=environment, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=log, start_new_session=True)
    try:
        record = {"name": name, "pool": pool, "pid": process.pid, "created": psutil.Process(process.pid).create_time()}
        state = home / STATE_FILE
        temporary = state.with_suffix(".tmp")
        temporary.write_text(json.dumps(record))
        temporary.replace(state)
        _wait_online(connection, pool, name, lambda: process.poll() is None, path)
    except BaseException:
        if process.poll() is None:
            process.terminate()
            process.wait()
        # Keep the process record for startup rollback and status reporting.
        raise


def stop(home):
    record = _record(home)
    if process := _process(record):
        emit("progress", phase="prefect_worker_stop", pool=record["pool"], pid=process.pid)
        try:
            process.terminate()
            process.wait()
        except psutil.NoSuchProcess:
            pass
    (home / STATE_FILE).unlink(missing_ok=True)
    return status(home, record)
