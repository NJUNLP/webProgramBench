"""Business only: all environment setup and cleanup belongs to test.py/reset.py."""

import json
from pathlib import Path
import shlex

from prefect import flow, get_run_logger
from wcs_cli.events import make_event
from wcs_exp.workflow_tasks import execute, copy_in, copy_out


@flow
def generate(directory: str):
    copy_in(directory, "main/left", "input.txt", "/work/input.txt")
    round = 0
    while True:
        futures = []
        for name, peer in (("left", "right"), ("right", "left")):
            progress = make_event(
                "urn:wcs:test:business",
                "wcs.command.progress",
                {"phase": name, "completed": 1, "total": 2},
            )
            report = json.dumps({"done": round == 1, "round": round})
            command = (
                f"printf '%s\\n' {shlex.quote(json.dumps(progress))}; "
                f"touch /work/{name}-{round}.ready; "
                f"while [ ! -e /work/{peer}-{round}.ready ]; do sleep 0.05; done; "
                f"echo {name}-{round} >>/work/count; "
                f"echo {name}-{round} >&2; "
                f"printf '%s' {shlex.quote(report)} >/work/{name}-report.json"
            )
            futures.append(
                execute.submit(
                    directory, "main/" + name, ["sh", "-c", command], events="stdout"
                )
            )
        for future in futures:
            future.result()
        copy_out(
            directory, "main/left", "/work/left-report.json", f"report-{round}.json"
        )
        report = json.loads((Path(directory) / f"report-{round}.json").read_text())
        if report["done"]:
            break
        round += 1
    copy_out(directory, "main/right", "/work/count", "count.txt")
    return {
        "rounds": round + 1,
        "report": str(Path(directory) / f"report-{round}.json"),
    }


@flow
def held(directory: str, marker: str = "held"):
    progress = make_event(
        "urn:wcs:test:business",
        "wcs.command.progress",
        {"phase": marker, "completed": 1, "total": 2},
    )
    command = (
        f"printf '%s\\n' {shlex.quote(json.dumps(progress))}; touch /work/{marker}.started; "
        f"while [ ! -e /work/{marker}.release ]; do sleep 0.05; done; echo done >/work/{marker}.done"
    )
    execute(directory, "main/left", ["sh", "-c", command], events="stdout")


@flow
def fail(directory: str):
    execute(directory, "main/right", ["sh", "-c", "echo expected >&2; exit 7"])


@flow
def logs(directory: str):
    get_run_logger().info("native-flow-log-proof")
    execute(directory, "main/left", ["sh", "-c", "echo container-log-proof >&2"])
