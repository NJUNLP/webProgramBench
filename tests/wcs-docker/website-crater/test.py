from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from support import CraterScene, verify_pdf


if __name__ == "__main__":
    scene = CraterScene(Path(__file__).parent)

    def after_business(scene):
        scene.exp(
            [
                "copy",
                "in",
                str(scene.experiment),
                "ground/ground",
                str(scene.scene / "inputs/browser.py"),
                "/workspace/browser.py",
            ],
            "copy-browser",
        )
        scene.execute(
            "ground/ground", ["python3", "/workspace/browser.py"], "browser-interaction"
        )
        verify_pdf(scene)

    try:
        scene.run(after_business=after_business)
    finally:
        print(
            f"[清理入口] 本场景环境保持运行，释放请执行 "
            f"uv run python {scene.scene / 'reset.py'}",
            flush=True,
        )
