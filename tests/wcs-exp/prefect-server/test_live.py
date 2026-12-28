import importlib.util
from pathlib import Path
import sys
import pytest


@pytest.mark.parametrize("postgres", [False, True], ids=["sqlite", "postgres"])
def test_live_server(tmp_path, monkeypatch, postgres):
    scene = Path(__file__).parent
    spec = importlib.util.spec_from_file_location(
        "prefect_scene_support", scene / "support.py"
    )
    support = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(support)
    monkeypatch.setitem(sys.modules, "support", support)
    entry_spec = importlib.util.spec_from_file_location(
        "prefect_scene_entry", scene / "test.py"
    )
    entry = importlib.util.module_from_spec(entry_spec)
    entry_spec.loader.exec_module(entry)
    try:
        entry.exercise(tmp_path, postgres=postgres)
    finally:
        support.cleanup(tmp_path)
        support.cleanup(tmp_path)
