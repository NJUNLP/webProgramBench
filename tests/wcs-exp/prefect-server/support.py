from pathlib import Path
import shutil
import time

from wcs_cli import load_settings
from wcs_exp import prefect_server
from postgres_support import cleanup_postgres, init_directory, open_port, start_postgres


def configure(work, *, postgres=False):
    work.mkdir(parents=True, exist_ok=True)
    port = open_port()
    postgres_config = ""
    if postgres:
        db_port = open_port()
        postgres_config = (
            "PREFECT_SERVER_DATABASE_CONNECTION_URL="
            f"postgresql+asyncpg://prefect:fixture%40only@127.0.0.1:{db_port}/prefect\n"
            "PREFECT_SQLALCHEMY_POOL_SIZE=32\n"
            "PREFECT_SQLALCHEMY_MAX_OVERFLOW=32\n"
        )
        init = init_directory(work, """
CREATE ROLE prefect LOGIN PASSWORD 'fixture@only';
CREATE DATABASE prefect OWNER prefect;
\\connect prefect
CREATE EXTENSION pg_trgm;
""")
        start_postgres(work, db_port, init)
    (work / ".env").write_text(
        f"PREFECT_HOME={work / 'prefect'}\nPREFECT_SERVER_API_HOST=127.0.0.1\n"
        f"PREFECT_SERVER_API_PORT={port}\nPREFECT_API_URL=http://127.0.0.1:{port}/api\n"
        "PREFECT_SERVER_ANALYTICS_ENABLED=false\n" + postgres_config,
        encoding="utf-8",
    )
    return load_settings(work)


def ready(settings):
    while True:
        data, _ = prefect_server.status(settings)
        if data["api_healthy"]:
            return data
        if data["pid"] is not None and data["process_state"] != "running":
            raise RuntimeError(f"Server exited; inspect {data['log']}")
        time.sleep(0.1)


def cleanup(work, *, remove=False):
    work = Path(work)
    if not (work / ".env").is_file():
        return
    settings = load_settings(work)
    home = Path(settings.require("PREFECT_HOME")).resolve()
    assert home.is_relative_to(work.resolve()), "Not this scene's Prefect instance"
    data, code = prefect_server.stop(settings)
    assert code == 0
    while data["process_state"] == "running":
        time.sleep(0.1)
        # Preserve the known PID even after official stop removes its PID file.
        data["process_state"] = prefect_server._process_state(data["pid"])
    if (work / "postgres-init").is_dir():
        cleanup_postgres(work)
    if remove:
        shutil.rmtree(work)
