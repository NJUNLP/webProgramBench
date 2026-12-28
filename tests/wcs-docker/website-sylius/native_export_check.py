"""Successful baseline native export on the retained Sylius scene, no setup/reset.

Serialize with output/site.lock. Host collection is the unchanged default copy:
nontransactional, with no preservation guarantee on an interrupted transfer.
Container publication fault tests remain in scene.py / test_publish_exports.py.
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

SCENE = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENE))
import scene as sylius


def main():
    from wcs_cli import Parser, add_output_argument, run_cli, emit
    from wcs_exp.cli import human
    from wcs_exp.results import document

    out = sylius.OUTPUT / "drop-framework-native-export" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out.mkdir(parents=True)
    result_file, events = out / "result.json", out / "events.jsonl"
    parser = Parser(prog="sylius-native-export-check")
    parser.set_defaults(command_id="native-export")
    add_output_argument(parser)

    def execute(args):
        emit("progress", phase="native-export")
        assert any(json.loads(row)["type"] == "wcs.command.progress"
                   for row in events.read_text().splitlines())
        result = sylius.run_export_workflow("drop-framework-native-export")
        host = sylius.EXPERIMENT / "exports"
        assert result["export"]["service"] == result["copy"]["service"] == "website/target"
        assert result["export"]["container_id"] == result["copy"]["container_id"]
        assert result["copy"]["destination"] == str(host)
        assert result["endpoints_file"] == str(host / "endpoints.json")
        assert result["schema_file"] == str(host / "schema.json")
        package = sylius.validate_export_bundle(host)
        report = json.loads((host / ".wcs-publish-report.json").read_text())
        assert set(report["files"]) == set(sylius.FIVE_PIECE)
        for name, metadata in report["files"].items():
            assert metadata["sha256"] == sylius._sha256(host / name)
            assert metadata["bytes"] == (host / name).stat().st_size
        return document("native-export", "ok", {
            "passed": True, "service_omitted": True, "export": result,
            "package": package, "container_publication": report["method"],
            "host_copy_transactional": False,
            "limitation": "default host copy can leave a partial or mixed bundle on failure",
            "optional_host_failure_probe": "removed with shared framework fix",
        }), 0

    options = ["-o", "human", "-o", f"json={result_file}", "-o", f"event={events}"]
    print("[TEST] Baseline native Sylius discovery/export; host copy is nontransactional.", flush=True)
    code = run_cli(options, parser=parser, execute=execute, document=document, human=human)
    result = json.loads(result_file.read_text())
    terminal = json.loads(events.read_text().splitlines()[-1])
    assert terminal["type"] == "wcs.command.finished"
    assert terminal["data"] == {"exit_code": code, "result": result}
    assert code == 0 and result["status"] == "ok", result
    print(f"[PASS] Native baseline export and container report validated. Evidence: {out}", flush=True)
    print(f"[Retained] No reset; cleanup: uv run python {SCENE / 'reset.py'}", flush=True)


if __name__ == "__main__":
    main()
