#!/usr/bin/env python3
"""Export Kolibri's routes from Django's native URL resolver.

The inventory is produced from the resolver that the running Kolibri
configuration actually builds, so dynamically registered plugin routes,
language prefixes and DRF router registrations are included. No route is
derived from a source-file name.

HTTP methods come from the framework objects themselves:

* DRF routers attach the ``{method: action}`` mapping to the view callback
  (``callback.actions``); only real HTTP verbs are kept.
* Django and DRF class-based views expose ``http_method_names`` plus the
  handlers implemented along their MRO.
* Plain function views carry no method metadata in Django, so the small table
  below maps the callbacks that exist in this snapshot to the methods their
  source implements. An unknown function callback fails the export instead of
  guessing.

``DefaultRouter`` and the custom ``BulkDeleteRouter`` enable DRF format
suffixes, producing a second URLPattern per route with
``\\.(?P<format>[a-z0-9]+)``. Those are alternate representations of the same
operation, not separate endpoints, so the canonical plain pattern is kept and
the suffix variant is skipped.
"""

import contextlib
import datetime
import inspect
import json
import logging
import re
import sys

# Function views that Django registers without HTTP method metadata. Keys are
# (module, function) of the unwrapped callback; values are the methods the
# implementation actually serves.
FUNCTION_VIEW_METHODS = {
    # @require_POST (kolibri/core/views.py:37-39)
    ("kolibri.core.views", "set_language"): ["POST"],
    # Session logout redirect; linked from the navigation (core/views.py:89-95).
    ("kolibri.core.views", "logout_view"): ["GET"],
    # Read-only facility CSV downloads (plugins/facility/views.py:71-240).
    ("kolibri.plugins.facility.views", "first_log_date"): ["GET"],
    ("kolibri.plugins.facility.views", "exported_csv_info"): ["GET"],
    ("kolibri.plugins.facility.views", "download_csv_file"): ["GET"],
    # Peer checksum exchange; POSTs a JSON/gzip body (core/public/api.py:193).
    ("kolibri.core.public.api", "get_public_file_checksums"): ["POST"],
}

HTTP_METHODS = {"get", "post", "put", "patch", "delete"}
NON_BUSINESS_METHODS = {"head", "options", "trace"}


def _walk(patterns, prefix=""):
    from django.urls import URLPattern, URLResolver

    for pattern in patterns:
        route = prefix + str(pattern.pattern)
        if isinstance(pattern, URLResolver):
            yield from _walk(pattern.url_patterns, route)
        elif isinstance(pattern, URLPattern):
            yield pattern, route


def _normalize_path(route):
    """Normalize a Django regex route to its native parameter expression.

    Named groups become ``<name>``. The single unnamed capture group in this
    snapshot (device initialization) becomes ``<arg0>`` so the route can be
    represented without inventing a handler name; that route is filtered out by
    the adapter exclusions. Any other regex construct fails the export.
    """
    path = route.replace("\\/", "/")
    path = path.replace("^", "").replace("$", "")
    path = re.sub(r"\(\?P<([A-Za-z_][A-Za-z0-9_]*)>[^)]+\)", r"<\1>", path)

    ordinal = 0

    def replace_unnamed(match):
        nonlocal ordinal
        if match.group(0)[1] == "?":
            raise ValueError(
                "cannot safely normalize Django route: {!r}".format(route)
            )
        name = "arg{}".format(ordinal)
        ordinal += 1
        return "<{}>".format(name)

    path = re.sub(r"\(([^()]*)\)", replace_unnamed, path)
    if any(token in path for token in ("(?", "[", "]", "|", "*", "+")):
        raise ValueError("cannot safely normalize Django route: {!r}".format(route))
    return "/" + path.lstrip("/")


def _class_methods(view_class):
    methods = []
    for name in view_class.http_method_names:
        if name in NON_BUSINESS_METHODS:
            continue
        if any(name in cls.__dict__ for cls in view_class.__mro__):
            methods.append(name.upper())
    if not methods:
        raise RuntimeError(
            "class-based view declares no behavior methods: {}".format(view_class)
        )
    return sorted(set(methods))


def _methods(pattern):
    callback = pattern.callback

    actions = getattr(callback, "actions", None)
    if actions:
        methods = sorted(
            {method.upper() for method in actions if method.lower() in HTTP_METHODS}
        )
        if not methods:
            raise RuntimeError(
                "DRF view route has no HTTP actions: {}".format(pattern.pattern)
            )
        return methods

    view_class = getattr(callback, "view_class", None)
    if view_class is not None:
        return _class_methods(view_class)

    function = inspect.unwrap(callback)
    key = (function.__module__, function.__name__)
    try:
        return list(FUNCTION_VIEW_METHODS[key])
    except KeyError as exc:
        raise RuntimeError(
            "unknown function callback {}.{}; refusing to guess methods".format(*key)
        ) from exc


def _setup_django():
    # Kolibri's initialize() installs a stdout console handler. Redirect stdout
    # while it runs so the log lines cannot corrupt the JSON document, and keep
    # any later records on stderr as well.
    with contextlib.redirect_stdout(sys.stderr):
        from kolibri.utils.main import initialize

        initialize(skip_update=True)

    for handler in logging.getLogger().handlers:
        if getattr(handler, "stream", None) is not None:
            try:
                handler.stream = sys.stderr
            except (AttributeError, ValueError):
                pass


def main():
    _setup_django()

    from django.urls import get_resolver

    endpoints = []
    for pattern, route in _walk(get_resolver().url_patterns):
        if "(?P<format>" in route:
            # DRF format-suffix variant of an already exported route.
            continue

        callback = pattern.callback
        if inspect.unwrap(callback).__name__ == "catch_all_view":
            # Django AdminSite fallback, not a discrete operation.
            continue

        endpoints.append(
            {
                "methods": _methods(pattern),
                "path": _normalize_path(route),
                # Keep the fields supplied by Django's official resolver.
                "route_pattern": route,
                "name": pattern.name,
                "lookup_str": pattern.lookup_str,
                "default_args": pattern.default_args,
            }
        )

    endpoints.sort(key=lambda item: (item["path"], item["methods"]))
    if not endpoints:
        raise RuntimeError("Django URL resolver returned no endpoints")

    json.dump(
        {
            "version": 1,
            "created": datetime.datetime.now(datetime.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "website": "kolibri",
            "endpoints": endpoints,
        },
        sys.stdout,
        indent=2,
        ensure_ascii=False,
    )
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
