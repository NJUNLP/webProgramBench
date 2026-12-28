#!/usr/bin/env python3
"""Export the GreaterWMS route registry from Django and DRF native sources.

Two framework-native facts sources are reconciled so that neither one alone can
silently lose endpoints:

* Django's own URL resolver (``django.urls.get_resolver``) owns route
  registration. Walking ``url_patterns`` yields every leaf ``URLPattern``,
  including admin, page/asset routes and DRF views.
* DRF's ``EndpointEnumerator`` owns the HTTP verbs of DRF views and viewsets.
  Django's ``URLPattern`` carries no verbs, and a ViewSet does not implement
  ``get``/``post`` on the class MRO: its verbs come from the router's
  ``actions`` mapping. The enumerator is run with schema visibility disabled as
  an inclusion criterion because OpenAPI documentation policy is not runtime
  availability.

Routes that are neither DRF views nor class-based Django views are classified
from their installed implementation. An unknown callback fails the export
instead of guessing methods. Admin callbacks use the method table of the
installed Django 4.1 admin; page/asset views are GET-only resources.

The output keeps native metadata (route pattern, resolver name, callback,
view class and ViewSet actions). It is written to stdout as a single JSON
document; import-time chatter from the greaterwms package is redirected to
stderr so stdout stays machine-readable.
"""

import contextlib
import datetime
import json
import os
import re
import sys

WEBSITE_ID = "greaterwms"
APP_ROOT = os.environ.get("WCS_APP_ROOT", "/GreaterWMS")
sys.path.insert(0, APP_ROOT)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "greaterwms.wcs_settings")

# Methods of the function callbacks registered by Django 4.1.2's admin site and
# ModelAdmin. Implicit HEAD/OPTIONS are not experiment endpoints.
ADMIN_CALLBACK_METHODS = {
    ("django.contrib.admin.sites", "AdminSite.index"): ["GET"],
    ("django.contrib.admin.sites", "AdminSite.login"): ["GET", "POST"],
    ("django.contrib.admin.sites", "AdminSite.logout"): ["POST"],
    ("django.contrib.admin.sites", "AdminSite.password_change"): ["GET", "POST"],
    ("django.contrib.admin.sites", "AdminSite.password_change_done"): ["GET"],
    ("django.contrib.admin.sites", "AdminSite.autocomplete_view"): ["GET"],
    ("django.contrib.admin.sites", "AdminSite.i18n_javascript"): ["GET"],
    ("django.contrib.admin.sites", "AdminSite.app_index"): ["GET"],
    ("django.contrib.admin.options", "ModelAdmin.add_view"): ["GET", "POST"],
    ("django.contrib.admin.options", "ModelAdmin.change_view"): ["GET", "POST"],
    ("django.contrib.admin.options", "ModelAdmin.changelist_view"): ["GET", "POST"],
    ("django.contrib.admin.options", "ModelAdmin.delete_view"): ["GET", "POST"],
    ("django.contrib.admin.options", "ModelAdmin.history_view"): ["GET"],
    ("django.contrib.auth.admin", "UserAdmin.add_view"): ["GET", "POST"],
    ("django.contrib.auth.admin", "UserAdmin.user_change_password"): ["GET", "POST"],
    ("django.contrib.contenttypes.views", "shortcut"): ["GET"],
}

# Plain Django function views whose verbs follow their implementation: both read
# a JSON request body unconditionally and are only usable with POST. They are
# deliberately not advertised as generic GET endpoints.
FUNCTION_VIEW_METHODS = {
    ("userlogin.views", "login"): ["POST"],
    ("userregister.views", "register"): ["POST"],
}

# Page/asset routes served by GreaterWMS itself. These are not business APIs;
# their path is the wildcard actually served by the registered view.
STATIC_PAGE_ROUTES = {
    ("greaterwms.views", "css"): ("/css/*", ["GET"]),
    ("greaterwms.views", "js"): ("/js/*", ["GET"]),
    ("greaterwms.views", "statics"): ("/statics/*", ["GET"]),
    ("greaterwms.views", "fonts"): ("/fonts/*", ["GET"]),
    ("greaterwms.views", "robots"): ("/robots.txt", ["GET"]),
    ("greaterwms.views", "favicon"): ("/favicon.ico", ["GET"]),
    ("greaterwms.views", "myip"): ("/myip/", ["GET"]),
    ("django.views.static", "serve"): ("/media/{path}", ["GET"]),
    ("greaterwms.urls", "return_static"): ("/static/{path}", ["GET"]),
}

