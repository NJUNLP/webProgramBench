"""Automatic run owns and releases its independent scene environment."""

import importlib.util
from pathlib import Path
import sys


def test_live_opencode_providers(tmp_path, monkeypatch):
    scene = Path(__file__).resolve().parent
    spec = importlib.util.spec_from_file_location("provider_scene_support", scene / "support.py")
    support = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(support)
    monkeypatch.setitem(sys.modules, "support", support)
    entry_spec = importlib.util.spec_from_file_location("provider_scene_entry", scene / "test.py")
    entry = importlib.util.module_from_spec(entry_spec)
    entry_spec.loader.exec_module(entry)
    try:
        entry.exercise(tmp_path)
    finally:
        support.cleanup(tmp_path)
        support.cleanup(tmp_path)
