#!/usr/bin/env python3
"""Successful native default export only; host copy is NOT transactional.

Use a retained own experiment, with same-site export/prepare serialized.
No Docker lifecycle changes or host-failure injections. Container-side fault
regressions remain in the existing scene; this helper adds no publication layer.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
from unittest.mock import patch

SCENE = Path(__file__).resolve().parent
REPO = SCENE.parents[2]
SITE = "docspell"
DEFAULT_EXPERIMENT = REPO / "tests/wcs-docker/website-docspell/output/run/experiment"
INITIAL = ("initial_rsg.json", "initial_variables.json", "provided_resource_values.json")
EXTRA = ('endpoints.raw.json', 'openapi.native.yml', 'verified-routes.json', 'endpoint-exclusions-report.json', 'native-generation.log', 'native-coverage.json', 'bundle.json')
sys.path[:0] = [str(REPO), str(REPO / "tests")]


def validate(result, experiment, site_input):
    host = experiment / "exports"
    for name in (*INITIAL, *EXTRA, "endpoints.json", "schema.json"):
        assert (host / name).is_file(), f"missing bundle artifact {name}"
    assert result["export"]["service"] == "website/target", result
    assert result["copy"]["destination"] == str(host), result
    for name in ("endpoints", "schema"):
        assert result[f"{name}_file"] == str(host / f"{name}.json"), result
        data = json.loads((host / f"{name}.json").read_text())
        assert data["endpoints" if name == "endpoints" else "tables"], name
    for name in INITIAL:
        assert (host / name).read_bytes() == (site_input / name).read_bytes(), name
    # Receipts belong to the SITE CONTAINER, not the unchanged host collector.
    receipt = host / "bundle.json"
    if SITE == "docspell":
        assert receipt.is_file(), "missing container bundle receipt"
    if receipt.exists():
        files = json.loads(receipt.read_text())["files"]
        assert files, "empty container bundle receipt"
        for name, expected in files.items():
            data = (host / name).read_bytes()
            assert len(data) == expected["bytes"], name
            assert hashlib.sha256(data).hexdigest() == expected["sha256"], name
    return {"service": result["export"]["service"], "destination": str(host),
            "initial_inputs_byte_identical": True, "host_copy_transactional": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", type=Path, default=DEFAULT_EXPERIMENT)
    args = parser.parse_args()
    experiment = args.experiment.resolve()
    assert experiment.is_relative_to(REPO), "use this worktree's own experiment"
    assert (experiment / "experiment.yaml").is_file(), experiment
    from workspace_support import available_local_port, write_workspace_settings
    port = available_local_port()
    out = SCENE / "output/drop-framework"
    work = out / "work"
    work.mkdir(parents=True, exist_ok=True)
    (out / "tmp").mkdir(exist_ok=True)
    os.environ.update(PREFECT_API_URL="", PREFECT_HOME=str(work / "prefect"),
                      PREFECT_SERVER_ANALYTICS_ENABLED="false", TMPDIR=str(out / "tmp"))
    write_workspace_settings(REPO, work)

    from prefect.testing.utilities import prefect_test_harness
    from prefect.settings import PREFECT_API_URL
    from wcs_cli import Parser, add_output_argument, emit, run_cli
    from wcs_exp.cli import human
    from wcs_exp.results import document
    from wcs_exp.workflow_runtime import run_workflow

    cli_parser = Parser(prog=f"{SITE}-native-export")
    cli_parser.set_defaults(command_id="native-export")
    add_output_argument(cli_parser)
    events = out / "native-export.events.jsonl"
    result_file = out / "native-export.json"

    def execute(_args):
        emit("progress", phase="native-export")
        assert any(json.loads(line)["type"] == "wcs.command.progress"
                   for line in events.read_text().splitlines()), "no live progress event"
        try:
            # Empty parameters: real baseline label discovery, not explicit service.
            result = run_workflow(str(REPO / "workflows/testsuite/export.py") + ":run",
                                  str(experiment), str(work), {})
            evidence = validate(result, experiment, REPO / "docker/websites" / SITE / "input")
        except Exception as error:
            return document("native-export", "error", None,
                            errors=[{"code": type(error).__name__, "message": str(error)}]), 1
        (out / "verification.json").write_text(json.dumps(evidence, indent=2) + "\n")
        return document("native-export", "ok", result), 0

    print(f"[native success only] {SITE}: {experiment}; host copy NONTRANSACTIONAL", flush=True)
    # Infrastructure-only port selection. No framework/product operation is patched.
    with patch("prefect.testing.utilities._find_available_port", return_value=port), \
            prefect_test_harness(server_startup_timeout=120):
        (work / ".env").write_text(settings + "\nPREFECT_API_URL=" + str(PREFECT_API_URL.value()) + "\n")
        code = run_cli(["-o", "human", "-o", f"json={result_file}", "-o", f"event={events}"],
                       parser=cli_parser, execute=execute, document=document, human=human)
    result = json.loads(result_file.read_text())
    rows = [json.loads(line) for line in events.read_text().splitlines()]
    assert rows[-1]["type"] == "wcs.command.finished"
    assert rows[-1]["data"] == {"exit_code": code, "result": result}
    assert code == 0 and result["status"] == "ok", result
    print(f"[pass] label discovery, returned paths, complete inputs; evidence: {out}", flush=True)


if __name__ == "__main__":
    main()
