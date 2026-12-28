import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from managed_docker_support import reset_managed
from workspace_support import reset

scene = Path(__file__).resolve().parent
reset_managed(scene)
reset(scene)
