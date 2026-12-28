import importlib.util
from pathlib import Path


def test_workspace_dashboard_lifecycle(tmp_path):
    spec = importlib.util.spec_from_file_location('dashboard_down_scene', Path(__file__).with_name('test.py'))
    scene = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scene)
    scene.exercise(tmp_path)
