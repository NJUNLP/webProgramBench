import json
import subprocess
import sys
from pathlib import Path

import pytest
from render_support import simple_model


@pytest.mark.parametrize(
    "ports,same,successes",
    [("20000-20010", False, 2), ("20000", False, 1), ("20000-20010", True, 2)],
)
def test_independent_sqlite_processes(tmp_path, batch_factory, ports, same, successes):
    source = batch_factory({"p": simple_model()})
    worker = Path(__file__).with_name("allocation_worker.py")
    processes = []
    streams = []
    gate = tmp_path / "gate"
    try:
        for i in range(2):
            streams.append(
                (
                    (tmp_path / f"{i}.stdout").open("w"),
                    (tmp_path / f"{i}.stderr").open("w"),
                )
            )
            processes.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        str(worker),
                        str(source),
                        str(tmp_path / ("same" if same else f"run-{i}")),
                        str(tmp_path / "state"),
                        ports,
                        str(gate),
                    ],
                    stdout=streams[-1][0],
                    stderr=streams[-1][1],
                    cwd=tmp_path,
                )
            )
        gate.touch()
        codes = [p.wait(timeout=30) for p in processes]
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait()
        for pair in streams:
            for stream in pair:
                stream.close()
    results = [json.loads((tmp_path / f"{i}.stdout").read_text()) for i in range(2)]
    assert codes.count(0) == successes
    if not same and successes == 2:
        subnets = [
            {r["key"] for r in item["data"]["resources"] if r["kind"] == "subnet"}
            for item in results
        ]
        assert subnets[0].isdisjoint(subnets[1])
        ports = [
            {r["key"] for r in item["data"]["resources"] if r["kind"] == "host_port"}
            for item in results
        ]
        assert ports[0].isdisjoint(ports[1])
    elif same:
        assert sorted(item["data"]["reused"] for item in results) == [False, True]
        assert results[0]["data"]["assignments"] == results[1]["data"]["assignments"]
    else:
        assert (
            next(r for r in results if not r["ok"])["code"] == "resource_pool_exhausted"
        )
