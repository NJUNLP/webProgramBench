from subprocess import CompletedProcess
import pytest
from exp_unit_support import populate
from wcs_exp.operations import copy
from wcs_resource_manager.workspace import Workspace
from wcs_resource_manager.ledger import ResourceError


def test_export_closing_with_broken_compose_and_native_failure(registered):
    directory, settings, _, obs, _, connection = registered
    populate(registered)
    (directory / "zeta.compose.yaml").unlink()
    with Workspace(directory, settings) as workspace:
        workspace.ledger.begin_closing(directory)
    data = copy("out", directory, "zeta/worker", "/state/.", "results/", settings)
    assert data["destination"] == str(directory) + "/results/"
    assert data["reservation_state"] == "closing"
    connection.run.return_value = CompletedProcess([], 1, b"", b"parent does not exist")
    with pytest.raises(ResourceError) as exc:
        copy("out", directory, "zeta/worker", "/state/.", "missing/results", settings)
    assert exc.value.data["source"] == "owned-container:/state/."
    assert connection.run.call_count == 2


def test_output_failure_never_repeats_or_deletes_export(registered, monkeypatch):
    from wcs_exp.cli import main
    from wcs_cli import output

    directory, settings, _, _, _, connection = registered
    populate(registered)
    monkeypatch.chdir(settings.cwd)
    (settings.cwd / ".env").write_text("WCS_RESOURCE_STATE_DIR=state\n")
    destination = directory / "exported.txt"

    def copy_once(*args, **kwargs):
        destination.write_text("exported content")
        return CompletedProcess([], 0, b"", b"")

    connection.run.side_effect = copy_once
    monkeypatch.setattr(
        output.os, "replace", lambda *_: (_ for _ in ()).throw(OSError("late failure"))
    )
    assert (
        main(
            [
                "copy",
                "out",
                str(directory),
                "zeta/worker",
                "/state/data",
                "exported.txt",
                "-o",
                "json=result.json",
            ]
        )
        == 1
    )
    connection.run.assert_called_once()
    assert destination.read_text() == "exported content"


def test_argparse_separator_preserves_dash_prefixed_host_operand(
    registered, monkeypatch, capsys
):
    import json
    from wcs_exp.cli import main

    directory, settings, _, _, _, connection = registered
    populate(registered)
    monkeypatch.chdir(settings.cwd)
    (settings.cwd / ".env").write_text("WCS_RESOURCE_STATE_DIR=state\n")
    assert (
        main(
            [
                "copy",
                "out",
                str(directory),
                "zeta/worker",
                "-o",
                "json",
                "--",
                "/state/data",
                "-result",
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["data"]["destination"] == str(directory) + "/-result"
