#!/usr/bin/env python3
"""Inspect a Task offline with the three outputs from each single invocation."""
from pathlib import Path
import shutil
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import cli, describe


def exercise():
    describe(SCENE, "离线初始化/读取 Task；保留已有输入，重复初始化不改写关联，错误不隐式创建目录。")
    work = SCENE / "output/manual"
    directory = work / "task"
    directory.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SCENE / "inputs/note.txt", directory / "note.txt")
    def command(args, label, expected=0):
        return cli(SCENE, "wcs_task", args, label, expected, cwd=work)
    result = command(["init", "task"], "initialize")["data"]
    assert result["experiments"] == {}
    before = (directory / "task.yaml").stat().st_mtime_ns
    command(["init", "task"], "initialize-again")
    assert (directory / "task.yaml").stat().st_mtime_ns == before
    assert (directory / "note.txt").read_bytes() == (SCENE / "inputs/note.txt").read_bytes()
    assert command(["show", "task"], "show")["data"] == result
    command(["show", "missing"], "missing", 1)
    assert not (work / "missing").exists()
    print(f"[保留现场] {directory}\n[清理] uv run --extra task {SCENE / 'reset.py'}")


if __name__ == "__main__":
    exercise()
