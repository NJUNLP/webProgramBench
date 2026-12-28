"""Local server operations backed by the installed official Prefect CLI."""

from contextlib import contextmanager
import fcntl
import runpy
import subprocess
import sys
import time

import psutil
from prefect.cli import _server_utils as native
from prefect.client.orchestration import SyncPrefectClient as PrefectClient
from sqlalchemy.engine import make_url
from wcs_cli import SettingsError, emit

from . import prefect_worker
from .prefect_config import prefect_context, subprocess_environment


def _process_state(pid):
    if pid is None:
        return "missing"
    try:
        process = psutil.Process(pid)
        return "stopped" if process.status() == psutil.STATUS_ZOMBIE else "running"
    except psutil.NoSuchProcess:
        return "stopped"


def _location(config):
    host = config.server.api.host
    connect_host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    url = f"http://{native._format_host_for_url(connect_host)}:{config.server.api.port}"
    return url + (config.server.api.base_path or "/api"), url


def _server_pid(home):
    return native._read_pid_file(home / native.SERVER_PID_FILE_NAME)


def _snapshot(config, *, pid=None):
    home = config.home.resolve()
    if pid is None:
        pid = _server_pid(home)
    api_url, ui_url = _location(config)
    with PrefectClient(api_url, httpx_settings={"timeout": None}) as connection:
        health = connection.api_healthcheck()
    return {
        "prefect_home": str(home),
        "pid": pid,
        "process_state": _process_state(pid),
        "api_url": api_url,
        "ui_url": ui_url,
        "api_healthy": health is None,
        "log": str(home / "server.log"),
        "worker": prefect_worker.status(home),
        "database": {
            "backend": make_url(config.server.database.connection_url.get_secret_value()).get_backend_name(),
            "managed": False,
        },
    }


def status(settings):
    with prefect_context(settings) as config:
        return _snapshot(config), 0