_NAMED_GROUP = re.compile(r"\(\?P<([A-Za-z_][A-Za-z0-9_]*)>")
_CONVERTER = re.compile(r"<(?:(?P<converter>[^>:]+):)?(?P<name>\w+)>")
_LEFTOVER_REGEX = re.compile(r"[()\[\]|+?*\\]")


def _replace_named_groups(route):
    """Replace ``(?P<name>...)`` groups, including alternations, by ``{name}``."""
    out = []
    index = 0
    while index < len(route):
        match = _NAMED_GROUP.match(route, index)
        if not match:
            out.append(route[index])
            index += 1
            continue
        depth = 1
        cursor = match.end()
        while cursor < len(route) and depth:
            if route[cursor] == "(":
                depth += 1
            elif route[cursor] == ")":
                depth -= 1
            cursor += 1
        if depth:
            raise ValueError("unbalanced regex group in Django route: {0!r}".format(route))
        out.append("{" + match.group(1) + "}")
        index = cursor
    return "".join(out)


def normalize_route(route):
    """Turn a concatenated Django route into a ``/a/{param}/`` template."""
    path = route.replace("\\/", "/")
    path = _replace_named_groups(path)
    path = _CONVERTER.sub(lambda match: "{" + match.group("name") + "}", path)
    path = path.replace("^", "").replace("$", "")
    leftover = _LEFTOVER_REGEX.search(path)
    if leftover:
        raise ValueError(
            "cannot safely normalize Django route {0!r}: leftover {1!r}".format(
                route, leftover.group(0)
            )
        )
    if not path.startswith("/"):
        path = "/" + path
    return path


def callback_identity(callback):
    return (
        getattr(callback, "__module__", ""),
        getattr(callback, "__qualname__", getattr(callback, "__name__", "")),
    )


def class_methods(view_class):
    methods = []
    for name in view_class.http_method_names:
        if name in {"head", "options", "trace"}:
            continue
        if any(name in cls.__dict__ for cls in view_class.__mro__):
            methods.append(name.upper())
    if not methods:
        raise RuntimeError(
            "class-based view declares no behavior methods: {0}".format(view_class)
        )
    return sorted(set(methods))


def classify_non_drf(callback, route):
    """Return (path, methods) for an admin, page/asset or plain Django view."""
    identity = callback_identity(callback)
    if identity in STATIC_PAGE_ROUTES:
        path, methods = STATIC_PAGE_ROUTES[identity]
        return path, list(methods), "page_asset_route"
    if identity in FUNCTION_VIEW_METHODS:
        return normalize_route(route), list(FUNCTION_VIEW_METHODS[identity]), "function_view"
    if identity in ADMIN_CALLBACK_METHODS:
        return normalize_route(route), list(ADMIN_CALLBACK_METHODS[identity]), "admin_view"
    view_class = getattr(callback, "view_class", None)
    if view_class is not None:
        # Django class-based view (TemplateView, auth views, admin redirects).
        return normalize_route(route), class_methods(view_class), "django_cbv"
    raise RuntimeError(
        "unknown Django function callback {0}; refusing to guess methods for {1!r}".format(
            ".".join(identity), route
        )
    )


