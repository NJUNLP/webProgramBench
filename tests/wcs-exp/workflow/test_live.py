import importlib.util
from pathlib import Path
import sys
import pytest
from docker_support import docker


def test_live_workflow(tmp_path, monkeypatch):
    scene = Path(__file__).parent
    if docker("info", "--format", "{{.ID}}").returncode:
        pytest.skip("Docker Engine unavailable")
    if docker("image", "inspect", "busybox:1.36").returncode:
        pytest.skip("Local busybox:1.36 required; tests never pull images")
    spec = importlib.util.spec_from_file_location(
        "workflow_scene_support", scene / "support.py"
    )
    support = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(support)
    monkeypatch.setitem(sys.modules, "support", support)
    entry_spec = importlib.util.spec_from_file_location(
        "workflow_scene_entry", scene / "test.py"
    )
    entry = importlib.util.module_from_spec(entry_spec)
    entry_spec.loader.exec_module(entry)
    try:
        entry.exercise(tmp_path)
    finally:
        support.cleanup(tmp_path)
        support.cleanup(tmp_path)
