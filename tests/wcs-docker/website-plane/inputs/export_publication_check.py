"""Native successful export; historical module name retained for callers.

No copy fault injection or host staging: the default collector is unchanged and
nontransactional. Container export fault tests remain in the site scene.
"""
import json
import os
import socket
from pathlib import Path
from unittest.mock import patch


def _write_prefect_url(path, url):
    """Keep exactly one process-local PREFECT_API_URL line in the scene .env."""
    lines = []
    if path.exists():
        lines = [
            line
            for line in path.read_text().splitlines()
            if not line.startswith("PREFECT_API_URL=")
        ]
    lines.append("PREFECT_API_URL=" + url)
    path.write_text("\n".join(lines) + "\n")


def run_export(experiment, work, repo, label, output):
    """Execute the real workflow with service omitted; never promise rollback."""
    experiment, work, repo, output = map(Path, (experiment, work, repo, output))
    os.environ["PREFECT_HOME"] = str(work / "prefect")
    os.environ["PREFECT_SERVER_ANALYTICS_ENABLED"] = "false"
    os.environ["PREFECT_API_URL"] = ""

    from prefect.settings import PREFECT_API_URL
    from prefect.testing.utilities import prefect_test_harness
    from wcs_exp.workflow_runtime import run_workflow

    port = None
    for candidate in range(59050, 59200):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", candidate))
            except OSError:
                continue
            port = candidate
            break
    assert port is not None, "no free allocated Plane Prefect port"
    path = work / ".env"
    original_env = path.read_bytes()
    try:
        with patch("prefect.testing.utilities._find_available_port", return_value=port), prefect_test_harness(server_startup_timeout=120):
            _write_prefect_url(path, str(PREFECT_API_URL.value()))
            result = run_workflow(str(repo / "workflows/testsuite/export.py") + ":run",
                                  str(experiment), str(work), {})
    finally:
        path.write_bytes(original_env)
    document = {"status": "ok", "result": result}
    output.mkdir(parents=True, exist_ok=True)
    (output / (label + ".json")).write_text(json.dumps(document, indent=2) + "\n")
    return document
