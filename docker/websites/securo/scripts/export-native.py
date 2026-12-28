#!/usr/bin/env python3
"""Export Securo's native FastAPI OpenAPI document.

``FastAPI.openapi()`` is the framework's own generator (the same document served
at ``/api/openapi.json``); it is not a hand-written route scan. The document is
stored verbatim as ``openapi.native.json`` so the shared reconciler can compare
it with the separately enumerated runtime registry. Only structural checks are
performed here; coverage is decided independently in ``native-openapi.py``.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, "/app")
os.chdir("/app")

from app.main import app  # noqa: E402

HTTP_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}


def main():
    stage = Path(sys.argv[1])
    document = app.openapi()

    if not isinstance(document, dict):
        raise RuntimeError("FastAPI.openapi() did not return a mapping")
    if not str(document.get("openapi", "")).startswith("3."):
        raise RuntimeError(f"Unexpected OpenAPI version: {document.get('openapi')!r}")
    paths = document.get("paths")
    if not isinstance(paths, dict) or not paths:
        raise RuntimeError("FastAPI OpenAPI document contains no paths")

    operations = 0
    for path, item in paths.items():
        if not isinstance(path, str) or not path.startswith("/"):
            raise RuntimeError(f"Non-absolute OpenAPI path: {path!r}")
        if not isinstance(item, dict):
            raise RuntimeError(f"OpenAPI path item is not a mapping: {path}")
        for method, operation in item.items():
            if method.lower() not in HTTP_METHODS:
                continue
            if not isinstance(operation, dict):
                raise RuntimeError(f"OpenAPI operation is not a mapping: {method} {path}")
            operations += 1

    (stage / "openapi.native.json").write_text(
        json.dumps(document, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (stage / "native-generation.log").write_text(
        "\n".join(
            [
                "source: fastapi.FastAPI.openapi() (native OpenAPI generator)",
                f"openapi: {document.get('openapi')}",
                f"paths: {len(paths)}",
                f"operations: {operations}",
                "diagnostics: none; coverage is reconciled independently against "
                "the runtime registry in native-openapi.py",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    print(
        f"export-native: {operations} OpenAPI operations across {len(paths)} paths",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
