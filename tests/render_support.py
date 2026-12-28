"""Injected Engine and generated batch mechanics; files stay in each scene."""

from unittest.mock import Mock

import pytest
from wcs_cli import Settings
from wcs_recipe.yaml_io import dump_yaml
from wcs_resource_manager import compose_render
from wcs_resource_manager.observed import DockerInventory


def simple_model():
    return {
        "services": {
            "worker": {
                "image": "busybox:1.36",
                "command": ["sh", "-c", "echo $$HOSTNAME; exec sleep infinity"],
                "environment": {"SECRET": "example-never-persist-business-environment"},
                "networks": {"net": {"ipv4_address": "{{ auto }}"}},
                "ports": [
                    {"target": 80, "published": "{{ auto }}", "host_ip": "127.0.0.1"}
                ],
            }
        },
        "networks": {
            "net": {
                "name": "{{ auto }}",
                "ipam": {"config": [{"subnet": "{{ auto }}", "gateway": "{{ auto }}"}]},
            }
        },
    }


@pytest.fixture
def fake_engine(monkeypatch):
    client = Mock()
    client.api.base_url = "http+docker://localhost"
    client.info.return_value = {"ID": "test-engine"}
    client.images.get.return_value.attrs = {
        "Id": "sha256:" + "a" * 64,
        "RepoDigests": [],
        "Config": {"Volumes": {}},
    }
    monkeypatch.setattr(compose_render, "_client", lambda: client)
    observation = {"inventory": DockerInventory({"id": "test-engine"}, (), (), ())}

    def observe(engine, *, names, labels, container_filters):
        assert engine is client and names is not None and labels
        return observation["inventory"]

    monkeypatch.setattr(compose_render, "collect_docker_inventory", observe)
    return client, observation


@pytest.fixture
def settings(tmp_path):
    return Settings(
        tmp_path,
        {
            "WCS_RESOURCE_STATE_DIR": "state",
            "WCS_RESOURCE_IPV4_POOLS": "10.240.0.0/16",
            "WCS_RESOURCE_HOST_PORT_RANGES": "20000-20010",
            "WCS_RESOURCE_DEFAULT_SUBNET_PREFIX": "29",
        },
    )


@pytest.fixture
def batch_factory(tmp_path):
    def create(models=None, name="assembled"):
        models = models or {"zeta": simple_model(), "alpha": simple_model()}
        source = tmp_path / name
        source.mkdir()
        (source / "experiment.yaml").write_text(
            dump_yaml({"projects": {g: ["source-no-longer-needed"] for g in models}})
        )
        for group, model in models.items():
            (source / (group + ".compose.yaml")).write_text(dump_yaml(model))
        return source

    return create
