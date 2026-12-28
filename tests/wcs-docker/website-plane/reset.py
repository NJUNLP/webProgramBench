"""Release only the Plane test experiments; never touch other scenes or images."""

import argparse
import json
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
OUTPUT = SCENE / "output"
WORK = OUTPUT / "run"
EXPERIMENT = WORK / "experiment"
SECOND = WORK / "second"

sys.path.insert(0, str(SCENE.parents[1]))
from docker.errors import DockerException  # noqa: E402
from workspace_support import resource_ledger
from workspace_support import cli as run_cli  # noqa: E402
from wcs_resource_manager.connection import docker_connection  # noqa: E402


# The shared Docker observer can lose a snapshot while other adaptations
# start/stop containers.  `incomplete_docker_observation` is raised during the
# inventory phase and re-running destroy is idempotent, so retry only that code.
TRANSIENT_DOCKER_CODES = {"incomplete_docker_observation"}
TRANSIENT_ATTEMPTS = 12


def transient_failure(label):
    path = OUTPUT / (label + ".json")
    if not path.exists():
        return False
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return any(
        (error or {}).get("code") in TRANSIENT_DOCKER_CODES
        for error in document.get("errors") or []
    )


def exp(arguments, label, expected=0):
    for attempt in range(1, TRANSIENT_ATTEMPTS + 1):
        try:
            return run_cli(
                SCENE,
                "wcs_exp",
                [str(argument) for argument in arguments],
                label,
                expected,
                cwd=WORK,
            )["data"]
        except RuntimeError:
            if attempt == TRANSIENT_ATTEMPTS or not transient_failure(label):
                raise
            print(
                "[重试] %s: 共享 Docker 观察竞态（incomplete_docker_observation），"
                "第 %d/%d 次。" % (label, attempt + 1, TRANSIENT_ATTEMPTS),
                flush=True,
            )
            time.sleep(min(6, 1 + attempt))


def docker_containers(client, **filters):
    """List containers, retrying when a concurrent teardown breaks the listing."""
    for attempt in range(1, TRANSIENT_ATTEMPTS + 1):
        try:
            return client.containers.list(**filters)
        except DockerException:
            if attempt == TRANSIENT_ATTEMPTS:
                raise
            print(
                "[重试] Docker 容器列表在并发销毁期间出现异常，第 %d/%d 次。"
                % (attempt + 1, TRANSIENT_ATTEMPTS),
                flush=True,
            )
            time.sleep(min(6, 1 + attempt))


def logs():
    path = OUTPUT / "render.json"
    if not path.exists():
        return
    data = json.loads(path.read_text()).get("data") or {}
    folder = OUTPUT / "containers"
    folder.mkdir(exist_ok=True, parents=True)
    with closing(docker_connection().client()) as client:
        for project in data.get("projects", []):
            for container in docker_containers(
                client,
                all=True,
                filters={"label": "com.docker.compose.project=" + project["name"]},
            ):
                (folder / (container.name + ".log")).write_bytes(
                    container.logs(timestamps=True)
                )


def project_names(directory):
    path = OUTPUT / (
        "render-second.json" if directory == SECOND else "render.json"
    )
    if not path.exists():
        return []
    return [
        project["name"]
        for project in json.loads(path.read_text())["data"]["projects"]
    ]


def assert_released(directory, names):
    with closing(docker_connection().client()) as client:
        for name in names:
            filters = {"label": "com.docker.compose.project=" + name}
            assert not docker_containers(client, all=True, filters=filters), name
            assert not client.networks.list(filters=filters), name
            assert not client.volumes.list(filters=filters), name


def ledger_borrowings():
    path = resource_ledger(WORK)
    if path is None or not path.exists():
        return None
    with sqlite3.connect("file:%s?mode=ro" % path, uri=True) as ledger:
        return ledger.execute(
            "SELECT count(*) FROM borrowings WHERE workspace IN (?, ?)",
            (str(EXPERIMENT.resolve()), str(SECOND.resolve())),
        ).fetchone()[0]


# Everything test.py writes lives directly under output/ (JSON/event envelopes,
# stdout/stderr logs, evidence and container logs). Only workflow orchestration
# and report files produced outside this scene's test run are preserved.
PRESERVED_FILES = {
    "batch-status.json",
    "final-report.md",
    "workflow-run.json",
    "workflow-result.json",
    "lead-verification.json",
    "work-order.json",
    "preflight.json",
    "supervisor-preflight.json",
    "supervisor-preflight.log",
    "session-id",
    "launch.sh",
    "poll.py",
    "launcher.log",
    "claude-prompt.txt",
    "claude-stream.jsonl",
    "claude-stderr.log",
    "claude-exit-code",
    "step2-input-export-evidence.json",
}
PRESERVED_PREFIXES = ("acceptance", "report")
PRESERVED_DIRS = {"serena-generation"}


def clean_generated():
    """Remove this scene's artifacts, keeping workflow-orchestration reports.

    Test runs create one JSON envelope, one JSONL event log and stdout/stderr
    files per command label, plus evidence/containers trees. Rather than
    enumerating every label (which silently leaves new outputs behind), remove
    all scene output except the explicit orchestration/report allow-list.
    """
    if WORK.exists():
        shutil.rmtree(WORK)
    for path in OUTPUT.iterdir():
        if path.name in PRESERVED_FILES or path.name in PRESERVED_DIRS:
            continue
        if path.name.startswith(PRESERVED_PREFIXES):
            continue
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.is_file() or path.is_symlink():
            path.unlink()
    for path in SCENE.rglob("__pycache__"):
        shutil.rmtree(path)


def reset(*, keep_output=False, remove_images=False):
    if (SECOND / "experiment.yaml").exists():
        names = project_names(SECOND) or []
        result = exp(["destroy", str(SECOND)], "reset-second")
        assert result["reservation_state"] == "released"
        assert_released(SECOND, names)
        print("[释放] 第二实例 " + str(SECOND), flush=True)
    if (EXPERIMENT / "experiment.yaml").exists():
        logs()
        names = project_names(EXPERIMENT)
        result = exp(["destroy", str(EXPERIMENT)], "reset-destroy")
        assert result["reservation_state"] == "released"
        assert_released(EXPERIMENT, names)
        print("[释放] 主实例 " + str(EXPERIMENT), flush=True)
    remaining = ledger_borrowings()
    if remaining is not None:
        assert remaining == 0, "借贷表仍有本场景记录: %s" % remaining
        print("[释放] 借贷表无本场景未归还记录。", flush=True)
    if remove_images:
        print(
            "[镜像保留] Plane、配套 Serena、ground、CoreDNS、VNC 与 Mailu 是测试目标或执行环境，"
            "PostgreSQL/Valkey/RabbitMQ/RustFS 为拉取依赖；本场景没有测试专用构建镜像。",
            flush=True,
        )
    if OUTPUT.exists() and not keep_output:
        clean_generated()
    print("[复位完成] " + str(SCENE), flush=True)
    print(
        "[清理入口] uv run python " + str(SCENE / "reset.py") + "（可重复执行）",
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="释放 Plane 测试场景的容器、网络、卷与借贷，并清空场景输出。"
    )
    parser.add_argument(
        "-f",
        action="store_true",
        help="额外清理测试专用镜像；本场景没有此类镜像",
    )
    arguments = parser.parse_args()
    reset(remove_images=arguments.f)
