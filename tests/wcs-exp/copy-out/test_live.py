from pathlib import Path
from exp_support import exercise, cleanup


def test_live_copy_out(tmp_path):
    scene = Path(__file__).parent
    try:
        exercise(scene, tmp_path)
    finally:
        cleanup(scene, tmp_path)
