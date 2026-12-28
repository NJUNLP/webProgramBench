#!/usr/bin/env python3
import json
from pathlib import Path
import signal
import subprocess
import sys
import time
from uuid import UUID

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import cli, describe
from support import setup, wait_file, wait_terminal, wait_progress_history
from wcs_exp.prefect_config import client


def exercise(work):
    describe(
        SCENE,
        "常驻 BusyBox 内导入/执行/导出；Python 条件循环与并行，实时事件、detach、观察中断、失败与原生取消。",
    )
    directory, settings, shared = setup(work)
    entry = str(work / "inputs/flows.py")

    def command(arguments, label, expected=0):
        return cli(SCENE, "wcs_exp", arguments, label, expected, cwd=work)

    result = command(
        ["workflow", "run", entry + ":generate", str(directory)], "generate"
    )["data"]
    assert result["state_type"] == "COMPLETED", result
    assert sorted((directory / "count.txt").read_text().splitlines()) == [
        "left-0",
        "left-1",
        "right-0",
        "right-1",
    ]
    assert len(result["remote_executions"]) == 4
    assert all(item["process_exit_code"] == 0 for item in result["remote_executions"])
    assert any(item["type"] == "progress" for item in result["artifacts"])
    assert (shared / "input.txt").read_bytes() == (directory / "input.txt").read_bytes()
    histories = command(["workflow", "events", result["run_id"]], "history")["data"]
    assert histories["event_count"] > 0
    command(["workflow", "status", result["run_id"]], "completed-status")
    command(["workflow", "cancel", result["run_id"]], "completed-cancel")
    failure = command(
        ["workflow", "run", entry + ":fail", str(directory)], "failure", 1
    )["data"]
    assert failure["remote_executions"][0]["process_exit_code"] == 7
    command(["workflow", "status", failure["run_id"]], "failure-status")
    command(["workflow", "run", entry + ":logs", str(directory)], "native-logs")
    logs = (SCENE / "output/native-logs.events.jsonl").read_text()
    assert "native-flow-log-proof" in logs and "container-log-proof" in logs
    # Hold a detached process, observe progress before releasing it, then reconnect.
    params = work / "detached.json"
    params.write_text(json.dumps({"marker": "detached"}))
    detached = command(
        [
            "workflow",
            "run",
            entry + ":held",
            str(directory),
            "--params",
            str(params),
            "-d",
        ],
        "detach",
    )["data"]
    wait_file(shared / "detached.started")
    from wcs_exp import workflow

    while not any(
        item["type"] == "progress" and item["data"] == 50
        for item in workflow.status(detached["run_id"], settings)["artifacts"]
    ):
        time.sleep(0.05)
    print(
        "[事件检查] 进度 Artifact 已可见；继续等待对应事件进入历史查询，再验证 CLI 输出。",
        flush=True,
    )
    progress = wait_progress_history(detached["run_id"], "detached", settings)
    assert not (shared / "detached.done").exists(), (
        "Progress must be observed before business completion"
    )
    command(["workflow", "events", detached["run_id"]], "events-before-completion")
    telemetry = [
        json.loads(line)
        for line in (SCENE / "output/events-before-completion.events.jsonl")
        .read_text()
        .splitlines()
    ]
    assert any(
        item["type"] == "wcs.command.progress"
        and (item["source"], item["id"]) == (progress["source"], progress["id"])
        for item in telemetry
    )
    command(["workflow", "status", detached["run_id"]], "detached-running")
    (shared / "detached.release").touch()
    command(["workflow", "events", detached["run_id"], "--follow"], "detached-follow")
    assert wait_terminal(UUID(detached["run_id"]), settings).state.is_completed()
    # Interrupt only the caller; a later observer uses the same native run ID.
    params = work / "interrupted.json"
    params.write_text(json.dumps({"marker": "interrupted"}))
    output = SCENE / "output"
    events = output / "interrupted.events.jsonl"
    result_file = output / "interrupted.json"
    with (output / "interrupted.stdout").open("w") as console:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "wcs_exp",
                "workflow",
                "run",
                entry + ":held",
                str(directory),
                "--params",
                str(params),
                "-o",
                "human",
                "-o",
                f"json={result_file}",
                "-o",
                f"event={events}",
            ],
            cwd=work,
            stdout=console,
            stderr=subprocess.STDOUT,
        )
        wait_file(shared / "interrupted.started")
        process.send_signal(signal.SIGINT)
        assert process.wait() == 130
    print((output / "interrupted.stdout").read_text(), flush=True)
    interrupted = json.loads(result_file.read_text())["data"]
    with client(settings) as connection:
        assert not connection.read_flow_run(
            UUID(interrupted["run_id"])
        ).state.is_final()
    (shared / "interrupted.release").touch()
    assert wait_terminal(UUID(interrupted["run_id"]), settings).state.is_completed()
    from check_cancel import exercise as check_cancellation
    check_cancellation(work, directory, settings, shared)
    final = command(["status", str(directory)], "resident-containers")["data"]
    assert all(
        service["state"] == "running"
        for project in final["projects"]
        for service in project["services"]
    )
    assert final["reservation_state"] == "reserved"
    (output / "verification.json").write_text(
        json.dumps(
            {"passed": True, "run_id": result["run_id"], "directory": str(directory)}
        )
    )
    print(f"[现场保留] 业务结束未释放环境。清理入口：{SCENE / 'reset.py'}", flush=True)


if __name__ == "__main__":
    exercise(SCENE / "output/manual")
