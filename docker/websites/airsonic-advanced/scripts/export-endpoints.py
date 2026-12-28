#!/usr/bin/env python3
"""Export Airsonic-Advanced endpoints from Spring Boot's native Actuator registry.

The application is a Spring MVC WAR. Spring Boot Actuator's /actuator/mappings
endpoint is the framework's own handler inventory: it reports the dispatcher
servlet entries with `handler`, `predicate` and the native
`details.requestMappingConditions` (patterns, methods, params, headers,
consumes, produces). This script normalizes those paths and methods without
inventing handlers from source files, and preserves the native fields for audit.

Actuator only exposes request-mapping conditions for annotated MVC handlers.
Handlers registered by other Spring HandlerMappings (static resources, SockJS,
and the SimpleUrlHandlerMapping for /podcast/**) appear with `details: null`.
They are recorded in `non_annotated_handlers` with their native handler and
predicate instead of having methods guessed from class names; the site
documentation records that they are outside the exported annotated inventory.

The raw inventory is written to stdout; diagnostics go to stderr. Exclusion
rules are applied by the shared /opt/wcs/tools/filter.py wrapper in export.sh.
"""

import base64
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

WEBSITE_ID = os.environ.get("WCS_WEBSITE_ID", "airsonic-advanced")
INPUT_DIR = Path(os.environ.get("WCS_INPUT_DIR", "/opt/wcs/input"))
TARGET_URL = os.environ.get(
    "WCS_EXPORT_TARGET_URL",
    "http://127.0.0.1:{}".format(os.environ.get("AIRSONIC_PORT", "80")),
).rstrip("/")
MAPPINGS_PATH = "/actuator/mappings"


def log(message):
    print("[export-endpoints] {}".format(message), file=sys.stderr, flush=True)


def read_credentials():
    values = json.loads(
        (INPUT_DIR / "provided_resource_values.json").read_text(encoding="utf-8")
    )
    account = values["resources"]["InitialAdministratorAccount"]
    return account["INITIAL_ADMIN_USERNAME"], account["INITIAL_ADMIN_PASSWORD"]


