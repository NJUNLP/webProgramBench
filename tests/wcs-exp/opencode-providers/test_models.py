"""Pure provider adaptation; no Prefect services, Docker objects or LLM calls."""

from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import sys
from urllib.error import HTTPError

import pytest
from wcs_cli import Settings
from wcs_recipe.yaml_io import load_yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO))
from workflows.llm import openrouter as models
from workflows.llm import apply_opencode as target


@pytest.fixture(autouse=True)
def model_settings(tmp_path):
    from wcs_cli.settings import invocation_settings
    from wcs_recipe.yaml_io import dump_yaml
    root = tmp_path / 'settings'
    (root / 'experiments').mkdir(parents=True)
    (root / 'experiments/models.yaml').write_text(dump_yaml(load_yaml(HERE / 'inputs/models.yaml')))
    settings = Settings(root, {'GATEWAY_A_URL': 'https://gateway-a.example/v1', 'GATEWAY_B_URL': 'https://gateway-b.example/v1'})
    token = invocation_settings.set(settings)
    try:
        yield settings
    finally:
        invocation_settings.reset(token)


def inputs():
    providers = models.declarations(load_yaml(HERE / "inputs/experiment.yaml"))
    catalog = {item["id"]: item for item in json.loads((HERE / "inputs/catalog.json").read_text())["data"]}
    return providers, catalog


def test_multiple_providers_actual_aliases_override_and_protocol():
    providers, catalog = inputs()
    native = models.compile_providers(providers, catalog)
    assert list(native) == ["gateway-a", "gateway-b"]
    assert native["gateway-a"]["package"] == "@opencode/ai/providers/openai-compatible"
    assert native["gateway-b"]["package"] == "@opencode/ai/providers/openai-compatible/responses"
    a = native["gateway-a"]["models"]["internal-model"]
    b = native["gateway-b"]["models"]["response-model"]
    assert a["limit"] == {"context": 16000, "output": 4096}
    assert b["limit"]["context"] == 32768
    assert a["capabilities"] == {"tools": True, "reasoning": {"supported": True}, "temperature": True, "input": ["text", "image"], "output": ["text"]}
    assert "example/model" not in native["gateway-a"]["models"]
    assert "cost" not in a and "settings" not in a
    assert native["gateway-a"]["models"]["other-model"] == {"modelID": "other-model", "limit": {"context": 16384, "output": 2048}}
    assert catalog["example/model"]["context_length"] == 32768
    providers["gateway-a"].pop("api", None)
    assert models.compile_providers(providers, catalog)["gateway-a"]["package"] == native["gateway-a"]["package"]


def test_aliases_share_request_slug_with_independent_native_parameters():
    providers, catalog = inputs()
    original = deepcopy(providers)
    native = models.compile_providers(providers, catalog)
    aliases = native["gateway-a"]["models"]
    think, direct = aliases["deepseek-think"], aliases["deepseek-direct"]
    assert think["modelID"] == direct["modelID"] == "internal-deepseek"
    assert think["limit"] == direct["limit"]
    assert think["settings"] == {"encoding": "none"}
    assert "settings" not in direct
    assert think["body"] == {"temperature": 1, "thinking": {"type": "enabled"}, "reasoning_effort": "max"}
    assert direct["body"] == {"temperature": 0, "thinking": {"type": "disabled"}}
    assert aliases["internal-model"]["modelID"] == "internal-model"
    think["body"]["thinking"]["type"] = "changed"
    assert providers == original


def test_anthropic_uses_native_package_and_preserves_model_options():
    providers, catalog = inputs()
    provider = providers["gateway-a"]
    provider["api"] = "anthropic"
    provider["models"]["internal-model"]["body"] = {"max_tokens": 4096}
    native = models.compile_providers(models.validate_declarations(providers), catalog)["gateway-a"]
    assert native["package"] == "@opencode/ai/providers/anthropic"
    assert native["models"]["internal-model"]["body"] == {"max_tokens": 4096}


@pytest.mark.parametrize(("field", "value"), [("modelID", ""), ("modelID", 1), ("settings", []), ("body", None)])
def test_invalid_alias_fields_fail_before_applying(field, value):
    providers, _ = inputs()
    providers["gateway-a"]["models"]["deepseek-think"][field] = value
    with pytest.raises(ValueError, match=field):
        models.validate_declarations(providers)


