import importlib.util
import json
from pathlib import Path

import pytest

from wcs_cli import run_cli
from wcs_cli import output
from wcs_recipe import cli as recipe_cli
from wcs_resource_manager import cli as resource_cli

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("output_demo", HERE / "demo.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)


def invoke(arguments, calls, code=0):
    def execute(args):
        calls.append(1)
        return demo.document("output", "ok" if code == 0 else "error",
                             json.loads((HERE / "sample.json").read_text()) if code == 0 else None,
                             errors=[] if code == 0 else [{"code": "business_failed", "message": "expected failure"}]), code
    return run_cli(arguments, parser=demo.parser(), execute=execute, document=demo.document, human=demo.human)


def test_one_operation_fans_out_to_identical_results(tmp_path, capsys):
    calls = []
    first, second, report = tmp_path / "第一份.json", tmp_path / "second=copy.json", tmp_path / "human.txt"
    assert invoke(["-o", "human", "-o", f"json={first}", "--output", f"json={second}", "-o", f"human={report}"], calls) == 0
    console = capsys.readouterr()
    assert calls == [1] and console.err == ""
    assert first.read_bytes() == second.read_bytes()
    result = json.loads(first.read_text())
    assert report.read_text() == console.out
    assert result["generated_at"] in console.out
    assert result["data"]["message"] in console.out


def test_only_files_leave_stdout_empty(tmp_path, capsys):
    calls = []
    target = tmp_path / "space in name.json"
    assert invoke(["--output=" + f"json={target}"], calls) == 0
    captured = capsys.readouterr()
    assert captured.out == captured.err == "" and calls == [1]
    assert json.loads(target.read_text())["command"] == "output"


def test_json_stdout_with_human_file(tmp_path, capsys):
    calls = []
    report = tmp_path / "human.txt"
    assert invoke(["-o", "json", "-o", f"human={report}"], calls) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert captured.out.count("\n") == 1 and captured.err == ""
    assert result["generated_at"] in report.read_text() and calls == [1]


def test_relative_output_path_uses_the_callers_directory(tmp_path, capsys, monkeypatch):
    calls = []
    monkeypatch.chdir(tmp_path)
    assert invoke(["-o", "json=result.json"], calls) == 0
    assert calls == [1] and capsys.readouterr().out == ""
    assert json.loads((tmp_path / "result.json").read_text())["status"] == "ok"


def test_multiple_stdout_formats_keep_requested_order(capsys):
    calls = []
    assert invoke(["-o", "human", "-o", "json"], calls) == 0
    captured = capsys.readouterr()
    assert calls == [1] and captured.out.startswith("Output routing demonstration")
    assert json.loads(captured.out.splitlines()[-1])["status"] == "ok"


@pytest.mark.parametrize("bad", [["-o", "csv"], ["-o", "json="], ["--unknown"]])
def test_usage_errors_use_valid_requested_destinations(bad, tmp_path, capsys):
    calls = []
    target = tmp_path / "error.json"
    assert invoke([*bad, "-o", "human", "-o", f"json={target}"], calls) == 2
    captured = capsys.readouterr()
    assert calls == [] and "usage_error" in captured.out
    assert json.loads(target.read_text())["errors"][0]["code"] == "usage_error"


def test_duplicate_files_are_rejected_without_overwrite(tmp_path, capsys):
    calls = []
    target = tmp_path / "result.json"
    target.write_text("preserved")
    assert invoke(["-o", "json", "-o", f"human={target}", "-o", f"json={target}"], calls) == 2
    assert json.loads(capsys.readouterr().out)["errors"][0]["code"] == "usage_error"
    assert calls == [] and target.read_text() == "preserved"


def test_output_preflight_failure_prevents_business(tmp_path, capsys):
    calls = []
    valid = tmp_path / "error.json"
    assert invoke(["-o", "json", "-o", f"json={valid}", "-o", f"json={tmp_path/'missing/result.json'}"], calls) == 1
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["errors"][0]["code"] == "output_failed"
    assert json.loads(valid.read_text()) == result
    assert calls == [] and "output_failed" in captured.err
    assert not list(tmp_path.glob(".*.tmp"))


def test_business_error_is_reported_to_all_destinations(tmp_path, capsys):
    calls = []
    target = tmp_path / "failure.json"
    assert invoke(["-o", "human", "-o", f"json={target}"], calls, code=1) == 1
    captured = capsys.readouterr()
    assert calls == [1] and "business_failed" in captured.out
    assert json.loads(target.read_text())["errors"][0]["code"] == "business_failed"


def test_late_write_failure_does_not_repeat_business(tmp_path, capsys, monkeypatch):
    calls = []
    target = tmp_path / "result.json"
    target.write_text("preserved")
    def fail(*args):
        raise OSError("disk write failed")
    monkeypatch.setattr(output.os, "replace", fail)
    assert invoke(["-o", "human", "-o", f"json={target}"], calls) == 1
    assert calls == [1] and "output_failed" in capsys.readouterr().err
    assert target.read_text() == "preserved"
    assert not list(tmp_path.glob(".*.tmp"))


@pytest.mark.parametrize("module,arguments", [
    (resource_cli, ["host", "status"]),
    (resource_cli, ["compose", "parse", "example.yaml"]),
    (resource_cli, ["compose", "actual", "example"]),
    (resource_cli, ["compose", "conflicts", "example.yaml"]),
    (recipe_cli, ["inspect", "example.yaml"]),
    (recipe_cli, ["assemble", "example.yaml", "--destination", "example"]),
])
def test_every_command_executes_business_once(module, arguments, tmp_path, capsys, monkeypatch):
    calls = []
    def execute(args):
        calls.append(1)
        envelope = module._envelope if module is resource_cli else module._document
        return envelope(args.command_id, "error", None, errors=[{"code": "example", "message": "business executed"}]), 1
    monkeypatch.setattr(module, "execute", execute)
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    assert module.main(["-o", f"json={first}", *arguments, "-o", "human", "-o", f"json={second}"]) == 1
    assert calls == [1] and first.read_bytes() == second.read_bytes()
    assert "business executed" in capsys.readouterr().out


def test_real_assemble_exports_once_for_all_outputs(tmp_path, capsys, monkeypatch):
    original = recipe_cli.export_assembly
    calls = []
    def export(assembly, destination):
        calls.append(destination)
        original(assembly, destination)
    monkeypatch.setattr(recipe_cli, "export_assembly", export)
    first, second, destination = tmp_path / "first.json", tmp_path / "second.json", tmp_path / "composes"
    assert recipe_cli.main(["assemble", str(HERE / "experiment.yaml"), "--destination", str(destination),
                            "-o", "human", "-o", f"json={first}", "-o", f"json={second}"]) == 0
    assert calls == [destination] and first.read_bytes() == second.read_bytes()
    assert (destination / "environment.compose.yaml").is_file()
    result = json.loads(first.read_text())
    assert result["data"]["projects"]["environment"]["file"] == str(destination / "environment.compose.yaml")
    assert "Experiment Compose assembly" in capsys.readouterr().out
