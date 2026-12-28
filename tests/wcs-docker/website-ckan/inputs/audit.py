"""Independent audit of the exported CKAN inventory inside the target container.

``scripts/export-endpoints.py`` reads ``ckan.logic._actions`` and the Flask
``url_map``.  This audit re-derives the same facts from a different native
source: the ``IActions`` plugin implementations, which is what core and the
datastore/datapusher plugins actually register.  Running it against the copied
``endpoints.raw.json`` proves the export did not silently drop or invent an
operation.

Usage (inside the CKAN container):
    python3 /tmp/wcs-audit.py /tmp/endpoints.raw.json /tmp/wcs-audit.json

The JSON summary goes to the second path (default ``/tmp/wcs-audit.json``)
because the application may write to stdout; the script prints that path.
"""

from __future__ import annotations

import json
import os
import re
import sys

CONVERTER_RE = re.compile(
    r"<(?:([A-Za-z_][A-Za-z0-9_]*)(?:\([^)]*\))?:)?"
    r"([A-Za-z_][A-Za-z0-9_]*)>"
)
IMPLICIT = {"HEAD", "OPTIONS"}


def normalize(rule: str) -> str:
    pieces = []
    position = 0
    for match in CONVERTER_RE.finditer(rule):
        pieces.append(rule[position:match.start()])
        pieces.append(":" + match.group(2))
        position = match.end()
    pieces.append(rule[position:])
    return "".join(pieces)


def main() -> None:
    path = sys.argv[1]
    with open(path, encoding="utf-8") as stream:
        raw = json.load(stream)

    from ckan.cli import load_config
    from ckan.config.middleware import make_app
    import ckan.plugins as plugins
    from ckan.plugins.interfaces import IActions

    app = make_app(load_config(os.environ.get("CKAN_INI", "/srv/app/ckan.ini")))
    flask_app = app._wsgi_app

    # The export reads the populated ``ckan.logic._actions`` cache.  Re-derive
    # the same set from the registration inputs instead: the core action
    # modules (one function per public name, imported, matching
    # ``ckan.authz.get_local_functions``) plus every ``IActions`` plugin.
    import importlib
    import inspect

    core = {}
    for module_name in ("get", "create", "update", "delete", "patch"):
        module = importlib.import_module("ckan.logic.action." + module_name)
        for name, function in inspect.getmembers(module):
            if (
                inspect.isfunction(function)
                and inspect.getmodule(function) is module
                and not name.startswith("_")
            ):
                core[name] = function

    plugin_actions = {}
    for implementation in plugins.PluginImplementations(IActions):
        plugin_actions.update(implementation.get_actions())

    registered = {**core, **plugin_actions}

    exported_actions = {
        entry["action"] for entry in raw["endpoints"] if entry["source"] == "action-api"
    }
    missing = sorted(set(registered) - exported_actions)
    extra = sorted(exported_actions - set(registered))
    assert not missing, "registered actions are missing from the export: {}".format(
        missing
    )
    assert not extra, "exported actions are not registered: {}".format(extra)

    exported_routes = {
        tuple(entry["native_rules"])
        for entry in raw["endpoints"]
        if entry["source"] == "url-map"
    }
    live_rules = {
        rule.rule
        for rule in flask_app.url_map.iter_rules()
        if set(rule.methods) - IMPLICIT
    }
    exported_rule_names = {rule for group in exported_routes for rule in group}
    assert live_rules == exported_rule_names, (
        "url_map rules differ: missing={} unexpected={}".format(
            sorted(live_rules - exported_rule_names),
            sorted(exported_rule_names - live_rules),
        )
    )
    normalized = {normalize(rule) for rule in live_rules}
    exported_paths = {
        entry["path"] for entry in raw["endpoints"] if entry["source"] == "url-map"
    }
    assert normalized == exported_paths, (
        "normalized paths differ: missing={} unexpected={}".format(
            sorted(exported_paths - normalized), sorted(normalized - exported_paths)
        )
    )
    dispatchers = {
        rule.rule
        for rule in flask_app.url_map.iter_rules()
        if rule.endpoint == "api.action"
    }
    assert dispatchers, "the Action API dispatcher must exist"
    summary = {
        "actions_via_iactions": len(plugin_actions),
        "actions_from_core_modules": len(core),
        "actions_total": len(registered),
        "url_map_rules": len(live_rules),
        "normalized_paths": len(normalized),
        "dispatchers": sorted(dispatchers),
    }
    # The application may log to stdout, so the machine-readable result is
    # written to a file instead of being parsed from a mixed stream.
    report = sys.argv[2] if len(sys.argv) > 2 else "/tmp/wcs-audit.json"
    with open(report, "w", encoding="utf-8") as stream:
        json.dump(summary, stream, indent=2)
        stream.write("\n")
    print(report)


if __name__ == "__main__":
    main()
