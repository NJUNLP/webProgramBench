import sys
from pathlib import Path

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from exp_support import exercise

if __name__ == "__main__":
    exercise(SCENE, SCENE / "output" / "manual")
