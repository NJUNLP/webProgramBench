"""Ephemeral model metadata and native OpenCode model configuration."""

from copy import deepcopy
import json
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener
from wcs_recipe.yaml_io import load_yaml
from wcs_cli import current_settings
from wcs_exp.models import resolve


MODELS_URL = "https://openrouter.ai/api/v1/models"
OPENCODE_PACKAGES = {
    "chat": "@opencode/ai/providers/openai-compatible",
    "responses": "@opencode/ai/providers/openai-compatible/responses",
    "anthropic": "@opencode/ai/providers/anthropic",
}


def first_model(providers):
    """Use declaration order across providers and their model keys."""
    return next((f'{provider}/{model}' for provider, settings in providers.items()
                 for model in settings.get('models', {})), None)


def default_model(directory, selected=None, *, index=0, preferred=None):
    experiment = load_yaml(Path(directory) / 'experiment.yaml')
    return resolve(experiment, current_settings()).default(selected, index=index, preferred=preferred)


def fetch_catalog(settings):
    proxy = (settings.values.get("WCS_PROXY_URL") or "").strip()
    opener = build_opener(ProxyHandler({"http": proxy, "https": proxy}) if proxy else ProxyHandler())
    try:
        with opener.open(Request(MODELS_URL, headers={"User-Agent": "WebCloneSuite/0.1"})) as response:
            result = json.load(response)
        return {item["id"]: item for item in result["data"]}
    except HTTPError as exc:
        raise ValueError(f"OpenRouter model directory request failed: HTTP {exc.code}") from None
    except (URLError, OSError, ValueError, KeyError, TypeError):
        raise ValueError("OpenRouter model directory could not be read") from None


def merge_metadata(base, overrides):
    result = deepcopy(base)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge_metadata(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def declarations(experiment, settings=None, *, api_formats=tuple(OPENCODE_PACKAGES)):
    providers = resolve(experiment, settings or current_settings()).providers
    return validate_declarations(providers, api_formats=api_formats)


def validate_declarations(providers, *, api_formats=tuple(OPENCODE_PACKAGES)):
    if not isinstance(providers, dict) or not providers:
        raise ValueError("experiment.yaml: models must reference at least one model")
    for name, provider in providers.items():
        if not isinstance(name, str) or not name or not isinstance(provider, dict):
            raise ValueError("providers: expected named provider objects")
        for field in ("base_url_env", "api_key_env"):
            if not isinstance(provider.get(field), str) or not provider[field].strip():
                raise ValueError(f"providers.{name}.{field}: expected a nonempty string")
        if provider.get("api", "chat") not in api_formats:
            raise ValueError(f"providers.{name}.api: expected {' or '.join(api_formats)}")
        models = provider.get("models")
        if not isinstance(models, dict) or not models:
            raise ValueError(f"providers.{name}.models: expected a nonempty mapping")
        for model_name, model in models.items():
            if not isinstance(model_name, str) or not model_name or not isinstance(model, dict):
                raise ValueError(f"providers.{name}.models: expected named model objects")
            if not isinstance(model.get("metadata_model"), str) or not model["metadata_model"]:
                raise ValueError(f"providers.{name}.models.{model_name}.metadata_model: required")
            if not isinstance(model.get("overrides", {}), dict):
                raise ValueError(f"providers.{name}.models.{model_name}.overrides: expected a mapping")
            if "modelID" in model and (not isinstance(model["modelID"], str) or not model["modelID"].strip()):
                raise ValueError(f"providers.{name}.models.{model_name}.modelID: expected a nonempty string")
            for field in ("settings", "body"):
                if field in model and not isinstance(model[field], dict):
                    raise ValueError(f"providers.{name}.models.{model_name}.{field}: expected a mapping")
    return providers


def model_capabilities(metadata, location):
    context = metadata.get("context_length")
    output = (metadata.get("top_provider") or {}).get("max_completion_tokens")
    for name, value in (("context_length", context), ("top_provider.max_completion_tokens", output)):
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ValueError(f"{location}: missing or invalid {name}; provide a metadata override")
    result = {"limit": {"context": context, "output": output}}
    capabilities = {}
    supported = metadata.get("supported_parameters")
    if isinstance(supported, list):
        capabilities.update(
            reasoning={"supported": bool({"reasoning", "reasoning_effort", "include_reasoning"}.intersection(supported))},
            tools="tools" in supported,
            temperature="temperature" in supported,
        )
    architecture = metadata.get("architecture") or {}
    for source, target in (("input_modalities", "input"), ("output_modalities", "output")):
        values = architecture.get(source)
        if isinstance(values, list):
            capabilities[target] = list(values)
    if capabilities:
        result["capabilities"] = capabilities
    return result


def compile_providers(providers, catalog, settings=None):
    settings = settings or current_settings()
    result = {}
    for name, provider in providers.items():
        models = {}
        for model_name, model in provider["models"].items():
            metadata_slug = model["metadata_model"]
            if metadata_slug not in catalog:
                raise ValueError(f"providers.{name}.models.{model_name}: OpenRouter model not found: {metadata_slug}")
            metadata = merge_metadata(catalog[metadata_slug], model.get("overrides", {}))
            native = model_capabilities(metadata, f"providers.{name}.models.{model_name}")
            native["modelID"] = model.get("modelID", model_name)
            for field in ("settings", "body"):
                if field in model:
                    native[field] = deepcopy(model[field])
            models[model_name] = native
        result[name] = {
            "package": OPENCODE_PACKAGES[provider.get("api", "chat")],
            "settings": {"baseURL": settings.require(provider["base_url_env"])},
            "models": models,
        }
    return result
