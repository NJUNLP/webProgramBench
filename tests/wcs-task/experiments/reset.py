#!/usr/bin/env python3
from pathlib import Path
import sys
SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from task_support import reset_scene
if __name__ == "__main__":
    reset_scene(SCENE)
