"""File I/O and SOP endpoint normalization shared by static stages."""

from pathlib import Path
import json
import os
import tempfile

import yaml

IGNORED_METHODS = {"HEAD", "OPTIONS"}


def has_json(path):
    """Optional website adaptation inputs may be absent or deliberately empty."""
    path = Path(path)
    return path.is_file() and bool(path.read_text(encoding="utf-8").strip())


def load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read JSON {path}: {exc}") from exc


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def load_yaml(path):
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def write_yaml(path, value):
    Path(path).write_text(yaml.safe_dump(value, allow_unicode=True, sort_keys=False), encoding="utf-8")


def normalize_endpoints(data):
    """Expand method(s), drop HEAD/OPTIONS, retain all exported route metadata."""
    normalized = []
    removed = {"HEAD": 0, "OPTIONS": 0}
    for endpoint in data["endpoints"]:
        methods = ([endpoint["method"]] if endpoint.get("method") else []) + endpoint.get("methods", [])
        methods = list(dict.fromkeys(method.strip().upper() for method in methods))
        for method in IGNORED_METHODS:
            removed[method] += int(method in methods)
        for method in methods:
            if method not in IGNORED_METHODS:
                item = dict(endpoint)
                item.pop("methods", None)
                item["method"] = method
                normalized.append(item)
    return {**data, "endpoints": normalized}, removed
