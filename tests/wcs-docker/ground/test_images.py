import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from docker.errors import APIError, ImageNotFound
import pytest
import image_support as images


@pytest.fixture
def engine(monkeypatch):
    entries = {}

    def get(key):
        if key not in entries:
            raise ImageNotFound(key)
        return entries[key]

    def remove(key, **kwargs):
        get(key)
        del entries[key]

    collection = SimpleNamespace(
        get=Mock(side_effect=get), remove=Mock(side_effect=remove)
    )
    client = SimpleNamespace(images=collection, close=Mock())
    monkeypatch.setattr(
        images,
        "docker_connection",
        lambda: SimpleNamespace(client=lambda: client, environment={}),
    )
    monkeypatch.setattr(
        images.subprocess,
        "run",
        Mock(
            return_value=SimpleNamespace(
                stdout=json.dumps({"services": {"app": {"image": "fixture/app:dev"}}})
            )
        ),
    )
    return entries, collection


def image():
    return SimpleNamespace(id="sha256:fixture")


def test_existing_fixture_is_reused_then_removed_without_build_record(
    tmp_path, monkeypatch, engine
):
    entries, collection = engine
    entries["fixture/app:dev"] = image()
    build = Mock()
    monkeypatch.setattr(images, "_stream", build)
    builds = [(tmp_path / "compose.build.yaml", "app")]
    images.ensure_images(tmp_path, builds)
    build.assert_not_called()
    collection.remove.assert_not_called()
    images.remove_test_images(builds)
    assert not entries


@pytest.mark.parametrize("failed", [False, True])
def test_missing_image_builds_once_and_cleans_even_partial_success(
    tmp_path, monkeypatch, engine, failed
):
    entries, collection = engine

    def build(*args):
        entries["fixture/app:dev"] = image()
        if failed:
            raise subprocess.CalledProcessError(1, ["docker", "compose", "build"])

    stream = Mock(side_effect=build)
    monkeypatch.setattr(images, "_stream", stream)
    if failed:
        with pytest.raises(subprocess.CalledProcessError):
            images.ensure_images(tmp_path, [(tmp_path / "compose.build.yaml", "app")])
    else:
        images.ensure_images(tmp_path, [(tmp_path / "compose.build.yaml", "app")])
    stream.assert_called_once()
    builds = [(tmp_path / "compose.build.yaml", "app")]
    images.remove_test_images(builds)
    collection.remove.assert_called_once_with(
        "fixture/app:dev", force=False, noprune=True
    )
    images.remove_test_images(builds)
    assert not entries


def test_failed_build_without_image_stops_and_cleanup_is_idempotent(
    tmp_path, monkeypatch, engine
):
    monkeypatch.setattr(
        images,
        "_stream",
        Mock(side_effect=subprocess.CalledProcessError(1, ["docker"])),
    )
    with pytest.raises(subprocess.CalledProcessError):
        images.ensure_images(tmp_path, [(tmp_path / "compose.build.yaml", "app")])
    images.remove_test_images([(tmp_path / "compose.build.yaml", "app")])
    assert not engine[0]


def test_missing_external_dependency_is_pulled(tmp_path, monkeypatch, engine):
    stream = Mock()
    monkeypatch.setattr(images, "_stream", stream)
    images.ensure_images(tmp_path, [], pulls=["postgres:18-bookworm"])
    assert stream.call_args.args[1] == ["image", "pull", "postgres:18-bookworm"]


def test_in_use_image_is_not_forced_and_can_be_retried(tmp_path, engine):
    entries, collection = engine
    entries["fixture/app:dev"] = image()
    builds = [(tmp_path / "compose.build.yaml", "app")]
    remove = collection.remove.side_effect
    collection.remove.side_effect = APIError("image is referenced by a container")
    with pytest.raises(RuntimeError, match="reset.py -f"):
        images.remove_test_images(builds)
    assert "fixture/app:dev" in entries
    assert collection.remove.call_args.kwargs["force"] is False
    collection.remove.side_effect = remove
    images.remove_test_images(builds)
    assert not entries


@pytest.mark.parametrize("scenario", ["ground", "vnc"])
def test_reset_only_removes_fixture_images_even_without_prior_setup(
    tmp_path, monkeypatch, engine, scenario
):
    scene = Path(__file__).parent.parent / scenario

    def load(name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    support = load("image_reset_support_" + scenario, scene / "support.py")
    monkeypatch.setitem(sys.modules, "support", support)
    reset = load("image_reset_" + scenario, scene / "reset.py")
    output = tmp_path / "output"
    output.mkdir()
    (output / "result.json").write_text("{}")
    for key, value in {
        "SCENE": tmp_path,
        "OUTPUT": output,
        "WORK": output / "run",
        "EXPERIMENT": output / "run/experiment",
    }.items():
        monkeypatch.setattr(reset, key, value, raising=False)
    entries, collection = engine
    tags = {
        "wcs/ground:0.1.0",
        "wcs/vnc:0.1.0",
        "wcs/test-ground-site:0.1.0",
        "postgres:18-bookworm",
    }
    entries.update({tag: image() for tag in tags})
    images.subprocess.run.return_value.stdout = json.dumps(
        {"services": {"site": {"image": "wcs/test-ground-site:0.1.0"}}}
    )
    reset.reset()
    assert not output.exists() and set(entries) == tags
    reset.reset(remove_images=True)
    reset.reset(remove_images=True)
    removed = {"wcs/test-ground-site:0.1.0"} if scenario == "ground" else set()
    assert set(entries) == tags - removed
    assert {call.args[0] for call in collection.remove.call_args_list} == removed


def test_real_compose_build_and_cleanup_obey_container_references(tmp_path):
    """A tiny scratch image exercises the real build path without downloads."""
    connection = images.docker_connection()
    client = connection.client()
    tag = "wcs/test-image-lifecycle:" + uuid4().hex
    container = None
    try:
        (tmp_path / "Dockerfile").write_text("FROM scratch\nCOPY proof /proof\n")
        (tmp_path / "proof").write_text("scene-owned image\n")
        compose = tmp_path / "compose.build.yaml"
        compose.write_text(
            json.dumps(
                {
                    "services": {
                        "app": {"image": tag, "build": {"context": str(tmp_path)}}
                    }
                }
            )
        )
        builds = [(compose, "app")]
        images.ensure_images(tmp_path, builds)
        identity = client.images.get(tag).id
        images.ensure_images(tmp_path, builds)
        assert client.images.get(tag).id == identity
        container = client.containers.create(tag, command=["/proof"])
        with pytest.raises(RuntimeError):
            images.remove_test_images(builds)
        assert client.containers.get(container.id).status == "created"
        container.remove()
        container = None
        images.remove_test_images(builds)
        with pytest.raises(ImageNotFound):
            client.images.get(tag)
        images.remove_test_images(builds)
    finally:
        if container is not None:
            container.remove()
        if (tmp_path / "compose.build.yaml").exists():
            images.remove_test_images([(tmp_path / "compose.build.yaml", "app")])
        client.close()
