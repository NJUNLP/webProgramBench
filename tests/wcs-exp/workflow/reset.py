#!/usr/bin/env python3
from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from workspace_support import reset
from support import cleanup

if __name__ == "__main__":
    output = SCENE / "output"
    workspaces = {
        path.parent
        for name in ("scene.json", "managed-test.json")
        for path in output.rglob(name)
    }
    workspaces.add(output / "manual")
    for work in sorted(workspaces):
        cleanup(work, remove=True)
    reset(SCENE)
