"""Release only the TaskView test experiment, preserving product images.

The scene owns exactly two rendered experiments (``output/run/experiment`` and
``output/run/second``), their containers, networks, volumes and the resource
ledger under ``output/run/state``.  ``WebsiteScene.reset`` destroys the second
instance first, then the main experiment, verifies that no container, network
or volume carrying either project label remains, asserts the ledger is empty,
and finally removes this scene's ``output`` directory.  Re-running is safe: an
absent experiment is skipped.

No test-only images exist: target/api/migration/serena are product images, the
remaining images are pulled dependencies or shared Mailu/Ground/CoreDNS/VNC
products, so ``-f`` only reports that nothing is deleted.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import OUTPUT, SCENE, scene


def main():
    parser = argparse.ArgumentParser(
        description="释放 TaskView 测试场景的容器、网络、卷、借贷与产物。"
    )
    parser.add_argument(
        "-f",
        action="store_true",
        help="额外清理测试专用镜像；本场景没有此类镜像（产品镜像保留）",
    )
    arguments = parser.parse_args()
    if arguments.f:
        print(
            "[镜像保留] TaskView target/api/migration/serena 是产品镜像；"
            "PostgreSQL 16 与 Mailu/Ground/CoreDNS/VNC 为拉取依赖或共享产品镜像。",
            flush=True,
        )
    # The workflow preflight receipt lives in output/ but is owned by an earlier
    # stage, not by this scene; keep it across repeated resets.
    receipt = OUTPUT / "preflight.json"
    preserved = receipt.read_bytes() if receipt.is_file() else None
    scene().reset(force=arguments.f)
    if preserved is not None:
        OUTPUT.mkdir(parents=True, exist_ok=True)
        receipt.write_bytes(preserved)
    print(
        f"[完成] 已释放 {SCENE} 的两个实验实例与借贷；未触碰其他场景或实验。",
        flush=True,
    )


if __name__ == "__main__":
    main()
