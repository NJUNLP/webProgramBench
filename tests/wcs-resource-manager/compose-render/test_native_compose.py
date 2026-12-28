"""Official Compose syntax integration; no real Engine objects are created."""

import hashlib

import pytest
from wcs_recipe import compose as native
from wcs_recipe.yaml_io import load_yaml
from wcs_resource_manager import allocation, compose_render
from wcs_resource_manager.ledger import ResourceError

from render_support import simple_model


@pytest.mark.parametrize("user", ["{{ auto }}", "1000:1000", "agent", "root", None])
def test_only_user_auto_uses_the_calling_host_identity(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch, user
):
    model = simple_model()
    if user is not None:
        model["services"]["worker"]["user"] = user
    monkeypatch.setattr(compose_render.os, "getuid", lambda: 2345)
    monkeypatch.setattr(compose_render.os, "getgid", lambda: 3456)
    result = compose_render.render_compose(batch_factory({"p": model}), tmp_path / "run", settings)
    concrete = load_yaml(tmp_path / "run/p.compose.yaml")
    worker = concrete["services"]["worker"]
    field = "p#/services/worker/user"
    if user == "{{ auto }}":
        assert worker["user"] == "2345:3456"
        assert result["assignments"][field] == "2345:3456"
    elif user is None:
        assert "user" not in worker and field not in result["assignments"]
    else:
        assert worker["user"] == user and field not in result["assignments"]


def test_native_short_ports_mount_options_and_literal_mappings(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch
):
    assets = tmp_path / "assets"
    assets.mkdir()
    model = simple_model()
    worker = model["services"]["worker"]
    worker["ports"] += [
        "127.0.0.1:20001-20002:81-82/tcp",
        "[::1]:20003:83/udp",
    ]
    worker["volumes"] = [f"{assets}:/assets:ro,z", "state:/state:ro,nocopy"]
    worker["labels"] = ["native.flag", "native.value=before=after", "native.$$key=literal"]
    worker["environment"] = [
        "SUBNET={{ ref:p#/networks/net/ipam/config/0/subnet }}",
        "LITERAL=$$WCS_NATIVE_TEST_VALUE=tail",
        "PRICE=$5",
        "EMPTY=",
    ]
    model["volumes"] = {"state": {}}
    model["networks"]["net"]["labels"] = ["native.network=before=after"]
    monkeypatch.setenv("WCS_NATIVE_TEST_VALUE", "must-not-be-inherited")
    result = compose_render.render_compose(
        batch_factory({"p": model}), tmp_path / "run", settings
    )
    concrete = load_yaml(tmp_path / "run/p.compose.yaml")
    worker = concrete["services"]["worker"]
    assert [(p["target"], p["published"], p["protocol"]) for p in worker["ports"]] == [
        (80, "20000", "tcp"), (81, "20001", "tcp"),
        (82, "20002", "tcp"), (83, "20003", "udp"),
    ]
    assert worker["ports"][-1]["host_ip"] == "::1"
    assert worker["volumes"][0]["read_only"]
    assert worker["volumes"][0]["bind"]["selinux"] == "z"
    assert worker["volumes"][1]["volume"]["nocopy"]
    assert worker["labels"]["native.flag"] == ""
    assert worker["labels"]["native.value"] == "before=after"
    assert worker["labels"]["native.$$key"] == "literal"
    assert concrete["networks"]["net"]["labels"]["native.network"] == "before=after"
    assert worker["environment"] == {
        "SUBNET": "10.240.0.0/29", "LITERAL": "$$WCS_NATIVE_TEST_VALUE=tail",
        "PRICE": "$5", "EMPTY": "",
    }
    assert "$$HOSTNAME" in worker["command"][-1]
    assert len([r for r in result["resources"] if r["kind"] == "host_port"]) == 4
    assert next(r["key"] for r in result["resources"] if r["kind"] == "bind_path") == str(assets)


