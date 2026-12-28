"""Focused service-omitted default-export workflow verification for Vikunja.

This module is the manual-workflow-repair integration hook.  It is deliberately
separate from ``support.py`` / ``test.py`` / ``reset.py`` so the parent can call
it after the scene experiment is up without changing any scene-owned file.

Contract exercised here:

* the real ``workflows/testsuite/export.py:run`` flow is submitted through
  ``wcs_exp workflow run`` with **no** ``service`` parameter and no mocked or
  ``.fn`` entrypoint;
* the flow discovers exactly one service declaring
  ``io.webclonesuite.export-inputs: "true"`` (``website/target``) and both the
  export execution and the ``/exports/`` retrieval run in that same backend
  container;
* the single JSON summary printed on the exporter's stdout carries the
  SHA-256 and size of every delivered file, and those values match the flat
  regular files copied into ``<experiment>/exports``.

The scene has no root Prefect server, so the check owns a transient local
Prefect server plus a process worker.  All Prefect state, worker logs and
evidence live under ``<scene>/output``; the OS selects an available loopback
port. Resource settings retain the workspace global ledger.  Helper processes are stopped
on normal, error and KeyboardInterrupt exits after a PID/create-time identity
check (SIGKILL cannot run cleanup; a later invocation stops the recorded
helpers first).

Optional failure injection: the exporter's atomic publication helper needs
``/var/lib/wcs-exports`` to be writable.  The check temporarily chmods that
scene-owned directory to ``0555``, runs the *default workflow* again, verifies
that the old uploaded package and the copied host package stayed byte
identical, and restores the original mode in ``finally``.  This changes no
shared file and no build artefact.

Usage::

    import workflow_check
    result = workflow_check.verify_default_export_workflow()

or::

    uv run python tests/wcs-docker/website-vikunja/workflow_check.py

The experiment must already be rendered and running (scene setup).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

import psutil

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
OUTPUT = SCENE / "output"
for _path in (SCENE, SCENE.parents[1]):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from dotenv import dotenv_values  # noqa: E402
from prefect.client.schemas.actions import WorkPoolCreate  # noqa: E402
from prefect.exceptions import ObjectNotFound  # noqa: E402
from prefect.workers.process import ProcessWorker  # noqa: E402
from wcs_cli import load_settings  # noqa: E402
from wcs_exp import prefect_server  # noqa: E402
from wcs_exp.prefect_config import (  # noqa: E402
    client,
    prefect_context,
    subprocess_environment,
)
from wcs_resource_manager.connection import docker_connection  # noqa: E402
from wcs_resource_manager.workspace import Workspace  # noqa: E402

import importlib.util as _importlib_util  # noqa: E402

_support_spec = _importlib_util.spec_from_file_location('vikunja_scene_support', SCENE / 'support.py')
_support = _importlib_util.module_from_spec(_support_spec)
sys.modules[_support_spec.name] = _support
_support_spec.loader.exec_module(_support)
SCENE_EXPERIMENT = _support.EXPERIMENT
EXPORT_FILES = _support.EXPORT_FILES
EXPORT_SELECTOR = _support.EXPORT_SELECTOR
SCENE_WORK = _support.WORK
from workspace_support import cli as run_cli  # noqa: E402

EXPORT_LABEL = "io.webclonesuite.export-inputs"
EXPORT_ENTRYPOINT = REPO / "workflows" / "testsuite" / "export.py"
WEBSITE = "vikunja"

RUN_DIR = OUTPUT / "manual-workflow-repair"
DEFAULT_RUNTIME = RUN_DIR / "runtime"
POOL_NAME = "wcs-vikunja-workflow-check"
SERVER_START_TIMEOUT = 90
WORKER_START_TIMEOUT = 90
STAGE_ROOT = "/var/lib/wcs-exports"
EXPORT_ROOT = "/exports"

LABEL_SERVER_START = "workflow-check-server-start"
LABEL_SERVER_STOP = "workflow-check-server-stop"
LABEL_SCENE_STATUS = "workflow-check-scene-status"
LABEL_EXPORT = "workflow-check-export"
LABEL_EXPORT_FAILURE = "workflow-check-export-failure"
LABEL_PACKAGE_HASHES = "workflow-check-package-hashes"
LABEL_FAILURE_HASHES = "workflow-check-failure-hashes"
LABEL_STAGE_MODE = "workflow-check-stage-mode"
LABEL_STAGE_BROKEN = "workflow-check-stage-broken"
LABEL_STAGE_RESTORE = "workflow-check-stage-restore"
LABEL_STAGE_RESTORE_CHECK = "workflow-check-stage-restore-check"

__all__ = [
    "DEFAULT_RUNTIME",
    "RUN_DIR",
    "verify_default_export_workflow",
]


# ---------------------------------------------------------------------------
# Small shared mechanics
# ---------------------------------------------------------------------------


_INHERITED_WORKFLOW_ENV = ("WCS_WORKFLOW_RUN_ID", "WCS_WORKFLOW_DIRECTORY")
_MISSING = object()


def _wcs(runtime: Path, label: str, arguments: list[str], expected: int = 0):
    """Run one WCS command through the scene helper (human + json + event).

    An outer WCS workflow may have exported these variables into this process;
    keeping them out of our direct exec commands prevents their evidence from
    being attributed to that unrelated run.
    """

    saved = {
        key: os.environ.pop(key, _MISSING) for key in _INHERITED_WORKFLOW_ENV
    }
    try:
        for attempt in range(12):
            error = None
            try:
                result = run_cli(SCENE, "wcs_exp", arguments, label, expected, cwd=runtime)
            except RuntimeError as exc:
                error = exc
                path = OUTPUT / f"{label}.json"
                if not path.exists():
                    raise
                result = json.loads(path.read_text())
            data = result.get("data") or {}
            inventory_race = any(
                item.get("code") == "incomplete_docker_observation"
                for item in result.get("errors", [])
            )
            if arguments[:2] == ["workflow", "run"]:
                # This exact flow only re-exports metadata and copies a bundle;
                # unlike business commands it is safe to repeat if collection
                # fails its inventory check after a successful export. Preserve
                # every attempted flow receipt; never retry a failed process.
                inventory_race = (
                    arguments[2] == f"{EXPORT_ENTRYPOINT}:run"
                    and "Cannot obtain a complete inventory from the pinned daemon"
                    in (data.get("state_message") or "")
                    and all(item.get("process_exit_code") == 0
                            for item in data.get("remote_executions", []))
                )
            retryable = inventory_race and not data.get("exec_id")
            if not retryable or attempt == 11:
                if error:
                    raise error
                return data
            archive = runtime / "inventory-races" / f"{label}-{time.time_ns()}"
            archive.mkdir(parents=True)
            for suffix in (".json", ".events.jsonl", ".stdout", ".stderr"):
                source = OUTPUT / f"{label}{suffix}"
                if source.exists():
                    shutil.move(str(source), str(archive / source.name))
            print(f"[重试] {label}: inventory failed; safe metadata-only retry; evidence={archive}", flush=True)
            time.sleep(min(5 + 2 * attempt, 20))
        raise AssertionError("unreachable")
    finally:
        for key, value in saved.items():
            if value is not _MISSING:
                os.environ[key] = value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _incomplete_observation(label: str) -> bool:
    """The shared daemon can race inventory listing with per-object inspect."""

    try:
        document = json.loads(
            (OUTPUT / f"{label}.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return False
    return "incomplete_docker_observation" in {
        error.get("code") for error in document.get("errors") or []
    }


def _status_with_retry(runtime: Path, label: str, experiment: Path) -> dict:
    for attempt in range(3):
        current = label if attempt == 0 else f"{label}-retry-{attempt}"
        try:
            return _wcs(runtime, current, ["status", str(experiment)])
        except RuntimeError:
            if attempt == 2 or not _incomplete_observation(current):
                raise
            time.sleep(2)
    raise AssertionError("unreachable")


def _free_port() -> int:
    from workspace_support import available_local_port
    return available_local_port()


def _pid_record(pid: int) -> dict:
    process = psutil.Process(pid)
    return {"pid": pid, "created": process.create_time()}


def _pid_state(record: dict) -> str:
    """Return ``running`` / ``stopped`` / ``foreign`` for a recorded PID."""

    try:
        process = psutil.Process(record["pid"])
    except psutil.NoSuchProcess:
        return "stopped"
    try:
        if process.create_time() != record["created"]:
            return "foreign"
        if process.status() == psutil.STATUS_ZOMBIE:
            return "stopped"
    except psutil.NoSuchProcess:
        return "stopped"
    return "running"


def _wait_pid_stopped(record: dict, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _pid_state(record) != "running":
            return
        time.sleep(0.1)
    raise RuntimeError(f"process {record['pid']} did not stop within {timeout}s")


def _owned_server_pid(pid: int, runtime: Path) -> bool:
    """True only when this PID is demonstrably the server of *runtime*."""

    try:
        process = psutil.Process(pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False
    try:
        home = process.environ().get("PREFECT_HOME")
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        home = None
    if home:
        try:
            return Path(home).resolve().is_relative_to(runtime.resolve())
        except (OSError, ValueError):
            return False
    # The PID came from this runtime's own PID file; fall back to the native
    # server command line when /proc environ is unavailable.
    try:
        command = " ".join(process.cmdline())
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False
    return "prefect" in command and "server" in command


def _server_pid_from_file(runtime: Path) -> int | None:
    path = runtime / "prefect" / "server.pid"
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Runtime configuration and owned Prefect infrastructure
# ---------------------------------------------------------------------------


def _prepare_runtime(runtime: Path, experiment: Path) -> object:
    """Validate inputs, stop stale owned helpers, and write this run's .env."""

    runtime = runtime.resolve()
    output_root = OUTPUT.resolve()
    if not runtime.is_relative_to(output_root):
        raise ValueError(f"runtime must stay under the scene output: {output_root}")
    runtime.mkdir(parents=True, exist_ok=True)
    # Stop helpers from an interrupted earlier invocation even if the scene was
    # reset in the meantime; they belong to this runtime directory.
    _stop_previous_helpers(runtime)

    if not experiment.is_dir():
        raise FileNotFoundError(f"experiment directory does not exist: {experiment}")
    if not (experiment / "experiment.yaml").is_file():
        raise FileNotFoundError(
            f"{experiment} is not a rendered experiment (experiment.yaml missing); "
            "run the scene setup first"
        )
    if not list(experiment.glob("*.compose.y*ml")):
        raise FileNotFoundError(
            f"{experiment} has no frozen Compose files; run the scene setup first"
        )
    if not (SCENE_WORK / ".env").is_file():
        raise FileNotFoundError(
            f"{SCENE_WORK / '.env'} is missing; run the scene setup first"
        )

    port = _free_port()
    values = dotenv_values(SCENE_WORK / ".env", interpolate=False)
    entries: dict[str, str] = {}
    for key, value in values.items():
        if not key or not key.startswith("WCS_RESOURCE_") or value is None:
            continue
        if key == "WCS_RESOURCE_STATE_DIR" and not os.path.isabs(value):
            value = str((SCENE_WORK / value).resolve())
        entries[key] = value
    entries.update(
        {
            "WCS_RESOURCE_STATE_DIR": entries.get(
                "WCS_RESOURCE_STATE_DIR",
                str((SCENE_WORK / "state").resolve()),
            ),
            "WCS_PREFECT_WORK_POOL": POOL_NAME,
            "PREFECT_HOME": str(runtime / "prefect"),
            "PREFECT_SERVER_API_HOST": "127.0.0.1",
            "PREFECT_SERVER_API_PORT": str(port),
            "PREFECT_API_URL": f"http://127.0.0.1:{port}/api",
            "PREFECT_SERVER_ANALYTICS_ENABLED": "false",
        }
    )
    (runtime / "worker-cwd").mkdir(exist_ok=True)
    text = "".join(f"{key}={value}\n" for key, value in entries.items())
    staged = runtime / ".env.writing"
    staged.write_text(text, encoding="utf-8")
    os.replace(staged, runtime / ".env")
    return load_settings(runtime)