def main():
    with contextlib.redirect_stdout(sys.stderr):
        import django

        django.setup()
        from django.urls import URLPattern, URLResolver, get_resolver
        from rest_framework.schemas.generators import EndpointEnumerator, is_api_view

        class RuntimeEndpoints(EndpointEnumerator):
            def should_include_endpoint(self, path, callback):
                # OpenAPI visibility (schema=None) is documentation policy, not
                # runtime availability, so it must not drop a live route.
                return is_api_view(callback)

        drf_pairs = []
        for path, method, callback in RuntimeEndpoints().get_api_endpoints():
            # Skip DRF's optional ``.json``/``.api`` style duplicates; the
            # canonical JSON endpoint is the one without a format suffix.
            if path.endswith(".{format}") or path.endswith(".{format}/"):
                continue
            cls = callback.cls
            schema_excluded = bool(
                getattr(callback, "initkwargs", {}).get("schema", getattr(cls, "schema", True))
                is None
            )
            drf_pairs.append((path, method.upper(), callback, cls, schema_excluded))

        def walk(patterns, prefix=""):
            for pattern in patterns:
                route = prefix + str(pattern.pattern)
                if isinstance(pattern, URLResolver):
                    for item in walk(pattern.url_patterns, route):
                        yield item
                elif isinstance(pattern, URLPattern):
                    yield pattern, route

    drf_by_path = {}
    for path, method, callback, cls, schema_excluded in drf_pairs:
        group = drf_by_path.setdefault(
            path,
            {
                "methods": set(),
                "view_class": cls.__module__ + "." + cls.__qualname__,
                "actions": None,
                "schema_excluded": schema_excluded,
            },
        )
        group["methods"].add(method)
        actions = getattr(callback, "actions", None)
        if actions:
            merged = dict(group["actions"] or {})
            for verb, action in actions.items():
                previous = merged.get(verb)
                if previous is not None and previous != action:
                    raise RuntimeError(
                        "conflicting viewset actions for {0}: {1} vs {2}".format(
                            path, previous, action
                        )
                    )
                merged[verb] = action
            group["actions"] = merged

    endpoints = {}
    url_leaf_count = 0
    skipped_admin_catch_all = 0
    matched_drf_paths = set()

    for pattern, route in walk(get_resolver().url_patterns):
        callback = pattern.callback
        identity = callback_identity(callback)
        url_leaf_count += 1

        # AdminSite.catch_all_view is a fallback shared by every unmatched admin
        # URL, not a discrete product operation.
        if identity == ("django.contrib.admin.sites", "AdminSite.catch_all_view"):
            skipped_admin_catch_all += 1
            continue

        row = {
            "name": pattern.name,
            "url_name": pattern.name,
            "route_pattern": route,
            "lookup_str": getattr(pattern, "lookup_str", None),
            "default_args": getattr(pattern, "default_args", None),
        }

        if is_api_view(callback):
            path = normalize_route(route)
            if path not in drf_by_path:
                raise RuntimeError(
                    "DRF view is registered in the URL resolver but the "
                    "EndpointEnumerator skipped it: {0}".format(path)
                )
            matched_drf_paths.add(path)
            info = drf_by_path[path]
            row.update(
                path=path,
                methods=sorted(info["methods"]),
                view_class=info["view_class"],
                schema_excluded=info["schema_excluded"],
                source="drf_endpoint_enumerator",
            )
            if info["actions"]:
                row["actions"] = info["actions"]
        else:
            path, methods, classification = classify_non_drf(callback, route)
            row.update(
                path=path,
                methods=methods,
                callback=".".join(identity),
                source=classification,
            )

        existing = endpoints.get(row["path"])
        if existing is not None:
            # Multiple native registrations can normalize to the same template
            # (for example path() and re_path() aliases). They must agree on
            # verbs; otherwise the exported registry would be ambiguous.
            if existing["methods"] != row["methods"]:
                raise RuntimeError(
                    "conflicting methods for {0}: {1} vs {2}".format(
                        row["path"], existing["methods"], row["methods"]
                    )
                )
            continue
        endpoints[row["path"]] = row

    missing = set(drf_by_path) - matched_drf_paths
    if missing:
        raise RuntimeError(
            "EndpointEnumerator paths absent from the Django URL resolver: {0}".format(
                sorted(missing)
            )
        )

    rows = sorted(endpoints.values(), key=lambda item: (item["path"], item["methods"]))
    print(
        "export-endpoints: django leaves={0} drf pairs={1} registry rows={2}".format(
            url_leaf_count, len(drf_pairs), len(rows)
        ),
        file=sys.stderr,
    )

    document = {
        "version": 1,
        "created": datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "website": WEBSITE_ID,
        "source": (
            "Django URLResolver plus DRF EndpointEnumerator, reconciled by exact "
            "path template; non-DRF callbacks classified from installed implementations"
        ),
        "reconciliation": {
            "django_url_leaves": url_leaf_count,
            "skipped_admin_catch_all": skipped_admin_catch_all,
            "drf_endpoint_pairs": len(drf_pairs),
            "drf_paths_matched": len(matched_drf_paths),
            "registry_rows": len(rows),
        },
        "endpoints": rows,
    }
    json.dump(document, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