def test_native_external_name_ref_preserves_the_single_provider(
    tmp_path, settings, fake_engine, batch_factory
):
    provider, consumer = simple_model(), simple_model()
    provider["services"]["worker"]["networks"]["net"]["ipv4_address"] = "{{ auto:2 }}"
    consumer["networks"]["net"] = {
        "external": True, "name": "{{ ref:provider#/networks/net/name }}",
    }
    consumer["services"]["worker"]["networks"]["net"]["ipv4_address"] = "{{ auto:3 }}"
    result = compose_render.render_compose(
        batch_factory({"consumer": consumer, "provider": provider}),
        tmp_path / "run", settings,
    )
    assert [p["group"] for p in result["projects"]] == ["consumer", "provider"]
    external = load_yaml(tmp_path / "run/consumer.compose.yaml")["networks"]["net"]
    created = load_yaml(tmp_path / "run/provider.compose.yaml")["networks"]["net"]
    assert external == {"external": True, "name": created["name"]}
    assert sum(r["kind"] == "subnet" for r in result["resources"]) == 1
    assert {r["attributes"]["address"] for r in result["resources"] if r["kind"] == "ip_address"} == {
        "10.240.0.2", "10.240.0.3",
    }


@pytest.mark.parametrize("invalid", ["networks-ref", "unknown-field"])
def test_official_schema_failure_has_no_lending_or_engine_inspection(
    tmp_path, settings, fake_engine, batch_factory, invalid
):
    model = simple_model()
    if invalid == "networks-ref":
        model["services"]["worker"]["networks"] = "{{ ref:p#/networks }}"
    else:
        model["services"]["worker"]["unknown_compose_option"] = True
    with pytest.raises(ResourceError) as exc:
        compose_render.render_compose(
            batch_factory({"p": model}), tmp_path / "run", settings
        )
    assert exc.value.code == "assembled_input_invalid"
    assert "docker compose config failed" in str(exc.value)
    assert not settings.path("WCS_RESOURCE_STATE_DIR").exists()
    assert not (tmp_path / "run").exists()
    fake_engine[0].images.get.assert_not_called()


def test_native_parser_uses_captured_bytes_and_the_same_fingerprint(
    tmp_path, batch_factory, monkeypatch
):
    source = batch_factory({"p": simple_model()})
    snapshot = (source / "experiment.yaml").read_bytes()
    path = source / "p.compose.yaml"
    captured = path.read_bytes()
    original = allocation.compose_config

    def change_source(files, **kwargs):
        assert files == ["-"] and kwargs["content"] == captured
        path.write_text("services: {}\n")
        return original(files, **kwargs)

    monkeypatch.setattr(allocation, "compose_config", change_source)
    models, fingerprint, captured_snapshot = allocation.read_batch(source, tmp_path / "run")
    assert captured_snapshot == snapshot
    assert models["p"]["services"]["worker"]["image"] == "busybox:1.36"
    assert fingerprint == hashlib.sha256(snapshot + b"\0p\0" + captured).hexdigest()


def test_docker_unavailable_has_no_custom_parser_fallback(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch
):
    source = batch_factory({"p": simple_model()})

    def unavailable(*args, **kwargs):
        raise FileNotFoundError("Docker CLI missing")

    monkeypatch.setattr(native.subprocess, "run", unavailable)
    with pytest.raises(ResourceError) as exc:
        compose_render.render_compose(source, tmp_path / "run", settings)
    assert exc.value.code == "assembled_input_invalid"
    assert "docker compose CLI is required" in str(exc.value)
    assert not settings.path("WCS_RESOURCE_STATE_DIR").exists()


def test_bare_environment_is_not_inherited_by_mapping_conversion(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch
):
    model = simple_model()
    model["services"]["worker"]["environment"] = ["WCS_NATIVE_TEST_INHERITED"]
    monkeypatch.setenv("WCS_NATIVE_TEST_INHERITED", "must-not-be-inherited")
    with pytest.raises(ResourceError) as exc:
        compose_render.render_compose(
            batch_factory({"p": model}), tmp_path / "run", settings
        )
    assert exc.value.code == "uncertain_resource"
    assert "implicit host environment" in str(exc.value)
    assert not (tmp_path / "run").exists()
