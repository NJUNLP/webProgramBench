#!/usr/bin/env python3
"""Export Plane endpoints from Django's native URL resolver registry.

Django's URL registry owns route enumeration. Plane registers three kinds of
callbacks:

* class-based views built with ``View.as_view()`` (``view_class`` is set);
  their HTTP verbs come from the handlers actually implemented in the class
  MRO, exactly as ``View.dispatch`` resolves them, and are intersected with
  the per-route ``http_method_names`` that ``as_view()`` recorded in the
  callback's ``initkwargs``;
* DRF ViewSets registered by ``DefaultRouter`` (``actions`` maps HTTP verbs to
  the action method names selected for that route);
* plain function callbacks outside DRF (the API health check and robots.txt).

DRF's format-suffix variants (``<drf_format_suffix:format>`` and the
``(?P<format>[a-z0-9]+)`` regex routes) address the same resource with an
alternate representation, so they normalize onto the base path and their verbs
are merged. Parameter converters are normalized to ``:name`` for the benchmark
contract, while the untouched native route pattern, route name, lookup string
and default arguments are preserved in each row.

Only stdout carries the JSON document; diagnostics never mix into it.
"""

import datetime
import inspect
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, "/code")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "plane.settings.production")

import django  # noqa: E402

django.setup()

from django.urls import URLPattern, URLResolver, get_resolver  # noqa: E402

WEBSITE_ID = "plane"

# The Live service is a separate Express application behind the same entry
# proxy.  Its compiled entry point writes an immutable manifest from the native
# @plane/decorators registry into a private volume shared with this API
# service.  The exporter never guesses routes from filenames and fails closed if
# the manifest is missing, empty, or inconsistent.
LIVE_MANIFEST = Path(
    os.environ.get(
        "WCS_LIVE_ROUTES_MANIFEST", "/var/lib/wcs/live-routes/live-routes.json"
    )
)
LIVE_MANIFEST_TIMEOUT = float(os.environ.get("WCS_LIVE_ROUTES_TIMEOUT", "60"))

# Plain function callbacks that are not DRF views. Django dispatches any HTTP
# method to a bare function view, and these two do not restrict it with
# require_http_methods, so every method answered by the resolver is listed.
# Anything else is a bug in the adapter and fails the export instead of
# guessing methods.
FUNCTION_METHODS = {
    "health_check": ["DELETE", "GET", "PATCH", "POST", "PUT"],
    "robots_txt": ["DELETE", "GET", "PATCH", "POST", "PUT"],
}

_EXCLUDED_VERBS = {"head", "options", "trace"}

_CONVERTER = re.compile(r"<(?:(?P<converter>[a-z_]+):)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)>")
_DRF_FORMAT_SUFFIX = re.compile(r"/?<drf_format_suffix:format>")
_REGEX_FORMAT_SUFFIX = re.compile(r"\\?\.\(\?P<format>\[a-z0-9\]\+\)/\?")
_REGEX_NAMED_GROUP = re.compile(r"\(\?P<(?P<name>[A-Za-z_][A-Za-z0-9_]*)>\[\^?/\.\]\+\)")


def _normalize_path(route: str) -> str:
    path = route.replace("\\/", "/")
    path = path.replace("^", "").replace("$", "")
    path = _DRF_FORMAT_SUFFIX.sub("", path)
    path = _REGEX_FORMAT_SUFFIX.sub("/", path)
    path = _REGEX_NAMED_GROUP.sub(r":\1", path)
    path = _CONVERTER.sub(lambda match: ":" + match.group("name"), path)
    path = re.sub(r"/{2,}", "/", path)
    if any(token in path for token in ("(?", "[", "]", "|", "*", "+")):
        raise ValueError(f"cannot safely normalize Django route: {route!r}")
    return "/" + path.lstrip("/")


def _walk(patterns, prefix=""):
    for pattern in patterns:
        route = prefix + str(pattern.pattern)
        if isinstance(pattern, URLResolver):
            yield from _walk(pattern.url_patterns, route)
        elif isinstance(pattern, URLPattern):
            yield pattern, route


def _methods(pattern) -> list:
    callback = pattern.callback

    actions = getattr(callback, "actions", None)
    if actions is not None:
        methods = sorted({verb.upper() for verb in actions if verb.lower() not in _EXCLUDED_VERBS})
        if methods:
            return methods

    view_class = getattr(callback, "view_class", None) or getattr(callback, "cls", None)
    if view_class is not None:
        names = list(getattr(view_class, "http_method_names", []) or [])
        # ``View.as_view(http_method_names=[...])`` restricts a single route
        # of an otherwise broader view class. Plane uses this for many APIView
        # endpoints (for example the asset uploads), so the class MRO alone
        # would over-report verbs that answer 405 on that route. Honour the
        # per-route restriction that Django's own View.dispatch applies.
        initkwargs = (
            getattr(callback, "initkwargs", None)
            or getattr(callback, "view_initkwargs", None)
            or {}
        )
        allowed = initkwargs.get("http_method_names")
        if allowed:
            allowed_set = {str(name).lower() for name in allowed}
            names = [name for name in names if name.lower() in allowed_set]
        implemented = [
            name
            for name in names
            if name not in _EXCLUDED_VERBS and any(name in cls.__dict__ for cls in view_class.__mro__)
        ]
        if implemented:
            return sorted({name.upper() for name in implemented})

    name = inspect.unwrap(callback).__name__
    if name in FUNCTION_METHODS:
        return list(FUNCTION_METHODS[name])

    raise RuntimeError(f"cannot derive HTTP methods for callback {callback!r}")


