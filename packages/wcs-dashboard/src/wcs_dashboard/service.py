"""Detached Uvicorn lifecycle, scoped to the canonical workspace directory."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

import psutil


class ServiceError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code, self.data = code, data


def runtime_directory(cwd):
    return Path(cwd).resolve() / 'workspace/.dashboard'


@contextmanager
def _control(cwd):
    directory = runtime_directory(cwd)
    directory.mkdir(parents=True, exist_ok=True)
    # Serialize start/down, including readiness and shutdown. The independent
    # lifetime lock stays with the server after the launcher returns.
    with (directory / 'control.lock').open('a+b') as control:
        fcntl.flock(control, fcntl.LOCK_EX)
        yield directory


def _claim(lock):
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def start(cwd, *, host='127.0.0.1', port=2332):
    cwd = Path(cwd).resolve()
    # Close, rather than explicitly unlock, the launcher's lifetime descriptor:
    # the child inherits the same open file description and keeps the lock.
    with _control(cwd) as directory, (directory / 'server.lock').open('a+b') as lock:
        state = directory / 'server.json'
        if not _claim(lock):
            record = json.loads(state.read_text())
            raise ServiceError('dashboard_running',
                f"Dashboard already running for {cwd}: {record['url']} (PID {record['pid']})", record)
        state.unlink(missing_ok=True)
        read_fd, write_fd = os.pipe()
        process = None
        try:
            with (directory / 'server.log').open('ab', buffering=0) as log:
                process = subprocess.Popen(
                    [sys.executable, '-m', __name__, str(lock.fileno()), str(write_fd), host, str(port)],
                    cwd=cwd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                    start_new_session=True, pass_fds=(lock.fileno(), write_fd))
            os.close(write_fd)
            write_fd = None
            with os.fdopen(read_fd, 'r') as reader:
                read_fd = None
                message = reader.readline()
            reply = json.loads(message) if message else {}
            if not reply.get('data'):
                process.wait()
                raise ServiceError('dashboard_start_failed',
                    f"{reply.get('error', 'Dashboard exited before readiness')}. Log: {directory / 'server.log'}")
            return {**reply['data'], 'running': True}
        except BaseException:
            if process is not None and process.poll() is None:
                process.terminate()
                process.wait()
            raise
        finally:
            for fd in (read_fd, write_fd):
                if fd is not None:
                    os.close(fd)


def down(cwd):
    cwd = Path(cwd).resolve()
    with _control(cwd) as directory, (directory / 'server.lock').open('a+b') as lock:
        state = directory / 'server.json'
        if _claim(lock):
            state.unlink(missing_ok=True)
            return {'directory': str(cwd), 'running': False, 'stopped': False}
        record = json.loads(state.read_text())
        process = None
        try:
            process = psutil.Process(record['pid'])
            if process.create_time() != record['created']:
                raise ServiceError('dashboard_process_changed', 'Recorded Dashboard PID belongs to another process')
            process.send_signal(signal.SIGTERM)
        except psutil.NoSuchProcess:
            pass
        # Wait for the server's lifespan (including accepted operations) to end.
        # No deadline or forced termination is added to Uvicorn shutdown.
        fcntl.flock(lock, fcntl.LOCK_EX)
        if process is not None:
            process.wait()
        state.unlink(missing_ok=True)
        return {**record, 'running': False, 'stopped': True}


def _serve(lock_fd, ready_fd, host, port):
    """Internal child entry point; the public CLI always detaches."""
    import uvicorn
    from .app import create_app

    directory = runtime_directory(Path.cwd())
    state = directory / 'server.json'
    with os.fdopen(lock_fd, 'rb'), os.fdopen(ready_fd, 'w') as ready:
        def notify(message):
            ready.write(json.dumps(message) + '\n')
            ready.flush()
            ready.close()

        class Server(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets)
                if self.started:
                    address = self.servers[0].sockets[0].getsockname()
                    connect_host = {'0.0.0.0': '127.0.0.1', '::': '::1'}.get(host, host)
                    if ':' in connect_host:
                        connect_host = '[' + connect_host + ']'
                    record = {'pid': os.getpid(), 'created': psutil.Process().create_time(),
                        'directory': str(Path.cwd().resolve()), 'url': f'http://{connect_host}:{address[1]}',
                        'log': str(directory / 'server.log')}
                    state.write_text(json.dumps(record))
                    notify({'data': record})

        try:
            Server(uvicorn.Config(create_app(), host=host, port=port,
                log_level='warning', timeout_graceful_shutdown=None)).run()
        except BaseException as exc:
            # Readiness is a one-shot pipe; later failures belong to server.log.
            if not ready.closed:
                message = (f'Dashboard exited during startup (exit code {exc.code})'
                    if isinstance(exc, SystemExit) else str(exc) or type(exc).__name__)
                notify({'error': message})
            raise


if __name__ == '__main__':
    _serve(int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], int(sys.argv[4]))
