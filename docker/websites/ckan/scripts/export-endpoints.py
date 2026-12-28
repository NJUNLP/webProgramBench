#!/usr/bin/env python3
"""Export CKAN's endpoints from the framework's own runtime registries.

Two native sources are combined:

* ``wsgi.application._wsgi_app.url_map`` -- the Flask/Werkzeug routing table
  built by ``ckan.config.middleware.make_app``. CKAN wraps the Flask app in
  ``I18nMiddleware``; the real Flask application is reachable through
  ``_wsgi_app`` (ckan/config/middleware/flask_app.py:403-407).
* ``ckan.logic._actions`` -- the Action API registry resolved by
  ``ckan.logic.get_action``. The ``/api/action/<logic_function>`` and
  ``/api/<ver>/action/<logic_function>`` dispatchers share this registry
  (ckan/views/api.py:503-508). Each registered action is expanded into one
  concrete ``/api/3/action/<name>`` entry; the two wildcard dispatcher rules
  stay in this raw inventory for audit and are removed by
  ``endpoint-exclusions.json`` so the same operation is not recorded twice.

Werkzeug route converters (``<int(min=1, max=3):ver>``, ``<path:filename>``,
plain ``<id>``) are normalized to the single path token form understood by
AutoTestSuite (``:name``); AutoTestSuite's token regex does not recognize
Werkzeug's angle-bracket syntax. The untouched native rule and endpoint name
are kept on every entry for audit.

Routes that normalize to the same path and methods (CKAN registers the resource
blueprint twice through ``lib_plugins``) are merged into one entry that lists
every native endpoint name. No handler is inferred from a file name and no
route is invented; ``stdout`` carries the JSON document only.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import re
import sys

WEBSITE_ID = "ckan"
CKAN_INI = os.environ.get("CKAN_INI", "/srv/app/ckan.ini")

ACTION_PATH = "/api/3/action/{}"
ACTION_DISPATCHER_ENDPOINT = "api.action"

# "converter(args):name" or "name" inside a Werkzeug rule. Converter arguments
# cannot contain ')' in CKAN's rules.
CONVERTER_RE = re.compile(
    r"<(?:([A-Za-z_][A-Za-z0-9_]*)(?:\([^)]*\))?:)?"
    r"([A-Za-z_][A-Za-z0-9_]*)>"
)

# Methods produced by automatic HTTP handling; the benchmark consumes the
# explicit application verbs only.
IMPLICIT_METHODS = {"HEAD", "OPTIONS"}


def log(message: str) -> None:
    print("[wcs-export] {}".format(message), file=sys.stderr, flush=True)


def normalize_path(rule: str) -> str:
    """Replace Werkzeug converters with AutoTestSuite's ``:name`` tokens."""
    pieces = []
    position = 0
    for match in CONVERTER_RE.finditer(rule):
        pieces.append(rule[position:match.start()])
        pieces.append(":" + match.group(2))
        position = match.end()
    pieces.append(rule[position:])
    path = "".join(pieces)
    if "<" in path or ">" in path:
        raise RuntimeError(
            "unrecognized Werkzeug route syntax in {!r}".format(rule)
        )
    return path


def route_entries(rules) -> list[dict]:
    grouped: dict[tuple[str, tuple[str, ...]], dict] = {}
    for rule in rules:
        methods = tuple(sorted(set(rule.methods) - IMPLICIT_METHODS))
        if not methods:
            continue
        path = normalize_path(rule.rule)
        key = (path, methods)
        entry = grouped.get(key)
        if entry is None:
            entry = {
                "methods": list(methods),
                "path": path,
                "source": "url-map",
                "native_endpoints": [],
                "native_rules": [],
                "arguments": [],
                "variants": [],
            }
            grouped[key] = entry
        if rule.endpoint not in entry["native_endpoints"]:
            entry["native_endpoints"].append(rule.endpoint)
        if rule.rule not in entry["native_rules"]:
            entry["native_rules"].append(rule.rule)
        for argument in sorted(rule.arguments):
            if argument not in entry["arguments"]:
                entry["arguments"].append(argument)
        variant = {
            "endpoint": rule.endpoint,
            "rule": rule.rule,
            "defaults": dict(rule.defaults or {}),
            "strict_slashes": rule.strict_slashes,
            "host": rule.host,
        }
        if variant not in entry["variants"]:
            entry["variants"].append(variant)
    for entry in grouped.values():
        entry["native_endpoints"].sort()
        entry["native_rules"].sort()
        entry["arguments"].sort()
    return list(grouped.values())


def action_entries(actions: dict, dispatcher_rules: list[str]) -> list[dict]:
    entries = []
    for name, function in sorted(actions.items()):
        side_effect_free = bool(getattr(function, "side_effect_free", False))
        entries.append(
            {
                "methods": ["GET", "POST"] if side_effect_free else ["POST"],
                "path": ACTION_PATH.format(name),
                "source": "action-api",
                "action": name,
                "side_effect_free": side_effect_free,
                "native_endpoints": [ACTION_DISPATCHER_ENDPOINT],
                "native_rules": dispatcher_rules,
            }
        )
    return entries


def main() -> None:
    with contextlib.redirect_stdout(sys.stderr):
        from ckan.cli import load_config
        from ckan.config.middleware import make_app

        application = make_app(load_config(CKAN_INI))
        flask_app = application._wsgi_app
        rules = list(flask_app.url_map.iter_rules())

        import ckan.logic as logic

        # ``get_action`` populates the registry on first use; touching it here
        # makes the action inventory independent of app-startup side effects.
        logic.get_action("status_show")
        actions = dict(logic._actions)

    if not rules:
        raise RuntimeError("CKAN URL map returned no routes")
    if not actions:
        raise RuntimeError("CKAN Action API registry returned no actions")

    dispatcher_rules = sorted(
        {
            rule.rule
            for rule in rules
            if rule.endpoint == ACTION_DISPATCHER_ENDPOINT
        }
    )
    if not dispatcher_rules:
        raise RuntimeError("CKAN Action API dispatcher rule is not registered")

    endpoints = route_entries(rules) + action_entries(actions, dispatcher_rules)
    endpoints.sort(
        key=lambda entry: (entry["path"], ",".join(entry["methods"]))
    )

    document = {
        "version": 1,
        "created": datetime.datetime.now(
            datetime.timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "website": WEBSITE_ID,
        "endpoints": endpoints,
    }
    json.dump(document, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
    log(
        "exported {} endpoints ({} route entries, {} actions) from {} "
        "native rules".format(
            len(endpoints),
            len(endpoints) - len(actions),
            len(actions),
            len(rules),
        )
    )


if __name__ == "__main__":
    main()