def _load_live_manifest(path: Path, timeout: float) -> dict:
    """Read the immutable Live route manifest, waiting briefly for startup."""
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        try:
            document = json.loads(path.read_text())
        except FileNotFoundError:
            last_error = f"live route manifest not found at {path}"
        except (OSError, json.JSONDecodeError) as error:
            raise RuntimeError(f"cannot read live route manifest {path}: {error}")
        else:
            return _validate_live_manifest(document)
        time.sleep(1)
    raise RuntimeError(f"{last_error} (waited {timeout:.0f}s)")


def _manifest_item_path(document: dict, item: dict) -> str:
    """Derive a controller metadata item's public path from native fields."""
    explicit = item.get("path")
    if isinstance(explicit, str) and explicit.startswith("/"):
        return explicit
    base = (document.get("base_path") or "/live").rstrip("/")
    raw = f"{item.get('base_route') or ''}{item.get('route') or ''}"
    return (base + "/" + raw.lstrip("/")).replace("//", "/")


def _validate_live_manifest(document: dict) -> dict:
    if document.get("version") != 1:
        raise RuntimeError("live route manifest version is not 1")
    if document.get("service") != "live":
        raise RuntimeError("live route manifest service is not 'live'")
    base_path = document.get("base_path")
    if not isinstance(base_path, str) or not base_path.startswith("/"):
        raise RuntimeError(f"invalid live base_path: {base_path!r}")
    endpoints = document.get("endpoints")
    if not isinstance(endpoints, list) or not endpoints:
        raise RuntimeError("live route manifest has no HTTP endpoints")

    pairs = set()
    paths = set()
    for row in endpoints:
        path = row.get("path")
        methods = row.get("methods")
        if not isinstance(path, str) or not path.startswith(base_path):
            raise RuntimeError(f"invalid live path outside {base_path}: {path!r}")
        if not isinstance(methods, list) or not methods:
            raise RuntimeError(f"live path {path} has no methods")
        if any(not isinstance(method, str) or method != method.upper() for method in methods):
            raise RuntimeError(f"live path {path} has non-uppercase methods: {methods!r}")
        if "WS" in methods:
            raise RuntimeError(f"live path {path} incorrectly exposes a WebSocket method")
        if path in paths:
            raise RuntimeError(f"duplicate live path: {path}")
        paths.add(path)
        for method in methods:
            pairs.add((path, method))

    controllers = document.get("controllers") or []
    if not isinstance(controllers, list) or not controllers:
        raise RuntimeError("live route manifest has no native controller metadata")
    metadata_pairs = set()
    for item in controllers:
        method = item.get("method")
        if method == "WS":
            continue
        path = _manifest_item_path(document, item)
        if not isinstance(method, str) or not path.startswith("/"):
            raise RuntimeError(f"invalid live controller metadata: {item!r}")
        metadata_pairs.add((path, method.upper()))
    if metadata_pairs != pairs:
        missing = sorted(metadata_pairs - pairs)[:10]
        extra = sorted(pairs - metadata_pairs)[:10]
        raise RuntimeError(
            f"live decorator metadata/router mismatch: missing={missing} extra={extra}"
        )
    return document


def _live_rows(document: dict) -> list:
    handlers_by_path = {}
    for item in document.get("controllers") or []:
        if item.get("method") == "WS":
            continue
        handlers_by_path.setdefault(
            _manifest_item_path(document, item), set()
        ).add(f"{item.get('controller')}.{item.get('handler')}")
    rows = []
    for endpoint in document["endpoints"]:
        path = endpoint["path"]
        handlers = sorted(handlers_by_path.get(path, set()))
        rows.append(
            {
                "methods": sorted(endpoint["methods"]),
                "path": path,
                "route_pattern": path,
                "name": handlers[0] if handlers else None,
                "lookup_str": ",".join(handlers) if handlers else None,
                "default_args": {},
                "service": "live",
                "handlers": handlers,
            }
        )
    return rows


def main() -> None:
    by_path = {}
    for pattern, route in _walk(get_resolver().url_patterns):
        path = _normalize_path(route)
        methods = _methods(pattern)
        callback = pattern.callback
        row = by_path.get(path)
        if row is None:
            by_path[path] = {
                "methods": methods,
                "path": path,
                "route_pattern": route,
                "name": pattern.name,
                "lookup_str": getattr(callback, "lookup_str", None),
                "default_args": pattern.default_args,
                "service": "api",
            }
        else:
            row["methods"] = sorted(set(row["methods"]) | set(methods))
            if row["name"] is None:
                row["name"] = pattern.name
            if row["lookup_str"] is None:
                row["lookup_str"] = getattr(callback, "lookup_str", None)

    live_document = _load_live_manifest(LIVE_MANIFEST, LIVE_MANIFEST_TIMEOUT)
    for row in _live_rows(live_document):
        existing = by_path.get(row["path"])
        if existing is None:
            by_path[row["path"]] = row
            continue
        # A path collision between the Django API and the Live service would be
        # ambiguous for consumers; fail instead of silently merging services.
        raise RuntimeError(
            f"live path {row['path']} collides with the Django API inventory"
        )
    print(
        "live manifest: %d HTTP endpoints from %s"
        % (len(live_document["endpoints"]), LIVE_MANIFEST),
        file=sys.stderr,
    )

    endpoints = sorted(by_path.values(), key=lambda item: (item["path"], item["methods"]))
    if not endpoints:
        raise RuntimeError("Django URL resolver returned no endpoints")
    services = sorted({row["service"] for row in endpoints})
    if services != ["api", "live"]:
        raise RuntimeError(f"unexpected exported services: {services}")

    document = {
        "version": 1,
        "created": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "website": WEBSITE_ID,
        "services": services,
        "endpoints": endpoints,
    }
    json.dump(document, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
