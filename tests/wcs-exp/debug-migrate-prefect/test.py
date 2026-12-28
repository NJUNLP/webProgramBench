#!/usr/bin/env python3
import asyncio
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from uuid import UUID, uuid4

import asyncpg
from sqlalchemy.engine import make_url

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
sys.path.insert(0, str(SCENE.parent / "prefect-server"))
from workspace_support import cli, describe
from support import configure, ready
from wcs_cli import load_settings
from wcs_exp.prefect_config import client, prefect_context, subprocess_environment


COMMAND = ["debug", "migrate-sqlite-to-postgres"]


def seed_sqlite(work):
    configure(work)
    source = work / "prefect" / "prefect.db"
    with (work / ".env").open("a") as env:
        env.write(f"PREFECT_SERVER_DATABASE_CONNECTION_URL=sqlite+aiosqlite:///{source}\n")
    with prefect_context(load_settings(work)) as config:
        subprocess.run(
            [sys.executable, "-m", "prefect", "server", "database", "upgrade", "-y"],
            cwd=work, env=subprocess_environment(config), check=True,
        )
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(" ")
    pool, queue, event = (str(uuid4()) for _ in range(3))
    flow, run, state = (str(uuid4()) for _ in range(3))
    payload = json.dumps({"actual": "A\0B", "literal": r"A\u0000B", "empty": ""})
    with closing(sqlite3.connect(source)) as sqlite, sqlite:
        sqlite.execute("INSERT INTO flow(id, name) VALUES (?, 'migration-flow')", (flow,))
        sqlite.execute(
            """INSERT INTO flow_run(id, flow_id, name, state_type, state_name, total_run_time)
               VALUES (?, ?, 'migration-run', 'COMPLETED', 'Completed', '1970-01-01 00:00:01.250000')""",
            (run, flow),
        )
        sqlite.execute(
            """INSERT INTO flow_run_state(id, flow_run_id, type, name)
               VALUES (?, ?, 'COMPLETED', 'Completed')""",
            (state, run),
        )
        sqlite.execute("UPDATE flow_run SET state_id=? WHERE id=?", (state, run))
        sqlite.execute("INSERT INTO variable(name, value) VALUES ('migration-proof', '\"kept\"')")
        sqlite.execute("INSERT INTO work_pool(id, name, type) VALUES (?, 'migration-pool', 'process')", (pool,))
        sqlite.execute("INSERT INTO work_queue(id, name, work_pool_id) VALUES (?, 'default', ?)", (queue, pool))
        sqlite.execute("UPDATE work_pool SET default_queue_id=? WHERE id=?", (queue, pool))
        sqlite.execute(
            """INSERT INTO events(id, occurred, event, resource_id, resource, payload, received, recorded)
               VALUES (?, ?, 'wcs.test', 'wcs.test', ?, ?, ?, ?)""",
            (event, now, '{"prefect.resource.id":"wcs.test"}', payload, now, now),
        )
        sqlite.execute(
            "INSERT INTO log(name, level, message, timestamp) VALUES ('test', 20, ?, ?)",
            ("A\0B\n", now),
        )
    return source, event, pool, queue, run, payload


async def verify_postgres(settings, event, pool, queue, *, empty=False):
    with prefect_context(settings) as config:
        url = make_url(config.server.database.connection_url.get_secret_value())
    connection = await asyncpg.connect(url.set(drivername="postgresql").render_as_string(hide_password=False))
    try:
        if empty:
            assert not await connection.fetchval("SELECT EXISTS (SELECT 1 FROM flow)")
            assert not await connection.fetchval("SELECT EXISTS (SELECT 1 FROM variable)")
            assert not await connection.fetchval("SELECT EXISTS (SELECT 1 FROM work_pool)")
            assert not await connection.fetchval("SELECT EXISTS (SELECT 1 FROM log)")
            return
        assert json.loads(await connection.fetchval("SELECT payload FROM events WHERE id=$1", event)) == {
            "actual": r"A\u0000B", "literal": r"A\u0000B", "empty": "",
        }
        assert await connection.fetchval("SELECT message FROM log WHERE name='test'") == r"A\u0000B" + "\n"
        assert str(await connection.fetchval("SELECT default_queue_id FROM work_pool WHERE id=$1", pool)) == queue
    finally:
        await connection.close()


def exercise(work):
    describe(SCENE, "在独立 PostgreSQL 中验证事务回滚、历史行与外键、NUL 转义、源库保留以及拒绝覆盖。")
    source, event, pool, queue, run, payload = seed_sqlite(work)
    settings = configure(work, postgres=True)
    with closing(sqlite3.connect(source)) as sqlite, sqlite:
        sqlite.execute("UPDATE events SET payload='invalid JSON' WHERE id=?", (event,))
    failed = cli(SCENE, "wcs_exp", COMMAND, "invalid-source", expected=1, cwd=work)
    assert "COPY failed for events" in failed["errors"][0]["message"]
    assert not list(source.parent.glob("sqlite-migration-nul-*.jsonl"))
    asyncio.run(verify_postgres(settings, event, pool, queue, empty=True))

    with closing(sqlite3.connect(source)) as sqlite:
        sqlite.execute("PRAGMA journal_mode=WAL")
        with sqlite:
            sqlite.execute("UPDATE events SET payload=? WHERE id=?", (payload, event))
        # Keep the corrected row in the WAL until the migration has read it.
        wal = source.with_name(source.name + "-wal")
        paths = [source, wal, work / ".env"]
        before = [sha256(path.read_bytes()).hexdigest() for path in paths]
        reply = cli(SCENE, "wcs_exp", COMMAND, "migration", cwd=work)["data"]
        assert [sha256(path.read_bytes()).hexdigest() for path in paths] == before
    assert reply["rows"] == 8
    assert reply["escaped_fields"] == 2
    assert reply["table_counts"]["events"] == reply["table_counts"]["log"] == 1
    originals = [json.loads(line) for line in Path(reply["nul_archive"]).read_text().splitlines()]
    assert {(item["table"], item["original"]) for item in originals} == {
        ("events", payload), ("log", "A\0B\n"),
    }
    asyncio.run(verify_postgres(settings, event, pool, queue))
    repeat = cli(SCENE, "wcs_exp", COMMAND, "target-has-data", expected=1, cwd=work)
    assert "target already contains data" in repeat["errors"][0]["message"]
    cli(SCENE, "wcs_exp", ["prefect", "server", "start", "-d"], "postgres-server", cwd=work)
    ready(settings)
    with client(settings) as prefect:
        assert prefect.read_variable_by_name("migration-proof").value == "kept"
        restored = prefect.read_flow_run(UUID(run))
        assert restored.state.is_completed()
        assert restored.total_run_time.total_seconds() == 1.25
    print(f"[现场保留] 请使用 {SCENE / 'reset.py'} 释放本场景资源。", flush=True)


if __name__ == "__main__":
    exercise(SCENE / "output" / "manual")