@contextmanager
def _control(home):
    home.mkdir(parents=True, exist_ok=True)
    with (home / "wcs-prefect.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _emit_logs(reader):
    if chunk := reader.read():
        emit("log", stream="stderr", text=chunk.decode(errors="replace"), component="prefect-server")


def _launch_server(settings, config, path, reader):
    environment = subprocess_environment(config)
    environment.setdefault(
        "PREFECT_SERVER_CONCURRENCY_LEASE_STORAGE", "prefect.server.concurrency.lease_storage.filesystem"
    )
    with path.open("ab", buffering=0) as log:
        process = subprocess.Popen(
            [sys.executable, "-m", __name__, "_native", "start", "--background"],
            cwd=settings.cwd, env=environment, stdin=subprocess.DEVNULL,
            stdout=log, stderr=log, start_new_session=True,
        )
    try:
        while process.poll() is None:
            _emit_logs(reader)
            time.sleep(0.1)
    except KeyboardInterrupt:
        # The native launcher owns creation of server.pid. Let it record the
        # new server before the caller tries to stop it.
        process.wait()
        raise
    _emit_logs(reader)
    return process.returncode


def _wait_for_api(connection, pid, reader, path):
    deadline = time.monotonic() + prefect_worker.STARTUP_TIMEOUT
    while _process_state(pid) == "running" and time.monotonic() < deadline:
        _emit_logs(reader)
        if connection.api_healthcheck() is None:
            return
        time.sleep(0.25)
    raise SettingsError(f"Prefect API did not become healthy. See {path}")


def start(settings, *, detach=False, server_only=False):
    with prefect_context(settings) as config:
        home = config.home.resolve()
        pool = "" if server_only else (settings.values.get("WCS_PREFECT_WORK_POOL") or "").strip()
        path = home / "server.log"
        reused = True
        launcher_code = 0
        interrupted = False
        worker = None
        pid = None
        with _control(home):
            path.touch(exist_ok=True)
            with path.open("rb") as reader:
                reader.seek(0, 2)
                try:
                    pid = _server_pid(home)
                    reused = _process_state(pid) == "running"
                    if not reused:
                        prefect_worker.stop(home)
                        if pid is not None:
                            (home / native.SERVER_PID_FILE_NAME).unlink(missing_ok=True)
                        launcher_code = _launch_server(settings, config, path, reader)
                        pid = _server_pid(home) if launcher_code == 0 else None
                    if launcher_code == 0 and pool:
                        api_url, _ = _location(config)
                        environment = {**subprocess_environment(config), "PREFECT_API_URL": api_url}
                        with PrefectClient(api_url, httpx_settings={"timeout": 5}) as connection:
                            _wait_for_api(connection, pid, reader, path)
                            prefect_worker.start(home, settings.cwd, environment, connection, pool)
                    _emit_logs(reader)
                except KeyboardInterrupt:
                    interrupted = True
                    if not reused and _server_pid(home) is not None:
                        pid = _server_pid(home)
                        stopped, _ = _stop_locked(settings, config)
                        worker = stopped["worker"]
                except Exception:
                    if not reused and _server_pid(home) is not None:
                        _stop_locked(settings, config)
                    raise
        if not detach and not reused and not interrupted and launcher_code == 0 and pid is not None:
            interrupted, worker = _follow_server(settings, config, path, pid)
        data = _snapshot(config, pid=pid)
        if worker is not None:
            data["worker"] = worker
        data.update(detached=detach, launcher_exit_code=launcher_code, interrupted=interrupted)
        if interrupted:
            return data, 130
        if launcher_code != 0 or (detach and data["process_state"] != "running"):
            return data, 1
        return data, 0


def _follow_server(settings, config, path, pid):
    interrupted = False
    worker = None
    with path.open("rb") as reader:
        reader.seek(0, 2)
        try:
            while _process_state(pid) == "running":
                _emit_logs(reader)
                time.sleep(0.1)
        except KeyboardInterrupt:
            interrupted = True
        finally:
            with _control(config.home.resolve()):
                # A separate stop/start may already have replaced this instance.
                if _server_pid(config.home) == pid:
                    data, code = _stop_locked(settings, config)
                    if code:
                        raise SettingsError(f"Could not stop Prefect. See {path}")
                    worker = data["worker"]
            while _process_state(pid) == "running":
                _emit_logs(reader)
                time.sleep(0.1)
            _emit_logs(reader)
    return interrupted, worker


def _stop_locked(settings, config):
    pid = _server_pid(config.home)
    worker = prefect_worker.stop(config.home)
    result = subprocess.run(
        [sys.executable, "-m", "prefect", "server", "stop"],
        cwd=settings.cwd, env=subprocess_environment(config),
        stdin=subprocess.DEVNULL, capture_output=True,
    )
    for name in ("stdout", "stderr"):
        if chunk := getattr(result, name):
            emit("log", stream=name, text=chunk.decode(errors="replace"), component="prefect-server")
    data = _snapshot(config, pid=pid)
    data.update(worker=worker, stop_requested=pid is not None, launcher_exit_code=result.returncode)
    return data, 0 if result.returncode == 0 else 1


def stop(settings):
    with prefect_context(settings) as config, _control(config.home.resolve()):
        return _stop_locked(settings, config)


def _native_main():
    """Keep the native launcher, adapting only its background log descriptors."""
    if "--background" in sys.argv:
        import prefect.settings

        path = prefect.settings.PREFECT_HOME.value() / "server.log"
        original = subprocess.Popen

        class LogProcesses:
            def __getattr__(self, key):
                return getattr(subprocess, key)

            def Popen(self, *args, **kwargs):
                with path.open("ab", buffering=0) as log:
                    kwargs.update(stdout=log, stderr=log, start_new_session=True)
                    return original(*args, **kwargs)

        native.subprocess = LogProcesses()
    sys.argv = ["prefect", "server", *sys.argv[2:]]
    runpy.run_module("prefect", run_name="__main__")


if __name__ == "__main__":
    _native_main()
