"""Lifecycle of an explicitly named standalone PostgreSQL instance."""

from contextlib import closing, contextmanager
from pathlib import Path
from secrets import token_hex
from time import sleep

from docker.errors import NotFound
from wcs_cli import SettingsError, emit
from wcs_cli.docker import docker_connection

from . import terminal
from .database_config import PREFECT_URL

IMAGE = "postgres:17-bookworm"
OWNER = "io.webclonesuite.baseboard.postgres"
DATA = "/var/lib/postgresql/data"
INIT = "/docker-entrypoint-initdb.d"


@contextmanager
def service(name):
    connection = docker_connection()
    with closing(connection.client()) as engine:
        yield Postgres(engine, name, local=connection.endpoint.startswith("unix://"))


class Postgres:
    def __init__(self, engine, name, *, local):
        self.engine = engine
        self.name = name
        self.local = local
        self.volume = f"{name}-data"

    def container(self):
        try:
            container = self.engine.containers.get(self.name)
        except NotFound:
            return None
        if container.labels.get(OWNER) != self.name:
            raise SettingsError(f"Docker container {self.name} is not managed by wcs-baseboard")
        return container

    def _volume(self):
        try:
            volume = self.engine.volumes.get(self.volume)
        except NotFound:
            volume = self.engine.volumes.create(name=self.volume, labels={OWNER: self.name})
        if (volume.attrs.get("Labels") or {}).get(OWNER) != self.name:
            raise SettingsError(f"Docker volume {self.volume} is not managed for {self.name}")

    @staticmethod
    def binding(container):
        binding = container.attrs["HostConfig"]["PortBindings"]["5432/tcp"][0]
        return binding["HostIp"], int(binding["HostPort"])

    def snapshot(self, container):
        host, port = self.binding(container) if container else (None, None)
        return {
            "container": self.name,
            "volume": self.volume,
            "state": container.status if container else "missing",
            "image": container.attrs["Config"]["Image"] if container else None,
            "address": {"host": host, "port": port} if container else None,
        }

    def status(self):
        return self.snapshot(self.container())

    def start(self, *, port=None, bind=None, max_connections=None, init_dir=None, databases=()):
        if databases and not self.local:
            raise SettingsError("Local PostgreSQL URLs require a local Docker daemon")
        container = self.container()
        if container is None:
            container = self._create(bind or "127.0.0.1", port or 55432, max_connections, init_dir)
        else:
            current_bind, current_port = self.binding(container)
            if (bind is not None and bind != current_bind) or (port is not None and port != current_port):
                raise SettingsError(f"Docker container {self.name} uses a different PostgreSQL address")
            if max_connections is not None and self._command(max_connections) != container.attrs["Config"]["Cmd"]:
                raise SettingsError(f"Docker container {self.name} uses different PostgreSQL server settings")
            if init_dir is not None and not any(m.get("Source") == str(init_dir) and m["Destination"] == INIT
                                               for m in container.attrs["Mounts"]):
                raise SettingsError(f"Docker container {self.name} uses a different initialization directory")
        terminal.stage(f"Starting {self.name}")
        emit("progress", phase="postgres_start", container=self.name)
        if container.status != "running":
            container.start()
        terminal.stage(f"Waiting for {self.name} to accept TCP connections")
        while True:
            container.reload()
            if container.status != "running":
                raise SettingsError(f"Docker container {self.name} exited before PostgreSQL was ready")
            # The temporary initdb server only listens on a Unix socket.
            if container.exec_run(["pg_isready", "-q", "-h", "127.0.0.1"]).exit_code == 0:
                break
            sleep(0.2)
        result = self.snapshot(container)
        if databases:
            result["databases"] = self._initialize_databases(container, databases)
        return result

    def _initialize_databases(self, container, databases):
        script = Path(__file__).with_name("bootstrap.sql").read_text()
        psql = ["psql", "-X", "-w", "-q", "-v", "ON_ERROR_STOP=1", "-U", "postgres"]
        initialized = []
        for database in databases:
            terminal.stage(f"Initializing database {database.name}")
            emit("progress", phase="postgres_initialize", container=self.name, database=database.name)
            result = container.exec_run(
                ["sh", "-ec", 'printf "%s\\n" "$WCS_POSTGRES_SQL" | "$@"', "bootstrap", *psql],
                environment={
                    "PGDATABASE": "postgres",
                    "WCS_POSTGRES_SQL": script,
                    "WCS_DB_NAME": database.name,
                    "WCS_DB_USER": database.user,
                    "WCS_DB_PASSWORD": database.password,
                },
            )
            if result.exit_code != 0:
                # psql output can include a statement with a password.
                raise SettingsError(f"Could not initialize the database for {database.setting}; check its database and owner")
            if database.setting == PREFECT_URL:
                result = container.exec_run([*psql, "-c", "CREATE EXTENSION IF NOT EXISTS pg_trgm"],
                                            environment={"PGDATABASE": database.name})
                if result.exit_code != 0:
                    raise SettingsError(f"Could not enable pg_trgm for {database.setting}")
            initialized.append({"name": database.name, "user": database.user})
        return initialized

    def stop(self):
        container = self.container()
        if container is not None and container.status in {"running", "restarting", "paused"}:
            terminal.stage(f"Stopping {self.name}")
            emit("progress", phase="postgres_stop", container=self.name)
            container.stop()
            container.reload()
        return self.snapshot(container)

    @staticmethod
    def _command(max_connections):
        return ["postgres", "-c", f"max_connections={max_connections}"] if max_connections else None

    def _create(self, bind, port, max_connections, init_dir):
        volumes = {self.volume: {"bind": DATA, "mode": "rw"}}
        if init_dir is not None:
            if not self.local or not init_dir.is_dir():
                raise SettingsError("Initialization requires an existing directory on the local Docker host")
            volumes[str(init_dir)] = {"bind": INIT, "mode": "ro"}
        try:
            self.engine.images.get(IMAGE)
        except NotFound:
            terminal.stage(f"Pulling {IMAGE}")
            emit("progress", phase="postgres_pull", image=IMAGE)
            self.engine.images.pull(IMAGE)
        self._volume()
        return self.engine.containers.create(
            IMAGE,
            command=self._command(max_connections),
            name=self.name,
            labels={OWNER: self.name},
            ports={"5432/tcp": (bind, port)},
            volumes=volumes,
            environment={"POSTGRES_PASSWORD": token_hex(32)},
        )
