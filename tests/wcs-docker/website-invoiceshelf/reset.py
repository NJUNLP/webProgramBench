"""Release only the two InvoiceShelf test experiments, preserving product images."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import SCENE, reset

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="恢复 InvoiceShelf 测试工作区并释放本场景运行资源。"
    )
    parser.add_argument(
        "-f",
        action="store_true",
        help="额外确认测试专用镜像清理；本场景只有产品镜像与拉取依赖",
    )
    parser.add_argument(
        "--keep-output",
        action="store_true",
        help="保留 output/ 中的日志、导出与证据，便于归档",
    )
    arguments = parser.parse_args()
    reset(keep_output=arguments.keep_output, remove_images=arguments.f)
