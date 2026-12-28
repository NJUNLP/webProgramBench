from dataclasses import replace
from subprocess import CompletedProcess
import pytest
from exp_unit_support import populate
from wcs_exp.operations import up
from wcs_resource_manager.ledger import ResourceError


def test_config_drift_rejected_and_no_recreate(registered):
    directory, settings, client, obs, data, connection = registered
    container, _ = populate(registered)
    obs["inventory"] = replace(
        obs["inventory"],
        containers=({**container, "config_hash": "different-version"},),
    )
    with pytest.raises(ResourceError) as exc:
        up(directory, settings)
    assert exc.value.code == "config_drift"
    assert not any("up" in call.args[0] for call in connection.run.call_args_list)
    obs["inventory"] = replace(obs["inventory"], containers=(container,))
    result = up(directory, settings)
    args = connection.run.call_args_list[-1].args[0]
    assert args[-6:] == [
        "up",
        "--wait",
        "--no-build",
        "--pull",
        "never",
        "--no-recreate",
    ]
    assert result["reservation_state"] == "reserved"


def test_partial_failure_retains_reservations_and_progress(registered):
    directory, settings, _, _, _, connection = registered
    connection.run.return_value = CompletedProcess(
        [], 1, b"", b"injected startup failure"
    )
    with pytest.raises(ResourceError) as exc:
        up(directory, settings)
    assert exc.value.data["projects"][0]["completed"] is False
    from wcs_resource_manager.workspace import Workspace

    with Workspace(directory, settings, readonly=True) as workspace:
        assert workspace.batch["phase"] == "reserved"
        assert workspace.resources


def test_second_project_failure_reports_first_completion(
    registered, batch_factory, monkeypatch
):
    from render_support import simple_model
    from wcs_resource_manager import compose_render

    directory, settings, _, obs, _, connection = registered
    other = directory.parent / "two-projects"
    source = batch_factory(
        {"first": simple_model(), "second": simple_model()}, name="two-inputs"
    )
    data = compose_render.render_compose(source, other, settings)
    calls = []

    def run(arguments, **kwargs):
        calls.append(arguments)
        return CompletedProcess([], 0 if len(calls) == 1 else 1, b"", b"second failed")

    connection.run.side_effect = run
    with pytest.raises(ResourceError) as exc:
        up(other, settings)
    assert [p["completed"] for p in exc.value.data["projects"]] == [True, False]
    assert len(exc.value.data["remaining"]) == 1
    assert len(calls) == 2
    from wcs_resource_manager.workspace import Workspace

    with Workspace(other, settings, readonly=True) as workspace:
        assert workspace.batch["phase"] == "reserved"


def test_output_publish_failure_does_not_repeat_startup(registered, monkeypatch):
    from wcs_cli import output
    from wcs_exp.cli import main

    directory, settings, _, _, _, connection = registered
    monkeypatch.chdir(settings.cwd)
    (settings.cwd / ".env").write_text("WCS_RESOURCE_STATE_DIR=state\n")

    def fail(*args):
        raise OSError("injected output publication failure")

    monkeypatch.setattr(output.os, "replace", fail)
    assert main(["up", str(directory), "-o", "json=result.json"]) == 1
    assert connection.run.call_count == 1
    assert "up" in connection.run.call_args.args[0]
