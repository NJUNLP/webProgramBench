"""Release only the two Securo test experiments, preserving product images."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import reset  # noqa: E402

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="恢复 Securo 测试工作区并释放本场景运行资源。"
    )
    parser.add_argument(
        "-f", action="store_true", help="额外清理测试专用镜像；本场景无此类构建镜像"
    )
    reset(remove_images=parser.parse_args().f)
