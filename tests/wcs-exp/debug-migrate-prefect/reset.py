#!/usr/bin/env python3
from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
sys.path.insert(0, str(SCENE.parent / "prefect-server"))
from workspace_support import reset
from support import cleanup


if __name__ == "__main__":
    work = SCENE / "output" / "manual"
    cleanup(work, remove=True)
    reset(SCENE)
