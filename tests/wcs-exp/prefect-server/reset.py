#!/usr/bin/env python3
from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import reset
from support import cleanup

if __name__ == "__main__":
    for env in sorted((SCENE / "output").rglob(".env")):
        if "PREFECT_HOME=" in env.read_text():
            cleanup(env.parent, remove=True)
    reset(SCENE)