def _stop_previous_helpers(runtime: Path) -> None:
    """Stop helpers left by an earlier invocation before rewriting .env."""

    worker_record = runtime / "worker.json"
    if worker_record.is_file():
        _terminate_worker(worker_record)
    if (runtime / ".env").is_file():
        _stop_server(runtime, load_settings(runtime))


def _wait_server_ready(settings, runtime: Path) -> dict:
    deadline = time.monotonic() + SERVER_START_TIMEOUT
    last = None
    while time.monotonic() < deadline:
        try:
            data, _ = prefect_server.status(settings)
        except Exception as exc:  # server is still binding / starting
            last = f"{type(exc).__name__}: {exc}"
        else:
            if data.get("process_state") == "running" and data.get("api_healthy"):
                return data
            if data.get("process_state") not in ("running", "missing"):
                raise RuntimeError(
                    f"Prefect server exited; inspect {runtime / 'prefect/server.log'}"
                )
        time.sleep(0.1)
    raise RuntimeError(
        f"Prefect API did not become healthy: {last}; "
        f"inspect {runtime / 'prefect/server.log'}"
    )


def _start_server(runtime: Path, settings) -> dict:
    _wcs(runtime, LABEL_SERVER_START, ["prefect", "server", "start", "-d", "--server-only"])
    ready = _wait_server_ready(settings, runtime)
    record = _pid_record(ready["pid"])
    record.update(
        api_url=ready["api_url"], port=settings.require("PREFECT_SERVER_API_PORT")
    )
    (runtime / "server.json").write_text(json.dumps(record, indent=2) + "\n")
    return record


