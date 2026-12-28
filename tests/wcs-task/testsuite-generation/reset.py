from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from task_support import reset_scene
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'wcs-dashboard'))
from support import stop_dashboard
stop_dashboard(Path(__file__).resolve().parent)
reset_scene(Path(__file__).resolve().parent)
