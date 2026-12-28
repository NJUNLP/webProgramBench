#!/usr/bin/env python3
"""Generate GreaterWMS's native OpenAPI document and record its validation.

The document is produced by drf-spectacular's own management command (the
framework-native generator configured by SPECTACULAR_SETTINGS), not by a
hand-written scanner. The generator log is kept verbatim next to the document.

drf-spectacular 0.26.2 reports many warnings/errors for this application
(missing serializers on some actions), so the validation result is recorded
separately instead of being reported as passed. The original document is always
kept, even when it does not validate; route coverage is reconciled independently
by the shared native-openapi helper.
"""

import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path

APP_ROOT = os.environ.get("WCS_APP_ROOT", "/GreaterWMS")
sys.path.insert(0, APP_ROOT)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "greaterwms.wcs_settings")


def fail(message):
    print("export-native: ERROR: " + message, file=sys.stderr, flush=True)
    raise SystemExit(1)


def main():
    if len(sys.argv) != 2:
        fail("usage: export-native.py <staging-directory>")
    stage = Path(sys.argv[1])
    document_path = stage / "openapi.native.json"
    log_path = stage / "native-generation.log"

    environment = dict(os.environ)
    environment.setdefault("DJANGO_SETTINGS_MODULE", "greaterwms.wcs_settings")
    with log_path.open("w") as log:
        subprocess.run(
            [
                sys.executable,
                "manage.py",
                "spectacular",
                "--format",
                "openapi-json",
                "--file",
                str(document_path),
                "--no-color",
            ],
            cwd=APP_ROOT,
            env=environment,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
        )

    if not document_path.is_file() or document_path.stat().st_size == 0:
        fail("drf-spectacular produced no OpenAPI document; see " + str(log_path))
    try:
        document = json.loads(document_path.read_text())
    except ValueError as exc:
        fail("native OpenAPI document is not valid JSON: {0}".format(exc))

    # drf_spectacular.validation imports Django settings, so configure Django
    # before importing it. Import-time output is kept out of stdout.
    with contextlib.redirect_stdout(sys.stderr):
        import django

        django.setup()
        from drf_spectacular.validation import validate_schema

    try:
        validate_schema(document)
    except Exception as exc:
        result = {
            "valid": False,
            "validator": "drf_spectacular.validation.validate_schema",
            "error_type": type(exc).__name__,
            "error": str(exc),
        }
    else:
        result = {
            "valid": True,
            "validator": "drf_spectacular.validation.validate_schema",
        }
    (stage / "native-validation.json").write_text(json.dumps(result, indent=2) + "\n")
    print(
        "export-native: document written ({0}); validate_schema valid={1}".format(
            document_path, result["valid"]
        ),
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