def _wait_worker_online(settings, process: subprocess.Popen, runtime: Path) -> None:
    deadline = time.monotonic() + WORKER_START_TIMEOUT
    pool = settings.require("WCS_PREFECT_WORK_POOL")
    while time.monotonic() < deadline:
        code = process.poll()
        if code is not None:
            raise RuntimeError(
                f"Prefect worker exited with {code}; inspect {runtime / 'worker.log'}"
            )
        with client(settings) as connection:
            workers = connection.read_workers_for_work_pool(pool)
        if any(
            str(getattr(worker.status, "value", worker.status)).upper() == "ONLINE"
            for worker in workers
        ):
            return
        time.sleep(0.2)
    raise RuntimeError(
        f"Prefect worker did not register as ONLINE; inspect {runtime / 'worker.log'}"
    )


def _start_worker(runtime: Path, settings) -> dict:
    pool = settings.require("WCS_PREFECT_WORK_POOL")
    with client(settings) as connection:
        try:
            definition = connection.read_work_pool(pool)
        except ObjectNotFound:
            connection.create_work_pool(
                WorkPoolCreate(
                    name=pool,
                    type="process",
                    base_job_template=ProcessWorker.get_default_base_job_template(),
                )
            )
        else:
            if definition.type != "process":
                raise RuntimeError(f"work pool {pool} is not a process pool")
    temporary = runtime / "tmp"
    temporary.mkdir(exist_ok=True)
    with prefect_context(settings) as config, (runtime / "worker.log").open("ab") as log:
        # Never share /tmp/runner_storage with another user's Prefect runner.
        environment = dict(subprocess_environment(config), TMPDIR=str(temporary))
        process = subprocess.Popen(
            [sys.executable, "-m", "prefect", "worker", "start", "--pool", pool],
            cwd=runtime / "worker-cwd",
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    record = _pid_record(process.pid)
    record.update(pool=pool, log=str(runtime / "worker.log"))
    (runtime / "worker.json").write_text(json.dumps(record, indent=2) + "\n")
    _wait_worker_online(settings, process, runtime)
    return record


def _terminate_worker(record_path: Path) -> None:
    record = json.loads(record_path.read_text(encoding="utf-8"))
    state = _pid_state(record)
    if state == "foreign":
        raise RuntimeError(
            f"worker PID {record['pid']} is no longer the recorded process; "
            "refusing to terminate it"
        )
    if state == "running":
        try:
            process = psutil.Process(record["pid"])
            children = process.children(recursive=True)
            process.terminate()
            try:
                process.wait(timeout=15)
            except psutil.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
            for child in children:
                try:
                    child.terminate()
                except psutil.NoSuchProcess:
                    continue
            psutil.wait_procs(children, timeout=10)
        except psutil.NoSuchProcess:
            pass
    record_path.unlink(missing_ok=True)


def _stop_server(runtime: Path, settings) -> None:
    if settings is None:
        return
    record_path = runtime / "server.json"
    record = (
        json.loads(record_path.read_text(encoding="utf-8"))
        if record_path.is_file()
        else None
    )
    try:
        status, _ = prefect_server.status(settings)
    except Exception:
        status = {"pid": None, "process_state": "missing"}

    live = None
    if record is not None:
        state = _pid_state(record)
        if state == "running":
            live = record
        elif state == "foreign":
            raise RuntimeError(
                f"Prefect server PID {record['pid']} is no longer the recorded "
                "process; refusing to stop it"
            )
    if live is None:
        pid = status.get("pid") or _server_pid_from_file(runtime)
        if pid and status.get("process_state") == "running":
            if not _owned_server_pid(pid, runtime):
                raise RuntimeError(
                    f"refusing to stop Prefect PID {pid}: PREFECT_HOME is not "
                    f"{runtime}"
                )
            try:
                live = _pid_record(pid)
            except psutil.NoSuchProcess:
                live = None
    if live is not None:
        _wcs(runtime, LABEL_SERVER_STOP, ["prefect", "server", "stop"])
        _wait_pid_stopped(live)
        # The native stop may have removed its PID file before the process exits.
        if _pid_state(live) == "running":
            process = psutil.Process(live["pid"])
            process.terminate()
            try:
                process.wait(timeout=15)
            except psutil.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
    record_path.unlink(missing_ok=True)


def _cleanup(runtime: Path, settings) -> None:
    worker_record = runtime / "worker.json"
    if worker_record.is_file():
        _terminate_worker(worker_record)
    _stop_server(runtime, settings)


# ---------------------------------------------------------------------------
# Scene discovery and workflow execution
# ---------------------------------------------------------------------------


def _scene_state(runtime: Path, experiment: Path) -> dict:
    data = _status_with_retry(runtime, LABEL_SCENE_STATUS, experiment)
    if data.get("reservation_state") != "reserved":
        raise RuntimeError(
            f"{experiment} is not a reserved running experiment: "
            f"{data.get('reservation_state')}"
        )
    services = {
        f"{project['group']}/{service['service']}": service["state"]
        for project in data.get("projects", [])
        for service in project.get("services", [])
    }
    for selector in ("website/target", "website/database"):
        if services.get(selector) != "running":
            raise RuntimeError(f"{selector} is not running")
    return {"reservation_state": data["reservation_state"], "services": services}


def _label_discovery(experiment: Path, settings) -> dict:
    """Cross-check the exact model the default flow inspects for labels."""

    from wcs_resource_manager.ledger import ResourceError

    with Workspace(experiment, settings, readonly=True) as workspace:
        with workspace.operation(shared=True):
            models = workspace.capture()
            candidates = [
                f"{group}/{name}"
                for group, model in models.items()
                for name, definition in (model.get("services") or {}).items()
                if (definition.get("labels") or {}).get(EXPORT_LABEL) == "true"
            ]
            target = None
            if len(candidates) == 1:
                for attempt in range(3):
                    try:
                        target = workspace.locate(candidates[0], running=True)
                        break
                    except ResourceError as exc:
                        if (
                            getattr(exc, "code", None) != "incomplete_docker_observation"
                            or attempt == 2
                        ):
                            raise
                        time.sleep(2)
    if len(candidates) != 1:
        raise RuntimeError(
            f"expected exactly one service with {EXPORT_LABEL}=true, found "
            f"{candidates or 'none'}; edit docker/websites/vikunja/compose.yaml, "
            "then rebuild and re-render the experiment"
        )
    if candidates[0] != EXPORT_SELECTOR:
        raise RuntimeError(
            f"label discovery selected {candidates[0]}, scene declares "
            f"{EXPORT_SELECTOR}"
        )
    group = candidates[0].split("/", 1)[0]
    return {
        "label": EXPORT_LABEL,
        "candidates": candidates,
        "selector": candidates[0],
        "container_id": target["id"],
        "compose_project": models[group].get("name"),
    }


@contextmanager
def _live_observation(label: str):
    """Prove a progress event was flushed before the final JSON result."""

    result = OUTPUT / f"{label}.json"
    events = OUTPUT / f"{label}.events.jsonl"
    for path in (result, events):
        path.unlink(missing_ok=True)
    observation: dict = {}
    stopped = threading.Event()

    def watch():
        while not stopped.wait(0.02):
            if result.exists() or not events.exists():
                continue
            try:
                rows = [
                    json.loads(line)
                    for line in events.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
            except (OSError, ValueError):
                continue
            if any(row.get("type") == "wcs.command.progress" for row in rows):
                observation.update(
                    progress_visible_before_final_json=True,
                    event_count_at_observation=len(rows),
                    observed_at=time.time(),
                )
                return

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield observation
    finally:
        stopped.set()
        thread.join()


def _operation_events(label: str) -> dict[str, list[dict]]:
    """Extract exec / copy.out task results from the forwarded run events."""

    path = OUTPUT / f"{label}.events.jsonl"
    found: dict[str, list[dict]] = {"exec": [], "copy.out": []}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("type") != "wcs.command.finished":
            continue
        payload = row.get("data")
        result = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(result, dict):
            continue
        command = result.get("command")
        if command in found:
            found[command].append(result)
    return found


def _run_default_export(
    runtime: Path, experiment: Path, label: str
) -> tuple[dict, dict]:
    with _live_observation(label) as observation:
        data = _wcs(
            runtime,
            label,
            [
                "workflow",
                "run",
                f"{EXPORT_ENTRYPOINT}:run",
                str(experiment),
            ],
        )
    if not observation:
        raise AssertionError(
            "no progress event was visible before the workflow result JSON"
        )
    return data, observation


def _assert_flow_tree(data: dict, experiment: Path) -> dict:
    if data.get("state_type") != "COMPLETED":
        raise AssertionError(f"default export flow did not complete: {data}")
    expected_entrypoint = f"{EXPORT_ENTRYPOINT.resolve()}:run"
    if data.get("entrypoint") != expected_entrypoint:
        raise AssertionError(
            f"unexpected entrypoint {data.get('entrypoint')!r}; "
            f"expected {expected_entrypoint!r}"
        )
    if data.get("parameters") != {}:
        raise AssertionError(
            f"the default workflow must be submitted without service: {data.get('parameters')}"
        )
    child = next(
        (
            item
            for item in data.get("flows", [])
            if item.get("flow_name") == "testsuite-export-inputs"
        ),
        None,
    )
    if child is None:
        raise AssertionError("testsuite-export-inputs flow run was not recorded")
    if child.get("state_type") != "COMPLETED":
        raise AssertionError(f"export child flow failed: {child}")
    parameters = child.get("parameters") or {}
    if Path(parameters.get("directory", "")).resolve() != experiment.resolve():
        raise AssertionError(f"child flow targeted another directory: {parameters}")
    if "service" in parameters and parameters["service"] is not None:
        raise AssertionError(f"child flow received a service: {parameters}")
    tasks = {}
    for name in ("export-website-json", "collect-website-inputs"):
        matches = [item for item in data.get("tasks", [])
                   if item.get("flow_run_id") == child["run_id"]
                   and (item["name"] == name or item["name"].startswith(name + "-"))]
        if len(matches) != 1 or matches[0]["state_type"] != "COMPLETED":
            raise AssertionError(f"task {name} did not complete uniquely: {matches}")
        tasks[matches[0]["name"]] = matches[0]["state_type"]
    return {"child_parameters": parameters, "tasks": tasks}


def _container_facts(container_id: str) -> dict:
    with closing(docker_connection().client()) as connection:
        container = connection.containers.get(container_id)
        labels = container.labels or {}
        return {
            "id": container.id,
            "state": container.status,
            "labels": {
                EXPORT_LABEL: labels.get(EXPORT_LABEL),
                "com.docker.compose.service": labels.get(
                    "com.docker.compose.service"
                ),
                "com.docker.compose.project": labels.get(
                    "com.docker.compose.project"
                ),
            },
        }


def _container_hashes(
    runtime: Path, experiment: Path, selector: str, label: str
) -> dict[str, str]:
    data = _wcs(
        runtime,
        label,
        [
            "exec",
            str(experiment),
            selector,
            "--",
            "sh",
            "-c",
            "cd /exports && sha256sum *",
        ],
    )
    hashes = {}
    for line in Path(data["stdout"]).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, name = line.split(maxsplit=1)
        hashes[name.strip()] = digest
    return hashes


def _package_hashes(destination: Path) -> dict[str, str]:
    return {
        entry.name: _sha256(Path(entry.path))
        for entry in os.scandir(destination)
        if entry.is_file(follow_symlinks=False)
    }


def _published_destination(experiment: Path, copy_data: dict) -> Path:
    """The baseline copy event names the host exports directory directly.

    This validates successful collection only, not host-copy failure atomicity.
    """
    destination = Path(copy_data["destination"])
    host = experiment / "exports"
    if destination.resolve() != host.resolve():
        raise AssertionError(f"copy did not target host exports: {destination}")
    if not host.is_dir() or host.is_symlink():
        raise AssertionError(f"copy destination is not a real directory: {host}")
    return host


def _validate_package(destination: Path, exported: dict) -> dict:
    if not destination.exists() or destination.is_symlink():
        raise AssertionError(f"copied package is not a real directory: {destination}")
    if not destination.is_dir():
        raise AssertionError(f"copied package is not a directory: {destination}")

    expected = set(EXPORT_FILES)
    entries = {}
    for entry in os.scandir(destination):
        info = entry.stat(follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or entry.is_symlink():
            raise AssertionError(
                f"copied package contains a non-regular file: {entry.name}"
            )
        entries[entry.name] = entry
    if set(entries) != expected:
        raise AssertionError(
            f"copied package names differ: extra={sorted(set(entries) - expected)}, "
            f"missing={sorted(expected - set(entries))}"
        )

    summary_path = Path(exported["stdout"])
    text = summary_path.read_text(encoding="utf-8")
    try:
        summary = json.loads(text)
    except ValueError as exc:
        raise AssertionError(
            f"export stdout is not one JSON document: {text[:500]!r}"
        ) from exc
    if summary.get("website") != WEBSITE:
        raise AssertionError(f"summary website mismatch: {summary.get('website')!r}")
    if summary.get("export_root") != EXPORT_ROOT:
        raise AssertionError(f"summary export_root mismatch: {summary.get('export_root')!r}")
    if set(summary.get("files") or {}) != expected:
        raise AssertionError(
            "summary files differ: "
            f"extra={sorted(set(summary.get('files') or {}) - expected)}, "
            f"missing={sorted(expected - set(summary.get('files') or {}))}"
        )

    hashes = {}
    sizes = {}
    for name in sorted(expected):
        path = Path(entries[name].path)
        digest = _sha256(path)
        size = path.stat().st_size
        stated = summary["files"][name]
        if digest != stated.get("sha256"):
            raise AssertionError(
                f"{name}: copied sha256 {digest} != summary {stated.get('sha256')}"
            )
        if size != stated.get("bytes"):
            raise AssertionError(
                f"{name}: copied bytes {size} != summary {stated.get('bytes')}"
            )
        hashes[name] = digest
        sizes[name] = size
    return {"summary": summary, "hashes": hashes, "sizes": sizes}


# ---------------------------------------------------------------------------
# Failure injection (runtime-only, restored in finally)
# ---------------------------------------------------------------------------


def _container_script(
    runtime: Path,
    experiment: Path,
    selector: str,
    label: str,
    script: str,
    expected: int = 0,
) -> str:
    data = _wcs(
        runtime,
        label,
        ["exec", str(experiment), selector, "--", "sh", "-c", script],
        expected,
    )
    return Path(data["stdout"]).read_text(encoding="utf-8").strip()


def _verify_failure_protection(
    runtime: Path,
    experiment: Path,
    selector: str,
    package_hashes: dict[str, str],
) -> dict:
    """Fail the container exporter before copy starts; not a host-copy fault test."""

    original_mode = _container_script(
        runtime,
        experiment,
        selector,
        LABEL_STAGE_MODE,
        f"stat -c %a {STAGE_ROOT}",
    )
    injected = False
    try:
        _container_script(
            runtime,
            experiment,
            selector,
            LABEL_STAGE_BROKEN,
            f"chmod 0555 {STAGE_ROOT}",
        )
        injected = True
        failed = _wcs(
            runtime,
            LABEL_EXPORT_FAILURE,
            [
                "workflow",
                "run",
                f"{EXPORT_ENTRYPOINT}:run",
                str(experiment),
            ],
            expected=1,
        )
        if failed.get("state_type") not in ("FAILED", "CRASHED"):
            raise AssertionError(f"default workflow did not fail: {failed}")
        events = _operation_events(LABEL_EXPORT_FAILURE)
        if not events["exec"]:
            raise AssertionError("failed workflow did not reach the export execution")
        execution = events["exec"][-1]
        if execution.get("status") != "error":
            raise AssertionError(f"failed export status was not error: {execution}")
        exit_code = (execution.get("data") or {}).get("process_exit_code")
        if exit_code in (None, 0):
            raise AssertionError(f"export process was not marked failed: {execution}")
        if events["copy.out"]:
            raise AssertionError("collect task ran after a failed export")
        remote = [
            item
            for item in failed.get("remote_executions") or []
            if item.get("service") == selector
        ]
        if not remote or all(item.get("process_exit_code") in (None, 0) for item in remote):
            raise AssertionError(
                "workflow evidence does not record a failed export execution"
            )

        copied_entries = {
            entry.name for entry in os.scandir(experiment / "exports")
        }
        if copied_entries != set(EXPORT_FILES):
            raise AssertionError(
                "failed workflow changed the copied host package entries: "
                f"{sorted(copied_entries)}"
            )
        after_host = _package_hashes(experiment / "exports")
        if after_host != package_hashes:
            raise AssertionError("failed workflow changed the copied host package")
        after_container = _container_hashes(
            runtime, experiment, selector, LABEL_FAILURE_HASHES
        )
        if after_container != package_hashes:
            raise AssertionError("failed workflow changed /exports in the container")
        return {
            "injected": True,
            "method": f"chmod 0555 {STAGE_ROOT}",
            "workflow_state": failed.get("state_type"),
            "process_exit_code": exit_code,
            "old_host_package_unchanged": True,
            "scope": "container export failed before copy; no host transfer attempted",
            "old_container_package_unchanged": True,
        }
    finally:
        if injected:
            _container_script(
                runtime,
                experiment,
                selector,
                LABEL_STAGE_RESTORE,
                f"chmod {original_mode} {STAGE_ROOT}",
            )
            restored = _container_script(
                runtime,
                experiment,
                selector,
                LABEL_STAGE_RESTORE_CHECK,
                f"stat -c %a {STAGE_ROOT}",
            )
            if restored != original_mode:
                raise RuntimeError(
                    f"{STAGE_ROOT} mode is {restored}, expected {original_mode}"
                )


# ---------------------------------------------------------------------------
# Public entrypoint
# ---------------------------------------------------------------------------


def verify_default_export_workflow(
    experiment: str | Path | None = None,
    *,
    runtime: str | Path | None = None,
    failure_injection: bool = True,
) -> dict:
    """Run and verify the default (service-omitted) export workflow.

    ``experiment`` defaults to the scene's rendered ``output/run/experiment``.
    ``runtime`` defaults to ``output/manual-workflow-repair/runtime`` and must
    stay under the scene output.  Returns the evidence document and writes the
    same document to ``<runtime>/workflow-check.json``.
    """

    experiment = Path(experiment or SCENE_EXPERIMENT).resolve()
    runtime = Path(runtime or DEFAULT_RUNTIME).resolve()
    settings = None
    evidence: dict = {
        "passed": False,
        "experiment": str(experiment),
        "runtime": str(runtime),
        "export_label": EXPORT_LABEL,
        "failure_injection_requested": bool(failure_injection),
    }
    try:
        settings = _prepare_runtime(runtime, experiment)
        evidence["scene"] = _scene_state(runtime, experiment)
        discovery = _label_discovery(experiment, settings)
        evidence["discovery"] = discovery
        selector = discovery["selector"]
        evidence["prefect"] = _start_server(runtime, settings)
        evidence["worker"] = _start_worker(runtime, settings)

        destination = experiment / "exports"
        previous = None
        if destination.exists():
            backup_root = runtime / "previous-exports"
            backup_root.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
            previous = backup_root / stamp
            # Diagnostic backup only: baseline host copy is nontransactional.
            # An interrupted copy can leave a partial/mixed bundle in place.
            shutil.copytree(destination, previous)
        evidence["previous_exports"] = str(previous) if previous else None

        try:
            data, observation = _run_default_export(runtime, experiment, LABEL_EXPORT)
            evidence["live_event"] = observation
            evidence["flow"] = _assert_flow_tree(data, experiment)

            events = _operation_events(LABEL_EXPORT)
            if len(events["exec"]) != 1 or len(events["copy.out"]) != 1:
                raise AssertionError(
                    "expected one exec and one copy.out result event, got "
                    f"{len(events['exec'])} and {len(events['copy.out'])}"
                )
            execution = events["exec"][0]
            copied = events["copy.out"][0]
            if execution.get("status") != "ok":
                raise AssertionError(f"export execution failed: {execution}")
            execution_data = execution["data"]
            copy_data = copied["data"]
            if execution_data.get("service") != selector:
                raise AssertionError(
                    f"exec used {execution_data.get('service')}, discovery chose {selector}"
                )
            if copy_data.get("service") != selector:
                raise AssertionError(
                    f"copy used {copy_data.get('service')}, discovery chose {selector}"
                )
            container_id = execution_data.get("container_id")
            if copy_data.get("container_id") != container_id:
                raise AssertionError(
                    "exec and copy ran against different containers: "
                    f"{container_id} vs {copy_data.get('container_id')}"
                )
            if container_id != discovery["container_id"]:
                raise AssertionError(
                    "discovered service does not resolve to the execution container"
                )
            if copy_data.get("source") != f"{container_id}:{EXPORT_ROOT}/.":
                raise AssertionError(
                    f"unexpected copy source: {copy_data.get('source')!r}"
                )
            destination = _published_destination(experiment, copy_data)
            if execution_data.get("execution_status") != "completed":
                raise AssertionError(f"export execution incomplete: {execution_data}")
            if execution_data.get("process_exit_code") != 0:
                raise AssertionError(f"export exited nonzero: {execution_data}")

            facts = _container_facts(container_id)
            if facts["state"] != "running":
                raise AssertionError(f"export backend is {facts['state']!r}")
            if facts["labels"].get(EXPORT_LABEL) != "true":
                raise AssertionError(
                    f"execution container lacks {EXPORT_LABEL}=true: {facts}"
                )
            if facts["labels"].get("com.docker.compose.service") != selector.split(
                "/", 1
            )[1]:
                raise AssertionError(f"execution container service mismatch: {facts}")
            if (
                discovery["compose_project"]
                and facts["labels"].get("com.docker.compose.project")
                != discovery["compose_project"]
            ):
                raise AssertionError(f"execution container project mismatch: {facts}")
            remote = [
                item
                for item in data.get("remote_executions") or []
                if item.get("service") == selector
            ]
            if len(remote) != 1 or remote[0].get("container_id") != container_id:
                raise AssertionError(
                    f"workflow execution evidence mismatch: {remote}"
                )

            package = _validate_package(destination, execution_data)
            container_hashes = _container_hashes(
                runtime, experiment, selector, LABEL_PACKAGE_HASHES
            )
            if container_hashes != package["hashes"]:
                raise AssertionError(
                    "container /exports hashes differ from the copied package"
                )
            evidence.update(
                execution={
                    key: execution_data.get(key)
                    for key in (
                        "service",
                        "container_id",
                        "exec_id",
                        "execution_status",
                        "process_exit_code",
                        "stdout",
                    )
                },
                copy={
                    **{key: copy_data.get(key)
                       for key in ("service", "container_id", "source")},
                    "destination": str(destination),
                    "copy_destination": copy_data["destination"],
                },
                backend=facts,
                package={
                    "names": sorted(package["hashes"]),
                    "flat_regular_files": True,
                    "sizes": package["sizes"],
                    "hashes": package["hashes"],
                    "summary_matches_copied_files": True,
                    "container_matches_copied_files": True,
                    "publication": package["summary"].get("publication"),
                },
                flow_run_id=data.get("run_id"),
                flow_ui_url=data.get("ui_url"),
            )

            if failure_injection:
                evidence["failure_injection"] = _verify_failure_protection(
                    runtime, experiment, selector, package["hashes"]
                )
            else:
                evidence["failure_injection"] = {"injected": False, "skipped": True}
        except BaseException:
            if previous is not None and not destination.exists():
                shutil.copytree(previous, destination)
            raise

        evidence["passed"] = True
        (runtime / "workflow-check.json").write_text(
            json.dumps(evidence, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(
            "[通过] 默认导出 workflow（未传 service）：标签发现 "
            f"{selector}；执行与取回容器 {container_id}；"
            f"{len(evidence['package']['names'])} 个扁平普通文件与 stdout 汇总哈希一致。",
            flush=True,
        )
        if evidence["failure_injection"].get("injected"):
            print(
                "[通过] 发布前失败注入：默认 workflow 失败，旧容器包与宿主机副本哈希不变，"
                "目录权限已恢复。",
                flush=True,
            )
        print(f"[证据] {runtime / 'workflow-check.json'}", flush=True)
        return evidence
    except BaseException as exc:
        evidence["passed"] = False
        evidence["error"] = f"{type(exc).__name__}: {exc}"
        try:
            (runtime / "workflow-check.failure.json").write_text(
                json.dumps(evidence, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass
        raise
    finally:
        if settings is not None:
            _cleanup(runtime, settings)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "experiment",
        nargs="?",
        help="rendered experiment directory (default: scene output/run/experiment)",
    )
    parser.add_argument(
        "--runtime",
        help=f"scene-owned runtime directory (default: {DEFAULT_RUNTIME})",
    )
    parser.add_argument(
        "--no-failure-injection",
        action="store_true",
        help="skip the controlled pre-publication failure run",
    )
    args = parser.parse_args(argv)
    result = verify_default_export_workflow(
        args.experiment,
        runtime=args.runtime,
        failure_injection=not args.no_failure_injection,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