def fetch_mappings(username, password, attempts=30, delay=2.0):
    """Read the running application's native mapping document.

    A 401/404 is reported immediately: retrying cannot fix a missing exposure
    setting or a wrong administrator password.
    """
    token = base64.b64encode(
        "{}:{}".format(username, password).encode("utf-8")
    ).decode("ascii")
    url = TARGET_URL + MAPPINGS_PATH
    last_error = None
    for attempt in range(1, attempts + 1):
        request = urllib.request.Request(
            url,
            headers={
                "Authorization": "Basic " + token,
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")[:300]
            if error.code in (401, 403):
                raise SystemExit(
                    "{} returned HTTP {}; the administrator credentials from "
                    "provided_resource_values.json cannot read the mappings "
                    "registry: {}".format(url, error.code, detail)
                )
            if error.code == 404:
                raise SystemExit(
                    "{} returned HTTP 404; the target must expose the mappings "
                    "endpoint through MANAGEMENT_ENDPOINTS_WEB_EXPOSURE_INCLUDE".format(
                        url
                    )
                )
            last_error = "HTTP {}: {}".format(error.code, detail)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            last_error = str(error)
        else:
            try:
                return json.loads(body)
            except json.JSONDecodeError as error:
                raise SystemExit(
                    "{} did not return JSON: {}".format(url, error)
                )
        if attempt < attempts:
            log(
                "mappings registry not ready ({}); retrying in {}s ({}/{})".format(
                    last_error, delay, attempt, attempts
                )
            )
            time.sleep(delay)
    raise SystemExit(
        "could not read the mappings registry at {}: {}".format(url, last_error)
    )


def classify_non_annotated(handler):
    handler = handler or ""
    if handler.startswith("ResourceHttpRequestHandler"):
        return "static-resource-handler"
    if "SockJsHttpRequestHandler" in handler:
        return "websocket-transport-handler"
    if "PodcastController" in handler:
        return "non-annotated-mvc-handler"
    return "handler-without-request-mapping-conditions"


def normalize_mappings(document):
    """Return (endpoint rows, non-annotated handlers, servlets, filters)."""
    contexts = document.get("contexts")
    if not isinstance(contexts, dict) or not contexts:
        raise SystemExit("Actuator mappings document has no contexts")

    endpoints = []
    non_annotated = []
    servlets = []
    filters = []
    for context_name, context in sorted(contexts.items()):
        mappings = context.get("mappings") or {}
        dispatchers = mappings.get("dispatcherServlets") or {}
        for dispatcher_name, entries in sorted(dispatchers.items()):
            for entry in entries:
                if not isinstance(entry, dict):
                    raise SystemExit(
                        "unexpected dispatcher entry in {}/{}: {!r}".format(
                            context_name, dispatcher_name, entry
                        )
                    )
                handler = entry.get("handler")
                predicate = entry.get("predicate")
                details = entry.get("details")
                conditions = None
                if isinstance(details, dict):
                    conditions = details.get("requestMappingConditions")
                if not isinstance(conditions, dict):
                    non_annotated.append(
                        {
                            "context": context_name,
                            "dispatcher": dispatcher_name,
                            "handler": handler,
                            "predicate": predicate,
                            "classification": classify_non_annotated(handler),
                            "reason": (
                                "Actuator reports no requestMappingConditions; "
                                "this handler comes from a non-annotated Spring "
                                "HandlerMapping and is not part of the exported "
                                "annotated endpoint inventory."
                            ),
                        }
                    )
                    continue

                patterns = conditions.get("patterns")
                if not isinstance(patterns, list) or not patterns:
                    raise SystemExit(
                        "request mappings without a path pattern: {!r}".format(entry)
                    )
                methods = []
                for method in conditions.get("methods") or []:
                    if not isinstance(method, str) or not method.strip():
                        raise SystemExit(
                            "invalid HTTP method in mappings entry: {!r}".format(
                                entry
                            )
                        )
                    methods.append(method.strip().upper())
                # One row per native pattern keeps `path` a single string while
                # retaining the complete native details on every row.
                for pattern in patterns:
                    if not isinstance(pattern, str) or not pattern.startswith("/"):
                        raise SystemExit(
                            "invalid path pattern in mappings entry: {!r}".format(
                                pattern
                            )
                        )
                    endpoints.append(
                        {
                            "path": pattern,
                            "methods": list(methods),
                            "context": context_name,
                            "dispatcher": dispatcher_name,
                            "handler": handler,
                            "predicate": predicate,
                            "details": details,
                        }
                    )

        for servlet in mappings.get("servlets") or []:
            if isinstance(servlet, dict):
                servlets.append({"context": context_name, **servlet})
        for servlet_filter in mappings.get("servletFilters") or []:
            if isinstance(servlet_filter, dict):
                filters.append({"context": context_name, **servlet_filter})

    if not endpoints:
        raise SystemExit("Actuator mappings produced no annotated endpoints")

    endpoints.sort(key=lambda row: (row["path"], row["methods"], row["handler"] or ""))
    return endpoints, non_annotated, servlets, filters


def main():
    username, password = read_credentials()
    document = fetch_mappings(username, password)
    endpoints, non_annotated, servlets, filters = normalize_mappings(document)
    result = {
        "version": 1,
        "created": datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "website": WEBSITE_ID,
        "source": "spring-boot-actuator:{}".format(MAPPINGS_PATH),
        "endpoints": endpoints,
        "non_annotated_handlers": non_annotated,
        "servlets": servlets,
        "servlet_filters": filters,
    }
    log(
        "normalized {} annotated path/method rows, {} non-annotated handlers".format(
            len(endpoints), len(non_annotated)
        )
    )
    json.dump(result, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
