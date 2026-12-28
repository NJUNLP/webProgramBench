import os
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
from wcs_cli import Settings, SettingsError, load_settings
from wcs_cli import output
from wcs_resource_manager.settings import resource_settings
from wcs_resource_manager.cli import main


def test_snapshot_no_search_no_expansion(tmp_path, monkeypatch):
    child = tmp_path / "child"
    child.mkdir()
    (tmp_path / ".env").write_text("WCS_RESOURCE_STATE_DIR=./state\nOTHER=${HOME}\n")
    monkeypatch.setenv("WCS_RESOURCE_STATE_DIR", "/shell")
    before = dict(os.environ)
    assert not load_settings(child).values
    snapshot = load_settings(tmp_path)
    assert snapshot.path("WCS_RESOURCE_STATE_DIR") == tmp_path / "state"
    assert snapshot.values["OTHER"] == "${HOME}"
    (tmp_path / ".env").write_text("OTHER=changed")
    assert snapshot.values["OTHER"] == "${HOME}"
    assert dict(os.environ) == before
    with pytest.raises(TypeError):
        snapshot.values["OTHER"] = "x"
    with pytest.raises(FrozenInstanceError):
        snapshot.cwd = child


def test_load_once_and_priorities(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    calls = []
    loader = output.load_settings
    monkeypatch.setattr(
        output, "load_settings", lambda cwd: (calls.append(cwd), loader(cwd))[1]
    )
    assert main(["host", "status", "-o", "json"]) == 0
    assert calls == [tmp_path]
    calls.clear()
    (tmp_path / ".env").write_text("SECRET=do-not-echo\nBAD='broken")
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    assert main(["unknown", "-o", "json"]) == 2
    assert not calls
    capsys.readouterr()
    assert main(["host", "status", "-o", "human", "-o", "json=result.json"]) == 1
    assert "do-not-echo" not in capsys.readouterr().out
    assert "settings_invalid" in (tmp_path / "result.json").read_text()


def test_unreadable_and_path_expansion(tmp_path, monkeypatch):
    original = Path.read_text
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda p, **kw: (
            (_ for _ in ()).throw(PermissionError())
            if p.name == ".env"
            else original(p, **kw)
        ),
    )
    with pytest.raises(SettingsError, match="cannot be read"):
        load_settings(tmp_path)
    with pytest.raises(SettingsError, match="explicit path"):
        Settings(tmp_path, {"PATH": "${HOME}/state"}).path("PATH")


def valid(tmp_path, **updates):
    values = dict(
        WCS_RESOURCE_STATE_DIR="./state",
        WCS_RESOURCE_IPV4_POOLS="10.1.0.0/16",
        WCS_RESOURCE_HOST_PORT_RANGES="20000-20002,20002-20004,20001",
        WCS_RESOURCE_DEFAULT_SUBNET_PREFIX="29",
    )
    values.update(updates)
    return Settings(tmp_path, values)


def test_normalization(tmp_path):
    settings = resource_settings(valid(tmp_path))
    assert settings.state_dir == tmp_path / "state"
    assert settings.port_ranges == ((20000, 20004),)
    assert settings.contains_port(20001)
    assert not settings.contains_port(19999)


@pytest.mark.parametrize(
    "key,value",
    [
        ("WCS_RESOURCE_STATE_DIR", ""),
        ("WCS_RESOURCE_IPV4_POOLS", None),
        ("WCS_RESOURCE_IPV4_POOLS", "10.1.0.1/16"),
        ("WCS_RESOURCE_IPV4_POOLS", "::/64"),
        ("WCS_RESOURCE_IPV4_POOLS", "10.1.0.0/16,10.1.0.0/24"),
        ("WCS_RESOURCE_HOST_PORT_RANGES", "0-5"),
        ("WCS_RESOURCE_HOST_PORT_RANGES", "1-65536"),
        ("WCS_RESOURCE_HOST_PORT_RANGES", "5-1"),
        ("WCS_RESOURCE_HOST_PORT_RANGES", ""),
        ("WCS_RESOURCE_DEFAULT_SUBNET_PREFIX", "31"),
        ("WCS_RESOURCE_DEFAULT_SUBNET_PREFIX", "8"),
    ],
)
def test_invalid_required(tmp_path, key, value):
    with pytest.raises(SettingsError):
        resource_settings(valid(tmp_path, **{key: value}))
