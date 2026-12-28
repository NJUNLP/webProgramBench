"""Shared resource settings and reset ownership; no Docker lifecycle calls."""

import importlib.util
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tests"))

from workspace_support import resource_ledger, write_workspace_settings
from wcs_cli import load_settings


def load(path, name, monkeypatch):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def workspace(tmp_path):
    repo = tmp_path / "workspace with spaces"
    repo.mkdir()
    (repo / ".env").write_text(
        "WCS_RESOURCE_STATE_DIR='./shared state'\n"
        "WCS_RESOURCE_IPV4_POOLS=10.220.0.0/16,10.221.0.0/16\n"
        "WCS_RESOURCE_HOST_PORT_RANGES=30000-30999,32000-32999\n"
        "WCS_RESOURCE_DEFAULT_SUBNET_PREFIX=28\n"
        "PORTKEY_API_KEY=test-only-must-not-be-copied\n"
    )
    scene = tmp_path / "scene"
    work = scene / "output/run"
    work.mkdir(parents=True)
    write_workspace_settings(repo, work)
    ledger = resource_ledger(work)
    ledger.parent.mkdir()
    with sqlite3.connect(ledger) as database:
        database.executescript(
            "CREATE TABLE borrowings (workspace TEXT);"
            "CREATE TABLE resources (id INTEGER);"
            "INSERT INTO borrowings VALUES ('/another/experiment');"
            "INSERT INTO resources VALUES (1);"
        )
    return SimpleNamespace(repo=repo, scene=scene, work=work, ledger=ledger,
                           output=work.parent, experiment=work / "experiment",
                           second=work / "second")


def test_shared_ledger_survives_scene_settings_and_prefect_updates(workspace):
    w = workspace
    settings = load_settings(w.work)
    assert settings.path("WCS_RESOURCE_STATE_DIR") == w.repo / "shared state"
    assert settings.require("WCS_RESOURCE_IPV4_POOLS") == "10.220.0.0/16,10.221.0.0/16"
    assert settings.require("WCS_RESOURCE_HOST_PORT_RANGES") == "30000-30999,32000-32999"
    write_workspace_settings(w.repo, w.work, {"PREFECT_API_URL": "http://127.0.0.1:12345/api"})
    assert resource_ledger(w.work) == w.ledger
    assert "PORTKEY_API_KEY" not in load_settings(w.work).values
    assert "test-only-must-not-be-copied" not in (w.work / ".env").read_text()


@pytest.mark.parametrize("site", ["plane", "redmine", "sylius", "vikunja"])
def test_release_checks_ignore_foreign_borrowings_and_detect_own(workspace, monkeypatch, site):
    w = workspace
    scene = REPO / f"tests/wcs-docker/website-{site}"
    support = SimpleNamespace(
        EXPERIMENT=w.experiment, OUTPUT=w.output, SCENE=w.scene,
        SECOND=w.second, WORK=w.work, exp=Mock(return_value={"reservation_state": "released"}),
        logs=Mock(),
    )
    monkeypatch.setitem(sys.modules, "support", support)
    module = load(scene / ("scene.py" if site == "sylius" else "reset.py"),
                  f"test_{site}_shared_reset", monkeypatch)
    for key in ("EXPERIMENT", "OUTPUT", "SCENE", "SECOND", "WORK"):
        monkeypatch.setattr(module, key, getattr(support, key), raising=False)
    monkeypatch.setattr(module, "docker_connection", lambda: SimpleNamespace(client=Mock), raising=False)
    if site == "vikunja":
        w.experiment.mkdir()
        (w.experiment / "experiment.yaml").write_text("metadata:\n  website: vikunja\n")

    def check():
        if site == "plane":
            assert module.ledger_borrowings() == 0
        elif site == "redmine":
            module.reset_inventory()
        elif site == "sylius":
            module.Scene()._assert_released()
        else:
            module.reset(keep_output=True)

    check()
    with sqlite3.connect(w.ledger) as database:
        assert database.execute("SELECT count(*) FROM resources").fetchone() == (1,)
        assert database.execute("SELECT workspace FROM borrowings").fetchall() == [("/another/experiment",)]
        database.execute("INSERT INTO borrowings VALUES (?)", (str(w.experiment.resolve()),))
    with pytest.raises(AssertionError):
        check()
