"""Release only the two Kolibri test experiments, preserving product images."""

import argparse
import sys
from pathlib import Path

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE))
sys.path.insert(0, str(SCENE.parents[1]))

from support import KolibriScene  # noqa: E402


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="恢复 Kolibri 测试工作区并释放本场景运行资源。"
    )
    parser.add_argument(
        "-f",
        action="store_true",
        help="额外清理测试专用镜像；本场景网站、Serena 与执行环境均为产品镜像",
    )
    args = parser.parse_args()
    KolibriScene(SCENE).reset(force=args.f)