def test_alias_updates_preserve_unrelated_options_and_other_alias(tmp_path):
    providers, catalog = inputs()
    native = models.compile_providers(providers, catalog)
    existing = {"model": "gateway-a/deepseek-direct", "providers": {"gateway-a": {"models": {
        "deepseek-think": {"modelID": "old", "settings": {"encoding": "gzip", "seed": 42},
                           "body": {"temperature": 0.5, "thinking": {"type": "disabled", "extra": True}, "metadata": {"keep": True}},
                           "headers": {"x-test": "keep"}, "variants": [{"id": "keep", "settings": {"topP": 0.9}}]},
    }}}}
    path = tmp_path / "opencode.json"
    path.write_text(json.dumps(existing))
    payload = {"providers": native, "keys": {name: "test-only-" + name for name in native}}
    assert target.apply(payload, path, key_root=tmp_path / "keys")["changed"]
    first = path.read_bytes()
    assert not target.apply(payload, path, key_root=tmp_path / "keys")["changed"]
    assert path.read_bytes() == first
    configured = json.loads(first)
    assert configured["model"] == existing["model"]
    assert configured["mcp"]["timeout"] == {"execution": 300_000}
    aliases = configured["providers"]["gateway-a"]["models"]
    think = aliases["deepseek-think"]
    assert think["modelID"] == "internal-deepseek"
    assert think["settings"] == {"encoding": "none", "seed": 42}
    assert think["body"] == {"temperature": 1, "thinking": {"type": "enabled", "extra": True}, "reasoning_effort": "max", "metadata": {"keep": True}}
    for field in ("headers", "variants"):
        assert think[field] == existing["providers"]["gateway-a"]["models"]["deepseek-think"][field]
    direct = deepcopy(aliases["deepseek-direct"])
    payload["providers"]["gateway-a"]["models"]["deepseek-think"]["body"]["temperature"] = 0.8
    assert target.apply(payload, path, key_root=tmp_path / "keys")["changed"]
    updated = json.loads(path.read_bytes())["providers"]["gateway-a"]["models"]
    assert updated["deepseek-think"]["body"]["temperature"] == 0.8
    assert updated["deepseek-direct"] == direct
    # Dropping an explicit modelID reverts routing to the map key.
    providers["gateway-a"]["models"]["deepseek-think"].pop("modelID")
    reset = target.merge_config(configured, models.compile_providers(providers, catalog))
    assert reset["providers"]["gateway-a"]["models"]["deepseek-think"]["modelID"] == "deepseek-think"


def test_recursive_override_lists_and_null():
    base = {"nested": {"a": 1, "b": [1, 2]}, "nullable": "old"}
    result = models.merge_metadata(base, {"nested": {"b": [3]}, "nullable": None})
    assert result == {"nested": {"a": 1, "b": [3]}, "nullable": None}
    assert base["nested"]["b"] == [1, 2]


@pytest.mark.parametrize("field", ["context_length", "top_provider"])
def test_missing_required_capability_is_actionable(field):
    providers, catalog = inputs()
    catalog["example/model"].pop(field)
    if field == "context_length":
        providers["gateway-a"]["models"]["internal-model"].pop("overrides")
    with pytest.raises(ValueError, match="provide a metadata override"):
        models.compile_providers(providers, catalog)


def test_absent_slug_and_invalid_protocol():
    providers, catalog = inputs()
    with pytest.raises(ValueError, match="OpenRouter model not found"):
        models.compile_providers(providers, {})
    providers["gateway-a"]["api"] = "invalid"
    with pytest.raises(ValueError, match="chat or responses"):
        models.validate_declarations(providers)


