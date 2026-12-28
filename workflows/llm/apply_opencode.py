"""Standalone container helper; only safe summaries go to stdout/stderr."""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


KEY_ROOT = Path("/tmp/wcs-opencode-keys")
CAPABILITIES = ("reasoning", "tools", "temperature", "input", "output")


def key_path(provider, root=KEY_ROOT):
    return Path(root) / (hashlib.sha256(provider.encode()).hexdigest() + ".key")


def overlay(existing, declared):
    """Update declared leaves while retaining unrelated native request options."""
    result = deepcopy(existing)
    for key, value in declared.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = overlay(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def merge_config(existing, providers):
    result = deepcopy(existing)
    result.setdefault("$schema", "https://opencode.ai/config.json")
    result.setdefault("mcp", {}).setdefault("timeout", {})["execution"] = 300_000
    registered = result.setdefault("providers", {})
    for name, provider in providers.items():
        target = registered.setdefault(name, {})
        target["package"] = provider["package"]
        target.setdefault("settings", {}).update(provider["settings"])
        models = target.setdefault("models", {})
        for model_name, model in provider["models"].items():
            previous = models.setdefault(model_name, {})
            previous["modelID"] = model["modelID"]
            for field in ("settings", "body"):
                if field in model:
                    previous[field] = overlay(previous.get(field, {}), model[field])
            capabilities = previous.setdefault("capabilities", {})
            for field in CAPABILITIES:
                capabilities.pop(field, None)
            capabilities.update(model.get("capabilities", {}))
            if not capabilities:
                previous.pop("capabilities", None)
            previous.setdefault("limit", {}).update(model["limit"])
    return result


def write_changed(path, content):
    path = Path(path)
    if path.exists() and path.read_bytes() == content:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, 0o600)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return True


def apply(payload, config_path, *, key_root=KEY_ROOT):
    config_path = Path(config_path)
    existing = json.loads(config_path.read_text()) if config_path.exists() else {}
    providers = deepcopy(payload["providers"])
    managed = set(payload.get('managed_models', []))
    for name, provider in list(existing.get('providers', {}).items()):
        for model in list(provider.get('models', {})):
            if model in managed and model not in providers.get(name, {}).get('models', {}):
                del provider['models'][model]
        if managed and not provider.get('models') and name not in providers:
            del existing['providers'][name]
    for name, provider in providers.items():
        provider["settings"]["apiKey"] = "{file:" + str(key_path(name, key_root)) + "}"
    updated = merge_config(existing, providers)
    content = (json.dumps(updated, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    credentials_changed = False
    for name, key in payload["keys"].items():
        credentials_changed = write_changed(key_path(name, key_root), key.encode()) or credentials_changed
    changed = write_changed(config_path, content)
    return {
        "config": str(config_path),
        "providers": {name: list(provider["models"]) for name, provider in providers.items()},
        "changed": changed,
        "credentials_changed": credentials_changed,
    }


def inspect_native():
    def native(*argv):
        process = subprocess.run(["opencode", *argv], capture_output=True, text=True)
        if process.returncode:
            raise ValueError("OpenCode native configuration check failed")
        return json.loads(process.stdout)

    # V2 debug config returns parsed configuration documents, not one merged
    # config. Model discovery supplies the actual effective runtime settings.
    # Both commands expand credentials: keep raw responses in memory only.
    documents = [entry for entry in native("debug", "config") if entry["type"] == "document"]
    configured = {name for entry in documents for name in entry["info"].get("providers", {})}
    models = native("api", "--standalone", "model.list")["data"]
    projected = {}
    for model in models:
        name = model["providerID"]
        if name not in configured:
            continue
        provider = projected.setdefault(name, {
            "package": model.get("package"),
            "base_url": model.get("settings", {}).get("baseURL"),
            "key_configured": bool(model.get("settings", {}).get("apiKey")),
            "models": {},
        })
        provider["models"][model["id"]] = {field: model.get(field) for field in ("modelID", "limit", "capabilities")}
    sources = [{
        "path": entry["path"],
        "model": entry["info"].get("model"),
        "agents": {name: {"model": agent.get("model")} for name, agent in entry["info"].get("agents", {}).items()},
        "mcp": list(entry["info"].get("mcp", {}).get("servers", {})),
        "declared_capabilities": {name: {slug: model.get("capabilities", {}) for slug, model in provider.get("models", {}).items()} for name, provider in entry["info"].get("providers", {}).items()},
    } for entry in documents]
    return {"providers": projected, "documents": sources}


def main():
    try:
        if sys.argv[1] == "inspect":
            result = inspect_native()
        else:
            payload = json.loads(Path(sys.argv[1]).read_text())
            config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
            result = apply(payload, config_home / "opencode/opencode.json")
        print(json.dumps(result, ensure_ascii=False))
    except Exception as exc:
        # Avoid exception values from a parsed key-bearing payload or a native
        # subprocess. The source stays available to diagnose non-secret code.
        print(f"OpenCode provider configuration failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
