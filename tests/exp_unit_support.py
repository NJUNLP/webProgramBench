"""Injected dependencies for public-workspace tests, with scene-local data."""

from dataclasses import replace
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import Mock

import pytest
from render_support import fake_engine, settings, batch_factory, simple_model
from wcs_resource_manager import compose_render
from wcs_resource_manager import workspace as api
from wcs_resource_manager.observed import DockerInventory


@pytest.fixture
def registered(tmp_path, settings, fake_engine, batch_factory, monkeypatch):
    client, observation = fake_engine
    source = batch_factory({"zeta": simple_model()})
    directory = tmp_path / "experiment"
    data = compose_render.render_compose(source, directory, settings)
    client.images.get.return_value.id = client.images.get.return_value.attrs["Id"]
    connection = Mock()
    connection.environment = {}
    connection.client.return_value = client
    connection.run.return_value = CompletedProcess([], 0, b"worker testhash\n", b"")
    monkeypatch.setattr(api, "docker_connection", lambda: connection)
    monkeypatch.setattr(
        api, "collect_docker_inventory", lambda *_, **scope: observation["inventory"]
    )
    monkeypatch.setattr(api, "inspect_container", lambda _, name: next(
        (obj for obj in observation["inventory"].containers if obj["name"] == name), None
    ))
    monkeypatch.setattr(
        compose_render, "collect_docker_inventory", lambda *_, **scope: observation["inventory"]
    )
    return directory, settings, client, observation, data, connection


def populate(registered):
    directory, settings, client, observation, data, connection = registered
    from wcs_recipe.yaml_io import load_yaml

    model = load_yaml(directory / "zeta.compose.yaml")
    project = model["name"]
    container = {
        "id": "owned-container",
        "name": next(r["key"] for r in data["resources"] if r["kind"] == "container"),
        "project": project,
        "service": "worker",
        "workspace": str(directory),
        "state": "running",
        "health": "not_configured",
        "active": True,
        "oneoff": False,
        "image_id": client.images.get.return_value.id,
        "image_ref": model["services"]["worker"]["image"],
        "config_hash": "testhash",
        "networks": [],
        "mounts": [],
        "ports": [],
        "tmpfs": {},
    }
    network = {
        "id": "owned-network",
        "name": model["networks"]["net"]["name"],
        "logical_name": "net",
        "project": project,
        "workspace": str(directory),
        "driver": "bridge",
        "internal": False,
        "subnets": [model["networks"]["net"]["ipam"]["config"][0]],
        "endpoints": [],
    }
    observation["inventory"] = DockerInventory(
        {"id": "test-engine"}, (network,), (container,), ()
    )
    return container, network