def test_lookup_has_no_cross_execution_cache_and_explicit_proxy(monkeypatch, tmp_path):
    calls = []
    _, catalog = inputs()

    class Response:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def read(self): return json.dumps({"data": list(catalog.values())}).encode()

    class Opener:
        def open(self, request):
            calls.append(request.full_url)
            assert not request.has_header("Authorization")
            return Response()

    handlers = []
    monkeypatch.setattr(models, "build_opener", lambda handler: handlers.append(handler) or Opener())
    settings = Settings(tmp_path, {"WCS_PROXY_URL": "http://proxy.example:7890"})
    assert models.fetch_catalog(settings) == catalog
    assert models.fetch_catalog(settings) == catalog
    assert len(calls) == 2
    assert handlers[0].proxies == {"http": "http://proxy.example:7890", "https": "http://proxy.example:7890"}


def test_metadata_http_failure_has_no_cached_fallback(monkeypatch, tmp_path):
    class Failed:
        def open(self, request):
            raise HTTPError(request.full_url, 503, "Unavailable", {}, None)
    monkeypatch.setattr(models, "build_opener", lambda *_: Failed())
    with pytest.raises(ValueError, match="HTTP 503"):
        models.fetch_catalog(Settings(tmp_path, {}))


def test_idempotent_merge_preserves_unrelated_fields_and_removes_stale_capability(tmp_path):
    providers, catalog = inputs()
    native = models.compile_providers(providers, catalog)
    existing = {
        "model": "keep/model", "agents": {"custom": {"model": "keep/agent"}, "title": {"model": "keep/title"}},
        "mcp": {
            "timeout": {"startup": 45_000, "catalog": 60_000, "execution": 43_200_000},
            "servers": {"keep": {"type": "local", "command": ["true"], "disabled": True}},
        },
        "permissions": {"edit": "ask"},
        "providers": {
            "unrelated": {"models": {"other": {}}},
            "gateway-a": {"name": "Keep name", "headers": {"x-custom": "keep"}, "settings": {"encoding": "none"}, "models": {
                "unlisted": {"name": "keep"},
                "internal-model": {"settings": {"reasoningEffort": "high"}, "limit": {"input": 123}},
                "other-model": {"capabilities": {"reasoning": {"supported": True}, "temperature": True}},
            }},
        },
    }
    path = tmp_path / "opencode.json"
    path.write_text(json.dumps(existing))
    payload = {"providers": native, "keys": {name: "test-only-" + name for name in native}}
    first = target.apply(payload, path, key_root=tmp_path / "keys")
    frozen = path.read_bytes()
    mtime = path.stat().st_mtime_ns
    second = target.apply(payload, path, key_root=tmp_path / "keys")
    assert first["changed"] and not second["changed"] and not second["credentials_changed"]
    assert path.read_bytes() == frozen and path.stat().st_mtime_ns == mtime
    config = json.loads(frozen)
    for field in ("model", "agents", "permissions"):
        assert config[field] == existing[field]
    assert config["mcp"]["servers"] == existing["mcp"]["servers"]
    assert config["mcp"]["timeout"] == {"startup": 45_000, "catalog": 60_000, "execution": 300_000}
    a = config["providers"]["gateway-a"]
    assert a["headers"] == {"x-custom": "keep"}
    assert a["settings"]["encoding"] == "none"
    assert a["models"]["internal-model"]["settings"] == {"reasoningEffort": "high"}
    assert a["models"]["internal-model"]["limit"]["input"] == 123
    assert "capabilities" not in a["models"]["other-model"]
    assert config["providers"]["unrelated"] == existing["providers"]["unrelated"]
    assert "test-only-gateway-a" not in path.read_text()
    payload["keys"]["gateway-a"] = "test-only-rotated"
    assert target.apply(payload, path, key_root=tmp_path / "keys")["credentials_changed"]
    assert path.read_bytes() == frozen
    assert target.key_path("gateway-a", tmp_path / "keys").read_text() == "test-only-rotated"
    assert target.key_path("gateway-a", tmp_path / "keys").stat().st_mode & 0o777 == 0o600


def test_invalid_existing_json_does_not_overwrite_or_create_credentials(tmp_path):
    providers, catalog = inputs()
    path = tmp_path / "opencode.json"
    path.write_text("invalid JSON")
    with pytest.raises(json.JSONDecodeError):
        target.apply({"providers": models.compile_providers(providers, catalog), "keys": {"gateway-a": "test-key"}}, path, key_root=tmp_path / "keys")
    assert path.read_text() == "invalid JSON" and not (tmp_path / "keys").exists()
