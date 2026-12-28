#!/usr/bin/env python3
import argparse
from pathlib import Path
import shutil
from support import cleanup, SCENE, reset


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="恢复 provider 测试工作区；保留被测试的 ground 镜像。")
    parser.add_argument("-f", action="store_true", help="清理测试专用镜像；本场景不构建额外测试镜像")
    parser.parse_args()
    output = SCENE / "output"
    workspaces = sorted({p.parent for p in output.rglob("managed-test.json")}) if output.exists() else []
    for work in workspaces:
        cleanup(work)
    shutil.rmtree(SCENE / "inputs/__pycache__", ignore_errors=True)
    reset(SCENE)
