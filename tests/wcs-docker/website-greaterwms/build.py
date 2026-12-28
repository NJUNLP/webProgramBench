"""Explicitly rebuild the GreaterWMS adapter images with the optional proxy.

``test.py`` only builds tags that do not exist yet.  After changing the source
snapshot or either Dockerfile, run this script first and then start a new
test/acceptance run:

    uv run python tests/wcs-docker/website-greaterwms/build.py
"""

import os
import subprocess
from pathlib import Path

from dotenv import dotenv_values

REPO = Path(__file__).resolve().parents[3]
PROXY = dotenv_values(REPO / ".env").get("WCS_PROXY_URL")
ENVIRONMENT = dict(os.environ)
if PROXY:
    ENVIRONMENT.update(
        {
            name: PROXY
            for name in (
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "http_proxy",
                "https_proxy",
            )
        }
    )
raise SystemExit(
    subprocess.call(
        [
            "docker",
            "compose",
            "-f",
            str(REPO / "docker/websites/greaterwms/compose.build.yaml"),
            "build",
        ],
        cwd=REPO,
        env=ENVIRONMENT,
    )
)
