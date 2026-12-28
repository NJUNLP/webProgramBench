#!/usr/bin/env python3
"""Export Securo's FastAPI runtime route registry.

FastAPI 0.143 registers routers lazily: ``app.routes`` alone no longer lists
the routes of an included ``APIRouter``. ``fastapi.routing.iter_route_contexts``
is the framework's own iteration helper and yields the effective path,
methods, name and endpoint of every included route -- the same registry uvicorn
serves. Only native fields are read; nothing is inferred from handler names.

Framework documentation routes (the OpenAPI JSON document, Swagger UI, its
OAuth2 redirect and ReDoc) are plain Starlette ``Route`` objects rather than
``APIRoute`` objects. They are not business endpoints, so they are recorded in
``excluded_non_api_routes`` and kept out of the registry. Any other non-
``APIRoute`` HTTP route fails the export instead of being silently dropped.
"""

import datetime
import json
import os
import sys

sys.path.insert(0, "/app")
os.chdir("/app")

from fastapi.routing import APIRoute, iter_route_contexts  # noqa: E402

from app.main import app  # noqa: E402

WEBSITE_ID = "securo"


def endpoint_identity(endpoint):
    if endpoint is None:
        return None
    module = getattr(endpoint, "__module__", None)
    qualname = getattr(endpoint, "__qualname__", getattr(endpoint, "__name__", None))
    if module and qualname:
        return f"{module}.{qualname}"
    return qualname


def documentation_paths():
    paths = set()
    for attribute in (
        "openapi_url",
        "docs_url",
        "redoc_url",
        "swagger_ui_oauth2_redirect_url",
    ):
        value = getattr(app, attribute, None)
        if value:
            paths.add(value)
    return paths


def main():
    docs_paths = documentation_paths()
    endpoints = []
    non_api = []

    for context in iter_route_contexts(app.routes):
        path = context.path
        methods = sorted(context.methods or [])

        if isinstance(context.route, APIRoute):
            tags = getattr(context, "tags", None) or []
            endpoints.append(
                {
                    "path": path,
                    "methods": methods,
                    # Native FastAPI route metadata, kept verbatim.
                    "path_format": getattr(context, "path_format", None),
                    "name": context.name,
                    "endpoint": endpoint_identity(context.endpoint),
                    "tags": [str(tag) for tag in tags],
                    "operation_id": getattr(context, "operation_id", None),
                    "summary": getattr(context, "summary", None),
                    "description": getattr(context, "description", None),
                    "deprecated": getattr(context, "deprecated", None),
                    "status_code": getattr(context, "status_code", None),
                    "include_in_schema": getattr(context, "include_in_schema", None),
                }
            )
            continue

        if path in docs_paths and set(methods) <= {"GET", "HEAD"}:
            non_api.append(
                {
                    "path": path,
                    "methods": methods,
                    "name": context.name,
                    "endpoint": endpoint_identity(context.endpoint),
                    "reason": (
                        "FastAPI framework documentation/OpenAPI UI route; "
                        "not a business endpoint."
                    ),
                }
            )
            continue

        raise RuntimeError(
            "Unclassified non-APIRoute HTTP route: "
            f"{path} {methods} {endpoint_identity(context.endpoint)}"
        )

    endpoints.sort(key=lambda row: (row["path"], row["methods"], row["endpoint"] or ""))
    non_api.sort(key=lambda row: (row["path"], row["methods"]))

    document = {
        "version": 1,
        "created": datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "website": WEBSITE_ID,
        "source": "FastAPI runtime registry via fastapi.routing.iter_route_contexts",
        "excluded_non_api_routes": non_api,
        "endpoints": endpoints,
    }
    json.dump(document, fp=sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
