import importlib.util
from pathlib import Path
from managed_docker_support import cleanup


def test_live_managed_batch(tmp_path):
    scene = Path(__file__).parent
    spec = importlib.util.spec_from_file_location("render_scene", scene / "test.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        module.exercise(tmp_path)
    finally:
        cleanup(scene, tmp_path)
