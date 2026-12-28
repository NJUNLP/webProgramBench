"""Runtime proxy projection uses native Compose parsing and per-batch freezing."""

import json
import subprocess

import pytest
from render_support import simple_model
from wcs_cli import Settings
from wcs_recipe.yaml_io import load_yaml
from wcs_resource_manager.compose_render import render_compose
from wcs_resource_manager.ledger import ResourceError


def configured(settings, **updates):
    return Settings(settings.cwd, {**settings.values, **updates})


def test_proxy_defaults_overrides_bypass_and_literal_dollars(
    tmp_path, settings, fake_engine, batch_factory
):
    model = simple_model()
    worker = model["services"]["worker"]
    worker["hostname"] = "analysis-host"
    worker["networks"]["net"]["aliases"] = ["analysis-alias"]
    worker["environment"].update(
        HTTP_PROXY="",
        https_proxy="http://service-proxy:7890",
        NO_PROXY=".service.internal",
        no_proxy="another.internal",
    )
    source = batch_factory({"zeta": model, "alpha": simple_model()})
    proxy_url = "http://test-user:literal-$SECRET@proxy.example:7890"
    render_compose(
        source,
        tmp_path / "run",
        configured(
            settings,
            WCS_PROXY_URL=proxy_url,
            WCS_NO_PROXY=" .work.internal, .work.internal ",
        ),
    )
    left = load_yaml(tmp_path / "run/zeta.compose.yaml")["services"]["worker"]
    right = load_yaml(tmp_path / "run/alpha.compose.yaml")["services"]["worker"]
    assert left["environment"]["HTTP_PROXY"] == left["environment"]["http_proxy"] == ""
    assert (
        left["environment"]["HTTPS_PROXY"]
        == left["environment"]["https_proxy"]
        == "http://service-proxy:7890"
    )
    assert right["environment"]["HTTP_PROXY"] == proxy_url.replace("$", "$$")
    for service in (left, right):
        env = service["environment"]
        assert env["NO_PROXY"] == env["no_proxy"]
        bypass = env["NO_PROXY"].split(",")
        assert len(bypass) == len(set(bypass))
        assert {
            "localhost",
            "127.0.0.1",
            "::1",
            ".test",
            "worker",
            "analysis-host",
            "analysis-alias",
            ".work.internal",
            left["networks"]["net"]["ipv4_address"],
            right["networks"]["net"]["ipv4_address"],
        } <= set(bypass)
    assert {".service.internal", "another.internal"} <= set(
        left["environment"]["NO_PROXY"].split(",")
    )
    native = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            "-f",
            str(tmp_path / "run/alpha.compose.yaml"),
            "config",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert (
        json.loads(native.stdout)["services"]["worker"]["environment"]["HTTP_PROXY"]
        == proxy_url.replace("$", "$$")
    )


def test_proxy_is_frozen_per_batch_and_release_ignores_current_proxy(
    tmp_path, settings, fake_engine, batch_factory
):
    from wcs_resource_manager.compose_render import release_compose

    source = batch_factory()
    first = configured(settings, WCS_PROXY_URL="http://first.example:7890")
    second = configured(settings, WCS_PROXY_URL="http://second.example:7890")
    render_compose(source, tmp_path / "first", first)
    assert render_compose(source, tmp_path / "first", first)["reused"]
    for changed in (
        second,
        settings,
        configured(first, WCS_NO_PROXY=".extra.internal"),
    ):
        with pytest.raises(ResourceError) as error:
            render_compose(source, tmp_path / "first", changed)
        assert error.value.code == "render_input_mismatch"
    # Both batches share one allocation policy and ledger.
    render_compose(source, tmp_path / "second", second)
    release_compose(tmp_path / "first", second)
    release_compose(tmp_path / "second", settings)


def test_disabled_proxy_preserves_service_environment_and_ignores_shell(
    tmp_path, settings, fake_engine, batch_factory, monkeypatch
):
    monkeypatch.setenv("WCS_PROXY_URL", "http://ambient.example:7890")
    model = simple_model()
    model["services"]["worker"]["environment"]["http_proxy"] = (
        "http://explicit.example:7890"
    )
    source = batch_factory({"zeta": model})
    render_compose(
        source, tmp_path / "run", configured(settings, WCS_NO_PROXY=".unused.internal")
    )
    environment = load_yaml(tmp_path / "run/zeta.compose.yaml")["services"]["worker"][
        "environment"
    ]
    assert environment == model["services"]["worker"]["environment"]
