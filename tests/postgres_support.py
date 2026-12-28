"""Disposable, explicitly named PostgreSQL service for live tests."""

from hashlib import sha256
from pathlib import Path
import socket
import subprocess
import sys

from docker.errors import NotFound
from wcs_baseboard.postgres import OWNER, service


def postgres_name(work):
    suffix = sha256(str(work.resolve()).encode()).hexdigest()[:16]
    return f"wcs-test-postgres-{suffix}"


def open_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def init_directory(work, sql):
    init = work / "postgres-init"
    init.mkdir(exist_ok=True)
    (init / "00-fixture.sql").write_text(sql)
    return init


def start_postgres(work, port, init, *, max_connections=120):
    subprocess.run(
        [sys.executable, "-m", "wcs_baseboard", "postgres", "start", postgres_name(work),
         "--port", str(port), "--max-connections", str(max_connections), "--init-dir", str(init)],
        cwd=work, check=True,
    )


def cleanup_postgres(work):
    with service(postgres_name(Path(work))) as postgres:
        postgres.stop()
        if container := postgres.container():
            container.remove()
        try:
            volume = postgres.engine.volumes.get(postgres.volume)
        except NotFound:
            return
        assert volume.attrs["Labels"][OWNER] == postgres.name
        volume.remove()
