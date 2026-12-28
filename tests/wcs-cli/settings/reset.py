import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from workspace_support import reset

reset(Path(__file__).resolve().parent)
