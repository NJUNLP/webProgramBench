#!/usr/bin/env python3
import asyncio
import json
from pathlib import Path
import signal
import subprocess
import sys
import time

import psutil

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import cli, describe
from support import configure, ready
from wcs_cli import load_settings
from wcs_exp.prefect_config import client, prefect_context
from prefect.client.schemas.actions import VariableCreate
from sqlalchemy.engine import make_url
import asyncpg


async def check_postgres_connections(settings, expected):
    with prefect_context(settings) as config:
        database = config.server.database
        url = make_url(database.connection_url.get_secret_value())
        assert database.sqlalchemy.pool_size == database.sqlalchemy.max_overflow == 32
    connection = await asyncpg.connect(url.set(drivername="postgresql").render_as_string(hide_password=False))
    try:
        limit = int(await connection.fetchval("SHOW max_connections"))
        assert limit == expected
        print(f"[通过] PostgreSQL max_connections={limit}", flush=True)
    finally:
        await connection.close()


def exercise(work, *, postgres=False):
    configure(work, postgres=postgres)
    pool_name = "wcs-server-scene"
    with (work / ".env").open("a") as stream:
        stream.write(f"WCS_PREFECT_WORK_POOL={pool_name}\n")
    settings = load_settings(work)
    backend = "postgresql" if postgres else "sqlite"
    describe(
        SCENE,
        f"Prefect ({backend}) 验证自动创建进程池、Worker 接单、前后台启停和恢复。",
    )

    def command(args, label):
        prefix = "postgres-" if postgres else ""
        reply = cli(SCENE, "wcs_exp", ["prefect", "server", *args], prefix + label, cwd=work)
        assert reply["data"]["database"]["backend"] == backend
        return reply["data"]

    def wait_ready(stage):
        print(f"[等待就绪] {stage}：API 可能仍在初始化，等待健康检查通过。", flush=True)
        data = ready(settings)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            data = ready(settings)
            if data["worker"] and data["worker"]["process_state"] == "running":
                with client(settings) as connection:
                    if any(worker.name == data["worker"]["name"] and worker.status == "ONLINE"
                           for worker in connection.read_workers_for_work_pool(pool_name)):
                        break
            time.sleep(0.2)
        else:
            raise AssertionError("Managed worker did not come online")
        print(
            f"[就绪确认] {stage}：api_healthy={data['api_healthy']}，"
            f"pid={data['pid']}，API={data['api_url']}",
            flush=True,
        )

    started = command(["start", "-d"], "start")
    wait_ready("首次后台启动")
    running = command(["status"], "running")
    assert running["api_healthy"] is True
    assert not running["database"]["managed"]
    assert running["worker"]["pool"] == pool_name
    assert command(["start", "-d"], "repeat-start")["worker"]["pid"] == started["worker"]["pid"]
    with client(settings) as connection:
        assert connection.read_work_pool(pool_name).type == "process"
    probe = work / "probe.py"
    probe.write_text('from pathlib import Path\nfrom prefect import flow\n\n'
                     '@flow\ndef probe(directory: str):\n'
                     '    (Path(directory) / "worker-proof").write_text("executed")\n')
    cli(SCENE, "wcs_exp", ["workflow", "run", f"{probe}:probe", str(work)],
        f"{backend}-worker-proof", cwd=work)
    assert (work / "worker-proof").read_text() == "executed"
    process = psutil.Process(running["worker"]["pid"])
    process.terminate()
    process.wait(timeout=20)
    recovered = command(["start", "-d"], "recover-worker")
    assert recovered["pid"] == running["pid"]
    assert recovered["worker"]["pid"] != running["worker"]["pid"]
    if postgres:
        asyncio.run(check_postgres_connections(settings, 120))
    with client(settings) as connection:
        connection.create_variable(
            VariableCreate(name="wcs-server-proof", value="persisted")
        )
    print("[停止验证] 停服后的 api_healthy=False 表示 API 已不可用，符合预期。", flush=True)
    stopped = command(["stop"], "stop")
    assert stopped["worker"]["process_state"] == "stopped"
    if postgres:
        assert not stopped["api_healthy"]
        asyncio.run(check_postgres_connections(settings, 120))
    command(["stop"], "repeat-stop")
    command(["status"], "stopped")
    # A second intentional start verifies persistence, not a second output format.
    command(["start", "-d"], "restart")
    wait_ready("后台重启")
    if postgres:
        asyncio.run(check_postgres_connections(settings, 120))
    with client(settings) as connection:
        assert connection.read_variable_by_name("wcs-server-proof").value == "persisted"
    command(["stop"], "before-foreground")
    output = SCENE / "output"
    foreground = "postgres-foreground" if postgres else "foreground"
    with (output / f"{foreground}.stdout").open("w") as console:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "wcs_exp",
                "prefect",
                "server",
                "start",
                "-o",
                "human",
                "-o",
                f"json={output / (foreground + '.json')}",
                "-o",
                f"event={output / (foreground + '.events.jsonl')}",
            ],
            cwd=work,
            stdout=console,
            stderr=subprocess.STDOUT,
        )
        wait_ready("前台启动")
        process.send_signal(signal.SIGINT)
        assert process.wait() == 130
    print((output / f"{foreground}.stdout").read_text(), flush=True)
    stopped = json.loads((output / f"{foreground}.json").read_text())["data"]
    assert stopped["interrupted"]
    assert stopped["worker"]["process_state"] == "stopped"
    if postgres:
        asyncio.run(check_postgres_connections(settings, 120))
    command(["start", "-d"], "retained-server")
    wait_ready("保留现场的后台启动")
    print(f"[现场保留] 请使用 {SCENE / 'reset.py'} 停服并恢复场景。", flush=True)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--postgres", action="store_true")
    postgres = parser.parse_args().postgres
    exercise(SCENE / "output" / ("postgres" if postgres else "manual"), postgres=postgres)
