#!/usr/bin/env python3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import time
from urllib.parse import quote

from psycopg import connect

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import cli, describe
from managed_docker_support import setup, remember
from postgres_support import open_port, postgres_name
from wcs_cli import load_settings
from wcs_exp import prefect_server
from wcs_exp.prefect_config import client
from prefect.client.schemas.actions import VariableCreate


def exercise(work):
    describe(SCENE, "验证按 .env 初始化 PostgreSQL、资源账本迁移和并发分配，以及 Prefect 停服后账本继续工作。")
    source = setup(SCENE, work, settings_file="settings.env")
    port, api_port = open_port(), open_port()
    name = postgres_name(work)

    def command(module, args, label, expected=0):
        return cli(SCENE, module, args, label, expected, cwd=work)["data"]

    def postgres(action, label, *args):
        return command("wcs_baseboard", ["postgres", action, name, *args], f"pg-{label}")

    assert postgres("status", "missing")["state"] == "missing"
    assembled = work / "assembled"
    command("wcs_recipe.cli", ["assemble", str(source), "-dest", str(assembled)], "assemble")

    def reserve(key, label=None):
        return command("wcs_resource_manager", [
            "compose", "render", str(assembled), "-dest", str(work / key),
        ], label or key)

    for key in ("original", "first", "second", "fresh", "second-fresh"):
        remember(work, work / key)
    original = reserve("original")
    env = work / ".env"
    prior = env.read_text()
    password = quote("fixture@'only%", safe="")
    ledger_dsn = f"postgresql://ledger:{password}@127.0.0.1:{port}/"
    env.write_text(prior + f"WCS_RESOURCE_DATABASE_URL={ledger_dsn}ledger\n"
                   f"PREFECT_SERVER_DATABASE_CONNECTION_URL=postgresql+asyncpg://prefect:{password}@localhost:{port}/prefect\n"
                   f"PREFECT_HOME={work / 'prefect'}\nPREFECT_SERVER_API_PORT={api_port}\n"
                   f"PREFECT_API_URL=http://127.0.0.1:{api_port}/api\nPREFECT_SERVER_ANALYTICS_ENABLED=false\n")
    started = postgres("start", "first-start", "--max-connections", "120")
    assert started["state"] == "running" and started["address"] == {"host": "127.0.0.1", "port": port}
    assert {(db["name"], db["user"]) for db in started["databases"]} == {("prefect", "prefect"), ("ledger", "ledger")}
    migrated = command("wcs_resource_manager", ["ledger", "migrate-sqlite-to-postgres"], "migrate")
    assert migrated["table_counts"]["batches"] == 1
    assert reserve("original", "reuse-migrated")["reused"]
    saved_env = env.read_text()
    env.write_text(saved_env.replace(f"{ledger_dsn}ledger\n", f"{ledger_dsn}fresh_ledger\n")
                   .replace("WCS_RESOURCE_STATE_DIR=./state", "WCS_RESOURCE_STATE_DIR=./fresh-state"))
    postgres("start", "add-database")
    reserve("fresh")
    command("wcs_resource_manager", ["compose", "release", str(work / "fresh")], "release-fresh")
    env.write_text(saved_env)
    settings = load_settings(work)
    command("wcs_exp", ["prefect", "server", "start", "-d"], "prefect-start")
    for _ in range(300):
        if prefect_server.status(settings)[0]["api_healthy"]:
            break
        time.sleep(0.1)
    else:
        raise AssertionError("Prefect did not become healthy")
    with client(settings) as connection:
        connection.create_variable(VariableCreate(name="proof", value="independent"))
    data = command("wcs_exp", ["prefect", "server", "stop"], "prefect-stop")
    assert data["database"] == {"backend": "postgresql", "managed": False}
    assert postgres("status", "after-prefect-stop")["state"] == "running"

    with ThreadPoolExecutor(max_workers=2) as threads:
        reservations = [original, *threads.map(reserve, ("first", "second"))]
    for kind in ("host_port", "subnet"):
        assigned = [resource["key"] for entry in reservations for resource in entry["resources"]
                    if resource["kind"] == kind]
        assert len(assigned) == len(set(assigned)) == 3, (kind, assigned)
    command("wcs_exp", ["up", str(work / "first")], "start-experiment")
    command("wcs_exp", ["destroy", str(work / "first")], "destroy-experiment")
    for key in ("original", "second"):
        command("wcs_resource_manager", ["compose", "release", str(work / key)], f"release-{key}")
    assert postgres("stop", "stop")["state"] == "exited"
    rotated = quote("changed @'only", safe="")
    env.write_text(saved_env.replace(f"ledger:{password}@", f"ledger:{rotated}@"))
    assert postgres("start", "restart")["state"] == "running"
    with connect(f"postgresql://ledger:{rotated}@127.0.0.1:{port}/ledger") as database:
        assert database.execute("SELECT current_user, current_database()").fetchone() == ("ledger", "ledger")
    persisted = command("wcs_resource_manager", ["compose", "release", str(work / "original")],
                        "verify-persisted-release")
    assert persisted["already_released"]
    assert reserve("second-fresh")["reservation_state"] == "reserved"
    command("wcs_resource_manager", ["compose", "release", str(work / "second-fresh")], "release-second-fresh")
    print(f"[现场保留] PostgreSQL 容器 {name} 保留至本场景 reset.py 执行。")


if __name__ == "__main__":
    exercise(SCENE / "output" / "manual")
