"""Mechanics shared by independent experiment scenes; all data stays in the scene."""

import json
from pathlib import Path

from managed_docker_support import (
    setup as managed_setup,
    remember,
    cleanup,
    reset_managed,
)
from workspace_support import cli, describe, reset


def setup(scene, work):
    source = managed_setup(scene, work)
    cli(
        scene,
        "wcs_recipe.cli",
        ["assemble", str(source), "--destination", str(work / "assembled")],
        "assemble-" + work.name,
        cwd=work,
    )
    destination = work / "experiment"
    remember(work, destination)
    result = cli(
        scene,
        "wcs_resource_manager",
        ["compose", "render", str(work / "assembled"), "-dest", str(destination)],
        "render-" + work.name,
        cwd=work,
    )
    return destination, result["data"]


def command(scene, work, arguments, label, expected=0):
    return cli(scene, "wcs_exp", arguments, label + "-" + work.name, expected, cwd=work)


def exercise(scene, work):
    name = scene.name
    describe(
        scene,
        f"验证 {name}：独立借贷表、跨 project 共享网络、常驻 BusyBox；每条业务命令只执行一次。",
    )
    directory, rendered = setup(scene, work)
    target = str(directory)
    if name == "up":
        data = command(scene, work, ["up", target], "up")["data"]
        assert data["start_order"] == [
            p["name"] for p in reversed(rendered["projects"])
        ]
        first = [s["container_id"] for p in data["projects"] for s in p["services"]]
        again = command(scene, work, ["up", target], "repeat-up")["data"]
        assert first == [
            s["container_id"] for p in again["projects"] for s in p["services"]
        ]
    elif name == "status":
        initial = command(scene, work, ["status", target], "before")["data"]
        assert all(
            s["state"] == "missing" for p in initial["projects"] for s in p["services"]
        )
        command(scene, work, ["up", target], "up")
        active = command(scene, work, ["status", target], "running")["data"]
        assert all(
            s["state"] == "running" for p in active["projects"] for s in p["services"]
        )
    elif name == "destroy":
        command(scene, work, ["up", target], "up")
        command(scene, work, ["destroy", target], "destroy")
        receipt = command(scene, work, ["destroy", target], "again")["data"]
        assert receipt["already_released"]
        assert (directory / "zeta.compose.yaml").exists()
    else:
        command(scene, work, ["up", target], "up")
        selector = "zeta/worker"
        if name == "exec":
            data = command(
                scene,
                work,
                [
                    "exec",
                    target,
                    selector,
                    "--",
                    "sh",
                    "-c",
                    "echo hello; echo problem >&2; exit 7",
                ],
                "exec-seven",
                1,
            )["data"]
            assert data["process_exit_code"] == 7
            assert Path(data["stdout"]).read_text() == "hello\n"
            assert Path(data["stderr"]).read_text() == "problem\n"
        elif name == "stop":
            before = command(scene, work, ["status", target], "before")["data"]
            command(
                scene,
                work,
                [
                    "exec",
                    target,
                    selector,
                    "--",
                    "sh",
                    "-c",
                    "echo persistent >/state/retained",
                ],
                "write",
            )
            command(scene, work, ["stop", target], "stop")
            stopped = command(scene, work, ["status", target], "stopped")["data"]
            assert all(
                s["state"] == "exited"
                for p in stopped["projects"]
                for s in p["services"]
            )
            command(scene, work, ["stop", target], "repeat-stop")
            command(scene, work, ["up", target], "resume")
            after = command(scene, work, ["status", target], "resumed")["data"]
            assert [
                s["container_id"] for p in before["projects"] for s in p["services"]
            ] == [s["container_id"] for p in after["projects"] for s in p["services"]]
            data = command(
                scene,
                work,
                ["exec", target, selector, "--", "cat", "/state/retained"],
                "read",
            )["data"]
            assert Path(data["stdout"]).read_text() == "persistent\n"
        else:
            inputs = directory / "inputs"
            inputs.mkdir()
            (inputs / "message.txt").write_text("copy verification\n")
            (inputs / "nested").mkdir()
            (inputs / "nested" / "child").write_text("nested material\n")
            (inputs / "link").symlink_to("message.txt")
            command(
                scene,
                work,
                ["copy", "in", target, selector, "inputs/.", "/state"],
                "copy-in",
            )
            if name == "copy-out":
                command(scene, work, ["stop", target], "stop-before-export")
                (directory / "results").mkdir()
                command(
                    scene,
                    work,
                    ["copy", "out", target, selector, "/state/.", "results"],
                    "copy-out",
                )
                assert (directory / "results" / "message.txt").read_bytes() == (
                    inputs / "message.txt"
                ).read_bytes()
                assert (
                    directory / "results" / "nested" / "child"
                ).read_text() == "nested material\n"
                assert (directory / "results" / "link").is_symlink()
            else:
                data = command(
                    scene,
                    work,
                    ["exec", target, selector, "--", "cat", "/state/message.txt"],
                    "check-copy",
                )["data"]
                assert Path(data["stdout"]).read_text() == "copy verification\n"
    print(
        f"[现场保留] {directory}\n[清理入口] uv run python {scene / 'reset.py'}",
        flush=True,
    )
    return directory


def reset_scene(scene):
    reset_managed(scene)
    reset(scene)
