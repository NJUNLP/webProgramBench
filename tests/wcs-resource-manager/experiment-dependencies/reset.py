from pathlib import Path
import sys

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE.parents[1]))
from managed_docker_support import reset_managed
from workspace_support import reset

if __name__ == '__main__':
    reset_managed(SCENE)
    reset(SCENE)
