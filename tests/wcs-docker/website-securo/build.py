"""Explicitly rebuild the Securo adapter images with the optional build proxy."""

import os
import subprocess
from pathlib import Path

from dotenv import dotenv_values

REPO = Path(__file__).resolve().parents[3]
proxy = dotenv_values(REPO / ".env").get("WCS_PROXY_URL")
environment = dict(os.environ)
if proxy:
    environment.update(
        {
            name: proxy
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
        }
    )
raise SystemExit(
    subprocess.call(
        [
            "docker",
            "compose",
            "-f",
            str(REPO / "docker/websites/securo/compose.build.yaml"),
            "build",
        ],
        cwd=REPO,
        env=environment,
    )
)
